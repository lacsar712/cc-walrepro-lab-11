# -*- coding: utf-8 -*-
"""失败测乙：WAL 段装载详情不得把重放中途改宽误标成可继续齐套；
并验证库实例册、崩溃重放、WAL 段装载三面在 HTTP 层同挂页宽禁令。
"""
from __future__ import annotations

import pytest

from http_core import handle
from services import page_width_svc as p
from services import instances_svc, replays_svc, segments_svc, wal_gate


@pytest.fixture()
def desk(tmp_path, monkeypatch):
    monkeypatch.setenv("WALREPRO_DATA", str(tmp_path))
    import seed
    seed.seed_data()
    p._ledger_ready = False
    p.ensure_ledger()
    yield


def _login(username: str = "admin") -> str:
    status, payload, *_ = handle("POST", "/api/login", {"username": username, "password": "admin123"}, {}, {})
    import json
    data = json.loads(payload)
    assert status == 200
    return data["token"]


def test_yi_loading_detail_must_not_greenlight_drift(desk):
    """失败测乙：重放中装载详情齐套判定必须为阻断，不能虚报可继续。"""
    seg_before = segments_svc.loading_detail("SEG-01")
    assert seg_before["found"] is True
    assert seg_before["readiness_guard"]["ok"] is True

    replay = replays_svc.create_item(
        {
            "replay_no": "RPL-Y",
            "ckpt_no": "CKPT-01",
            "applied": 1,
            "skipped": 1,
            "status": "重放中",
            "inst_code": "ORD-01",
        },
        "admin",
    )
    assert replay["page_bytes_frozen"] == 64.0

    # 装载详情：重放中一律拒收新页宽、不可继续齐套。
    detail = segments_svc.loading_detail("SEG-01")
    guard = detail["readiness_guard"]
    assert guard["ok"] is False
    assert guard["locked"] is True
    assert guard["frozen_page_bytes"] == 64.0

    # 联读门闩同样不许假绿：snapshot 与 triage 都要暴露封锁。
    snap = wal_gate.snapshot()
    frozen = snap["page_width_freeze"]
    assert "ORD-01" in frozen["locked_instances"]
    assert any(not check["ok"] for check in frozen["checks"] if check["title"] == "页宽封锁·ORD-01")
    seg_guards = {g["seg_no"]: g for g in snap["segment_guards"]}
    assert seg_guards["SEG-01"]["locked"] is True
    triage = wal_gate.triage()
    kinds = {item["kind"] for item in triage["items"]}
    assert "页宽封锁" in kinds and "装载冻结" in kinds

    # 重放收尾后详情才恢复可继续，且三面页宽同一数值。
    replays_svc.update_status(replay["id"], "已重放", "admin")
    p.change_page_width("ORD-01", 128, "admin")
    detail_after = segments_svc.loading_detail("SEG-01")
    assert detail_after["readiness_guard"]["ok"] is True
    assert detail_after["readiness_guard"]["locked"] is False
    assert detail_after["readiness_guard"]["page_bytes"] == 128.0
    assert instances_svc.get_item(1)["page_bytes"] == 128.0
    replay_view = next(row for row in replays_svc.list_items() if row["replay_no"] == "RPL-Y")
    assert replay_view["page_width_view"]["page_bytes"] == 128.0


def test_http_three_sides_return_409_while_replay_active(desk):
    """三面写口在 HTTP 层同挂禁令：实例改宽、段装载夹带页宽都回 409。"""
    token = _login("admin")
    headers = {"X-Walrepro-Token": token}
    replays_svc.create_item(
        {
            "replay_no": "RPL-H",
            "ckpt_no": "CKPT-01",
            "applied": 1,
            "skipped": 1,
            "status": "重放中",
            "inst_code": "ORD-01",
        },
        "admin",
    )

    # 甲面：库实例册页宽抽屉写口。
    status, payload, *_ = handle(
        "POST", "/api/page-width/change",
        {"inst_code": "ORD-01", "page_bytes": 256}, {}, headers,
    )
    import json
    data = json.loads(payload)
    assert status == 409
    assert data["code"] == "replay_active"
    assert data["inst_code"] == "ORD-01"

    # 丙面：段装载通用写口夹带新页宽同样 409。
    status, payload, *_ = handle(
        "POST", "/api/segments",
        {
            "seg_no": "SEG-H",
            "inst_code": "ORD-01",
            "start_lsn": 1,
            "byte_len": 10,
            "fixture_path": "/tmp/h",
            "status": "草稿",
            "page_bytes": 512,
        },
        {}, headers,
    )
    data = json.loads(payload)
    assert status == 409
    assert data["code"] == "replay_active"

    # 页宽抽屉读口径：重放中锁、徽标互斥。
    status, payload, *_ = handle("GET", "/api/page-width/view?inst_code=ORD-01", None, {}, headers)
    view = json.loads(payload)
    assert status == 200 and view["locked"] is True
    assert view["badges"] == ["重放中"]
    assert view["page_bytes"] == 64.0

    # 只读账号连写口都进不来（403），禁令不靠角色绕过。
    obs_token = _login("observer")
    status, *_ = handle(
        "POST", "/api/page-width/change",
        {"inst_code": "ORD-01", "page_bytes": 256}, {},
        {"X-Walrepro-Token": obs_token},
    )
    assert status == 403


def test_http_change_allowed_after_replay_finishes(desk):
    token = _login("admin")
    headers = {"X-Walrepro-Token": token}
    replay = replays_svc.create_item(
        {
            "replay_no": "RPL-F",
            "ckpt_no": "CKPT-01",
            "applied": 1,
            "skipped": 1,
            "status": "重放中",
            "inst_code": "ORD-01",
        },
        "admin",
    )
    status, *_ = handle(
        "POST", "/api/page-width/change",
        {"inst_code": "ORD-01", "page_bytes": 256}, {}, headers,
    )
    assert status == 409
    replays_svc.update_status(replay["id"], "待验", "admin")
    status, payload, *_ = handle(
        "POST", "/api/page-width/change",
        {"inst_code": "ORD-01", "page_bytes": 256}, {}, headers,
    )
    import json
    assert status == 200
    assert json.loads(payload)["item"]["page_bytes"] == 256.0
