# -*- coding: utf-8 -*-
"""cheesecave-05 · 甲路径（alpha）拆签验收。

故事：洛林在木箱签发页把一张 crate_seal 母签拆成两张子签。
旧写口先落子签、母签拆分痕却漏写 -> “子签在而母拆痕空”，出厂溯源断。

甲路径铁律：
1. 拆签必须在同一事务内写「子签集合 + 母签拆痕」；
2. 拆痕未落（含写痕故障注入）则整笔回滚，子签正式条零增；
3. 拆签详情必须留下缺痕码 SPLIT_MARK_MISSING 与中文拒因；
4. 复现出来的“无痕子签”必须被 crates_svc / racks_svc / cave_gate 三读面判红，
   不允许任何单点把半拆刷成齐套假绿。

本文件先于实现运行时应整体挂红（services.split_core 尚不存在）——见红后才准改写口。
"""
from __future__ import annotations

import json
import sys
import threading
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest

REPO = Path(__file__).resolve().parents[1]
BACKEND = REPO / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

MISSING_CODE = "SPLIT_MARK_MISSING"
OK_CODE = "SPLIT_MARK_OK"


def _hex() -> str:
    return uuid.uuid4().hex[:8]


@pytest.fixture()
def lab(tmp_path, monkeypatch):
    # 每个测试一个独立 sqlite 数据目录；db 模块在首次导入时按环境定路径，
    # 这里同时改写模块全局，确保所有 connect() 都落到 tmp_path。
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
                "crate_no": crate_no or f"CRAT-A-{_hex()}",
                "ripen_no": ripen_no or f"RIPE-A-{_hex()}",
                "box_code": f"BOX-A-{_hex()}",
                "status": status,
                "note": "alpha-fixture-母签",
            },
            actor,
        )

    def link_chain(mother):
        """补一条 成熟终点 -> 窖位 链，让 racks 出厂灯能沿 ripen_no/rack_no 联到母签。"""
        rack_no = f"RACK-LK-{_hex()}"
        ripenings_svc.create_item(
            {
                "ripen_no": mother["ripen_no"],
                "rack_no": rack_no,
                "days": 18.0,
                "status": "已完成",
                "note": "alpha-link-ripen",
            },
            "洛林",
        )
        racks_svc.create_item(
            {
                "rack_no": rack_no,
                "brine_no": f"BRIN-LK-{_hex()}",
                "shelf": "A1",
                "status": "已上架",
                "note": "alpha-link-rack",
            },
            "洛林",
        )
        return rack_no

    def plant_legacy_half_split(mother, codes=None, actor="旧写口(漏拆痕)"):
        """夹具：原样复现线上事故——子签已正式落库，母签拆痕一条都没有。

        这是“拆签漏拆痕”的红灯夹具；任何正确实现的读面都必须把它判为缺痕。
        """
        codes = codes or [f"{mother['crate_no']}-S1-OLD", f"{mother['crate_no']}-S2-OLD"]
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
                        seq, "正式", 1, "legacy-buggy-write", actor, ts, ts,
                    ),
                )
            conn.commit()
        return codes

    def count(sql, args=()):
        with db.connect() as conn:
            return conn.execute(sql, args).fetchone()[0]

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
        plant_legacy_half_split=plant_legacy_half_split,
        count=count,
    )


# ---------------------------------------------------------------------------
# 1) 甲路径正常拆签：同事务落拆痕 + 两张正式子签 + 母签归档只读
# ---------------------------------------------------------------------------
def test_alpha_happy_split_atomic_mark_and_two_formal_children(lab):
    mother = lab.make_mother()
    rack_no = lab.link_chain(mother)

    detail = lab.split.split_crate(mother["id"], "洛林")

    assert detail["complete"] is True
    mark = detail["mark"]
    assert mark is not None
    assert mark["status"] == "已拆"
    assert mark["mark_code"] == OK_CODE
    assert mark["path"] == "alpha"
    assert mark["mother_crate_id"] == mother["id"]
    assert mark["mother_crate_no"] == mother["crate_no"]
    assert mark["child_count"] == 2

    children = detail["children"]
    assert len(children) == 2
    assert {c["seq"] for c in children} == {1, 2}
    for c in children:
        assert c["status"] == "正式"
        assert int(c["formal"]) == 1
        assert c["split_id"] == mark["id"]
        assert c["split_no"] == mark["split_no"]
        assert c["mother_crate_no"] == mother["crate_no"]

    # 拆痕表恰好一行、子签集合恰好两条正式
    assert lab.count(
        "SELECT COUNT(*) FROM crate_split_mark WHERE mother_crate_id=? AND status='已拆'",
        (mother["id"],),
    ) == 1
    assert lab.count(
        "SELECT COUNT(*) FROM crate_sub_seal WHERE mother_crate_id=? AND formal=1",
        (mother["id"],),
    ) == 2

    # 母签降只读归档：通用状态写口必须拒改
    archived = lab.crates.get_item(mother["id"])
    assert archived["status"] == "已拆归档"
    with pytest.raises(ValueError):
        lab.crates.update_status(mother["id"], "正式", "dispatcher")

    # 跨表对账齐套，三读面全绿
    rep = lab.split.reconcile()
    assert rep["green"] is True
    assert rep["counts"]["orphan_children"] == 0
    assert rep["counts"]["empty_marks"] == 0
    assert rep["counts"]["double_marks"] == 0
    assert rep["counts"]["marks_missing_children"] == 0
    assert lab.crates.split_summary()["green"] is True
    assert lab.gate.factory_release()["green"] is True

    view = next(r for r in lab.racks.release_view() if r["rack_no"] == rack_no)
    assert view["factory_green"] is True
    assert view["badge_tone"] == "ok"


