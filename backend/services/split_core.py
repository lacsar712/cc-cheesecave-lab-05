# -*- coding: utf-8 -*-
"""cheesecave-05 · 木箱拆签域核心（母签拆痕 × 子签集合 × 对账门闩）。

铁律（题目定档）：
- 拆签必须在 *同一事务* 内写「子签集合 crate_sub_seal」与「母签拆痕 crate_split_mark」；
  拆痕未落则整笔回滚，子签正式条零增，失败详情落 crate_split_attempt 并带缺痕码；
- 甲路径 alpha：严格同事务，缺痕即回滚（SplitMarkMissing -> SPLIT_MARK_MISSING）；
- 乙路径 beta：意图先写快照表 crate_split_intent 并沉旁路账册 split_ledger，
  正式零改；升正 promote 时同事务补痕、子签转正式、母签降只读归档，出厂改读子签集合；
- 同一母签并发抢拆只许一路成功：BEGIN IMMEDIATE 串行化 + 事务内复检 +
  「已拆母签」部分唯一索引三重保险；
- 定档后禁止「子签有、拆痕无」：reconcile/factory_release 对孤儿正式子签硬红，
  crates_svc / racks_svc / cave_gate 三个读面共用本模块对账结果，禁止单点假绿。
"""
from __future__ import annotations

import json
import secrets
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any, Iterator

from db import audit, connect, now_iso

# ---- 缺痕/冲突码（详情页与附页据此显示拒因，不得自创“齐套”文案）----
OK_MARK_CODE = "SPLIT_MARK_OK"
MISSING_MARK_CODE = "SPLIT_MARK_MISSING"          # 缺痕码：母签拆分痕未落
RACE_CONFLICT_CODE = "SPLIT_RACE_CONFLICT"        # 抢拆落败
ALREADY_SPLIT_CODE = "SPLIT_ALREADY_SPLIT"        # 母签已拆归档
INTENT_PENDING_CODE = "SPLIT_INTENT_PENDING"      # 乙意向在途未升正
CHILD_WITHOUT_MARK_CODE = "SPLIT_CHILD_WITHOUT_MARK"  # 子签有、拆痕无
EMPTY_MARK_CODE = "SPLIT_MARK_EMPTY_ROW"          # 拆痕表空行/缺关键字段
MARK_WITHOUT_CHILDREN_CODE = "SPLIT_MARK_WITHOUT_CHILDREN"  # 有痕无子/子不足
DOUBLE_MARK_CODE = "SPLIT_DOUBLE_MARK"            # 同一母签两条已拆痕
INTENT_PROMOTED_NO_MARK_CODE = "SPLIT_INTENT_PROMOTED_NO_MARK"


class SplitError(ValueError):
    """拆签业务错误；code 会透传到 HTTP 响应与拆签详情。"""

    code = "SPLIT_ERROR"
    http_status = 400

    def __init__(self, message: str, code: str | None = None, http_status: int | None = None):
        super().__init__(message)
        if code:
            self.code = code
        if http_status:
            self.http_status = http_status


class SplitMarkMissing(SplitError):
    code = MISSING_MARK_CODE
    http_status = 409


class SplitConflict(SplitError):
    code = RACE_CONFLICT_CODE
    http_status = 409


class SplitNotFound(SplitError):
    code = "SPLIT_REF_NOT_FOUND"
    http_status = 404


REJECT_ZH = {
    MISSING_MARK_CODE: "母签拆分痕未落，拆签整笔回滚，子签未正式（缺痕码 SPLIT_MARK_MISSING）",
    RACE_CONFLICT_CODE: "同一母签已被另一席抢拆成功，本路请求冲突落败（SPLIT_RACE_CONFLICT）",
    ALREADY_SPLIT_CODE: "母签已拆并降为只读归档，禁止重复拆签（SPLIT_ALREADY_SPLIT）",
    INTENT_PENDING_CODE: "乙路径拆签意向在途：快照已落、旁路账册已沉，正式零改，升正前不得按齐套出厂（SPLIT_INTENT_PENDING）",
    CHILD_WITHOUT_MARK_CODE: "子签已存在但母签拆痕缺失；定档后禁止『子签有、拆痕无』（SPLIT_CHILD_WITHOUT_MARK）",
    EMPTY_MARK_CODE: "拆痕表存在空行：拆痕号/母签/痕码缺失（SPLIT_MARK_EMPTY_ROW）",
    MARK_WITHOUT_CHILDREN_CODE: "母签拆痕已落但子签集合不足，半拆不得刷齐套（SPLIT_MARK_WITHOUT_CHILDREN）",
    DOUBLE_MARK_CODE: "同一母签存在两条已拆拆痕，争用保护失效（SPLIT_DOUBLE_MARK）",
    INTENT_PROMOTED_NO_MARK_CODE: "乙意向已标记升正但查无拆痕（SPLIT_INTENT_PROMOTED_NO_MARK）",
}

# 只有这些状态的母签本身是可出厂单元；草稿母签不算放行单元。
RELEASABLE_MOTHER_STATUS = {"已签发", "正式", "已封", "已完成"}
TWO_CHILDREN = 2


# ---------------------------------------------------------------------------
# 基础工具
# ---------------------------------------------------------------------------
def _new_no(prefix: str) -> str:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d%H%M%S")
    return f"{prefix}-{stamp}-{secrets.token_hex(3)}-{uuid.uuid4().hex[:4]}"


