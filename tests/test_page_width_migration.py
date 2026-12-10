# -*- coding: utf-8 -*-
"""迁移回归：全新库在任何写口被调用前，只读请求也不得因缺列报 500。

复现路径：observer 登录后直接 GET /api/page-width/view，
此时 crash_replay 必须已带 inst_code / page_bytes_frozen 列。
"""
from __future__ import annotations

import json

import pytest

from http_core import handle


@pytest.fixture()
def fresh_db(tmp_path, monkeypatch):
    monkeypatch.setenv("WALREPRO_DATA", str(tmp_path))
    import auth
    import db
    import services.page_width_svc as p
    monkeypatch.setattr(p, "_ledger_ready", False)
    db.ensure_db()
    auth.ensure_users()  # 仅建登录用户，仍不触发页宽迁移
    yield


def _login(username: str) -> str:
    status, payload, *_ = handle(
        "POST", "/api/login",
        {"username": username, "password": "admin123"}, {}, {},
    )
    assert status == 200
    return json.loads(payload)["token"]


def test_view_works_on_fresh_db_before_any_write(fresh_db):
    from db import connect
    # 新库建表已直接带影子页宽列；旧库则由 ensure_ledger 在启动/首读时补列。
    with connect() as conn:
        cols = {row["name"] for row in conn.execute("PRAGMA table_info(crash_replay)").fetchall()}
    assert {"inst_code", "page_bytes_frozen"} <= cols

    token = _login("observer")
    status, payload, *_ = handle(
        "GET", "/api/page-width/view?inst_code=ORD-01", None, {},
        {"X-Walrepro-Token": token},
    )
    assert status == 200, f"只读请求不得 500，实际 {status}: {payload!r}"
    data = json.loads(payload)
    assert data["found"] is False  # 空库无实例，但接口正常返回
    assert data["locked"] is False


def test_legacy_db_gets_columns_on_boot(tmp_path, monkeypatch):
    """旧库（crash_replay 无影子页宽列）在 boot 后自动迁移。"""
    monkeypatch.setenv("WALREPRO_DATA", str(tmp_path))
    import db
    from db import connect
    import services.page_width_svc as p
    monkeypatch.setattr(p, "_ledger_ready", False)  # 复位进程内迁移缓存
    db.ensure_db()
    with connect() as conn:
        # 回退成旧结构，模拟升级前的库。
        conn.execute("CREATE TABLE crash_replay_old AS SELECT id,replay_no,ckpt_no,applied,skipped,status,note,actor,created_at,updated_at FROM crash_replay")
        conn.execute("DROP TABLE crash_replay")
        conn.execute("ALTER TABLE crash_replay_old RENAME TO crash_replay")
        cols = {row["name"] for row in conn.execute("PRAGMA table_info(crash_replay)").fetchall()}
        conn.commit()
    assert "page_bytes_frozen" not in cols

    import http_core
    http_core.boot()
    with connect() as conn:
        cols = {row["name"] for row in conn.execute("PRAGMA table_info(crash_replay)").fetchall()}
    assert {"inst_code", "page_bytes_frozen"} <= cols


def test_snapshot_and_triage_work_on_fresh_db(fresh_db):
    from services import wal_gate
    # 不经过任何写口直接联读，旧结构下也不得抛异常。
    snap = wal_gate.snapshot()
    assert "page_width_freeze" in snap
    triage = wal_gate.triage()
    assert "count" in triage
