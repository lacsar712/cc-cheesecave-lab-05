#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""洛林（lorraine）拆签并发双请求脚本 —— cheesecave-05 过关盯项④。

场景：洛林把同一张母签 crate_seal 拆成两张子签，两个席位（两个并发 HTTP 请求）
同时抢拆同一张母签。要求：恰好一路 200 成功（子签集合 + 母签拆痕同事务落账），
另一路 409（SPLIT_RACE_CONFLICT / SPLIT_ALREADY_SPLIT），拆痕表恰好 1 行已拆、
子签恰好 2 张正式，母子对账 green。

用法：
  python scripts/lorraine_split_race.py                 # 默认 http://127.0.0.1:14100
  BASE_URL=http://127.0.0.1:14100 python scripts/lorraine_split_race.py
退出码：0 全部不变量成立；1 有任一不变量被破坏。
报告：scripts/out/lorraine_race_report.json
"""
from __future__ import annotations

import json
import os
import secrets
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

BASE_URL = os.environ.get("BASE_URL", "http://127.0.0.1:14100").rstrip("/")
USERNAME = os.environ.get("LORRAINE_USER", "lorraine")
PASSWORD = os.environ.get("LORRAINE_PASS", "cheesecave")
OUT_DIR = Path(__file__).resolve().parent / "out"
REPORT_PATH = OUT_DIR / "lorraine_race_report.json"
CONFLICT_CODES = {"SPLIT_RACE_CONFLICT", "SPLIT_ALREADY_SPLIT"}


def http(method: str, path: str, token: str | None = None, body: dict | None = None, timeout: float = 30.0):
    url = BASE_URL + path
    data = None
    headers = {"Accept": "application/json"}
    if body is not None:
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json; charset=utf-8"
    if token:
        headers["X-Cheesecave-Token"] = token
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8")
            return resp.status, json.loads(raw) if raw else {}
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", errors="replace")
        try:
            payload = json.loads(raw) if raw else {}
        except json.JSONDecodeError:
            payload = {"raw": raw}
        return e.code, payload
    except urllib.error.URLError as e:
        return 0, {"error": f"connection failed: {e}"}


def must(cond: bool, msg: str, failures: list) -> None:
    print(("  PASS " if cond else "  FAIL ") + msg)
    if not cond:
        failures.append(msg)


def main() -> int:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    failures: list[str] = []
    run_id = secrets.token_hex(4)
    stamp = time.strftime("%Y%m%d%H%M%S")

    print(f"[lorraine-race] BASE_URL={BASE_URL} run={run_id}")

    # 1) 洛林登录
    st, me = http("POST", "/api/login", body={"username": USERNAME, "password": PASSWORD})
    must(st == 200 and me.get("token"), f"洛林登录成功 status={st}", failures)
    token = me.get("token") or ""
    who = me.get("user") or {}
    print(f"[lorraine-race] login as {who.get('username')} role={who.get('role')}")

    # 2) 铺一条完整主链：盐渍槽号 -> 窖位 -> 成熟判定 -> 母签（已签发）
    rack_no = f"RACK-LR-{stamp}-{run_id}"
    brine_no = f"BRIN-LR-{stamp}-{run_id}"
    ripen_no = f"RIP-LR-{stamp}-{run_id}"
    mother_no = f"CRAT-LR-{stamp}-{run_id}"
    box_code = f"BOX-LR-{stamp}-{run_id}"

    st, r = http("POST", "/api/racks", token, {
        "rack_no": rack_no, "brine_no": brine_no, "shelf": "A1",
        "status": "已上架", "note": "洛林抢拆脚本铺链"})
    must(st == 200 and r.get("item", {}).get("rack_no") == rack_no,
         f"创建窖位 {rack_no} status={st}", failures)

    st, r = http("POST", "/api/ripenings", token, {
        "ripen_no": ripen_no, "rack_no": rack_no, "days": 18.0,
        "status": "已完成", "note": "洛林抢拆脚本铺链"})
    must(st == 200 and r.get("item", {}).get("ripen_no") == ripen_no,
         f"创建成熟判定 {ripen_no} status={st}", failures)

    st, r = http("POST", "/api/crates", token, {
        "crate_no": mother_no, "ripen_no": ripen_no, "box_code": box_code,
        "status": "已签发", "note": "洛林并发双拆母签"})
    mother_id = (r.get("item") or {}).get("id")
    must(st == 200 and bool(mother_id), f"创建母签 {mother_no} id={mother_id} status={st}", failures)

    # 3) 两个席位 Barrier 齐发，抢拆同一张母签（子签码留空 -> 确定性自动码，
    #    两路必然争同一母签/同一子签码，由 IMMEDIATE 事务 + 唯一索引裁决）
    barrier = threading.Barrier(2)
    outcomes: list[dict] = []
    lock = threading.Lock()

    def seat(idx: int) -> None:
        barrier.wait(timeout=30)
        t0 = time.time()
        status, payload = http("POST", "/api/crates/split", token, {"mother_ref": mother_no})
        with lock:
            outcomes.append({"seat": idx, "status": status,
                             "code": payload.get("code"),
                             "error": payload.get("error"),
                             "ok": bool(payload.get("ok")),
                             "split_complete": (payload.get("split") or {}).get("complete"),
                             "mark_code": ((payload.get("split") or {}).get("mark") or {}).get("mark_code"),
                             "elapsed_ms": round((time.time() - t0) * 1000, 1)})

    threads = [threading.Thread(target=seat, args=(i + 1,), name=f"lorraine-seat-{i+1}") for i in range(2)]
    t_start = time.time()
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=60)
    for t in threads:
        must(not t.is_alive(), f"席位线程 {t.name} 已结束（无挂死）", failures)
    wall_ms = round((time.time() - t_start) * 1000, 1)

    # 4) 不变量断言
    statuses = sorted(o["status"] for o in outcomes)
    must(statuses == [200, 409], f"双请求状态码恰好 [200,409]，实际 {statuses}（明细 {outcomes}）", failures)
    wins = [o for o in outcomes if o["status"] == 200]
    loses = [o for o in outcomes if o["status"] == 409]
    must(len(wins) == 1, f"恰好一路成功，实际 {len(wins)}", failures)
    must(len(loses) == 1 and loses[0]["code"] in CONFLICT_CODES,
         f"败路返回冲突码 {loses[0]['code'] if loses else None} ∈ {sorted(CONFLICT_CODES)}", failures)
    if wins:
        must(all(o["ok"] for o in wins) and wins[0]["split_complete"] is True
             and wins[0]["mark_code"] == "SPLIT_MARK_OK",
             f"胜路详情 complete=true 且 mark_code=SPLIT_MARK_OK：{wins}", failures)
    else:
        must(False, "存在胜路 200 响应（实际无）", failures)

    # 5) 读面复核：对账 / 窖位出厂灯 / 出厂门
    st, rec = http("GET", "/api/crates/split/reconcile", token)
    rep = rec.get("reconcile") or {}
    must(st == 200 and rep.get("green") is True,
         f"母子对账 green=true（green={rep.get('green')}，violations="
         f"{[v.get('code') for v in (rep.get('violations') or [])]}）", failures)
    counts = rep.get("counts") or {}
    mother_rows = [r for r in rep.get("rows", []) if r.get("mother_crate_no") == mother_no]
    must(len(mother_rows) == 1 and mother_rows[0].get("state") == "齐套" and mother_rows[0].get("complete") is True,
         f"对账行中母签 {mother_no} 状态=齐套 complete=true：{mother_rows}", failures)
    mrow = mother_rows[0] if mother_rows else {}
    must(isinstance(mrow.get("mark"), dict) and len(mrow.get("marks") or []) == 1
         and (mrow.get("mark") or {}).get("status") == "已拆",
         f"母签拆痕恰好 1 行已拆（marks={mrow.get('marks')}）", failures)
    must(len(mrow.get("children") or []) == 2 and all(ch.get("formal") == 1 for ch in mrow["children"]),
         f"子签恰好 2 张且全部正式：{mrow.get('children')}", failures)

    st, rv = http("GET", "/api/racks/release-view", token)
    items = rv.get("items") or []
    rack_view = next((it for it in items if it.get("rack_no") == rack_no), None)
    must(st == 200 and rack_view is not None, f"窖位出厂灯包含 {rack_no}", failures)
    if rack_view:
        must(rack_view.get("factory_green") is True and rack_view.get("badge_tone") == "ok"
             and "齐套" in (rack_view.get("badge_text") or ""),
             f"窖位 {rack_no} 出厂灯绿/齐套：tone={rack_view.get('badge_tone')} text={rack_view.get('badge_text')} codes={rack_view.get('codes')}",
             failures)
        must(mother_no in (rack_view.get("mother_tags") or []),
             f"窖位仍挂母签 {mother_no}：mother_tags={rack_view.get('mother_tags')}", failures)

    st, fac = http("GET", "/api/gate/factory", token)
    factory = fac.get("factory") or {}
    must(st == 200 and factory.get("green") is True,
         f"出厂门 factory_release green=true（codes={factory.get('codes')}）", failures)
    units = factory.get("release_units") or []
    child_nos = [ch.get("sub_crate_no") if isinstance(ch, dict) else ch for ch in (mrow.get("children") or [])]
    must(all(any(cn in str(u) for u in units) for cn in child_nos if cn),
         f"出厂放行单元改读子签集合 {child_nos}；release_units={units}", failures)
    archive = factory.get("mother_archive") or []
    must(any(a.get("crate_no") == mother_no and a.get("status") == "已拆归档" for a in archive),
         f"母签 {mother_no} 进入只读归档 mother_archive={archive}", failures)

    # 6) 败路留痕：overview attempts 至少有 1 条该母签的冲突拒
    st, ov = http("GET", "/api/crates/split/overview", token)
    overview = ov.get("overview") or {}
    attempts = overview.get("attempts") or []
    race_attempts = [a for a in attempts if a.get("mother_crate_no") == mother_no
                     and a.get("reject_code") in CONFLICT_CODES]
    must(st == 200 and len(race_attempts) >= 1,
         f"拆签尝试留痕含冲突拒 {CONFLICT_CODES}：{[a.get('reject_code') for a in attempts if a.get('mother_crate_no')==mother_no]}",
         failures)

    report = {
        "script": "lorraine_split_race.py",
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "base_url": BASE_URL,
        "run_id": run_id,
        "actor": USERNAME,
        "chain": {"rack_no": rack_no, "brine_no": brine_no, "ripen_no": ripen_no,
                  "mother_crate_no": mother_no, "mother_id": mother_id, "box_code": box_code},
        "wall_ms": wall_ms,
        "outcomes": outcomes,
        "statuses": statuses,
        "reconcile_green": rep.get("green"),
        "reconcile_counts": counts,
        "rack_view": {k: rack_view.get(k) for k in ("rack_no", "mother_tags", "split_state", "factory_green", "badge_tone", "badge_text", "codes")} if rack_view else None,
        "factory_green": factory.get("green"),
        "factory_codes": factory.get("codes"),
        "release_units": units,
        "conflict_attempts": [{"attempt_no": a.get("attempt_no"), "status": a.get("status"),
                               "reject_code": a.get("reject_code")} for a in race_attempts],
        "invariants_passed": not failures,
        "failures": failures,
    }
    REPORT_PATH.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[lorraine-race] report -> {REPORT_PATH}")
    if failures:
        print(f"[lorraine-race] RESULT: FAIL ({len(failures)} 项)")
        return 1
    print("[lorraine-race] RESULT: PASS —— 同母双抢仅一路成功，四项盯项之④成立")
    return 0


if __name__ == "__main__":
    sys.exit(main())
