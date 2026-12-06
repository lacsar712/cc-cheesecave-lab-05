# -*- coding: utf-8 -*-
"""cheesecave-05 · 乙路径（beta）拆签验收。

乙路径（台账在途）：
1. 木箱签发页先把「拆签意图」写入快照表 crate_split_intent，并沉到旁路账册 split_ledger；
2. 正式表零改：不产生正式拆痕、子签仅为意向态（formal=0），母签仍为正式在签；
3. racks_svc / cave_gate 不得把“无痕子签/意向子签”刷成可出厂绿（失败测乙）；
4. 升正（promote/定档）后：同一事务落母签拆痕 + 子签转正式，出厂改读子签集合，
   母签降只读归档；
5. 定档后禁止「子签有、拆痕无」——任何只写 crates_svc 子签的半修，三读面仍须红；
6. 盐渍槽页面不得出现拆分徽（拆签是木箱签发页的切口，不得在盐渍页挂徽）。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

REPO = Path(__file__).resolve().parents[1]
BACKEND = REPO / "backend"
FRONTEND = REPO / "frontend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

MISSING_CODE = "SPLIT_MARK_MISSING"
PENDING_CODE = "SPLIT_INTENT_PENDING"
CHILD_WITHOUT_MARK = "SPLIT_CHILD_WITHOUT_MARK"
OK_CODE = "SPLIT_MARK_OK"


def _hex() -> str:
    import uuid

    return uuid.uuid4().hex[:8]


@pytest.fixture()
def lab(tmp_path, monkeypatch):
    monkeypatch.setenv("CHEESECAVE_DATA", str(tmp_path))
    import db

    monkeypatch.setattr(db, "DATA", tmp_path)
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "cheesecave.sqlite3")
    db.ensure_db()

    from seed import seed_data

    seed_data()

    import services.split_core as split_core
    import services.crates_svc as crates_svc
    import services.racks_svc as racks_svc
    import services.cave_gate as cave_gate
    import services.ripenings_svc as ripenings_svc

    def make_mother(crate_no=None, ripen_no=None, status="已签发", actor="洛林"):
        return crates_svc.create_item(
            {
                "crate_no": crate_no or f"CRAT-B-{_hex()}",
                "ripen_no": ripen_no or f"RIPE-B-{_hex()}",
                "box_code": f"BOX-B-{_hex()}",
                "status": status,
                "note": "beta-fixture-母签",
            },
            actor,
        )

    def link_chain(mother, rack_no=None):
        rack_no = rack_no or f"RACK-B-{_hex()}"
        ripenings_svc.create_item(
            {
                "ripen_no": mother["ripen_no"],
                "rack_no": rack_no,
                "days": 21.0,
                "status": "已完成",
                "note": "beta-link-ripen",
            },
            "洛林",
        )
        racks_svc.create_item(
            {
                "rack_no": rack_no,
                "brine_no": f"BRIN-B-{_hex()}",
                "shelf": "B2",
                "status": "已上架",
                "note": "beta-link-rack",
            },
            "洛林",
        )
        return rack_no

    def plant_child_only(mother, codes):
        """半修写口夹具：只写子签集合（正式），完全不写拆痕/意图。"""
        ts = db.now_iso()
        with db.connect() as conn:
            for seq, code in enumerate(codes, start=1):
                conn.execute(
                    """INSERT INTO crate_sub_seal(
                        sub_crate_no, split_no, split_id, intent_no,
                        mother_crate_id, mother_crate_no, box_code, seq,
                        status, formal, source_path, actor, created_at, updated_at)
                       VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (
                        code, None, None, None,
                        mother["id"], mother["crate_no"], mother.get("box_code") or "",
                        seq, "正式", 1, "half-fix-crates-only", "半修写口", ts, ts,
                    ),
                )
            conn.commit()
        return codes

    def count(sql, args=()):
        with db.connect() as conn:
            return conn.execute(sql, args).fetchone()[0]

    def ledger_events(ref_no=None, event=None):
        sql = "SELECT * FROM split_ledger WHERE 1=1"
        args = []
        if ref_no:
            sql += " AND ref_no=?"
            args.append(ref_no)
        if event:
            sql += " AND event=?"
            args.append(event)
        sql += " ORDER BY id"
        with db.connect() as conn:
            return [dict(r) for r in conn.execute(sql, args).fetchall()]

    return SimpleNamespace(
        tmp=tmp_path,
        db=db,
        split=split_core,
        crates=crates_svc,
        racks=racks_svc,
        gate=cave_gate,
        ripenings=ripenings_svc,
        make_mother=make_mother,
        link_chain=link_chain,
        plant_child_only=plant_child_only,
        count=count,
        ledger_events=ledger_events,
    )