# ---------------------------------------------------------------------------
# 2) 失败测甲（红灯夹具）：子签在而母拆痕空 —— 三读面必须全部挂红
# ---------------------------------------------------------------------------
def test_alpha_legacy_missing_mark_fixture_is_red_on_all_three_surfaces(lab):
    mother = lab.make_mother()
    rack_no = lab.link_chain(mother)
    codes = lab.plant_legacy_half_split(mother)

    # 核心跨表对账：检出“子签有、拆痕无”
    rep = lab.split.reconcile()
    assert rep["green"] is False
    vcodes = {v["code"] for v in rep["violations"]}
    assert "SPLIT_CHILD_WITHOUT_MARK" in vcodes
    assert rep["counts"]["orphan_children"] == 2
    row = next(r for r in rep["rows"] if r["mother_crate_id"] == mother["id"])
    assert row["state"] == "缺痕"
    assert row["complete"] is False

    # crates_svc 侧：只算子签集合中“挂得上拆痕”的正式条，孤儿不计正式
    cs = lab.crates.split_summary()
    assert cs["green"] is False
    assert cs["formal_child_ok"] == 0
    assert cs["orphan_formal_children"] == 2

    # cave_gate 出厂门 / 联读快照：不得假绿
    factory = lab.gate.factory_release()
    assert factory["green"] is False
    assert "SPLIT_CHILD_WITHOUT_MARK" in factory["codes"]
    snap = lab.gate.snapshot()
    assert snap["split"]["green"] is False
    crate_check = next(c for c in snap["readiness"]["checks"] if c["title"] == "crates")
    assert crate_check["ok"] is False

    # racks_svc 侧：无痕子签不得被刷成“可出厂绿”，窖位仍挂母签
    view = next(r for r in lab.racks.release_view() if r["rack_no"] == rack_no)
    assert view["factory_green"] is False
    assert view["badge_tone"] == "err"
    assert any(c in view["codes"] for c in (MISSING_CODE, "SPLIT_CHILD_WITHOUT_MARK"))
    assert mother["crate_no"] in " ".join(view.get("mother_tags", []))

    # 出厂改读：存在缺痕时，放行单元仍不得包含那两张无痕子签
    assert all(code not in factory.get("release_units", []) for code in codes)