@contextmanager
def _immediate_tx() -> Iterator[sqlite3.Connection]:
    """显式 BEGIN IMMEDIATE 的写事务：第一个写者拿 RESERVED 锁，并发拆签在此串行。"""
    conn = connect()
    conn.isolation_level = None  # 关闭 sqlite3 模块的隐式事务，全部显式控制
    try:
        conn.execute("BEGIN IMMEDIATE")
        yield conn
        conn.execute("COMMIT")
    except BaseException:
        try:
            conn.execute("ROLLBACK")
        except Exception:
            pass
        raise
    finally:
        conn.close()


def _find_mother(conn: sqlite3.Connection, ref: Any) -> sqlite3.Row | None:
    if ref is None:
        return None
    if isinstance(ref, int) or (isinstance(ref, str) and str(ref).strip().isdigit()):
        row = conn.execute(
            "SELECT * FROM crate_seal WHERE id=?", (int(str(ref).strip()),)
        ).fetchone()
        if row is not None:
            return row
    text = str(ref).strip()
    return conn.execute("SELECT * FROM crate_seal WHERE crate_no=?", (text,)).fetchone()


def _load_mother(ref: Any) -> dict[str, Any] | None:
    with connect() as conn:
        row = _find_mother(conn, ref)
    return dict(row) if row else None


def _normalize_specs(mother: dict[str, Any], child_codes: list[Any] | None) -> list[dict[str, Any]]:
    """把入参规整为恰好两张子签的规格；缺省按母签号自动生成。"""
    if child_codes is None:
        codes = [f"{mother['crate_no']}-S1", f"{mother['crate_no']}-S2"]
    else:
        codes = [str(c).strip() for c in child_codes if str(c or "").strip()]
        if len(codes) != TWO_CHILDREN:
            raise SplitError(
                f"一张母签必须拆成 {TWO_CHILDREN} 张子签，当前子签码数量={len(codes)}",
                code="SPLIT_CHILD_COUNT_INVALID",
            )
    box_base = str(mother.get("box_code") or mother["crate_no"])
    specs = []
    for seq, code in enumerate(codes, start=1):
        specs.append({
            "seq": seq,
            "sub_crate_no": code,
            "box_code": f"{box_base}-S{seq}",
        })
    return specs


def _insert_mark(conn: sqlite3.Connection, mark: dict[str, Any]) -> int:
    """落母签拆痕（拆签写口的一半）。测试可 monkeypatch 本函数注入『漏拆痕』故障。"""
    cur = conn.execute(
        """INSERT INTO crate_split_mark(
             split_no, path, mother_crate_id, mother_crate_no, mark_code, status,
             child_count, intent_no, reject_code, detail, actor, created_at, updated_at)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (
            mark["split_no"], mark["path"], mark.get("mother_crate_id"),
            mark["mother_crate_no"], mark["mark_code"], mark["status"],
            int(mark.get("child_count") or TWO_CHILDREN), mark.get("intent_no"),
            mark.get("reject_code"), mark.get("detail"), mark.get("actor"),
            now_iso(), now_iso(),
        ),
    )
    return int(cur.lastrowid)


def _insert_child(conn: sqlite3.Connection, *, spec: dict[str, Any], mother: dict[str, Any],
                  split_no: str, split_id: int | None, intent_no: str | None,
                  status: str, formal: int, source_path: str, actor: str) -> int:
    ts = now_iso()
    cur = conn.execute(
        """INSERT INTO crate_sub_seal(
             sub_crate_no, split_no, split_id, intent_no,
             mother_crate_id, mother_crate_no, box_code, seq,
             status, formal, source_path, actor, created_at, updated_at)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (
            spec["sub_crate_no"], split_no, split_id, intent_no,
            mother["id"], mother["crate_no"], spec.get("box_code") or "", spec["seq"],
            status, formal, source_path, actor, ts, ts,
        ),
    )
    return int(cur.lastrowid)


def _append_ledger(conn: sqlite3.Connection, *, event: str, ref_no: str | None,
                   mother_crate_no: str | None, path: str, payload: dict[str, Any],
                   actor: str) -> None:
    conn.execute(
        """INSERT INTO split_ledger(entry_no, event, ref_no, mother_crate_no, path, payload, actor, created_at)
           VALUES (?,?,?,?,?,?,?,?)""",
        (_new_no("LED"), event, ref_no, mother_crate_no, path,
         json.dumps(payload, ensure_ascii=False), actor, now_iso()),
    )


def _record_failure(mother: dict[str, Any] | None, path: str, err: SplitError,
                    actor: str, requested: list[str] | None = None) -> dict[str, Any]:
    """回滚之后在独立事务里留拆签详情：缺痕码/冲突码必须查得到。"""
    if err.code == MISSING_MARK_CODE:
        status = "缺痕拒"
    elif err.code in (RACE_CONFLICT_CODE, ALREADY_SPLIT_CODE):
        status = "冲突拒"
    else:
        status = "失败"
    attempt_no = _new_no("ATT")
    ts = now_iso()
    with connect() as conn:
        conn.execute(
            """INSERT INTO crate_split_attempt(
                 attempt_no, mother_crate_id, mother_crate_no, path,
                 requested_children, status, reject_code, detail, actor, created_at)
               VALUES (?,?,?,?,?,?,?,?,?,?)""",
            (
                attempt_no,
                mother["id"] if mother else None,
                mother["crate_no"] if mother else None,
                path,
                json.dumps(requested or [], ensure_ascii=False),
                status, err.code, str(err), actor, ts,
            ),
        )
        _append_ledger(
            conn, event="SPLIT_REJECT_" + err.code, ref_no=attempt_no,
            mother_crate_no=(mother or {}).get("crate_no"), path=path,
            payload={"reject_code": err.code, "message": str(err), "status": status},
            actor=actor,
        )
        conn.commit()
    return {"attempt_no": attempt_no, "reject_code": err.code, "status": status}


