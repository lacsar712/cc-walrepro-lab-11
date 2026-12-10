# -*- coding: utf-8 -*-
"""吞吐压测护栏：页宽封锁不得把值班台面读口压破线。

读口（列表/联读/抽屉）走批量预取，200 行台面数据下必须保持百级 ops/s；
写口沿用系统既有的双提交审计结构，只要求不慢于既有通用写口的同档水平。
破线即视为本需求未完成。
"""
from __future__ import annotations

import time

import pytest

from db import connect, now_iso
from services import page_width_svc as p
from services import replays_svc, segments_svc, wal_gate


@pytest.fixture()
def bench_desk(tmp_path, monkeypatch):
    monkeypatch.setenv("WALREPRO_DATA", str(tmp_path))
    import seed
    seed.seed_data()
    p._ledger_ready = False
    p.ensure_ledger()
    with connect() as conn:
        for i in range(200):
            conn.execute(
                "INSERT INTO wal_segment(seg_no,inst_code,start_lsn,byte_len,fixture_path,status,note,actor,created_at,updated_at)"
                " VALUES (?,?,?,?,?,?,?,?,?,?)",
                (f"SB{i}", "ORD-01", float(i), 10.0, "/tmp/x", "草稿", "b", "s", now_iso(), now_iso()),
            )
            conn.execute(
                "INSERT INTO crash_replay(replay_no,ckpt_no,applied,skipped,status,note,actor,created_at,updated_at,inst_code)"
                " VALUES (?,?,?,?,?,?,?,?,?,?)",
                (f"RB{i}", "CKPT-01", 1.0, 1.0, "草稿", "b", "s", now_iso(), now_iso(), "ORD-01"),
            )
        conn.commit()
    yield


def _rate(fn, rounds: int) -> float:
    fn()  # warm
    start = time.perf_counter()
    for _ in range(rounds):
        fn()
    return rounds / (time.perf_counter() - start)


def test_read_throughput_holds_under_guard(bench_desk):
    # 读口护栏：200 行台面数据下列表/联读仍须百级 ops/s（N+1 时仅个位数）。
    assert _rate(segments_svc.list_items, 30) > 100
    assert _rate(replays_svc.list_items, 30) > 100
    assert _rate(wal_gate.snapshot, 30) > 100
    assert _rate(lambda: p.width_view("ORD-01"), 100) > 300


def test_write_throughput_not_below_existing_pattern(bench_desk):
    # 写口护栏：页宽写口与既有通用写口同为“事务提交 + 审计提交”结构，
    # 同档数据下不得显著更慢（允许 0.5 倍的环境抖动余量）。
    def generic_write(i: int) -> None:
        segments_svc.create_item(
            {
                "seg_no": f"GW{i}",
                "inst_code": "ORD-02",
                "start_lsn": float(i),
                "byte_len": 1.0,
                "fixture_path": "/tmp/g",
                "status": "草稿",
            },
            "s",
        )

    rounds = 20
    start = time.perf_counter()
    for i in range(rounds):
        generic_write(i)
    baseline = rounds / (time.perf_counter() - start)

    start = time.perf_counter()
    for _ in range(rounds):
        p.change_page_width("ORD-02", 64.0, "s")  # 同值，仅台账留痕
    guarded = rounds / (time.perf_counter() - start)
    assert guarded >= baseline * 0.5


def test_mixed_contention_keeps_throughput(bench_desk):
    """争用期间吞吐要稳住：大量并发读与被拒写混合，读口不破线、写口全拒收。

    阈值相对同一次运行内测得的通用写口基线（同磁盘、同 fsync 条件），
    避免用绝对 ops/s 时被磁盘本身的快慢误判。
    """
    replays_svc.create_item(
        {
            "replay_no": "RPL-BENCH",
            "ckpt_no": "CKPT-01",
            "applied": 1,
            "skipped": 1,
            "status": "重放中",
            "inst_code": "ORD-01",
        },
        "admin",
    )

    # 同盘基线：既有通用写口（同为双提交结构）的单写耗时。
    base_rounds = 20
    start = time.perf_counter()
    for i in range(base_rounds):
        segments_svc.create_item(
            {
                "seg_no": f"BASE{i}",
                "inst_code": "ORD-02",
                "start_lsn": float(i),
                "byte_len": 1.0,
                "fixture_path": "/tmp/g",
                "status": "草稿",
            },
            "s",
        )
    baseline_write_secs = (time.perf_counter() - start) / base_rounds

    rejected = 0
    rounds = 40

    def blocked_write(i: int) -> None:
        nonlocal rejected
        try:
            p.change_page_width("ORD-01", 128.0 + i, "duty")
        except p.ReplayActiveError:
            rejected += 1

    start = time.perf_counter()
    for i in range(rounds):
        blocked_write(i)
        wal_gate.snapshot()  # 争用期间联读不被锁拖垮（读路径不抢实例写锁）
    elapsed = time.perf_counter() - start
    assert rejected == rounds
    # 40 笔被拒写（与基线同构的双提交）+ 40 次毫秒级联读，允许 50% 抖动余量；
    # 超出即说明争用路径引入了额外串行或连接退化。
    assert elapsed <= baseline_write_secs * rounds * 1.5
