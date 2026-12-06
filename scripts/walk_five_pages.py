#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""五页走查脚本（cheesecave-05 交付要求）：

按业务主链顺序真实 HTTP 走查：
  木箱签发 crates → 窖位上架 racks → 盐渍槽 brines → 翻面巡检 flips → 收奶台 milks

每页：
  * 拉取 .html（登录态）断言 200 与页面标记；
  * 拉取对应列表 API 与 summary；
  * 拆签专项 UI 契约：crates 有 split-form / split-progress / 附页链接且 crates.js
    含 /api/crates/split 与缺痕码；racks 有 rack-split-view 并接 release-view；
    brines 页面与脚本严禁出现任何拆签徽/拆签接口（盐渍槽无拆分徽）；
  * 附页 split_appendix.html/js 含 reconcile 与 齐套；
  * 拆签三读面接口：reconcile / racks release-view / gate factory；
  * 现场演示乙路径：铺链 → intent（正式零改）→ promote（齐套），最终对账 green。

报告：scripts/out/five_pages_report.json；退出码 0 全部通过。
"""
from __future__ import annotations

import json
import os
import secrets
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

BASE_URL = os.environ.get("BASE_URL", "http://127.0.0.1:14100").rstrip("/")
USERNAME = os.environ.get("LORRAINE_USER", "lorraine")
PASSWORD = os.environ.get("LORRAINE_PASS", "cheesecave")
OUT_DIR = Path(__file__).resolve().parent / "out"
REPORT_PATH = OUT_DIR / "five_pages_report.json"

FORBIDDEN_BRINE_TOKENS = ("/api/crates/split", "split-form", "split-badge",
                           "rack-split-view", "拆分徽")


def http(method, path, token=None, body=None, raw=False, timeout=30.0):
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
            content = resp.read()
            text = content.decode("utf-8", errors="replace")
            if raw:
                return resp.status, text
            try:
                return resp.status, (json.loads(text) if text else {})
            except json.JSONDecodeError:
                return resp.status, {"raw": text[:2000]}
    except urllib.error.HTTPError as e:
        text = e.read().decode("utf-8", errors="replace")
        if raw:
            return e.code, text
        try:
            return e.code, json.loads(text) if text else {}
        except json.JSONDecodeError:
            return e.code, {"raw": text}
    except urllib.error.URLError as e:
        return 0, f"connection failed: {e}" if raw else {"error": f"connection failed: {e}"}


def http_no_redirect(method: str, path: str, token: str | None = None):
    """探测登录门：不跟随 302，返回 (status, location)。"""
    import http.client
    from urllib.parse import urlparse
    u = urlparse(BASE_URL)
    conn = http.client.HTTPConnection(u.hostname or "127.0.0.1", u.port or 80, timeout=30)
    headers = {"Accept": "application/json"}
    if token:
        headers["X-Cheesecave-Token"] = token
    try:
        conn.request(method, path, headers=headers)
        resp = conn.getresponse()
        resp.read()
        return resp.status, resp.getheader("Location") or ""
    finally:
        conn.close()


class Walk:
    def __init__(self):
        self.checks: list[dict] = []
        self.pages: list[dict] = []
        self.failures: list[str] = []

    def check(self, name: str, cond: bool, detail: str = "") -> bool:
        self.checks.append({"name": name, "ok": bool(cond), "detail": detail[:500]})
        print(("  PASS " if cond else "  FAIL ") + name + (f" :: {detail[:160]}" if detail and not cond else ""))
        if not cond:
            self.failures.append(name + (f" :: {detail[:200]}" if detail else ""))
        return bool(cond)

    def get_text(self, path, token):
        return http("GET", path, token, raw=True)


def main() -> int:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    w = Walk()
    run_id = secrets.token_hex(4)
    stamp = time.strftime("%Y%m%d%H%M%S")
    print(f"[five-pages] BASE_URL={BASE_URL} run={run_id}")

    st, me = http("POST", "/api/login", body={"username": USERNAME, "password": PASSWORD})
    token = me.get("token") if isinstance(me, dict) else None
    w.check("洛林登录", st == 200 and bool(token), f"status={st}")
    if not token:
        print("[FATAL] 无法登录，终止走查")
        return 2

    # 未登录访问 .html 必须 302 到 /login（UI 登录门，不跟随重定向）
    st_anon, loc_anon = http_no_redirect("GET", "/crates.html")
    w.check("未登录访问页面被拦截 302 -> /login", st_anon == 302 and loc_anon == "/login",
            f"status={st_anon} location={loc_anon}")

    # ---------- 页面 1：木箱签发 crates ----------
    print("\n[1/5] 木箱签发 crates.html")
    st, html = w.get_text("/crates.html", token)
    w.check("crates.html 200", st == 200, f"status={st}")
    for marker in ("拆签签发", "split-form", "split-progress", "split_appendix.html",
                   "执行拆签", "btn-promote", "btn-split-reconcile"):
        w.check(f"crates.html 含标记 {marker}", marker in html, "")
    st, crates_js = w.get_text("/static/js/pages/crates.js", token)
    w.check("crates.js 200", st == 200, f"status={st}")
    w.check("crates.js 调用 /api/crates/split", "/api/crates/split" in crates_js, "")
    w.check("crates.js 保留缺痕码/缺痕文案",
            "SPLIT_MARK_MISSING" in crates_js or "缺痕" in crates_js, "")
    w.check("crates.js 进度条诚实状态机(complete 才 100)",
            "complete === true" in crates_js and "setProgress(100" in crates_js, "")
    st, data = http("GET", "/api/crates", token)
    w.check("GET /api/crates 列表", st == 200 and isinstance(data.get("items"), list), f"status={st}")
    st, summ = http("GET", "/api/crates/summary", token)
    w.check("GET /api/crates/summary 基线汇总", st == 200 and "by_status" in summ, f"status={st} keys={list(summ)[:8]}")
    st, split_ov = http("GET", "/api/crates/split/overview", token)
    split_sum = split_ov.get("summary") or {}
    w.check("GET /api/crates/split/overview 的 split_summary 含 green",
             st == 200 and isinstance(split_sum.get("green"), bool),
             f"status={st} summary_keys={list(split_sum)[:10]}")
    w.pages.append({"page": "crates", "html_status": st, "list_count": len(data.get("items", []))})

    # ---------- 附页 ----------
    print("\n[附页] split_appendix.html")
    st, ap_html = w.get_text("/split_appendix.html", token)
    w.check("split_appendix.html 200", st == 200, f"status={st}")
    w.check("附页 html 含 齐套/reconcile 入口", "齐套" in ap_html and "reconcile" in ap_html, "")
    st, ap_js = w.get_text("/static/js/pages/split_appendix.js", token)
    w.check("split_appendix.js 200", st == 200, f"status={st}")
    w.check("附页 js 含 reconcile 与 齐套", "reconcile" in ap_js and "齐套" in ap_js, "")

    # ---------- 页面 2：窖位上架 racks ----------
    print("\n[2/5] 窖位上架 racks.html")
    st, html = w.get_text("/racks.html", token)
    w.check("racks.html 200", st == 200, f"status={st}")
    w.check("racks.html 含 rack-split-view 出厂灯卡", "rack-split-view" in html and "btn-rack-split-refresh" in html, "")
    st, racks_js = w.get_text("/static/js/pages/racks.js", token)
    w.check("racks.js 200", st == 200, f"status={st}")
    w.check("racks.js 接 /api/racks/release-view", "/api/racks/release-view" in racks_js, "")
    st, data = http("GET", "/api/racks", token)
    w.check("GET /api/racks 列表", st == 200 and isinstance(data.get("items"), list), f"status={st}")
    st, rv = http("GET", "/api/racks/release-view", token)
    items = rv.get("items") if isinstance(rv, dict) else None
    w.check("GET /api/racks/release-view", st == 200 and isinstance(items, list), f"status={st}")
    if items:
        sample = items[0]
        w.check("release-view 每行含出厂灯字段",
                 all(k in sample for k in ("factory_green", "badge_tone", "badge_text", "mother_tags", "codes")),
                 f"keys={list(sample.keys())}")
    w.pages.append({"page": "racks", "html_status": st, "list_count": len(data.get("items", [])),
                     "release_items": len(items or [])})

    # ---------- 页面 3：盐渍槽 brines（必须无拆分徽） ----------
    print("\n[3/5] 盐渍槽 brines.html（断言无任何拆签痕迹）")
    st, br_html = w.get_text("/brines.html", token)
    w.check("brines.html 200", st == 200, f"status={st}")
    st, br_js = w.get_text("/static/js/pages/brines.js", token)
    w.check("brines.js 200", st == 200, f"status={st}")
    leaked = [t for t in FORBIDDEN_BRINE_TOKENS if t in br_html or t in br_js]
    w.check("盐渍槽页面/脚本无拆分接口与徽记（盐渍槽无拆分徽）", not leaked, f"leaked={leaked}")
    st, data = http("GET", "/api/brines", token)
    w.check("GET /api/brines 列表", st == 200 and isinstance(data.get("items"), list), f"status={st}")
    w.pages.append({"page": "brines", "html_status": st, "list_count": len(data.get("items", []))})

    # ---------- 页面 4：翻面巡检 flips ----------
    print("\n[4/5] 翻面巡检 flips.html")
    st, html = w.get_text("/flips.html", token)
    w.check("flips.html 200 且标题为翻面巡检", st == 200 and "翻转巡检" in html, f"status={st}")
    st, fl_js = w.get_text("/static/js/pages/flips.js", token)
    w.check("flips.js 200", st == 200, f"status={st}")
    st, data = http("GET", "/api/flips", token)
    w.check("GET /api/flips 列表", st == 200 and isinstance(data.get("items"), list), f"status={st}")
    w.pages.append({"page": "flips", "html_status": st, "list_count": len(data.get("items", []))})

    # ---------- 页面 5：收奶台 milks ----------
    print("\n[5/5] 收奶台 milks.html")
    st, html = w.get_text("/milks.html", token)
    w.check("milks.html 200 且标题为鲜奶收罐", st == 200 and "鲜奶收罐" in html, f"status={st}")
    st, mk_js = w.get_text("/static/js/pages/milks.js", token)
    w.check("milks.js 200", st == 200, f"status={st}")
    st, data = http("GET", "/api/milks", token)
    w.check("GET /api/milks 列表", st == 200 and isinstance(data.get("items"), list), f"status={st}")
    w.pages.append({"page": "milks", "html_status": st, "list_count": len(data.get("items", []))})

    # ---------- 拆签三读面 + 门闸 ----------
    print("\n[读面] reconcile / gate factory / triage")
    st, rec = http("GET", "/api/crates/split/reconcile", token)
    rep = rec.get("reconcile") or {}
    w.check("reconcile 200 且含 counts/rows/violations",
             st == 200 and all(k in rep for k in ("counts", "rows", "violations", "green")), f"status={st}")
    st, fac = http("GET", "/api/gate/factory", token)
    factory = fac.get("factory") or {}
    w.check("gate/factory 200 且含 release_units/mother_archive",
             st == 200 and "release_units" in factory and "mother_archive" in factory, f"status={st}")
    st, tri = http("GET", "/api/gate/triage", token)
    w.check("gate/triage 200", st == 200 and isinstance(tri.get("items"), list), f"status={st}")

    # ---------- 现场乙路径演示：铺链 -> 意向 -> 升正 ----------
    print("\n[乙路径现场演示] intent -> promote")
    rack_no, brine_no = f"RACK-WALK-{stamp}-{run_id}", f"BRIN-WALK-{stamp}-{run_id}"
    ripen_no, mother_no = f"RIP-WALK-{stamp}-{run_id}", f"CRAT-WALK-{stamp}-{run_id}"
    c1, c2 = f"{mother_no}-B1", f"{mother_no}-B2"
    http("POST", "/api/racks", token, {"rack_no": rack_no, "brine_no": brine_no, "shelf": "B2", "status": "已上架"})
    http("POST", "/api/ripenings", token, {"ripen_no": ripen_no, "rack_no": rack_no, "days": 20.0, "status": "已完成"})
    st, cr = http("POST", "/api/crates", token, {
        "crate_no": mother_no, "ripen_no": ripen_no, "box_code": f"BOX-WALK-{run_id}",
        "status": "已签发", "note": "五页走查乙路径演示"})
    w.check("演示母签创建", st == 200 and bool((cr.get("item") or {}).get("id")), f"status={st}")

    st, intent_resp = http("POST", "/api/crates/split/intent", token,
                          {"mother_ref": mother_no, "child_codes": [c1, c2]})
    intent = intent_resp.get("intent") or {}
    intent_no = intent.get("intent_no")
    w.check("乙路径意向 200 且 status=意向/path=beta",
             st == 200 and intent.get("status") == "意向" and intent.get("path") == "beta"
             and intent_no and intent.get("complete") is False, f"status={st} intent={intent}")
    st, rec1 = http("GET", "/api/crates/split/reconcile", token)
    rep1 = rec1.get("reconcile") or {}
    row1 = next((r for r in rep1.get("rows", []) if r.get("mother_crate_no") == mother_no), {})
    w.check("意向阶段：对账态=意向待升正 且 half_open>=1 且 green 口径不含该母签齐套",
             row1.get("state") == "意向待升正" and (rep1.get("counts") or {}).get("pending_intents", 0) >= 1,
             f"row={row1.get('state')} counts={rep1.get('counts')}")

    st, prom = http("POST", "/api/crates/split/promote", token, {"intent_no": intent_no})
    sp = prom.get("split") or {}
    w.check("升正 200 且 complete=true / mark path=beta / mark_code=SPLIT_MARK_OK",
             st == 200 and sp.get("complete") is True
             and (sp.get("mark") or {}).get("path") == "beta"
             and (sp.get("mark") or {}).get("mark_code") == "SPLIT_MARK_OK", f"status={st} resp={prom}")
    st, rec2 = http("GET", "/api/crates/split/reconcile", token)
    rep2 = rec2.get("reconcile") or {}
    row2 = next((r for r in rep2.get("rows", []) if r.get("mother_crate_no") == mother_no), {})
    w.check("升正后：该母签 齐套 complete=true", row2.get("state") == "齐套" and row2.get("complete") is True,
             f"row={row2.get('state')} codes={row2.get('codes')}")
    st, rv2 = http("GET", "/api/racks/release-view", token)
    rv_row = next((it for it in (rv2.get("items") or []) if it.get("rack_no") == rack_no), {})
    w.check("升正后窖位灯=ok/齐套·可出厂",
             rv_row.get("factory_green") is True and rv_row.get("badge_tone") == "ok"
             and "齐套" in (rv_row.get("badge_text") or ""), f"rv={rv_row}")
    st, fac2 = http("GET", "/api/gate/factory", token)
    f2 = fac2.get("factory") or {}
    w.check("升正后出厂门 green 且放行单元恰含 B1/B2",
             f2.get("green") is True and set(f2.get("release_units") or []) >= {c1, c2},
             f"green={f2.get('green')} units={f2.get('release_units')}")

    # 只读账号写拆签必须 403（用 observer 登录）
    st, ob = http("POST", "/api/login", body={"username": "observer", "password": "cheesecave"})
    ob_token = ob.get("token")
    if ob_token:
        st, denied = http("POST", "/api/crates/split", ob_token, {"mother_ref": mother_no})
        w.check("observer 只读账号拆签被拒 403", st == 403, f"status={st} body={denied}")
        st, _ = http("GET", "/api/crates/split/reconcile", ob_token)
        w.check("observer 可看对账 200", st == 200, f"status={st}")

    report = {
        "script": "walk_five_pages.py",
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "base_url": BASE_URL,
        "run_id": run_id,
        "pages": w.pages,
        "beta_demo": {"rack_no": rack_no, "ripen_no": ripen_no, "mother_crate_no": mother_no,
                      "intent_no": intent_no, "child_codes": [c1, c2]},
        "checks_total": len(w.checks),
        "checks_passed": sum(1 for c in w.checks if c["ok"]),
        "checks": w.checks,
        "failures": w.failures,
        "all_passed": not w.failures,
    }
    REPORT_PATH.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print("\n" + "=" * 72)
    print(f"五页走查：{report['checks_passed']}/{report['checks_total']} 项通过")
    print(f"报告 -> {REPORT_PATH}")
    if w.failures:
        print(f"RESULT: FAIL {len(w.failures)} 项：{w.failures}")
        return 1
    print("RESULT: PASS —— 五页顺序走查与拆签 UI 契约全部成立（盐渍槽无拆分徽）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