def _attempt_detail(row: sqlite3.Row | dict[str, Any]) -> dict[str, Any]:
    a = dict(row)
    code = a.get("reject_code")
    return {
        **a,
        "path": a.get("path") or "alpha",
        "mark": None,
        "children": [],
        "intent": None,
        "complete": False,
        "codes": [code] if code else [],
        "reject_code": code,
        "reject_reason_zh": REJECT_ZH.get(code, str(a.get("detail") or "拆签被拒")),
    }


def _mark_detail(mark_row: dict[str, Any], *, children: list[dict[str, Any]] | None = None,
                 intent: dict[str, Any] | None = None) -> dict[str, Any]:
    children = children if children is not None else _children_of_mark(mark_row["id"])
    formal_ok = all(int(c.get("formal") or 0) == 1 for c in children) and len(children) >= int(mark_row.get("child_count") or TWO_CHILDREN)
    codes: list[str] = []
    if mark_row.get("status") != "已拆" or mark_row.get("mark_code") != OK_MARK_CODE:
        codes.append(mark_row.get("reject_code") or MISSING_MARK_CODE)
    if not formal_ok:
        codes.append(MARK_WITHOUT_CHILDREN_CODE)
    complete = mark_row.get("status") == "已拆" and mark_row.get("mark_code") == OK_MARK_CODE and formal_ok
    mother = None
    if mark_row.get("mother_crate_id") is not None:
        m = _load_mother(mark_row["mother_crate_id"])
        mother = m
    return {
        **mark_row,
        "path": mark_row.get("path") or "alpha",
        "mother": mother,
        "mark": mark_row,
        "children": children,
        "intent": intent,
        "complete": bool(complete),
        "codes": codes,
        "reject_code": mark_row.get("reject_code"),
        "reject_reason_zh": REJECT_ZH.get(mark_row.get("reject_code") or "", "") if mark_row.get("reject_code") else "",
    }


def _children_of_mark(mark_id: int) -> list[dict[str, Any]]:
    with connect() as conn:
        rows = conn.execute(
            "SELECT * FROM crate_sub_seal WHERE split_id=? ORDER BY seq, id", (mark_id,)
        ).fetchall()
    return [dict(r) for r in rows]


def _intent_detail(intent_row: dict[str, Any]) -> dict[str, Any]:
    with connect() as conn:
        children = [dict(r) for r in conn.execute(
            "SELECT * FROM crate_sub_seal WHERE intent_no=? ORDER BY seq, id",
            (intent_row["intent_no"],),
        ).fetchall()]
    codes: list[str] = []
    complete = False
    reject_code = None
    reason = ""
    if intent_row["status"] == "意向":
        codes.append(INTENT_PENDING_CODE)
        reject_code = INTENT_PENDING_CODE
        reason = REJECT_ZH[INTENT_PENDING_CODE]
    elif intent_row["status"] == "已升正":
        with connect() as conn:
            mark = conn.execute(
                "SELECT * FROM crate_split_mark WHERE intent_no=? AND status='已拆'",
                (intent_row["intent_no"],),
            ).fetchone()
        if mark is None:
            codes.append(INTENT_PROMOTED_NO_MARK_CODE)
            reject_code = INTENT_PROMOTED_NO_MARK_CODE
            reason = REJECT_ZH[INTENT_PROMOTED_NO_MARK_CODE]
        else:
            return _mark_detail(dict(mark), children=children, intent=intent_row)
    elif intent_row["status"] == "已驳回":
        codes.append("SPLIT_INTENT_REJECTED")
        reason = intent_row.get("reject_reason") or "拆签意向已驳回"
    mother = _load_mother(intent_row.get("mother_crate_id")) if intent_row.get("mother_crate_id") is not None else None
    return {
        **intent_row,
        "path": "beta",
        "mother": mother,
        "mark": None,
        "children": children,
        "intent": intent_row,
        "complete": complete,
        "codes": codes,
        "reject_code": reject_code,
        "reject_reason_zh": reason,
    }


def get_detail(ref: Any) -> dict[str, Any]:
    """拆签详情：ref 可以是 split_no / attempt_no / intent_no / 母签 id 或 crate_no。"""
    if ref is None or str(ref).strip() == "":
        raise SplitError("缺少拆签引用 ref", code="SPLIT_REF_EMPTY")
    text = str(ref).strip()
    with connect() as conn:
        mark = conn.execute("SELECT * FROM crate_split_mark WHERE split_no=?", (text,)).fetchone()
        if mark is not None:
            return _mark_detail(dict(mark))
        attempt = conn.execute("SELECT * FROM crate_split_attempt WHERE attempt_no=?", (text,)).fetchone()
        if attempt is not None:
            return _attempt_detail(attempt)
        intent = conn.execute("SELECT * FROM crate_split_intent WHERE intent_no=?", (text,)).fetchone()
        if intent is not None:
            return _intent_detail(dict(intent))
        mother = _find_mother(conn, text)
        if mother is not None:
            done = conn.execute(
                "SELECT * FROM crate_split_mark WHERE mother_crate_id=? AND status='已拆' ORDER BY id DESC LIMIT 1",
                (mother["id"],),
            ).fetchone()
            if done is not None:
                return _mark_detail(dict(done))
            pending = conn.execute(
                "SELECT * FROM crate_split_intent WHERE mother_crate_id=? AND status='意向' ORDER BY id DESC LIMIT 1",
                (mother["id"],),
            ).fetchone()
            if pending is not None:
                return _intent_detail(dict(pending))
            m = dict(mother)
            return {
                **m, "path": None, "mother": m, "mark": None, "children": [],
                "intent": None, "complete": True, "codes": [],
                "reject_code": None, "reject_reason_zh": "",
                "split_state": "无拆分",
            }
    raise SplitNotFound(f"查无拆签/母签引用: {text}")


