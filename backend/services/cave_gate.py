# -*- coding: utf-8 -*-
"""联读门闩 · 奶酪成熟窖（cheesecave-05 起钉死拆签母子对账门闩）。"""
from __future__ import annotations
from typing import Any
from db import connect
from services import split_core


def snapshot(ref: str = "") -> dict[str, Any]:
    with connect() as conn:
        packs = {
        "milks": conn.execute("SELECT * FROM milk_tank ORDER BY id DESC LIMIT 8").fetchall(),
        "curds": conn.execute("SELECT * FROM curd_cut ORDER BY id DESC LIMIT 8").fetchall(),
        "presses": conn.execute("SELECT * FROM press_form ORDER BY id DESC LIMIT 8").fetchall(),
        "brines": conn.execute("SELECT * FROM brine_bath ORDER BY id DESC LIMIT 8").fetchall(),
        "racks": conn.execute("SELECT * FROM cave_rack ORDER BY id DESC LIMIT 8").fetchall(),
        "flips": conn.execute("SELECT * FROM flip_patrol ORDER BY id DESC LIMIT 8").fetchall(),
        "ripenings": conn.execute("SELECT * FROM ripen_judge ORDER BY id DESC LIMIT 8").fetchall(),
        "crates": conn.execute("SELECT * FROM crate_seal ORDER BY id DESC LIMIT 8").fetchall(),
        }
    out = {k: [dict(r) for r in rows] for k, rows in packs.items()}
    split_rep = split_core.reconcile()
    factory = split_core.factory_release()
    checks = []
    for k, rows in out.items():
        ok = bool(rows)
        detail = ("已有记录" if ok else "尚无记录") + (f" · 引用={ref}" if ref else "")
        if k == "crates":
            # 木箱签发页的就绪灯必须看母子拆痕对账：半拆/缺痕/无痕子签一律不亮绿
            ok = bool(rows) and split_rep["green"] and split_rep["counts"]["half_open"] == 0
            if ok:
                detail += " · 拆签母子对账齐套"
            else:
                detail += " · 拆签对账阻断: " + ",".join(factory["codes"] or ["SPLIT_INCOMPLETE"])
        checks.append({
            "title": k,
            "ok": ok,
            "detail": detail,
        })
    from services.rules import rules_bundle
    return {
        "ref": ref,
        "pages": out,
        "rules": rules_bundle(),
        "split": split_rep,
        "factory": factory,
        "readiness": {
            "summary_zh": "联读齐套概览：八工序在册 + 拆签母子拆痕跨表对账（半拆不刷齐套）",
            "checks": checks,
        },
    }


def factory_release() -> dict[str, Any]:
    """出厂门：升正齐套后改读子签集合；缺痕/在途/争用异常一律红。"""
    return split_core.factory_release()


def triage() -> dict[str, Any]:
    items = []
    snap = snapshot()
    for c in snap["readiness"]["checks"]:
        if not c["ok"]:
            items.append({"kind": "缺册/拆签阻断", "ref": c["title"], "text": c["detail"]})
    # 拆签域缺陷进全页阻断队列（详情拒因可在木箱签发页拆签详情查缺痕码）
    for v in snap["split"]["violations"]:
        items.append({
            "kind": "拆签缺痕" if v["severity"] == "err" else "拆签在途",
            "ref": v.get("mother_crate_no") or v.get("split_no") or v.get("ref") or "crate_split",
            "text": f"[{v['code']}] {v['detail']}",
        })
    pending = snap["split"]["counts"]["pending_intents"]
    if pending:
        items.append({
            "kind": "拆签意向", "ref": "crate_split_intent",
            "text": f"{pending} 张乙路径拆签意向在途：快照/旁路账册已落、正式零改，升正前不得刷齐套",
        })
    from services.rules import all_rule_entries
    for e in all_rule_entries():
        if e.get("status") in {"草稿", "试焙", "试煮", "试凝", "试拆", "试配", "失败"}:
            items.append({"kind": "规则提示", "ref": e["slug"], "text": e["hint"]})
    return {"count": len(items), "items": items}


def board() -> dict[str, Any]:
    t = triage()
    from services.rules import rules_bundle
    return {"title": '奶酪成熟窖', "triage": t, "chain": '鲜奶收罐 → 凝乳切割 → 压榨成型 → 盐渍 → 上架入窖 → 翻转巡检 → 成熟终点 → 出窖封箱', "rules": rules_bundle()}
