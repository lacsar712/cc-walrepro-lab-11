# -*- coding: utf-8 -*-
"""失败测甲 · 争用失败测：重放尚未结束时页宽不得被改掉；
两名值班争用同一库页宽时正式页宽不得双写。

三面同挂禁令：库实例册（页宽写口）、崩溃重放（运行中锁）、
WAL 段装载（装载详情拒收新页宽）。
"""
from __future__ import annotations

import threading

import pytest

from services import page_width_svc as p
from services import instances_svc, replays_svc, segments_svc


@pytest.fixture()
def desk(tmp_path, monkeypatch):
    monkeypatch.setenv("WALREPRO_DATA", str(tmp_path))
    import seed
    from db import connect
    seed.seed_data()
    p._ledger_ready = False
    p.ensure_ledger()
    yield {"connect": connect}


def _start_replay(inst_code: str = "ORD-01", replay_no: str = "RPL-LOCK"):
    return replays_svc.create_item(
        {
            "replay_no": replay_no,
            "ckpt_no": "CKPT-01",
            "applied": 1,
            "skipped": 1,
            "status": "重放中",
            "inst_code": inst_code,
        },
        "admin",
    )


def test_jia_replay_active_blocks_page_width_change_on_three_sides(desk):
    """失败测甲：重放尚未结束，任何一面改页宽都必须被拒收。"""
    before = instances_svc.get_item(1)
    assert before["page_bytes"] == 64.0
    replay = _start_replay()

    # 崩溃重放进度必须挂运行中锁，并冻结影子页宽。
    assert replay["replay_running_lock"] is True
    assert replay["page_bytes_frozen"] == 64.0
    view = p.width_view("ORD-01")
    assert view["locked"] is True
    # 重放中徽与已改页宽徽互斥并写：只许出现重放中。
    assert view["badges"] == ["重放中"]
    assert "已改页宽" not in view["badges"]

    # 甲面：库实例册页宽写口拒收（409 口径）。
    with pytest.raises(p.ReplayActiveError):
        p.change_page_width("ORD-01", 256, "duty-a")
    # 借新建实例写口塞同业务键新页宽同样拒收。
    with pytest.raises(p.ReplayActiveError):
        instances_svc.create_item(
            {
                "inst_code": "ORD-01",
                "engine_name": "heap",
                "page_bytes": 256,
                "wal_dir": "/var/lib/wal/ord",
                "status": "草稿",
            },
            "duty-a",
        )
    # 丙面：WAL 段装载详情夹带新页宽拒收。
    with pytest.raises(p.ReplayActiveError):
        segments_svc.create_item(
            {
                "seg_no": "SEG-LOCK",
                "inst_code": "ORD-01",
                "start_lsn": 1,
                "byte_len": 10,
                "fixture_path": "/tmp/seg-lock",
                "status": "草稿",
                "page_bytes": 512,
            },
            "duty-a",
        )

    # 正式页宽一行不动：影子页宽不得当现行。
    after = instances_svc.get_item(1)
    assert after["page_bytes"] == 64.0
    ledger = p.ledger_items()
    assert ledger, "拒收必须留痕，争用可复盘"
    assert all(row["outcome"] == "拒收" for row in ledger)
    assert {row["new_page_bytes"] for row in ledger} >= {256.0, 512.0}


def test_jia_unlock_only_after_replay_finishes(desk):
    """重放结束后三面才允许新页宽，且三面读到同一数值。"""
    replay = _start_replay(replay_no="RPL-U")
    with pytest.raises(p.ReplayActiveError):
        p.change_page_width("ORD-01", 256, "admin")
    replays_svc.update_status(replay["id"], "已重放", "admin")

    view = p.width_view("ORD-01")
    assert view["locked"] is False
    item = p.change_page_width("ORD-01", 256, "admin")
    assert item["page_bytes"] == 256.0

    # 三面口径一致：实例主行、重放边、装载边都是同一个现行页宽。
    inst = instances_svc.get_item(1)
    replay_rows = replays_svc.list_items()
    seg_rows = segments_svc.list_items()
    target_replay = next(row for row in replay_rows if row["replay_no"] == "RPL-U")
    target_seg = next(row for row in seg_rows if row["seg_no"] == "SEG-01")
    assert inst["page_bytes"] == 256.0
    assert target_replay["page_width_view"]["page_bytes"] == 256.0
    assert target_seg["page_width_view"]["page_bytes"] == 256.0
    assert target_seg["readiness_guard"]["ok"] is True


def test_contention_two_duties_cannot_double_write(desk):
    """争用失败测：两名值班抢改同一库页宽，重放中双双拒收，
    重放后也必须串行落成单一正式值，台账逐笔留痕。"""
    replay = _start_replay(replay_no="RPL-C")
    outcomes: list[tuple[str, str]] = []

    def duty(width: int, actor: str) -> None:
        try:
            p.change_page_width("ORD-01", width, actor)
            outcomes.append((actor, "ok"))
        except p.ReplayActiveError:
            outcomes.append((actor, "blocked"))

    threads = [
        threading.Thread(target=duty, args=(256, "duty-a")),
        threading.Thread(target=duty, args=(512, "duty-b")),
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sorted(outcomes) == [("duty-a", "blocked"), ("duty-b", "blocked")]
    assert instances_svc.get_item(1)["page_bytes"] == 64.0

    # 重放结束后并发改宽：锁内串行，正式页宽只能是其中一个值且全表唯一。
    replays_svc.update_status(replay["id"], "已重放", "admin")
    post: list[tuple[str, str]] = []

    def duty_after(width: int, actor: str) -> None:
        try:
            p.change_page_width("ORD-01", width, actor)
            post.append((actor, "ok"))
        except Exception as exc:  # pragma: no cover - 争用不应抛错
            post.append((actor, repr(exc)))

    threads = [
        threading.Thread(target=duty_after, args=(1024, "duty-a")),
        threading.Thread(target=duty_after, args=(2048, "duty-b")),
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert {result for _, result in post} == {"ok"}
    final_width = instances_svc.get_item(1)["page_bytes"]
    assert final_width in (1024.0, 2048.0)
    # 全库只有一个正式页宽值，不存在两套页格子口径。
    with desk["connect"]() as conn:
        values = {
            row["page_bytes"]
            for row in conn.execute("SELECT page_bytes FROM db_instance WHERE inst_code='ORD-01'").fetchall()
        }
    assert values == {final_width}
    accepted = [row for row in p.ledger_items() if row["outcome"] == "放行"]
    rejected = [row for row in p.ledger_items() if row["outcome"] == "拒收"]
    assert len(accepted) == 2 and len(rejected) == 2