def list_overview(limit: int = 200) -> dict[str, Any]:
    with connect() as conn:
        marks = [dict(r) for r in conn.execute(
            "SELECT * FROM crate_split_mark ORDER BY id DESC LIMIT ?", (limit,)).fetchall()]
        attempts = [dict(r) for r in conn.execute(
            "SELECT * FROM crate_split_attempt ORDER BY id DESC LIMIT ?", (limit,)).fetchall()]
        intents = [dict(r) for r in conn.execute(
            "SELECT * FROM crate_split_intent ORDER BY id DESC LIMIT ?", (limit,)).fetchall()]
        children = [dict(r) for r in conn.execute(
            "SELECT * FROM crate_sub_seal ORDER BY id DESC LIMIT ?", (limit * 2,)).fetchall()]
        ledger = [dict(r) for r in conn.execute(
            "SELECT * FROM split_ledger ORDER BY id DESC LIMIT ?", (limit,)).fetchall()]
    return {"marks": marks, "attempts": attempts, "intents": intents,
            "children": children, "ledger": ledger}


# ---------------------------------------------------------------------------
# 甲路径：严格同事务拆签
# ---------------------------------------------------------------------------
def split_crate(mother_ref: Any, actor: str, *, child_codes: list[Any] | None = None) -> dict[str, Any]:
    mother = _load_mother(mother_ref)
    if mother is None:
        raise SplitNotFound(f"母签不存在: {mother_ref}")
    specs = _normalize_specs(mother, child_codes)
    requested_codes = [s["sub_crate_no"] for s in specs]
    split_no = _new_no("SPLIT")
    actor = actor or "system"

    try:
        with _immediate_tx() as conn:
            mrow = _find_mother(conn, mother["id"])
            if mrow is None:
                raise SplitNotFound(f"母签不存在: {mother['id']}")
            existing = conn.execute(
                "SELECT * FROM crate_split_mark WHERE mother_crate_id=? AND status='已拆'",
                (mrow["id"],),
            ).fetchone()
            if existing is not None or mrow["status"] == "已拆归档":
                raise SplitConflict(
                    f"母签 {mrow['crate_no']} 已拆签（{existing['split_no'] if existing else '归档态'}），"
                    f"同一母签只许一路拆成",
                    code=ALREADY_SPLIT_CODE,
                )
            mark_row = {
                "split_no": split_no, "path": "alpha",
                "mother_crate_id": mrow["id"], "mother_crate_no": mrow["crate_no"],
                "mark_code": OK_MARK_CODE, "status": "已拆",
                "child_count": len(specs), "intent_no": None,
                "detail": "甲路径同事务拆签：子签集合与母签拆痕同写",
                "actor": actor,
            }
            try:
                mark_id = _insert_mark(conn, mark_row)
            except sqlite3.IntegrityError as e:
                # 部分唯一索引兜底：并发双拆只有一路能落痕
                raise SplitConflict(f"母签拆痕唯一约束冲突（抢拆落败）: {e}",
                                    code=RACE_CONFLICT_CODE) from e
            for spec in specs:
                _insert_child(
                    conn, spec=spec, mother=dict(mrow), split_no=split_no,
                    split_id=mark_id, intent_no=None, status="正式", formal=1,
                    source_path="alpha", actor=actor,
                )
            conn.execute(
                "UPDATE crate_seal SET status='已拆归档', updated_at=? WHERE id=?",
                (now_iso(), mrow["id"]),
            )
            _append_ledger(
                conn, event="ALPHA_SPLIT_OK", ref_no=split_no,
                mother_crate_no=mrow["crate_no"], path="alpha",
                payload={"split_no": split_no, "child_codes": requested_codes,
                         "mark_id": mark_id},
                actor=actor,
            )
    except SplitError as e:
        _record_failure(mother, "alpha", e, actor, requested_codes)
        raise
    except sqlite3.IntegrityError as e:
        err = SplitConflict(f"拆签写入完整性冲突，整笔回滚: {e}", code=RACE_CONFLICT_CODE)
        _record_failure(mother, "alpha", err, actor, requested_codes)
        raise err from e

    audit("crate_split_mark", 0, "split",
          f"alpha 拆签 {split_no}: 母签 {mother['crate_no']} -> 子签 {requested_codes}", actor)
    return get_detail(split_no)


