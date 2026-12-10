# -*- coding: utf-8 -*-
"""页宽封锁台 · 重放进行中禁止改页宽。

正式页宽的业务键挂在库实例册（db_instance.page_bytes）。崩溃重放一旦进入
「重放中」，同一业务键（实例代号）的页宽即被冻结：库实例册、崩溃重放、
WAL 段装载三面共用这一道锁，重放未结束前任何一面改页宽都拒收，重放结束后
三面才同时放行新页宽。

并发：两名值班可能同时抢改同一库的页宽。进程内每实例一把 threading.Lock
串行化同一业务键的写口，锁内再用 SQLite 事务复查重放状态，避免双写把
正式页宽拧成两套口径。

吞吐：列表读口走批量预取（一次连接取齐所有业务键口径），写口在同一连接
同一事务内完成读-判-写-台账，避免 N+1 连接与多次提交把值班台面压垮。
"""
from __future__ import annotations

import threading
from typing import Any

from db import audit, connect, now_iso

TABLE = "db_instance"
SEG_TABLE = "wal_segment"
REPLAY_TABLE = "crash_replay"
LEDGER_TABLE = "page_width_change"
TITLE = "页宽封锁"

# 重放进行中的状态：崩溃重放册里出现这些状态即视为运行中锁未落。
REPLAY_ACTIVE = ("重放中",)
# 重放已经收尾的状态：只有落到这些状态后，新页宽才三面放行。
REPLAY_DONE = ("已重放", "待验", "通过", "未过", "阻塞")

# 同一业务键一把锁，挡住两名值班同刻双写。
_locks_guard = threading.Lock()
_inst_locks: dict[str, threading.Lock] = {}
# 影子页宽列迁移只做一次，读路径不重复付 PRAGMA/DDL 代价。
_ledger_ready = False


def _lock_for(inst_code: str) -> threading.Lock:
    key = (inst_code or "").strip()
    with _locks_guard:
        lock = _inst_locks.get(key)
        if lock is None:
            lock = threading.Lock()
            _inst_locks[key] = lock
        return lock


def ensure_ledger() -> None:
    """页宽变更台账：每一笔被接受或被拒的改宽都留痕，争用可复盘。"""
    global _ledger_ready
    if _ledger_ready:
        return
    with connect() as conn:
        conn.execute(
            "CREATE TABLE IF NOT EXISTS " + LEDGER_TABLE + "("
            "id INTEGER PRIMARY KEY AUTOINCREMENT,"
            "inst_code TEXT NOT NULL,"
            "old_page_bytes REAL,"
            "new_page_bytes REAL NOT NULL,"
            "outcome TEXT NOT NULL,"
            "reason TEXT,"
            "actor TEXT,"
            "created_at TEXT)"
        )
        # 崩溃重放册补影子页宽：重放开口时冻结的页宽，重放中的新页宽不得顶替。
        cols = {row["name"] for row in conn.execute("PRAGMA table_info(" + REPLAY_TABLE + ")").fetchall()}
        if "inst_code" not in cols:
            conn.execute("ALTER TABLE " + REPLAY_TABLE + " ADD COLUMN inst_code TEXT")
        if "page_bytes_frozen" not in cols:
            conn.execute("ALTER TABLE " + REPLAY_TABLE + " ADD COLUMN page_bytes_frozen REAL")
        conn.commit()
    _ledger_ready = True


class ReplayActiveError(RuntimeError):
    """重放未结束时改页宽，三面统一抛这个冲突。"""

    def __init__(self, inst_code: str, replay_no: str | None = None):
        self.inst_code = inst_code
        self.replay_no = replay_no
        tail = ("（重放 " + replay_no + " 运行中锁未落）") if replay_no else "（崩溃重放运行中锁未落）"
        super().__init__("实例 " + inst_code + " 崩溃重放未结束，禁止改页宽" + tail)


