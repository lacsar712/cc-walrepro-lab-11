# -*- coding: utf-8 -*-
"""联读门闩 · 预写日志崩溃重放。"""
from __future__ import annotations

from importlib import import_module
from typing import Any

from db import connect

BUNDLE_CALLS = [
    ("instances_svc", "inst_bundle"),
    ("segments_svc", "segs_bundle"),
    ("checkpoints_svc", "ckpt_bundle"),
    ("torns_svc", "torn_bundle"),
    ("replays_svc", "rply_bundle"),
    ("verifies_svc", "verf_bundle"),
    ("promotes_svc", "prom_bundle")
]
BAD_STATUS = ('撕裂', '截断', '校验坏', '缺口', '未过', '阻塞')


def snapshot(ref: str = "") -> dict[str, Any]:
    packs = {}
    with connect() as conn:
        packs["instances"] = conn.execute("SELECT * FROM db_instance ORDER BY id DESC LIMIT 8").fetchall()
        packs["segments"] = conn.execute("SELECT * FROM wal_segment ORDER BY id DESC LIMIT 8").fetchall()
        packs["checkpoints"] = conn.execute("SELECT * FROM wal_checkpoint ORDER BY id DESC LIMIT 8").fetchall()
        packs["torns"] = conn.execute("SELECT * FROM torn_page ORDER BY id DESC LIMIT 8").fetchall()
        packs["replays"] = conn.execute("SELECT * FROM crash_replay ORDER BY id DESC LIMIT 8").fetchall()
        packs["verifies"] = conn.execute("SELECT * FROM replay_verify ORDER BY id DESC LIMIT 8").fetchall()
        packs["promotes"] = conn.execute("SELECT * FROM wal_promote ORDER BY id DESC LIMIT 8").fetchall()
    pages = {key: [dict(row) for row in rows] for key, rows in packs.items()}
    titles = {
        "instances": "库实例册",
        "segments": "WAL段装载",
        "checkpoints": "检查点钉",
        "torns": "撕裂页探测",
        "replays": "崩溃重放",
        "verifies": "复原校验",
        "promotes": "升正放行",
    }
    from services.page_width_svc import width_views_batch, segment_readiness
    checks = []
    for key, rows in pages.items():
        ok = bool(rows)
        detail = ("已有记录" if ok else "尚无记录")
        if ref:
            detail = detail + " · 引用=" + ref
        checks.append({"title": titles[key], "ok": ok, "detail": detail})
    # 页宽封锁齐套：重放中的实例，库实例册/崩溃重放/段装载三面都不得放行新页宽。
    inst_codes = [str(row.get("inst_code") or "") for row in pages.get("instances", [])]
    views = width_views_batch(inst_codes)
    freeze_checks = []
    locked_keys: set[str] = set()
    for inst_code in dict.fromkeys(inst_codes):
        view = views.get(inst_code) or {}
        if view.get("locked"):
            locked_keys.add(inst_code)
            freeze_checks.append({
                "title": "页宽封锁·" + inst_code,
                "ok": False,
                "locked": True,
                "detail": "崩溃重放 " + str((view.get("active_replays") or ["?"])[0]) + " 运行中锁未落，三面禁止改页宽",
            })
        else:
            freeze_checks.append({
                "title": "页宽封锁·" + inst_code,
                "ok": True,
                "locked": False,
                "detail": "无运行中重放，页宽抽屉可写",
            })
    # 段装载详情齐套判定：重放中的段不得虚报可继续（复用批量口径，零额外连接）。
    segment_guards = []
    for row in pages.get("segments", []):
        seg = dict(row)
        guard = segment_readiness(seg, views.get(str(seg.get("inst_code") or "")))
        segment_guards.append({"seg_no": row.get("seg_no"), **guard})
    from services.rules import rules_bundle
    return {
        "ref": ref,
        "pages": pages,
        "rules": rules_bundle(),
        "readiness": {"summary_zh": "预写重放链齐套概览", "checks": checks},
        "page_width_freeze": {"checks": freeze_checks, "locked_instances": sorted(locked_keys)},
        "segment_guards": segment_guards,
    }