# ---------------------------------------------------------------------------
# 乙路径：意向快照 + 旁路账册（正式零改）
# ---------------------------------------------------------------------------
def create_intent(mother_ref: Any, actor: str, *, child_codes: list[Any] | None = None) -> dict[str, Any]:
    mother = _load_mother(mother_ref)
    if mother is None:
        raise SplitNotFound(f"母签不存在: {mother_ref}")
    specs = _normalize_specs(mother, child_codes)
    requested_codes = [s["sub_crate_no"] for s in specs]
    intent_no = _new_no("INT")
    split_no = _new_no("SPLIT")  # 升正时拆痕沿用此号
    actor = actor or "system"
    snapshot = [dict(s) for s in specs]
    ts = now_iso()

    try:
        with _immediate_tx() as conn:
            mrow = _find_mother(conn, mother["id"])
            if mrow is None:
                raise SplitNotFound(f"母签不存在: {mother['id']}")
            done = conn.execute(
                "SELECT id FROM crate_split_mark WHERE mother_crate_id=? AND status='已拆'",
                (mrow["id"],),
            ).fetchone()
            if done is not None or mrow["status"] == "已拆归档":
                raise SplitConflict(
                    f"母签 {mrow['crate_no']} 已拆归档，不能再登记拆签意向",
                    code=ALREADY_SPLIT_CODE,
                )
            active = conn.execute(
                "SELECT intent_no FROM crate_split_intent WHERE mother_crate_id=? AND status='意向'",
                (mrow["id"],),
            ).fetchone()
            if active is not None:
                raise SplitError(
                    f"母签 {mrow['crate_no']} 已有在途意向 {active['intent_no']}，请先升正或驳回",
                    code="SPLIT_INTENT_EXISTS", http_status=409,
                )
            cur = conn.execute(
                """INSERT INTO crate_split_intent(
                     intent_no, split_no, mother_crate_id, mother_crate_no,
                     child_snapshot, status, reject_reason, actor, created_at, updated_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?)""",
                (intent_no, split_no, mrow["id"], mrow["crate_no"],
                 json.dumps(snapshot, ensure_ascii=False), "意向", None, actor, ts, ts),
            )
            for spec in specs:
                _insert_child(
                    conn, spec=spec, mother=dict(mrow), split_no=split_no,
                    split_id=None, intent_no=intent_no, status="意向", formal=0,
                    source_path="beta-intent", actor=actor,
                )
            _append_ledger(
                conn, event="BETA_INTENT_SINK", ref_no=intent_no,
                mother_crate_no=mrow["crate_no"], path="beta",
                payload={"intent_no": intent_no, "split_no": split_no,
                         "child_count": len(snapshot), "child_codes": requested_codes,
                         "snapshot": snapshot},
                actor=actor,
            )
    except SplitError as e:
        _record_failure(mother, "beta-intent", e, actor, requested_codes)
        raise

    audit("crate_split_intent", 0, "split_intent",
          f"beta 意向 {intent_no}: 母签 {mother['crate_no']} 快照 {requested_codes}（正式零改）", actor)
    return get_detail(intent_no)


def _find_intent(conn: sqlite3.Connection, ref: Any) -> sqlite3.Row | None:
    text = str(ref).strip()
    row = conn.execute("SELECT * FROM crate_split_intent WHERE intent_no=?", (text,)).fetchone()
    if row is not None:
        return row
    if text.isdigit():
        return conn.execute("SELECT * FROM crate_split_intent WHERE id=?", (int(text),)).fetchone()
    return None


def promote_intent(intent_ref: Any, actor: str) -> dict[str, Any]:
    actor = actor or "system"
    with connect() as conn:
        irow = _find_intent(conn, intent_ref)
    if irow is None:
        raise SplitNotFound(f"拆签意向不存在: {intent_ref}")
    intent = dict(irow)
    if intent["status"] == "已升正":
        return get_detail(intent["intent_no"])  # 幂等
    if intent["status"] == "已驳回":
        raise SplitError("意向已驳回，不能升正；请重新登记拆签意向", code="SPLIT_INTENT_REJECTED")
    snapshot = json.loads(intent["child_snapshot"] or "[]")
    if len(snapshot) != TWO_CHILDREN:
        raise SplitError(f"意向快照子签数异常: {len(snapshot)}", code="SPLIT_SNAPSHOT_INVALID")

    try:
        with _immediate_tx() as conn:
            irow = _find_intent(conn, intent["intent_no"])
            if irow is None or irow["status"] != "意向":
                raise SplitConflict("意向状态已变化，升正失败（并发处理）",
                                    code=RACE_CONFLICT_CODE)
            mrow = conn.execute("SELECT * FROM crate_seal WHERE id=?",
                                (irow["mother_crate_id"],)).fetchone()
            if mrow is None:
                raise SplitNotFound(f"母签不存在: {irow['mother_crate_id']}")
            done = conn.execute(
                "SELECT id FROM crate_split_mark WHERE mother_crate_id=? AND status='已拆'",
                (mrow["id"],),
            ).fetchone()
            if done is not None:
                raise SplitConflict(
                    f"母签 {mrow['crate_no']} 已有拆痕，升正被抢拆拦截",
                    code=ALREADY_SPLIT_CODE,
                )
            mark_row = {
                "split_no": irow["split_no"], "path": "beta",
                "mother_crate_id": mrow["id"], "mother_crate_no": mrow["crate_no"],
                "mark_code": OK_MARK_CODE, "status": "已拆",
                "child_count": len(snapshot), "intent_no": irow["intent_no"],
                "detail": "乙路径升正定档：快照子签转正式，母签降只读归档",
                "actor": actor,
            }
            try:
                mark_id = _insert_mark(conn, mark_row)
            except sqlite3.IntegrityError as e:
                raise SplitConflict(f"升正落痕唯一约束冲突: {e}", code=RACE_CONFLICT_CODE) from e

            staged = conn.execute(
                "SELECT * FROM crate_sub_seal WHERE intent_no=? ORDER BY seq, id",
                (irow["intent_no"],),
            ).fetchall()
            if len(staged) != len(snapshot):
                # 快照与子签集合不一致：缺痕/缺子，整笔回滚
                raise SplitMarkMissing(
                    f"升正校验失败：快照 {len(snapshot)} 张而意向子签 {len(staged)} 张，整笔回滚")
            for r in staged:
                conn.execute(
                    "UPDATE crate_sub_seal SET split_id=?, split_no=?, status='正式', formal=1, updated_at=? WHERE id=?",
                    (mark_id, irow["split_no"], now_iso(), r["id"]),
                )
            conn.execute(
                "UPDATE crate_seal SET status='已拆归档', updated_at=? WHERE id=?",
                (now_iso(), mrow["id"]),
            )
            conn.execute(
                "UPDATE crate_split_intent SET status='已升正', updated_at=? WHERE id=?",
                (now_iso(), irow["id"]),
            )
            _append_ledger(
                conn, event="BETA_PROMOTE", ref_no=irow["intent_no"],
                mother_crate_no=mrow["crate_no"], path="beta",
                payload={"intent_no": irow["intent_no"], "split_no": irow["split_no"],
                         "mark_id": mark_id,
                         "child_codes": [s["sub_crate_no"] for s in snapshot]},
                actor=actor,
            )
    except SplitError as e:
        mother = _load_mother(intent.get("mother_crate_id"))
        _record_failure(mother, "beta-promote", e, actor,
                        [s.get("sub_crate_no") for s in snapshot])
        raise

    audit("crate_split_intent", intent["id"], "split_promote",
          f"beta 升正 {intent['intent_no']} -> 拆痕 {intent['split_no']}，出厂改读子签集合", actor)
    return get_detail(intent["intent_no"])