# ---------------------------------------------------------------------------
# 3) 甲路径写口故障注入：拆痕写失败 -> 整笔回滚，缺痕码留在拆签详情
# ---------------------------------------------------------------------------
def test_alpha_mark_write_failure_rolls_back_and_leaves_missing_code(lab, monkeypatch):
    mother = lab.make_mother(status="已签发")

    formal_before = lab.count(
        "SELECT COUNT(*) FROM crate_sub_seal WHERE mother_crate_id=? AND formal=1",
        (mother["id"],),
    )
    assert formal_before == 0

    def _boom(conn, mark_row):  # noqa: ANN001 - 模拟拆痕写口漏写/故障
        raise lab.split.SplitMarkMissing("拆痕未落：夹具注入拆痕写失败（子签不得正式）")

    monkeypatch.setattr(lab.split, "_insert_mark", _boom)

    with pytest.raises(lab.split.SplitError) as exc:
        lab.split.split_crate(mother["id"], "洛林")
    assert exc.value.code == MISSING_CODE
    assert exc.value.http_status == 409

    # 整笔回滚：子签零增、拆痕表无该母签任何行、母签状态原样（窖位仍挂母签）
    assert lab.count(
        "SELECT COUNT(*) FROM crate_sub_seal WHERE mother_crate_id=?",
        (mother["id"],),
    ) == 0
    assert lab.count(
        "SELECT COUNT(*) FROM crate_split_mark WHERE mother_crate_id=?",
        (mother["id"],),
    ) == 0
    assert lab.crates.get_item(mother["id"])["status"] == "已签发"

    # 拆签详情留下缺痕码与中文拒因（尝试记录在回滚事务之外落库）
    overview = lab.split.list_overview()
    attempts = [a for a in overview["attempts"] if a["mother_crate_id"] == mother["id"]]
    assert len(attempts) == 1
    assert attempts[0]["status"] == "缺痕拒"
    assert attempts[0]["reject_code"] == MISSING_CODE

    detail = lab.split.get_detail(attempts[0]["attempt_no"])
    assert detail["reject_code"] == MISSING_CODE
    assert "缺痕" in detail["reject_reason_zh"]
    assert detail["complete"] is False

    # 正式子签条不涨
    formal_after = lab.count(
        "SELECT COUNT(*) FROM crate_sub_seal WHERE mother_crate_id=? AND formal=1",
        (mother["id"],),
    )
    assert formal_after == 0

    # 对账面本身干净（没有留下半拆实体），但失败详情可查
    rep = lab.split.reconcile()
    assert rep["counts"]["orphan_children"] == 0


# ---------------------------------------------------------------------------
# 4) HTTP 端口：洛林(dispatcher 角色) 可拆；observer 只读 403；详情/对账可达
# ---------------------------------------------------------------------------
def test_alpha_http_split_detail_reconcile_and_write_permission(lab):
    from http_core import handle
    from auth import login

    token = login("lorraine", "cheesecave")
    mother = lab.make_mother()

    st, body, _ct, _sc, _dc, _redir = handle(
        "POST", "/api/crates/split", {"crate_id": mother["id"]},
        {}, {"X-Cheesecave-Token": token},
    )
    assert st == 200, body
    data = json.loads(body)
    assert data["ok"] is True
    assert data["split"]["complete"] is True
    split_no = data["split"]["split_no"]

    # 按母签号查拆签详情
    st, body, *_ = handle(
        "GET", f"/api/crates/split/detail?ref={mother['crate_no']}",
        None, {}, {"X-Cheesecave-Token": token},
    )
    assert st == 200, body
    detail = json.loads(body)["detail"]
    assert detail["split_no"] == split_no
    assert detail["mark"]["mark_code"] == OK_CODE

    # 跨表对账端点
    st, body, *_ = handle(
        "GET", "/api/crates/split/reconcile", None, {},
        {"X-Cheesecave-Token": token},
    )
    assert st == 200, body
    assert json.loads(body)["reconcile"]["green"] is True

    # 只读账号禁止拆签
    obs = login("observer", "cheesecave")
    mother2 = lab.make_mother()
    st, body, *_ = handle(
        "POST", "/api/crates/split", {"crate_no": mother2["crate_no"]},
        {}, {"X-Cheesecave-Token": obs},
    )
    assert st == 403, body

    # 未登录 401
    st, _body, *_ = handle(
        "POST", "/api/crates/split", {"crate_id": mother2["id"]}, {}, {},
    )
    assert st == 401


# ---------------------------------------------------------------------------
# 5) 并发保险的服务层双线程在 alpha 文件里只做轻量 sanity；
#    严格争用断言在 test_cave_split_race.py
# ---------------------------------------------------------------------------
def test_alpha_concurrent_calls_never_leave_two_marks(lab):
    mother = lab.make_mother()
    barrier = threading.Barrier(2)
    outcomes = []

    def worker(idx):
        barrier.wait()
        try:
            d = lab.split.split_crate(mother["id"], f"洛林席次{idx}")
            outcomes.append(("ok", d["split_no"]))
        except Exception as e:  # noqa: BLE001
            outcomes.append(("err", getattr(e, "code", type(e).__name__)))

    t1 = threading.Thread(target=worker, args=(1,))
    t2 = threading.Thread(target=worker, args=(2,))
    t1.start(); t2.start(); t1.join(); t2.join()

    wins = [o for o in outcomes if o[0] == "ok"]
    assert len(wins) == 1, outcomes
    assert lab.count(
        "SELECT COUNT(*) FROM crate_split_mark WHERE mother_crate_id=? AND status='已拆'",
        (mother["id"],),
    ) == 1
