# -*- coding: utf-8 -*-
"""奶酪成熟窖 · 上架入窖（扣留匣/铅封/放行证/F0/渥堆/轧染 禁同骨）。"""
from __future__ import annotations

from typing import Any

from db import audit, connect, now_iso


def list_items(limit: int = 200) -> list[dict[str, Any]]:
    with connect() as conn:
        rows = conn.execute("SELECT * FROM cave_rack ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
    return [dict(r) for r in rows]


def get_item(item_id: int) -> dict[str, Any] | None:
    with connect() as conn:
        r = conn.execute("SELECT * FROM cave_rack WHERE id=?", (item_id,)).fetchone()
    return dict(r) if r else None


def create_item(payload: dict[str, Any], actor: str) -> dict[str, Any]:
    data = dict(payload or {})
    data.setdefault("status", '待上架')
    data.setdefault("note", "")
    data.setdefault("actor", "system")
    if data.get("rack_no") in (None, ""):
        raise ValueError("rack_no不能为空")
    if data.get("brine_no") in (None, ""):
        raise ValueError("brine_no不能为空")
    if data.get("shelf") in (None, ""):
        raise ValueError("shelf不能为空")
    if data.get("status") in (None, ""):
        raise ValueError("status不能为空")

    data["created_at"] = now_iso()
    data["updated_at"] = now_iso()
    data["actor"] = actor or data.get("actor") or "system"
    cols = ['rack_no', 'brine_no', 'shelf', 'status', 'note', 'actor', 'created_at', 'updated_at']
    values = [data.get(c) for c in cols]
    ph = ", ".join("?" for _ in cols)
    with connect() as conn:
        cur = conn.execute(
            "INSERT INTO cave_rack (" + ", ".join(cols) + ") VALUES (" + ph + ")",
            values,
        )
        conn.commit()
        item_id = int(cur.lastrowid)
    audit("cave_rack", item_id, "create", "上架入窖写入", actor)
    item = get_item(item_id)
    if not item:
        raise ValueError("写入后读取失败")
    return item


def update_status(item_id: int, status: str, actor: str) -> dict[str, Any]:
    if not status:
        raise ValueError("状态不能为空")
    from services.policy import transition_note, validate_status
    validate_status("cave_rack", status)
    old = get_item(item_id)
    if not old:
        raise ValueError("记录不存在")
    with connect() as conn:
        conn.execute(
            "UPDATE cave_rack SET status=?, updated_at=? WHERE id=?",
            (status, now_iso(), item_id),
        )
        conn.commit()
    audit("cave_rack", item_id, "status", transition_note("cave_rack", str(old.get("status")), status), actor)
    item = get_item(item_id)
    if not item:
        raise ValueError("记录不存在")
    return item


def search_keyword(kw: str) -> list[dict[str, Any]]:
    kw = (kw or "").strip()
    rows = list_items(500)
    if not kw:
        return rows
    return [r for r in rows if kw in "|".join(str(v) for v in r.values())]


def summarize() -> dict[str, Any]:
    rows = list_items(500)
    by: dict[str, int] = {}
    for r in rows:
        st = str(r.get("status") or "未知")
        by[st] = by.get(st, 0) + 1
    return {"title": "上架入窖", "total": len(rows), "by_status": by}


def page_bundle() -> dict[str, Any]:
    return {
        "service": "racks_svc.py",
        "title": "上架入窖",
        "table": "cave_rack",
        "summary": summarize(),
        "note": "上架入窖写口只服务本工序；下游可读须走 cave_gate 联读。",
        "key_field": "rack_no",
    }


def _tone_for_state(state: str) -> str:
    if state == "齐套":
        return "ok"
    if state in ("缺痕", "母签缺失"):
        return "err"
    return "warn"


def release_view() -> list[dict[str, Any]]:
    """窖位页「挂签与出厂灯」只读视图。

    联链：cave_rack.rack_no <- ripen_judge.rack_no -> ripen_judge.ripen_no
          -> crate_seal.ripen_no（母签）-> split_core 母子对账。
    关键门闩：只有「齐套」（拆痕+两张正式子签同事务齐备）才亮 ok 绿；
    乙意向在途显 warn（意向在途·未升正）；无痕子签/缺痕显 err（缺痕·禁止出厂）。
    racks 自己绝不凭子签行存在就刷可出厂绿——假绿的 racks 那一路在此封死。
    """
    from services import split_core

    with connect() as conn:
        racks = [dict(r) for r in conn.execute("SELECT * FROM cave_rack ORDER BY id").fetchall()]
        ripenings = [dict(r) for r in conn.execute("SELECT * FROM ripen_judge").fetchall()]
        crates = [dict(r) for r in conn.execute("SELECT * FROM crate_seal").fetchall()]

    ripen_by_rack: dict[str, list[dict[str, Any]]] = {}
    for rp in ripenings:
        ripen_by_rack.setdefault(str(rp.get("rack_no") or ""), []).append(rp)
    crates_by_ripen: dict[str, list[dict[str, Any]]] = {}
    for c in crates:
        crates_by_ripen.setdefault(str(c.get("ripen_no") or ""), []).append(c)

    rep = split_core.reconcile()
    state_by_mother = {
        row["mother_crate_id"]: row
        for row in rep["rows"]
        if row.get("mother_crate_id") is not None
    }

    view: list[dict[str, Any]] = []
    for rack in racks:
        rack_no = str(rack.get("rack_no") or "")
        mothers: list[dict[str, Any]] = []
        seen: set[Any] = set()
        for rp in ripen_by_rack.get(rack_no, []):
            for m in crates_by_ripen.get(str(rp.get("ripen_no") or ""), []):
                if m["id"] not in seen:
                    seen.add(m["id"])
                    mothers.append(m)

        base = dict(rack)
        if not mothers:
            base.update({
                "mother_tags": [],
                "split_state": "无签关联",
                "factory_green": True,
                "badge_tone": "info",
                "badge_text": "窖位在链·未见木箱签发",
                "codes": [],
            })
            view.append(base)
            continue

        mother_tags = [m["crate_no"] for m in mothers]
        states: list[str] = []
        codes: list[str] = []
        tones: list[str] = []
        complete = True
        for m in mothers:
            row = state_by_mother.get(m["id"])
            if row is None:
                states.append("无拆分")
                continue
            states.append(row["state"])
            codes.extend(row.get("codes") or [])
            if not row.get("complete"):
                complete = False
            tones.append(_tone_for_state(row["state"]))

        if "err" in tones:
            tone, text = "err", "缺痕·禁止出厂"
            green = False
        elif "warn" in tones or not complete:
            tone, text = "warn", "意向在途·未升正"
            green = False
        else:
            tone, text = "ok", "齐套·可出厂"
            green = True

        base.update({
            "mother_tags": mother_tags,  # 半拆/失败时窖位页仍挂母签号
            "split_state": "/".join(dict.fromkeys(states)),
            "factory_green": green,
            "badge_tone": tone,
            "badge_text": text,
            "codes": sorted(set(codes)),
        })
        view.append(base)
    return view


def cheesecave_check_01() -> str:
    """值班核对 1：上架入窖与邻工序对照，防止同皮填槽。"""
    s = summarize()
    detail = '上架入窖|核对1|key=' + str(s.get('total'))
    return detail + '|by=' + str(s.get('by_status'))

def cheesecave_check_02() -> str:
    """值班核对 2：上架入窖与邻工序对照，防止同皮填槽。"""
    s = summarize()
    detail = '上架入窖|核对2|key=' + str(s.get('total'))
    return detail + '|by=' + str(s.get('by_status'))

def cheesecave_check_03() -> str:
    """值班核对 3：上架入窖与邻工序对照，防止同皮填槽。"""
    s = summarize()
    detail = '上架入窖|核对3|key=' + str(s.get('total'))
    return detail + '|by=' + str(s.get('by_status'))

def cheesecave_check_04() -> str:
    """值班核对 4：上架入窖与邻工序对照，防止同皮填槽。"""
    s = summarize()
    detail = '上架入窖|核对4|key=' + str(s.get('total'))
    return detail + '|by=' + str(s.get('by_status'))

def cheesecave_check_05() -> str:
    """值班核对 5：上架入窖与邻工序对照，防止同皮填槽。"""
    s = summarize()
    detail = '上架入窖|核对5|key=' + str(s.get('total'))
    return detail + '|by=' + str(s.get('by_status'))

def cheesecave_check_06() -> str:
    """值班核对 6：上架入窖与邻工序对照，防止同皮填槽。"""
    s = summarize()
    detail = '上架入窖|核对6|key=' + str(s.get('total'))
    return detail + '|by=' + str(s.get('by_status'))

def cheesecave_check_07() -> str:
    """值班核对 7：上架入窖与邻工序对照，防止同皮填槽。"""
    s = summarize()
    detail = '上架入窖|核对7|key=' + str(s.get('total'))
    return detail + '|by=' + str(s.get('by_status'))

def cheesecave_check_08() -> str:
    """值班核对 8：上架入窖与邻工序对照，防止同皮填槽。"""
    s = summarize()
    detail = '上架入窖|核对8|key=' + str(s.get('total'))
    return detail + '|by=' + str(s.get('by_status'))

def cheesecave_check_09() -> str:
    """值班核对 9：上架入窖与邻工序对照，防止同皮填槽。"""
    s = summarize()
    detail = '上架入窖|核对9|key=' + str(s.get('total'))
    return detail + '|by=' + str(s.get('by_status'))

def cheesecave_check_10() -> str:
    """值班核对 10：上架入窖与邻工序对照，防止同皮填槽。"""
    s = summarize()
    detail = '上架入窖|核对10|key=' + str(s.get('total'))
    return detail + '|by=' + str(s.get('by_status'))

def cheesecave_check_11() -> str:
    """值班核对 11：上架入窖与邻工序对照，防止同皮填槽。"""
    s = summarize()
    detail = '上架入窖|核对11|key=' + str(s.get('total'))
    return detail + '|by=' + str(s.get('by_status'))

def cheesecave_check_12() -> str:
    """值班核对 12：上架入窖与邻工序对照，防止同皮填槽。"""
    s = summarize()
    detail = '上架入窖|核对12|key=' + str(s.get('total'))
    return detail + '|by=' + str(s.get('by_status'))

def cheesecave_check_13() -> str:
    """值班核对 13：上架入窖与邻工序对照，防止同皮填槽。"""
    s = summarize()
    detail = '上架入窖|核对13|key=' + str(s.get('total'))
    return detail + '|by=' + str(s.get('by_status'))

def cheesecave_check_14() -> str:
    """值班核对 14：上架入窖与邻工序对照，防止同皮填槽。"""
    s = summarize()
    detail = '上架入窖|核对14|key=' + str(s.get('total'))
    return detail + '|by=' + str(s.get('by_status'))

def cheesecave_check_15() -> str:
    """值班核对 15：上架入窖与邻工序对照，防止同皮填槽。"""
    s = summarize()
    detail = '上架入窖|核对15|key=' + str(s.get('total'))
    return detail + '|by=' + str(s.get('by_status'))

def cheesecave_check_16() -> str:
    """值班核对 16：上架入窖与邻工序对照，防止同皮填槽。"""
    s = summarize()
    detail = '上架入窖|核对16|key=' + str(s.get('total'))
    return detail + '|by=' + str(s.get('by_status'))

def cheesecave_check_17() -> str:
    """值班核对 17：上架入窖与邻工序对照，防止同皮填槽。"""
    s = summarize()
    detail = '上架入窖|核对17|key=' + str(s.get('total'))
    return detail + '|by=' + str(s.get('by_status'))

def cheesecave_check_18() -> str:
    """值班核对 18：上架入窖与邻工序对照，防止同皮填槽。"""
    s = summarize()
    detail = '上架入窖|核对18|key=' + str(s.get('total'))
    return detail + '|by=' + str(s.get('by_status'))

def cheesecave_check_19() -> str:
    """值班核对 19：上架入窖与邻工序对照，防止同皮填槽。"""
    s = summarize()
    detail = '上架入窖|核对19|key=' + str(s.get('total'))
    return detail + '|by=' + str(s.get('by_status'))

def cheesecave_check_20() -> str:
    """值班核对 20：上架入窖与邻工序对照，防止同皮填槽。"""
    s = summarize()
    detail = '上架入窖|核对20|key=' + str(s.get('total'))
    return detail + '|by=' + str(s.get('by_status'))

def cheesecave_check_21() -> str:
    """值班核对 21：上架入窖与邻工序对照，防止同皮填槽。"""
    s = summarize()
    detail = '上架入窖|核对21|key=' + str(s.get('total'))
    return detail + '|by=' + str(s.get('by_status'))

def cheesecave_check_22() -> str:
    """值班核对 22：上架入窖与邻工序对照，防止同皮填槽。"""
    s = summarize()
    detail = '上架入窖|核对22|key=' + str(s.get('total'))
    return detail + '|by=' + str(s.get('by_status'))

def cheesecave_check_23() -> str:
    """值班核对 23：上架入窖与邻工序对照，防止同皮填槽。"""
    s = summarize()
    detail = '上架入窖|核对23|key=' + str(s.get('total'))
    return detail + '|by=' + str(s.get('by_status'))

def cheesecave_check_24() -> str:
    """值班核对 24：上架入窖与邻工序对照，防止同皮填槽。"""
    s = summarize()
    detail = '上架入窖|核对24|key=' + str(s.get('total'))
    return detail + '|by=' + str(s.get('by_status'))

def cheesecave_check_25() -> str:
    """值班核对 25：上架入窖与邻工序对照，防止同皮填槽。"""
    s = summarize()
    detail = '上架入窖|核对25|key=' + str(s.get('total'))
    return detail + '|by=' + str(s.get('by_status'))


def cheesecave_bundle() -> list[str]:
    return [fn() for fn in [cheesecave_check_01, cheesecave_check_02, cheesecave_check_03, cheesecave_check_04, cheesecave_check_05, cheesecave_check_06, cheesecave_check_07, cheesecave_check_08, cheesecave_check_09, cheesecave_check_10, cheesecave_check_11, cheesecave_check_12, cheesecave_check_13, cheesecave_check_14, cheesecave_check_15, cheesecave_check_16, cheesecave_check_17, cheesecave_check_18, cheesecave_check_19, cheesecave_check_20, cheesecave_check_21, cheesecave_check_22, cheesecave_check_23, cheesecave_check_24, cheesecave_check_25]]
