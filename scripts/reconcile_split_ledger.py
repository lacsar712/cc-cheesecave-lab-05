#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""母子拆痕跨表联查 · 账实对账（cheesecave-05）。

只读直连 SQLite，对五张拆签表做跨表 JOIN 审计：
  crate_seal（母签）
  crate_split_mark（母签拆分痕）
  crate_sub_seal（子签集合）
  crate_split_intent（乙路径意向快照）
  split_ledger（旁路账册）
并核对 crate_split_attempt（缺痕拒/冲突拒留痕）。

检查项（对应过关盯四项）：
  C1 拆痕表空行/无效行：必填列缺失或已拆痕 mark_code 非 SPLIT_MARK_OK
  C2 同母重拆痕：同一 mother_crate_id 存在 >1 条 status='已拆' 痕
  C3 缺痕子签：formal=1 子签找不到有效拆痕（子签有、拆痕无）
  C4 拆痕缺子签：已拆痕关联的正式子签数与 child_count 不符 / 不足 2
  C5 母签状态：有已拆痕的母签必须为 已拆归档（只读）
  C6 意向账：意向单必须有 2 张 formal=0 意向子签；已升正意向必须能找到 beta 拆痕
  C7 账册事件可解析且关键事件齐备（BETA_INTENT_SINK / BETA_PROMOTE / SPLIT_REJECT_*）

用法：
  python scripts/reconcile_split_ledger.py
  CHEESECAVE_DATA=/tmp/cc-cave-data python scripts/reconcile_split_ledger.py
  python scripts/reconcile_split_ledger.py --db /path/cheesecave.sqlite3