def reject_intent(intent_ref: Any, actor: str, reason: str = "") -> dict[str, Any]:
    actor = actor or "system"
    with connect() as conn:
        irow = _find_intent(conn, intent_ref)
        if irow is None:
            raise SplitNotFound(f"拆签意向不存在: {intent_ref}")
        intent = dict(irow)
        with _immediate_tx() as tx:
            tx.execute(
                "UPDATE crate_split_intent SET status='已驳回', reject_reason=?, updated_at=? WHERE id=?",
                (reason or "人工驳回", now_iso(), intent["id"]),
            )
            tx.execute(
                "UPDATE crate_sub_seal SET status='意向驳回', updated_at=? WHERE intent_no=?",
                (now_iso(), intent["intent_no"]),
            )
            _append_ledger(
                tx, event="BETA_REJECT", ref_no=intent["intent_no"],
                mother_crate_no=intent["mother_crate_no"], path="beta",
                payload={"reason": reason or "人工驳回"}, actor=actor,
            )
    return get_detail(intent["intent_no"])


def repair_orphan_children_with_mark(mother_ref: Any, actor: str,
                                     *, child_codes: list[Any]) -> dict[str, Any]:
    """账实核销修复：对已存在的『无痕正式子签』补落母签拆痕并同事务挂链。

    这是完整修复（痕+子同事务），不是只刷计数的单点半修；修复后三读面一起转绿。
    """
    mother = _load_mother(mother_ref)
    if mother is None:
        raise SplitNotFound(f"母签不存在: {mother_ref}")
    codes = [str(c).strip() for c in (child_codes or []) if str(c or "").strip()]
    if len(codes) != TWO_CHILDREN:
        raise SplitError(f"核销需要恰好 {TWO_CHILDREN} 张既有子签码，得到 {len(codes)}")
    split_no = _new_no("SPLIT")
    actor = actor or "system"

    with _immediate_tx() as conn:
        mrow = _find_mother(conn, mother["id"])
        existing = conn.execute(
            "SELECT id FROM crate_split_mark WHERE mother_crate_id=? AND status='已拆'",
            (mrow["id"],),
        ).fetchone()
        if existing is not None:
            raise SplitConflict("母签已有拆痕，无需核销补痕", code=ALREADY_SPLIT_CODE)
        placeholders = ", ".join("?" for _ in codes)
        orphans = conn.execute(
            f"SELECT * FROM crate_sub_seal WHERE mother_crate_id=? AND sub_crate_no IN ({placeholders}) ORDER BY seq, id",
            (mrow["id"], *codes),
        ).fetchall()
        if len(orphans) != len(codes):
            found = [r["sub_crate_no"] for r in orphans]
            raise SplitError(f"待核销子签不齐：要求 {codes}，实有 {found}",
                             code="SPLIT_REPAIR_CHILD_MISSING")
        mark_row = {
            "split_no": split_no, "path": "repair",
            "mother_crate_id": mrow["id"], "mother_crate_no": mrow["crate_no"],
            "mark_code": OK_MARK_CODE, "status": "已拆",
            "child_count": len(codes), "intent_no": None,
            "detail": "账实核销：为既有无痕子签补落母签拆痕并挂链",
            "actor": actor,
        }
        mark_id = _insert_mark(conn, mark_row)
        for r in orphans:
            conn.execute(
                "UPDATE crate_sub_seal SET split_id=?, split_no=?, status='正式', formal=1, updated_at=? WHERE id=?",
                (mark_id, split_no, now_iso(), r["id"]),
            )
        conn.execute(
            "UPDATE crate_seal SET status='已拆归档', updated_at=? WHERE id=?",
            (now_iso(), mrow["id"]),
        )
        _append_ledger(
            conn, event="SPLIT_REPAIR_LINK_MARK", ref_no=split_no,
            mother_crate_no=mrow["crate_no"], path="repair",
            payload={"split_no": split_no, "child_codes": codes, "mark_id": mark_id},
            actor=actor,
        )
    audit("crate_split_mark", 0, "split_repair",
          f"核销补痕 {split_no}: 母签 {mother['crate_no']} 挂链子签 {codes}", actor)
    return get_detail(split_no)