def triage() -> dict[str, Any]:
    items = []
    snap = snapshot()
    for check in snap["readiness"]["checks"]:
        if not check["ok"]:
            items.append({"kind": "缺册", "ref": check["title"], "text": check["detail"]})
    queries = [
        ("db_instance", "库实例册"),
        ("wal_segment", "WAL段装载"),
        ("wal_checkpoint", "检查点钉"),
        ("torn_page", "撕裂页探测"),
        ("crash_replay", "崩溃重放"),
        ("replay_verify", "复原校验"),
        ("wal_promote", "升正放行"),
    ]
    holders = ",".join("?" for _ in BAD_STATUS)
    for table, title in queries:
        with connect() as conn:
            bad = conn.execute(
                "SELECT count(*) AS c FROM " + table + " WHERE status IN (" + holders + ")",
                BAD_STATUS,
            ).fetchone()["c"]
        if bad:
            items.append({"kind": "未闭合", "ref": title, "text": "有" + str(bad) + "条撕裂、截断、缺口或未过"})
    from services.rules import all_rule_entries
    for entry in all_rule_entries():
        items.append({"kind": "规则提示", "ref": entry["slug"], "text": entry["hint"]})
    # 页宽禁令进阻断队列：重放中任何一面改页宽都算阻断，不靠前端自觉。
    from services.page_width_svc import width_views_batch, segment_readiness
    seen: set[str] = set()
    with connect() as conn:
        inst_rows = conn.execute("SELECT DISTINCT inst_code FROM db_instance").fetchall()
        seg_rows = conn.execute("SELECT seg_no, inst_code, status FROM wal_segment").fetchall()
    codes = [str(row["inst_code"] or "") for row in inst_rows]
    views = width_views_batch(codes)
    for inst_code in dict.fromkeys(codes):
        view = views.get(inst_code) or {}
        if view.get("locked") and inst_code not in seen:
            seen.add(inst_code)
            items.append({
                "kind": "页宽封锁",
                "ref": inst_code,
                "text": "崩溃重放 " + str((view.get("active_replays") or ["?"])[0]) + " 运行中，库实例册/崩溃重放/WAL段装载三面禁止改页宽",
            })
    for row in seg_rows:
        seg = dict(row)
        guard = segment_readiness(seg, views.get(str(seg.get("inst_code") or "")))
        if guard.get("locked"):
            items.append({
                "kind": "装载冻结",
                "ref": str(row["seg_no"]),
                "text": guard["detail"],
            })
    return {"count": len(items), "items": items}


def collect_bundles() -> list[dict[str, Any]]:
    found = []
    for mod_name, fn_name in BUNDLE_CALLS:
        module = import_module("services." + mod_name)
        lines = getattr(module, fn_name)()
        found.append({"module": mod_name, "lines": lines, "count": len(lines)})
    return found


def board() -> dict[str, Any]:
    bundles = collect_bundles()
    from services.rules import rules_bundle
    return {
        "title": "预写重放台",
        "chain": "库实例册 → WAL段装载 → 检查点钉 → 撕裂页探测 → 崩溃重放 → 复原校验 → 升正放行",
        "triage": triage(),
        "rules": rules_bundle(),
        "bundles": bundles,
        "bundle_count": len(bundles),
    }


def promote_check(verify_no: str) -> dict[str, Any]:
    key = (verify_no or "").strip()
    if not key:
        return {"status": "阻塞", "promote_ok": False, "reason": "要先点名一条复原校验"}
    with connect() as conn:
        row = conn.execute("SELECT * FROM replay_verify WHERE verify_no=?", (key,)).fetchone()
        torns = conn.execute("SELECT torn_no, page_no, half_gap, status FROM torn_page WHERE status=?", ("撕裂",)).fetchall()
        segments = conn.execute(
            "SELECT seg_no, status FROM wal_segment WHERE status IN ('截断','校验坏','缺口')"
        ).fetchall()
    if not row:
        return {"status": "阻塞", "promote_ok": False, "reason": "找不到校验号 " + key}
    reasons = []
    if row["status"] != "通过":
        reasons.append("校验 " + key + " 当前是" + str(row["status"]) + "，不是通过")
    if int(row["expect_lsn"]) != int(row["got_lsn"]):
        reasons.append("期望日志号与实测日志号不一致")
    if torns:
        reasons.append("仍有 " + str(len(torns)) + " 条撕裂页未改判完好")
    if segments:
        reasons.append("仍有 " + str(len(segments)) + " 段处于截断、校验坏或缺口")
    if reasons:
        return {
            "status": "阻塞",
            "promote_ok": False,
            "reason": "；".join(reasons),
            "verify": dict(row),
            "open_torns": [dict(item) for item in torns],
        }
    return {
        "status": "已升正",
        "promote_ok": True,
        "reason": "校验通过且没有未处理的撕裂页，可以升正",
        "verify": dict(row),
    }