# ---------------------------------------------------------------------------
# 1) 乙路径意向：快照表 + 旁路账册落账，正式零改
# ---------------------------------------------------------------------------
def test_beta_intent_sinks_snapshot_and_side_ledger_without_formal_change(lab):
    mother = lab.make_mother()
    codes = [f"{mother['crate_no']}-B1", f"{mother['crate_no']}-B2"]

    intent = lab.split.create_intent(mother["id"], "洛林", child_codes=codes)

    assert intent["status"] == "意向"
    assert intent["path"] == "beta"
    snapshot = json.loads(intent["child_snapshot"])
    assert [c["sub_crate_no"] for c in snapshot] == codes
    assert intent["intent_no"].startswith("INT-")
    assert intent["split_no"].startswith("SPLIT-")

    # 快照表一行
    assert lab.count("SELECT COUNT(*) FROM crate_split_intent WHERE intent_no=?", (intent["intent_no"],)) == 1
    # 拆痕表仍空（意向不是拆痕）
    assert lab.count("SELECT COUNT(*) FROM crate_split_mark") == 0
    # 子签集合只有意向态、formal=0、不挂拆痕
    children = lab.split.list_overview()["children"]
    mine = [c for c in children if c["mother_crate_id"] == mother["id"]]
    assert len(mine) == 2
    assert all(c["status"] == "意向" and int(c["formal"]) == 0 and c["split_id"] is None for c in mine)
    assert {c["sub_crate_no"] for c in mine} == set(codes)
    # 正式条零增
    assert lab.count("SELECT COUNT(*) FROM crate_sub_seal WHERE formal=1") == 0
    # 母签仍为正式在签，未归档
    assert lab.crates.get_item(mother["id"])["status"] == "已签发"

    # 旁路账册沉账：至少一条 BETA_INTENT_SINK，载荷含意向号与两张子签
    events = lab.ledger_events(ref_no=intent["intent_no"], event="BETA_INTENT_SINK")
    assert len(events) == 1
    payload = json.loads(events[0]["payload"])
    assert payload["child_count"] == 2
    assert set(payload["child_codes"]) == set(codes)
    assert events[0]["actor"] == "洛林"

    # 拆签详情：半拆不得报齐套，且给出在途码
    detail = lab.split.get_detail(intent["intent_no"])
    assert detail["complete"] is False
    assert detail["intent"] is not None
    assert PENDING_CODE in detail["codes"]


# ---------------------------------------------------------------------------
# 2) 失败测乙：racks 不得把无痕/意向子签刷成可出厂绿
# ---------------------------------------------------------------------------
def test_beta_racks_must_not_green_markless_children(lab):
    mother = lab.make_mother()
    rack_no = lab.link_chain(mother)
    lab.split.create_intent(mother["id"], "洛林")  # 自动生成两张意向子签

    view = lab.racks.release_view()
    row = next(r for r in view if r["rack_no"] == rack_no)

    # 窖位页仍挂母签
    assert mother["crate_no"] in " ".join(row.get("mother_tags", []))
    # 但绝不能亮可出厂绿
    assert row["factory_green"] is False
    assert row["badge_tone"] in {"warn", "err"}
    assert row["split_state"] in {"意向待升正", "半拆缺痕", "缺痕"}
    assert any(code in row["codes"] for code in (PENDING_CODE, MISSING_CODE, CHILD_WITHOUT_MARK))
    assert "齐套" not in row["badge_text"]
    assert "可出厂" not in row["badge_text"]

    # cave_gate 出厂门同样不绿
    factory = lab.gate.factory_release()
    assert factory["green"] is False
    assert PENDING_CODE in factory["codes"]

    # 徽标文案不得把在途半拆刷成“齐套/可出厂”
    assert "齐套" not in row["badge_text"]
    assert "可出厂" not in row["badge_text"]

    # 复核附页口径：半拆行不得显示齐套
    rep = lab.split.reconcile()
    assert rep["half_open"] >= 1
    mrow = next(r for r in rep["rows"] if r["mother_crate_id"] == mother["id"])
    assert mrow["complete"] is False
    assert mrow["state"] != "齐套"

    # 联读快照里 crates 就绪灯不得亮“可继续/齐套”
    snap = lab.gate.snapshot()
    crate_check = next(c for c in snap["readiness"]["checks"] if c["title"] == "crates")
    assert crate_check["ok"] is False