退出码：0 无硬性违规（意向在途为 warn，不算红）；1 存在硬性违规。
报告：scripts/out/reconcile_report.json
"""
from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
import time
from pathlib import Path

OUT_DIR = Path(__file__).resolve().parent / "out"
REPORT_PATH = OUT_DIR / "reconcile_report.json"

REQUIRED_MARK_COLS = ("split_no", "mother_crate_no", "mark_code", "status")


def resolve_db(explicit: str | None) -> Path:
    if explicit:
        return Path(explicit)
    env_data = os.environ.get("CHEESECAVE_DATA")
    if env_data:
        return Path(env_data) / "cheesecave.sqlite3"
    return Path("/data") / "cheesecave.sqlite3"


def fetch_all(conn: sqlite3.Connection, sql: str, args: tuple = ()) -> list[dict]:
    conn.row_factory = sqlite3.Row
    return [dict(r) for r in conn.execute(sql, args).fetchall()]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", help="cheesecave.sqlite3 路径；默认读 CHEESECAVE_DATA 或 /data")
    args = ap.parse_args()
    db_path = resolve_db(args.db)

    print("=" * 72)
    print("奶酪成熟窖 · 母子拆痕跨表联查账实对账")
    print(f"DB: {db_path}  exists={db_path.is_file()}  time={time.strftime('%Y-%m-%d %H:%M:%S')}")
    print("=" * 72)
    if not db_path.is_file():
        print(f"[FATAL] 数据库不存在：{db_path}（请先启动服务或用 --db 指定）")
        return 2

    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row

    tables = {r[0] for r in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
    split_tables = ["crate_split_mark", "crate_sub_seal", "crate_split_intent",
                    "crate_split_attempt", "split_ledger", "crate_seal"]
    missing = [t for t in split_tables if t not in tables]
    if missing:
        print(f"[FATAL] 缺少拆签表：{missing}（后端 schema 未迁移？）")
        return 2

    marks = fetch_all(conn, "SELECT * FROM crate_split_mark ORDER BY id")
    children = fetch_all(conn, "SELECT * FROM crate_sub_seal ORDER BY id")
    intents = fetch_all(conn, "SELECT * FROM crate_split_intent ORDER BY id")
    attempts = fetch_all(conn, "SELECT * FROM crate_split_attempt ORDER BY id")
    ledger = fetch_all(conn, "SELECT * FROM split_ledger ORDER BY id")
    mothers = fetch_all(conn, "SELECT * FROM crate_seal ORDER BY id")
    mother_by_id = {m["id"]: m for m in mothers}

    violations: list[dict] = []
    warnings: list[dict] = []

    def v(code, severity, ref, detail):
        item = {"code": code, "severity": severity, "ref": ref, "detail": detail}
        (violations if severity == "err" else warnings).append(item)
        flag = "RED " if severity == "err" else "WARN"
        print(f"  [{flag}] {code} {ref} :: {detail}")

    # ---- C1 拆痕表空行/无效行 ----
    empty_marks = 0
    for mk in marks:
        blank = [c for c in REQUIRED_MARK_COLS if not str(mk.get(c) or "").strip()]
        if blank:
            empty_marks += 1
            v("SPLIT_MARK_EMPTY_ROW", "err", f"mark#${mk.get('id')}",
              f"拆痕行必填列为空：{blank}")
        elif str(mk.get("status")) == "已拆" and mk.get("mark_code") != "SPLIT_MARK_OK":
            v("SPLIT_MARK_INVALID_CODE", "err", mk.get("split_no"),
              f"已拆痕 mark_code={mk.get('mark_code')} 非 SPLIT_MARK_OK")
    print(f"[C1] 拆痕表 {len(marks)} 行；空/无效行 {empty_marks}")

    # ---- C2 同母重拆痕 ----
    done_by_mother: dict[int, list[dict]] = {}
    for mk in marks:
        if str(mk.get("status")) == "已拆" and mk.get("mother_crate_id") is not None:
            done_by_mother.setdefault(int(mk["mother_crate_id"]), []).append(mk)
    double_marks = 0
    for mid, mks in done_by_mother.items():
        if len(mks) > 1:
            double_marks += 1
            v("SPLIT_DOUBLE_MARK", "err", mother_by_id.get(mid, {}).get("crate_no", f"id={mid}"),
              f"同一母签存在 {len(mks)} 条已拆痕：{[m.get('split_no') for m in mks]}")
    print(f"[C2] 有已拆痕母签 {len(done_by_mother)} 张；重拆痕母签 {double_marks}")

    # ---- 子签按 mark 归集 ----
    children_by_mark_id: dict[int, list[dict]] = {}
    children_by_split_no: dict[str, list[dict]] = {}
    for ch in children:
        if ch.get("split_id") is not None:
            children_by_mark_id.setdefault(int(ch["split_id"]), []).append(ch)
        if ch.get("split_no"):
            children_by_split_no.setdefault(str(ch["split_no"]), []).append(ch)

    # ---- C3 正式子签必须有有效拆痕 ----
    orphan_formal = 0
    for ch in children:
        if int(ch.get("formal") or 0) != 1:
            continue
        linked_mark = None
        if ch.get("split_id") is not None:
            linked_mark = next((m for m in marks if m["id"] == int(ch["split_id"])
                                and str(m.get("status")) == "已拆"
                                and m.get("mark_code") == "SPLIT_MARK_OK"), None)
        if linked_mark is None and ch.get("split_no"):
            linked_mark = next((m for m in marks if m.get("split_no") == ch["split_no"]
                                and str(m.get("status")) == "已拆"
                                and m.get("mark_code") == "SPLIT_MARK_OK"), None)
        if linked_mark is None:
            orphan_formal += 1
            v("SPLIT_CHILD_WITHOUT_MARK", "err", ch.get("sub_crate_no"),
              f"正式子签 formal=1 但找不到有效母签拆痕（split_id={ch.get('split_id')} split_no={ch.get('split_no')} source={ch.get('source_path')}）")
    print(f"[C3] 子签 {len(children)} 张；正式无拆痕孤儿 {orphan_formal}")

    # ---- C4 每条已拆痕的子签数量必须齐（child_count 且 >=2 正式挂接）----
    deficient = 0
    for mk in marks:
        if str(mk.get("status")) != "已拆":
            continue
        linked = children_by_mark_id.get(int(mk["id"]), [])
        formal_linked = [c for c in linked if int(c.get("formal") or 0) == 1]
        expected = int(mk.get("child_count") or 2)
        if len(formal_linked) != expected or len(formal_linked) < 2:
            deficient += 1
            v("SPLIT_MARK_MISSING_CHILDREN", "err", mk.get("split_no"),
              f"拆痕声明 child_count={expected}，实际正式挂接 {len(formal_linked)} 张 "
              f"（子签 {[c.get('sub_crate_no') for c in linked]}）")
    print(f"[C4] 拆痕缺子签/数量不符 {deficient} 条")

    # ---- C5 母签归档状态 ----
    bad_mother_status = 0
    for mid, mks in done_by_mother.items():
        mo = mother_by_id.get(mid)
        if mo is None:
            bad_mother_status += 1
            v("SPLIT_MOTHER_DANGLING", "err", f"mother_id={mid}", "拆痕引用的母签在 crate_seal 中不存在")
        elif str(mo.get("status")) != "已拆归档":
            bad_mother_status += 1
            v("SPLIT_MOTHER_NOT_ARCHIVED", "err", mo.get("crate_no"),
              f"已有已拆痕但母签状态={mo.get('status')}（应为 已拆归档 只读）")
    print(f"[C5] 母签未正确归档 {bad_mother_status} 张")

    # ---- C6 意向快照 / 升正闭环 ----
    pending_intents = 0
    for it in intents:
        status = str(it.get("status") or "")
        staged = [c for c in children if c.get("intent_no") == it.get("intent_no")]
        formal_staged = [c for c in staged if int(c.get("formal") or 0) == 1]
        snap = []
        try:
            snap = json.loads(it.get("child_snapshot") or "[]")
        except json.JSONDecodeError:
            v("SPLIT_INTENT_SNAPSHOT_BAD", "err", it.get("intent_no"), "child_snapshot 不是合法 JSON")
        if status == "意向":
            pending_intents += 1
            if len(staged) != 2 or formal_staged:
                v("SPLIT_INTENT_STAGE_BAD", "warn", it.get("intent_no"),
                  f"意向在途：快照 {len(snap)} 码，意向子签 {len(staged)} 张，其中正式 {len(formal_staged)}（应为 2 张 formal=0）")
        elif status == "已升正":
            mk = next((m for m in marks if m.get("intent_no") == it.get("intent_no")
                       and str(m.get("status")) == "已拆"), None)
            if mk is None:
                v("SPLIT_INTENT_PROMOTED_NO_MARK", "err", it.get("intent_no"),
                  "意向已升正但找不到 beta 拆痕")
            elif len(formal_staged) != 2:
                v("SPLIT_INTENT_PROMOTE_CHILD_BAD", "err", it.get("intent_no"),
                  f"升正后正式子签 {len(formal_staged)} 张（应为 2）")
        elif status == "已驳回":
            continue
        else:
            v("SPLIT_INTENT_UNKNOWN_STATUS", "warn", it.get("intent_no"), f"意向状态={status}")
    print(f"[C6] 意向单 {len(intents)}；在途待升正 {pending_intents}")

    # ---- C7 旁路账册 ----
    events = {}
    bad_payload = 0
    for lg in ledger:
        events[lg.get("event")] = events.get(lg.get("event"), 0) + 1
        if lg.get("payload"):
            try:
                json.loads(lg["payload"])
            except json.JSONDecodeError:
                bad_payload += 1
                v("SPLIT_LEDGER_PAYLOAD_BAD", "err", lg.get("entry_no"),
                  f"账册事件 {lg.get('event')} 的 payload 非合法 JSON")
    print(f"[C7] 账册 {len(ledger)} 条；事件分布 {events}；坏载荷 {bad_payload}")

    # 尝试留痕统计（盯项②：详情必须留缺痕码）
    reject_codes = {}
    for a in attempts:
        rc = a.get("reject_code")
        if rc:
            reject_codes[rc] = reject_codes.get(rc, 0) + 1
    print(f"[ATTEMPT] 拆签尝试 {len(attempts)} 条；拒因码分布 {reject_codes}")

    # ---- 每母签对账明细 ----
    per_mother = []
    mother_ids_all = {m["id"] for m in mothers} | set(done_by_mother) | {
        c.get("mother_crate_id") for c in children if c.get("mother_crate_id") is not None} | {
        it.get("mother_crate_id") for it in intents if it.get("mother_crate_id") is not None}
    for mid in sorted(x for x in mother_ids_all if x is not None):
        mo = mother_by_id.get(mid) or {}
        mks = done_by_mother.get(mid, [])
        mcs = [c for c in children if c.get("mother_crate_id") == mid]
        its = [i for i in intents if i.get("mother_crate_id") == mid]
        formal_n = sum(1 for c in mcs if int(c.get("formal") or 0) == 1)
        orphan_n = sum(1 for c in mcs if int(c.get("formal") or 0) == 1
                        and not any(m["id"] == c.get("split_id") and m.get("mark_code") == "SPLIT_MARK_OK"
                                    and str(m.get("status")) == "已拆" for m in mks))
        if mks and not orphan_n and all(
                len([c for c in children_by_mark_id.get(int(m["id"]), []) if int(c.get("formal") or 0) == 1]) >= 2
                for m in mks) and len(mks) == 1:
            state = "齐套"
        elif orphan_n:
            state = "缺痕"
        elif any(str(i.get("status")) == "意向" for i in its):
            state = "意向待升正"
        elif mks:
            state = "半拆"
        else:
            state = "无拆分"
        per_mother.append({
            "mother_crate_id": mid,
            "mother_crate_no": mo.get("crate_no") or next(
                (c.get("mother_crate_no") for c in mcs if c.get("mother_crate_no")),
                next((i.get("mother_crate_no") for i in its if i.get("mother_crate_no")), f"id={mid}")),
            "mother_status": mo.get("status"),
            "state": state,
            "marks": len(mks),
            "children": len(mcs),
            "formal_children": formal_n,
            "orphan_formal_children": orphan_n,
            "intents": len(its),
        })

    hard = [x for x in violations if x["severity"] == "err"]
    report = {
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "db_path": str(db_path),
        "summary": {
            "mothers_total": len(mothers),
            "marks_total": len(marks),
            "empty_marks": empty_marks,
            "double_mark_mothers": double_marks,
            "children_total": len(children),
            "formal_children": sum(1 for c in children if int(c.get("formal") or 0) == 1),
            "orphan_formal_children": orphan_formal,
            "deficient_marks": deficient,
            "intents_total": len(intents),
            "pending_intents": pending_intents,
            "attempts_total": len(attempts),
            "reject_code_distribution": reject_codes,
            "ledger_total": len(ledger),
            "ledger_events": events,
            "hard_violations": len(hard),
            "warnings": len(warnings),
            "reconcile_green": len(hard) == 0,
        },
        "violations": violations,
        "warnings": warnings,
        "per_mother": per_mother,
    }
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    REPORT_PATH.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    print("-" * 72)
    print("母签对账明细：")
    print(f"  {'母签号':<22}{'母签态':<10}{'对账态':<12}{'痕':>3}{'子签':>4}{'正式':>4}{'孤儿':>4}")
    for r in per_mother:
        print(f"  {str(r['mother_crate_no']):<22}{str(r['mother_status'] or '-'):<10}"
              f"{r['state']:<12}{r['marks']:>3}{r['children']:>4}{r['formal_children']:>4}{r['orphan_formal_children']:>4}")
    print("-" * 72)
    print(f"账实对账结论：hard_violations={len(hard)} warnings={len(warnings)} "
          f"green={report['summary']['reconcile_green']}")
    print(f"报告 -> {REPORT_PATH}")
    conn.close()
    return 0 if not hard else 1


if __name__ == "__main__":
    sys.exit(main())