# ---------------------------------------------------------------------------
# 跨表联查对账（母子拆痕账实对账）
# ---------------------------------------------------------------------------
def reconcile() -> dict[str, Any]:
    with connect() as conn:
        mothers = [dict(r) for r in conn.execute("SELECT * FROM crate_seal ORDER BY id").fetchall()]
        marks = [dict(r) for r in conn.execute("SELECT * FROM crate_split_mark ORDER BY id").fetchall()]
        children = [dict(r) for r in conn.execute("SELECT * FROM crate_sub_seal ORDER BY id").fetchall()]
        intents = [dict(r) for r in conn.execute("SELECT * FROM crate_split_intent ORDER BY id").fetchall()]
        attempts_n = conn.execute("SELECT COUNT(*) c FROM crate_split_attempt").fetchone()["c"]

    marks_by_mother: dict[Any, list[dict[str, Any]]] = {}
    for m in marks:
        key = m.get("mother_crate_id") if m.get("mother_crate_id") is not None else m.get("mother_crate_no")
        marks_by_mother.setdefault(key, []).append(m)
    children_by_mark: dict[Any, list[dict[str, Any]]] = {}
    for c in children:
        children_by_mark.setdefault(c.get("split_id"), []).append(c)
    children_by_mother: dict[Any, list[dict[str, Any]]] = {}
    for c in children:
        children_by_mother.setdefault(c.get("mother_crate_id"), []).append(c)
    intents_by_mother: dict[Any, list[dict[str, Any]]] = {}
    for i in intents:
        intents_by_mother.setdefault(i.get("mother_crate_id"), []).append(i)

    violations: list[dict[str, Any]] = []

    def add_v(code: str, severity: str, ref: str, detail: str, mother_id=None, split_no=None):
        violations.append({"code": code, "severity": severity, "ref": ref,
                           "mother_crate_id": mother_id, "split_no": split_no, "detail": detail})

    empty_marks = 0
    double_groups = 0
    deficient_marks = 0
    orphan_children = 0

    # 1) 拆痕表空行 / 关键字段缺失
    for m in marks:
        if not str(m.get("split_no") or "").strip() or not str(m.get("mother_crate_no") or "").strip() \
                or not str(m.get("mark_code") or "").strip() or not str(m.get("status") or "").strip():
            empty_marks += 1
            add_v(EMPTY_MARK_CODE, "err", str(m.get("id")),
                  f"拆痕行 id={m.get('id')} 缺少 split_no/mother_crate_no/mark_code/status",
                  m.get("mother_crate_id"), m.get("split_no"))

    # 2) 同一母签两条及以上已拆痕
    done_groups: dict[Any, list[dict[str, Any]]] = {}
    for m in marks:
        if m.get("status") == "已拆":
            key = m.get("mother_crate_id") if m.get("mother_crate_id") is not None else m.get("mother_crate_no")
            done_groups.setdefault(key, []).append(m)
    for key, group in done_groups.items():
        if len(group) > 1:
            double_groups += 1
            add_v(DOUBLE_MARK_CODE, "err", str(key),
                  f"母签 {group[0].get('mother_crate_no')} 存在 {len(group)} 条已拆拆痕: "
                  + ",".join(g.get("split_no") or "?" for g in group),
                  group[0].get("mother_crate_id"), group[0].get("split_no"))

    # 3) 每条已拆痕的子签集合必须齐（正式、数量达标且挂本痕）
    valid_mark_ids: set[Any] = set()
    for m in marks:
        if m.get("status") != "已拆":
            continue
        valid_mark_ids.add(m["id"])
        linked = children_by_mark.get(m["id"], [])
        formal_linked = [c for c in linked if int(c.get("formal") or 0) == 1]
        need = int(m.get("child_count") or TWO_CHILDREN)
        if len(formal_linked) < need:
            deficient_marks += 1
            add_v(MARK_WITHOUT_CHILDREN_CODE, "err", m["split_no"],
                  f"拆痕 {m['split_no']}（母签 {m.get('mother_crate_no')}）应挂 {need} 张正式子签，"
                  f"实挂 {len(formal_linked)} 张",
                  m.get("mother_crate_id"), m["split_no"])

    # 4) 孤儿正式子签：formal=1 但挂不到有效已拆痕 —— “子签有、拆痕无”
    for c in children:
        if int(c.get("formal") or 0) != 1:
            continue
        sid = c.get("split_id")
        linked_mark_ok = sid in valid_mark_ids
        if not linked_mark_ok:
            orphan_children += 1
            add_v(CHILD_WITHOUT_MARK_CODE, "err", c["sub_crate_no"],
                  f"子签 {c['sub_crate_no']}（母签 {c.get('mother_crate_no')}）为正式态但无有效母签拆痕",
                  c.get("mother_crate_id"), c.get("split_no"))

    # 5) 已升正意向必须能找到拆痕
    pending_intents = 0
    for i in intents:
        if i.get("status") == "意向":
            pending_intents += 1
        elif i.get("status") == "已升正":
            if not any(m.get("intent_no") == i["intent_no"] and m.get("status") == "已拆" for m in marks):
                add_v(INTENT_PROMOTED_NO_MARK_CODE, "err", i["intent_no"],
                      f"意向 {i['intent_no']} 已升正但拆痕表无对应痕", i.get("mother_crate_id"))

    # 6) 母签维度对照行（附页/racks/gate 共用）
    rows: list[dict[str, Any]] = []
    seen_mother_ids: set[Any] = set()
    for mother in mothers:
        mid = mother["id"]
        seen_mother_ids.add(mid)
        mmarks = [m for m in marks_by_mother.get(mid, []) if m.get("status") == "已拆"]
        mchildren = children_by_mother.get(mid, [])
        mintents = [i for i in intents_by_mother.get(mid, []) if i.get("status") == "意向"]
        row_codes = [v["code"] for v in violations if v.get("mother_crate_id") == mid]
        if row_codes:
            state, complete = "缺痕", False
        elif len(mmarks) == 1:
            m = mmarks[0]
            linked = [c for c in mchildren if c.get("split_id") == m["id"] and int(c.get("formal") or 0) == 1]
            need = int(m.get("child_count") or TWO_CHILDREN)
            if len(linked) >= need and not mintents:
                state, complete = "齐套", True
            else:
                state, complete = "半拆", False
                if mintents:
                    row_codes.append(INTENT_PENDING_CODE)
        elif mintents:
            state, complete = "意向待升正", False
            row_codes.append(INTENT_PENDING_CODE)
        else:
            state, complete = "无拆分", True
        rows.append({
            "mother_crate_id": mid,
            "mother_crate_no": mother["crate_no"],
            "mother_status": mother.get("status"),
            "mother": mother,
            "state": state,
            "complete": complete,
            "codes": sorted(set(row_codes)),
            "mark": mmarks[0] if mmarks else None,
            "marks": mmarks,
            "children": mchildren,
            "intent": mintents[0] if mintents else None,
        })
    # 拆表引用了 crate_seal 里不存在的母签（悬空引用）
    for key, group in marks_by_mother.items():
        mid = group[0].get("mother_crate_id")
        if mid is not None and mid not in seen_mother_ids:
            rows.append({
                "mother_crate_id": mid, "mother_crate_no": group[0].get("mother_crate_no"),
                "mother_status": None, "mother": None, "state": "母签缺失", "complete": False,
                "codes": ["SPLIT_MOTHER_MISSING"], "mark": group[0], "marks": group,
                "children": children_by_mother.get(mid, []), "intent": None,
            })

    err_count = sum(1 for v in violations if v["severity"] == "err")
    half_open = pending_intents + deficient_marks
    return {
        "green": err_count == 0,
        "half_open": half_open,
        "generated_at": now_iso(),
        "counts": {
            "mothers_total": len(mothers),
            "marks_total": len(marks),
            "children_total": len(children),
            "formal_children": sum(1 for c in children if int(c.get("formal") or 0) == 1),
            "intents_total": len(intents),
            "pending_intents": pending_intents,
            "attempts_total": attempts_n,
            "orphan_children": orphan_children,
            "empty_marks": empty_marks,
            "double_marks": double_groups,
            "marks_missing_children": deficient_marks,
            "half_open": half_open,
        },
        "violations": violations,
        "rows": rows,
    }


