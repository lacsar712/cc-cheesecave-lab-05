# -*- coding: utf-8 -*-
"""cheesecave-05 · 争用（race）拆签验收。

失败测争用：同一母签被两席（洛林的两个签发会话/并发双请求）同时抢拆，
旧写口无事务锁、无唯一拆痕约束 -> 双拆双成功，拆痕表两行、子签四份、溯源重复。

铁律：
1. 同一母签只允许一路拆签成功（SQLite BEGIN IMMEDIATE 串行化 +
   「母签已拆」部分唯一索引 + 事务内复检）；
2. 落败一路必须收到明确冲突码 SPLIT_RACE_CONFLICT / SPLIT_ALREADY_SPLIT，
   并在拆签尝试详情留痕；
3. 无论并发多少路，最终：已拆拆痕恰 1 行、正式子签恰 2 条、母签归档 1 次、对账全绿；
4. HTTP 层并发双请求（洛林 token）同样是一 200 一 409。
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

CONFLICT_CODES = {"SPLIT_RACE_CONFLICT", "SPLIT_ALREADY_SPLIT"}


def _hex() -> str:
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

    def make_mother():
        return crates_svc.create_item(
            {
                "crate_no": f"CRAT-R-{_hex()}",
                "ripen_no": f"RIPE-R-{_hex()}",
                "box_code": f"BOX-R-{_hex()}",
                "status": "已签发",
                "note": "race-fixture-母签",
            },
            "洛林",
        )

    def count(sql, args=()):
        with db.connect() as conn:
            return conn.execute(sql, args).fetchone()[0]

    return SimpleNamespace(db=db, split=split_core, crates=crates_svc,
                           make_mother=make_mother, count=count)


def _run_threads(n, fn):
    barrier = threading.Barrier(n)
    outcomes: list[tuple[int, str, str]] = []
    lock = threading.Lock()

    def worker(idx):
        barrier.wait()
        try:
            payload = fn(idx)
            with lock:
                outcomes.append((idx, "ok", str(payload)))
        except Exception as e:  # noqa: BLE001
            with lock:
                outcomes.append((idx, "err", getattr(e, "code", type(e).__name__)))

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(n)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)
    assert all(not t.is_alive() for t in threads), "并发线程超时未结束"
    return outcomes


# ---------------------------------------------------------------------------
# 1) 失败测争用原型：同母签双线程双拆 -> 只许一路成功
# ---------------------------------------------------------------------------
def test_race_two_seats_same_mother_only_one_split_wins(lab):
    mother = lab.make_mother()

    outcomes = _run_threads(
        2,
        lambda idx: lab.split.split_crate(mother["id"], f"洛林·席次{idx}"),
    )

    oks = [o for o in outcomes if o[1] == "ok"]
    errs = [o for o in outcomes if o[1] == "err"]
    assert len(oks) == 1, f"必须恰有一路成功，实际: {outcomes}"
    assert len(errs) == 1, f"必须恰有一路冲突落败，实际: {outcomes}"
    assert errs[0][2] in CONFLICT_CODES, f"落败方应得冲突码，实际 {errs[0][2]}"

    # 账实：拆痕 1、正式子签 2、母签归档
    assert lab.count(
        "SELECT COUNT(*) FROM crate_split_mark WHERE mother_crate_id=? AND status='已拆'",
        (mother["id"],),
    ) == 1
    assert lab.count(
        "SELECT COUNT(*) FROM crate_sub_seal WHERE mother_crate_id=? AND formal=1",
        (mother["id"],),
    ) == 2
    assert lab.crates.get_item(mother["id"])["status"] == "已拆归档"

    rep = lab.split.reconcile()
    assert rep["green"] is True
    assert rep["counts"]["double_marks"] == 0
    assert rep["counts"]["orphan_children"] == 0

    # 落败冲突在拆签详情留痕（缺痕码家族之外的冲突码可查）
    attempts = lab.split.list_overview()["attempts"]
    conflict_attempts = [a for a in attempts if a.get("reject_code") in CONFLICT_CODES]
    assert len(conflict_attempts) >= 1


# ---------------------------------------------------------------------------
# 2) 四席抢拆：仍然只有一路成功（压测唯一约束/锁）
# ---------------------------------------------------------------------------
def test_race_four_seats_still_single_split(lab):
    mother = lab.make_mother()
    outcomes = _run_threads(
        4,
        lambda idx: lab.split.split_crate(mother["crate_no"], f"洛林·四席{idx}"),
    )
    oks = [o for o in outcomes if o[1] == "ok"]
    errs = [o for o in outcomes if o[1] == "err"]
    assert len(oks) == 1, outcomes
    assert len(errs) == 3
    assert all(e[2] in CONFLICT_CODES for e in errs)
    assert lab.count(
        "SELECT COUNT(*) FROM crate_split_mark WHERE mother_crate_id=?",
        (mother["id"],),
    ) == 1
    assert lab.count("SELECT COUNT(*) FROM crate_sub_seal WHERE formal=1") == 2


# ---------------------------------------------------------------------------
# 3) HTTP 并发双请求（洛林登录态）：一 200 一 409，库内状态唯一
# ---------------------------------------------------------------------------
def test_race_http_dual_request_one_200_one_409(lab):
    from http_core import handle
    from auth import login

    token = login("lorraine", "cheesecave")
    mother = lab.make_mother()
    headers = {"X-Cheesecave-Token": token}
    barrier = threading.Barrier(2)
    responses: list[tuple[int, dict]] = []
    lock = threading.Lock()

    def call(idx):
        barrier.wait()
        st, body, _ct, _sc, _dc, _redir = handle(
            "POST", "/api/crates/split",
            {"crate_no": mother["crate_no"], "request_seat": idx},
            {}, headers,
        )
        with lock:
            responses.append((st, json.loads(body or b"{}")))

    threads = [threading.Thread(target=call, args=(i,)) for i in (1, 2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)
    assert all(not t.is_alive() for t in threads)

    statuses = sorted(st for st, _ in responses)
    assert statuses == [200, 409], responses
    conflict_body = next(b for st, b in responses if st == 409)
    assert conflict_body.get("code") in CONFLICT_CODES, conflict_body
    ok_body = next(b for st, b in responses if st == 200)
    assert ok_body["ok"] is True
    assert ok_body["split"]["complete"] is True

    assert lab.count(
        "SELECT COUNT(*) FROM crate_split_mark WHERE mother_crate_id=? AND status='已拆'",
        (mother["id"],),
    ) == 1
    assert lab.split.reconcile()["green"] is True


# ---------------------------------------------------------------------------
# 4) 两路针对不同母签并发：互不阻塞，各自成功（锁粒度只到母签）
# ---------------------------------------------------------------------------
def test_race_different_mothers_concurrent_both_succeed(lab):
    m1 = lab.make_mother()
    m2 = lab.make_mother()

    def split_one(idx):
        m = m1 if idx == 0 else m2
        return lab.split.split_crate(m["id"], f"洛林·并行{idx}")

    outcomes = _run_threads(2, split_one)
    assert len([o for o in outcomes if o[1] == "ok"]) == 2, outcomes
    assert lab.count("SELECT COUNT(*) FROM crate_split_mark WHERE status='已拆'") == 2
    assert lab.count("SELECT COUNT(*) FROM crate_sub_seal WHERE formal=1") == 4
    assert lab.split.reconcile()["green"] is True