# ---------------------------------------------------------------------------
# 3) 升正：同事务落痕 + 子签转正式；出厂改读子签集合；母签只读归档
# ---------------------------------------------------------------------------
def test_beta_promote_makes_children_formal_and_archives_mother(lab):
    mother = lab.make_mother()
    rack_no = lab.link_chain(mother)
    intent = lab.split.create_intent(mother["id"], "洛林", child_codes=[
        f"{mother['crate_no']}-P1", f"{mother['crate_no']}-P2",
    ])

    out = lab.split.promote_intent(intent["intent_no"], "洛林")

    assert out["complete"] is True
    mark = out["mark"]
    assert mark["path"] == "beta"
    assert mark["mark_code"] == OK_CODE
    assert mark["status"] == "已拆"
    assert mark["intent_no"] == intent["intent_no"]

    children = out["children"]
    assert len(children) == 2
    assert all(c["status"] == "正式" and int(c["formal"]) == 1 for c in children)
    assert all(c["split_id"] == mark["id"] for c in children)
    assert {c["sub_crate_no"] for c in children} == {
        f"{mother['crate_no']}-P1", f"{mother['crate_no']}-P2",
    }

    # 意向升正、账册留痕
    assert lab.split.get_detail(intent["intent_no"])["intent"]["status"] == "已升正"
    promote_events = lab.ledger_events(ref_no=intent["intent_no"], event="BETA_PROMOTE")
    assert len(promote_events) == 1

    # 母签降只读归档，改态被拒
    assert lab.crates.get_item(mother["id"])["status"] == "已拆归档"
    with pytest.raises(ValueError):
        lab.crates.update_status(mother["id"], "已签发", "dispatcher")

    # 出厂改读子签集合
    factory = lab.gate.factory_release()
    assert factory["green"] is True
    assert set(factory["release_units"]) == {
        f"{mother['crate_no']}-P1", f"{mother['crate_no']}-P2",
    }
    assert any(a.get("crate_no") == mother["crate_no"] and a.get("status") == "已拆归档"
               for a in factory["mother_archive"])

    # racks 出厂灯转绿（母子对照齐套）
    row = next(r for r in lab.racks.release_view() if r["rack_no"] == rack_no)
    assert row["factory_green"] is True
    assert row["badge_tone"] == "ok"
    assert row["split_state"] == "齐套"

    rep = lab.split.reconcile()
    assert rep["green"] is True
    assert rep["counts"]["orphan_children"] == 0
    assert rep["counts"]["marks_missing_children"] == 0