def split_summary() -> dict[str, Any]:
    """crates_svc 侧拆签汇总：正式子签只认挂得上有效拆痕的条目。"""
    rep = reconcile()
    with connect() as conn:
        formal_raw = conn.execute(
            "SELECT COUNT(*) AS c FROM crate_sub_seal WHERE formal=1"
        ).fetchone()["c"]
        formal_ok = conn.execute(
            """SELECT COUNT(*) AS c FROM crate_sub_seal ch
               JOIN crate_split_mark m ON ch.split_id = m.id
               WHERE ch.formal=1 AND m.status='已拆'"""
        ).fetchone()["c"]
    codes = [v["code"] for v in rep["violations"] if v["severity"] == "err"]
    if rep["counts"]["pending_intents"]:
        codes.append(INTENT_PENDING_CODE)
    green = rep["green"] and rep["counts"]["half_open"] == 0
    return {
        "title": "拆签母子对账",
        "service": "crates_svc.py",
        "mother_total": rep["counts"]["mothers_total"],
        "marks_total": rep["counts"]["marks_total"],
        "children_total": rep["counts"]["children_total"],
        "formal_child_raw": int(formal_raw),
        "formal_child_ok": int(formal_ok),
        "orphan_formal_children": rep["counts"]["orphan_children"],
        "pending_intents": rep["counts"]["pending_intents"],
        "half_open": rep["counts"]["half_open"],
        "green": green,
        "codes": sorted(set(codes)),
    }


def factory_release() -> dict[str, Any]:
    """出厂门判定：齐套母签改读子签集合；在途/缺痕一律不绿。"""
    rep = reconcile()
    codes = [v["code"] for v in rep["violations"] if v["severity"] == "err"]
    pending = rep["counts"]["pending_intents"]
    if pending:
        codes.append(INTENT_PENDING_CODE)
    if rep["counts"]["marks_missing_children"]:
        codes.append(MARK_WITHOUT_CHILDREN_CODE)

    release_units: list[str] = []
    mother_archive: list[dict[str, Any]] = []
    for row in rep["rows"]:
        state = row["state"]
        mother = row.get("mother") or {}
        no = row.get("mother_crate_no")
        if state == "齐套" and row.get("mark"):
            for c in row["children"]:
                if int(c.get("formal") or 0) == 1 and c.get("split_id") == row["mark"]["id"]:
                    release_units.append(c["sub_crate_no"])
            mother_archive.append({
                "crate_no": no,
                "status": "已拆归档",
                "split_no": row["mark"]["split_no"],
                "path": row["mark"].get("path"),
            })
        elif state == "意向待升正":
            # 正式零改：母签仍是当前正式单元，但整单放行灯不绿（见 codes）
            if no:
                release_units.append(no)
        elif state == "无拆分":
            if mother.get("status") in RELEASABLE_MOTHER_STATUS and no:
                release_units.append(no)
        # 缺痕 / 半拆 / 母签缺失：不放行任何单元

    green = rep["green"] and pending == 0 and rep["counts"]["marks_missing_children"] == 0
    return {
        "green": bool(green),
        "codes": sorted(set(codes)),
        "release_units": release_units,
        "mother_archive": mother_archive,
        "reconcile": rep,
        "generated_at": now_iso(),
    }