def _replay_chain_inst(conn, replay_no: str) -> str | None:
    """崩溃重放 → 检查点 → WAL 段 → 实例代号，沿链回溯业务键。"""
    row = conn.execute(
        "SELECT inst_code, ckpt_no FROM " + REPLAY_TABLE + " WHERE replay_no=?",
        (replay_no,),
    ).fetchone()
    if not row:
        return None
    direct = row["inst_code"]
    if direct:
        return direct
    seg = conn.execute(
        "SELECT inst_code FROM wal_segment WHERE seg_no=(SELECT seg_no FROM wal_checkpoint WHERE ckpt_no=?)",
        (row["ckpt_no"],),
    ).fetchone()
    return seg["inst_code"] if seg else None


def _active_replays_conn(conn, inst_code: str) -> list[dict[str, Any]]:
    key = (inst_code or "").strip()
    if not key:
        return []
    placeholders = ",".join("?" for _ in REPLAY_ACTIVE)
    direct = conn.execute(
        "SELECT replay_no, ckpt_no, status, page_bytes_frozen FROM " + REPLAY_TABLE
        + " WHERE inst_code=? AND status IN (" + placeholders + ") ORDER BY id",
        (key, *REPLAY_ACTIVE),
    ).fetchall()
    rows = list(direct)
    if not rows:
        # 旧数据没有 inst_code 列值时，沿 ckpt_no → 段链回溯。
        chained = conn.execute(
            "SELECT r.replay_no, r.ckpt_no, r.status, r.page_bytes_frozen"
            " FROM " + REPLAY_TABLE + " r"
            " JOIN wal_checkpoint c ON c.ckpt_no = r.ckpt_no"
            " JOIN wal_segment s ON s.seg_no = c.seg_no"
            " WHERE s.inst_code=? AND r.status IN (" + placeholders + ")"
            " ORDER BY r.id",
            (key, *REPLAY_ACTIVE),
        ).fetchall()
        rows = list(chained)
    return [dict(row) for row in rows]


def active_replays(inst_code: str) -> list[dict[str, Any]]:
    """该业务键下所有仍在重放中的重放单（含冻结的影子页宽）。"""
    ensure_ledger()
    with connect() as conn:
        return _active_replays_conn(conn, inst_code)


def is_replay_active(inst_code: str) -> bool:
    return bool(active_replays(inst_code))


def _coerce_page_bytes(value: Any) -> float:
    try:
        width = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError("页宽必须是数字") from exc
    if width <= 0:
        raise ValueError("页宽必须为正数")
    return width


def _record_ledger(conn, inst_code: str, old: Any, new: float, outcome: str, reason: str, actor: str) -> None:
    conn.execute(
        "INSERT INTO " + LEDGER_TABLE
        + "(inst_code, old_page_bytes, new_page_bytes, outcome, reason, actor, created_at)"
        + " VALUES (?,?,?,?,?,?,?)",
        (inst_code, old, new, outcome, reason, actor or "system", now_iso()),
    )


def change_page_width(inst_code: str, new_page_bytes: Any, actor: str) -> dict[str, Any]:
    """正式页宽唯一写口。重放中拒收；同业务键串行，杜绝双写。

    返回更新后的实例行；重放未结束抛 ReplayActiveError（HTTP 翻 409）。
    读-判-写-台账在同一连接同一事务内完成，单次提交，吞吐不被多次 fsync 拖垮。
    """
    key = (inst_code or "").strip()
    if not key:
        raise ValueError("实例代号不能为空")
    width = _coerce_page_bytes(new_page_bytes)
    lock = _lock_for(key)
    with lock:
        with connect() as conn:
            row = conn.execute(
                "SELECT id, page_bytes, status FROM " + TABLE + " WHERE inst_code=?",
                (key,),
            ).fetchone()
            if not row:
                raise ValueError("实例 " + key + " 不在库实例册")
            old_width = float(row["page_bytes"])
            active = _active_replays_conn(conn, key)
            if active:
                replay_no = active[0].get("replay_no")
                err = ReplayActiveError(key, replay_no)
                _record_ledger(conn, key, old_width, width, "拒收", str(err), actor)
                conn.commit()
                audit(TABLE, int(row["id"]), "page-width-blocked", str(err), actor)
                raise err
            if width == old_width:
                _record_ledger(conn, key, old_width, width, "放行", "页宽未变", actor)
            else:
                conn.execute(
                    "UPDATE " + TABLE + " SET page_bytes=?, updated_at=? WHERE id=?",
                    (width, now_iso(), row["id"]),
                )
                _record_ledger(conn, key, old_width, width, "放行", "重放已结束，三面放行新页宽", actor)
            conn.commit()
            item = conn.execute("SELECT * FROM " + TABLE + " WHERE id=?", (row["id"],)).fetchone()
            result = dict(item)
        if width != old_width:
            audit(TABLE, int(row["id"]), "page-width", str(old_width) + " -> " + str(width), actor)
        return result