# ---------------------------------------------------------------------------
# 4) 定档后禁止「子签有、拆痕无」：半修只写 crates_svc 子签 -> 三红
# ---------------------------------------------------------------------------
def test_beta_finalized_child_only_half_fix_stays_red_everywhere(lab):
    mother = lab.make_mother()
    rack_no = lab.link_chain(mother)
    codes = lab.plant_child_only(mother, [f"{mother['crate_no']}-H1", f"{mother['crate_no']}-H2"])

    # crates_svc 子签汇总不得把无痕子签算成正式齐套
    cs = lab.crates.split_summary()
    assert cs["green"] is False
    assert cs["formal_child_ok"] == 0
    assert cs["orphan_formal_children"] == 2

    # 跨表对账硬红
    rep = lab.split.reconcile()
    assert rep["green"] is False
    assert CHILD_WITHOUT_MARK in {v["code"] for v in rep["violations"]}
    assert lab.count(
        "SELECT COUNT(*) FROM crate_split_mark WHERE mother_crate_id=?", (mother["id"],),
    ) == 0  # 拆痕表确实空

    # cave_gate 出厂门 + 联读灯红
    factory = lab.gate.factory_release()
    assert factory["green"] is False
    assert CHILD_WITHOUT_MARK in factory["codes"]
    crate_check = next(c for c in lab.gate.snapshot()["readiness"]["checks"] if c["title"] == "crates")
    assert crate_check["ok"] is False

    # racks 不得刷绿
    row = next(r for r in lab.racks.release_view() if r["rack_no"] == rack_no)
    assert row["factory_green"] is False
    assert row["badge_tone"] == "err"

    # 完整修复：在同一事务内补落母签拆痕并把既有子签挂到拆痕上（账实核销），
    # 三读面才允许一起转绿——证明救齐靠的是“拆痕+子签同事务”，不是单点刷数。
    repaired = lab.split.repair_orphan_children_with_mark(
        mother["id"], "洛林", child_codes=codes,
    )
    assert repaired["complete"] is True
    assert repaired["mark"]["mark_code"] == OK_CODE
    assert lab.split.reconcile()["green"] is True
    assert lab.crates.split_summary()["green"] is True
    assert lab.gate.factory_release()["green"] is True
    row = next(r for r in lab.racks.release_view() if r["rack_no"] == rack_no)
    assert row["factory_green"] is True
    assert row["badge_tone"] == "ok"


# ---------------------------------------------------------------------------
# 5) 盐渍槽页面无拆分徽；木箱签发页有拆签入口与复核附页
# ---------------------------------------------------------------------------
def test_beta_brine_page_has_no_split_badge_but_crates_page_does():
    brines_html = (FRONTEND / "brines.html").read_text(encoding="utf-8")
    brines_js = (FRONTEND / "js" / "pages" / "brines.js").read_text(encoding="utf-8")
    crates_html = (FRONTEND / "crates.html").read_text(encoding="utf-8")
    crates_js = (FRONTEND / "js" / "pages" / "crates.js").read_text(encoding="utf-8")
    appendix_html = (FRONTEND / "split_appendix.html").read_text(encoding="utf-8")
    appendix_js = (FRONTEND / "js" / "pages" / "split_appendix.js").read_text(encoding="utf-8")

    # 盐渍页与其脚本不得出现任何拆签接线/拆分徽标记
    for token in ("/api/crates/split", "split-form", "split-badge", "rack-split-view", "拆分徽"):
        assert token not in brines_html, f"brines.html 不应出现 {token}"
        assert token not in brines_js, f"brines.js 不应出现 {token}"

    # 木箱签发页必须具备拆签写口、缺痕详情、进度条与附页入口
    for token in ("split-form", "/api/crates/split", "split-progress", "split_appendix.html"):
        assert token in crates_html or token in crates_js, token
    assert "/api/crates/split" in crates_js
    assert "SPLIT_MARK_MISSING" in crates_js or "缺痕" in crates_js

    # 复核附页真实存在且走跨表对账端点，不得把半拆刷成齐套
    assert "reconcile" in appendix_js
    assert "齐套" in appendix_html or "齐套" in appendix_js


# ---------------------------------------------------------------------------
# 6) HTTP 乙路径端到端：意向 -> 升正
# ---------------------------------------------------------------------------
def test_beta_http_intent_and_promote_flow(lab):
    from http_core import handle
    from auth import login

    token = login("lorraine", "cheesecave")
    mother = lab.make_mother()
    headers = {"X-Cheesecave-Token": token}

    st, body, *_ = handle(
        "POST", "/api/crates/split/intent",
        {"crate_no": mother["crate_no"], "child_codes": [f"{mother['crate_no']}-H1", f"{mother['crate_no']}-H2"]},
        {}, headers,
    )
    assert st == 200, body
    intent = json.loads(body)["intent"]
    assert intent["status"] == "意向"

    st, body, *_ = handle(
        "POST", "/api/crates/split/promote", {"intent_no": intent["intent_no"]}, {}, headers,
    )
    assert st == 200, body
    out = json.loads(body)["split"]
    assert out["complete"] is True
    assert out["mark"]["path"] == "beta"

    st, body, *_ = handle("GET", "/api/gate/factory", None, {}, headers)
    assert st == 200
    assert json.loads(body)["factory"]["green"] is True