def guard_segment_payload(payload: dict[str, Any], actor: str) -> None:
    """WAL 段装载写口：重放中不允许借装载详情塞入新页宽。

    段表本身没有页宽列，调用方把装载详情里携带的页宽（page_bytes /
    page_size / new_page_bytes）递进来；该实例重放中一律拒收，避免装载边
    把中途改宽误标成可继续齐套。
    """
    data = payload or {}
    inst_code = str(data.get("inst_code") or "").strip()
    width_keys = ("page_bytes", "page_size", "new_page_bytes")
    if not inst_code or not any(data.get(k) not in (None, "") for k in width_keys):
        return
    width_value = next((data[k] for k in width_keys if data.get(k) not in (None, "")), None)
    width = _coerce_page_bytes(width_value)
    lock = _lock_for(inst_code)
    with lock:
        with connect() as conn:
            active = _active_replays_conn(conn, inst_code)
            if active:
                err = ReplayActiveError(inst_code, active[0].get("replay_no"))
                _record_ledger(conn, inst_code, None, width, "拒收", "段装载详情改宽：" + str(err), actor)
                conn.commit()
                raise err


def freeze_on_replay_start(item_id: int) -> dict[str, Any] | None:
    """崩溃重放进入「重放中」时冻结影子页宽。

    影子页宽取重放链回溯到的实例当前正式页宽；重放中它就是唯一合法口径，
    正式页宽若被其他面改动也不得顶替（写口本身已封，这里再留快照对账）。
    """
    with connect() as conn:
        row = conn.execute("SELECT * FROM " + REPLAY_TABLE + " WHERE id=?", (item_id,)).fetchone()
        if not row:
            return None
        if str(row["status"]) not in REPLAY_ACTIVE:
            return dict(row)
        inst_code = row["inst_code"] or _replay_chain_inst(conn, str(row["replay_no"]))
        frozen = row["page_bytes_frozen"]
        if inst_code and frozen is None:
            inst = conn.execute(
                "SELECT page_bytes FROM " + TABLE + " WHERE inst_code=?",
                (inst_code,),
            ).fetchone()
            frozen = float(inst["page_bytes"]) if inst else None
            conn.execute(
                "UPDATE " + REPLAY_TABLE + " SET inst_code=?, page_bytes_frozen=?, updated_at=? WHERE id=?",
                (inst_code, frozen, now_iso(), item_id),
            )
            conn.commit()
        return dict(conn.execute("SELECT * FROM " + REPLAY_TABLE + " WHERE id=?", (item_id,)).fetchone())


def _view_conn(conn, key: str) -> dict[str, Any]:
    rows = conn.execute(
        "SELECT id, page_bytes, status FROM " + TABLE + " WHERE inst_code=?",
        (key,),
    ).fetchall()
    if not rows:
        return {"inst_code": key, "found": False, "locked": False, "badges": []}
    current = float(rows[0]["page_bytes"])
    active = _active_replays_conn(conn, key)
    locked = bool(active)
    frozen = float(active[0]["page_bytes_frozen"]) if active and active[0].get("page_bytes_frozen") is not None else None
    seg_rows = conn.execute(
        "SELECT seg_no, status FROM " + SEG_TABLE + " WHERE inst_code=? ORDER BY id",
        (key,),
    ).fetchall()
    ledger = conn.execute(
        "SELECT outcome, count(*) AS c FROM " + LEDGER_TABLE + " WHERE inst_code=? GROUP BY outcome",
        (key,),
    ).fetchall()
    badges: list[str] = []
    # 重放中徽与已改页宽徽互斥并写：重放未结束只挂运行中锁。
    if locked:
        badges.append("重放中")
    changed = frozen is not None and float(frozen) != current
    if changed and not locked:
        badges.append("已改页宽")
    return {
        "inst_code": key,
        "found": True,
        "locked": locked,
        "status": rows[0]["status"],
        "page_bytes": current,
        "frozen_page_bytes": frozen,
        "active_replays": [item.get("replay_no") for item in active],
        "changed_after_freeze": changed,
        "segments": [dict(item) for item in seg_rows],
        "ledger": {item["outcome"]: item["c"] for item in ledger},
        "badges": badges,
        "rule": "重放进行中禁止改页宽；重放结束后库实例册、崩溃重放、WAL段装载三面同时放行新页宽",
    }


def width_view(inst_code: str) -> dict[str, Any]:
    """三面页宽抽屉共用的同一份口径。"""
    key = (inst_code or "").strip()
    if not key:
        return {"inst_code": "", "found": False, "locked": False, "badges": []}
    with connect() as conn:
        return _view_conn(conn, key)


def width_views_batch(inst_codes: list[str]) -> dict[str, dict[str, Any]]:
    """批量口径：列表读口一次连接取齐所有业务键，避免逐行 N+1。"""
    keys = []
    for code in inst_codes:
        key = str(code or "").strip()
        if key and key not in keys:
            keys.append(key)
    if not keys:
        return {}
    out: dict[str, dict[str, Any]] = {}
    with connect() as conn:
        for key in keys:
            out[key] = _view_conn(conn, key)
    return out


def segment_readiness(seg_row: dict[str, Any], view: dict[str, Any] | None = None) -> dict[str, Any]:
    """装载详情齐套判定：重放中的实例，段不得把中途改宽标成可继续。

    可传入已预取的 width_view 复用口径；不传则按业务键单查。
    """
    inst_code = str(seg_row.get("inst_code") or "").strip()
    if view is None:
        view = width_view(inst_code) if inst_code else {"found": False, "locked": False}
    if not inst_code or not view.get("found"):
        return {
            "ok": not inst_code,
            "locked": False,
            "detail": "无实例口径，跳过页宽封锁判定" if not inst_code else "实例 " + inst_code + " 不在册",
            "frozen_page_bytes": None,
            "page_bytes": None,
            "width_drift": False,
        }
    locked = bool(view.get("locked"))
    frozen = view.get("frozen_page_bytes")
    current = view.get("page_bytes")
    width_drift = frozen is not None and current is not None and float(frozen) != float(current)
    if locked:
        return {
            "ok": False,
            "locked": True,
            "detail": "实例 " + inst_code + " 崩溃重放运行中，段装载详情拒收新页宽，不得标记可继续齐套",
            "frozen_page_bytes": frozen,
            "page_bytes": current,
            "width_drift": width_drift,
        }
    return {
        "ok": True,
        "locked": False,
        "detail": "无运行中重放，段装载可按现行页宽继续",
        "frozen_page_bytes": None,
        "page_bytes": current,
        "width_drift": width_drift,
    }


def ledger_items(limit: int = 100) -> list[dict[str, Any]]:
    with connect() as conn:
        rows = conn.execute(
            "SELECT * FROM " + LEDGER_TABLE + " ORDER BY id DESC LIMIT ?",
            (limit,),
        ).fetchall()
    return [dict(row) for row in rows]
