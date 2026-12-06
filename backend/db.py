# -*- coding: utf-8 -*-
from __future__ import annotations
import os
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

DATA = Path(os.environ.get("CHEESECAVE_DATA") or "/data")
DB_PATH = DATA / "cheesecave.sqlite3"

SCHEMA = """
CREATE TABLE IF NOT EXISTS milk_tank(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  tank_no TEXT NOT NULL,
  farm TEXT NOT NULL,
  liters REAL NOT NULL,
  status TEXT NOT NULL,
  note TEXT,
  actor TEXT,
  created_at TEXT,
  updated_at TEXT
);
CREATE TABLE IF NOT EXISTS curd_cut(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  curd_no TEXT NOT NULL,
  tank_no TEXT NOT NULL,
  cut_min REAL NOT NULL,
  status TEXT NOT NULL,
  note TEXT,
  actor TEXT,
  created_at TEXT,
  updated_at TEXT
);
CREATE TABLE IF NOT EXISTS press_form(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  press_no TEXT NOT NULL,
  curd_no TEXT NOT NULL,
  press_bar REAL NOT NULL,
  status TEXT NOT NULL,
  note TEXT,
  actor TEXT,
  created_at TEXT,
  updated_at TEXT
);
CREATE TABLE IF NOT EXISTS brine_bath(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  brine_no TEXT NOT NULL,
  press_no TEXT NOT NULL,
  salt_pct REAL NOT NULL,
  status TEXT NOT NULL,
  note TEXT,
  actor TEXT,
  created_at TEXT,
  updated_at TEXT
);
CREATE TABLE IF NOT EXISTS cave_rack(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  rack_no TEXT NOT NULL,
  brine_no TEXT NOT NULL,
  shelf TEXT NOT NULL,
  status TEXT NOT NULL,
  note TEXT,
  actor TEXT,
  created_at TEXT,
  updated_at TEXT
);
CREATE TABLE IF NOT EXISTS flip_patrol(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  flip_no TEXT NOT NULL,
  rack_no TEXT NOT NULL,
  flip_n REAL NOT NULL,
  status TEXT NOT NULL,
  note TEXT,
  actor TEXT,
  created_at TEXT,
  updated_at TEXT
);
CREATE TABLE IF NOT EXISTS ripen_judge(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ripen_no TEXT NOT NULL,
  rack_no TEXT NOT NULL,
  days REAL NOT NULL,
  status TEXT NOT NULL,
  note TEXT,
  actor TEXT,
  created_at TEXT,
  updated_at TEXT
);
CREATE TABLE IF NOT EXISTS crate_seal(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  crate_no TEXT NOT NULL,
  ripen_no TEXT NOT NULL,
  box_code TEXT NOT NULL,
  status TEXT NOT NULL,
  note TEXT,
  actor TEXT,
  created_at TEXT,
  updated_at TEXT
);
CREATE TABLE IF NOT EXISTS users(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  username TEXT UNIQUE NOT NULL,
  password TEXT NOT NULL,
  role TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS audit_log(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  table_name TEXT, row_id INTEGER, action TEXT, detail TEXT, actor TEXT, created_at TEXT
);
-- ===== cheesecave-05 拆签域：母签拆痕 / 子签集合 / 乙路径快照 / 拆签详情 / 旁路账册 =====
-- 母签拆分痕（权威拆痕表）：一张母签至多一条 status='已拆' 的痕（部分唯一索引兜底争用）。
CREATE TABLE IF NOT EXISTS crate_split_mark(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  split_no TEXT NOT NULL UNIQUE,
  path TEXT NOT NULL,
  mother_crate_id INTEGER,
  mother_crate_no TEXT NOT NULL,
  mark_code TEXT NOT NULL,
  status TEXT NOT NULL,
  child_count INTEGER NOT NULL DEFAULT 2,
  intent_no TEXT,
  reject_code TEXT,
  detail TEXT,
  actor TEXT,
  created_at TEXT,
  updated_at TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_crate_split_mark_mother_done
  ON crate_split_mark(mother_crate_id) WHERE status='已拆';
CREATE INDEX IF NOT EXISTS ix_crate_split_mark_mother_no
  ON crate_split_mark(mother_crate_no);
-- 子签集合：正式子签 formal=1 且必须挂得到已拆拆痕；乙路径意向子签 formal=0、挂 intent_no。
CREATE TABLE IF NOT EXISTS crate_sub_seal(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  sub_crate_no TEXT NOT NULL UNIQUE,
  split_no TEXT,
  split_id INTEGER,
  intent_no TEXT,
  mother_crate_id INTEGER,
  mother_crate_no TEXT NOT NULL,
  box_code TEXT,
  seq INTEGER NOT NULL DEFAULT 1,
  status TEXT NOT NULL,
  formal INTEGER NOT NULL DEFAULT 0,
  source_path TEXT,
  actor TEXT,
  created_at TEXT,
  updated_at TEXT
);
CREATE INDEX IF NOT EXISTS ix_crate_sub_seal_split ON crate_sub_seal(split_id);
CREATE INDEX IF NOT EXISTS ix_crate_sub_seal_mother ON crate_sub_seal(mother_crate_id);
CREATE INDEX IF NOT EXISTS ix_crate_sub_seal_intent ON crate_sub_seal(intent_no);
-- 乙路径拆签意图快照表（正式零改期间的在途凭证）。
CREATE TABLE IF NOT EXISTS crate_split_intent(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  intent_no TEXT NOT NULL UNIQUE,
  split_no TEXT NOT NULL,
  mother_crate_id INTEGER,
  mother_crate_no TEXT NOT NULL,
  child_snapshot TEXT NOT NULL,
  status TEXT NOT NULL,
  reject_reason TEXT,
  actor TEXT,
  created_at TEXT,
  updated_at TEXT
);
-- 拆签尝试/详情表：失败回滚后仍在此留下缺痕码（拆签详情点得开拒因）。
CREATE TABLE IF NOT EXISTS crate_split_attempt(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  attempt_no TEXT NOT NULL UNIQUE,
  mother_crate_id INTEGER,
  mother_crate_no TEXT,
  path TEXT,
  requested_children TEXT,
  status TEXT NOT NULL,
  reject_code TEXT,
  detail TEXT,
  actor TEXT,
  created_at TEXT
);
-- 旁路账册（append-only）：乙路径意图沉账、升正、以及甲路径关键事件。
CREATE TABLE IF NOT EXISTS split_ledger(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  entry_no TEXT NOT NULL UNIQUE,
  event TEXT NOT NULL,
  ref_no TEXT,
  mother_crate_no TEXT,
  path TEXT,
  payload TEXT,
  actor TEXT,
  created_at TEXT
);
"""


def now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def connect() -> sqlite3.Connection:
    DATA.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def ensure_db() -> None:
    with connect() as conn:
        conn.executescript(SCHEMA)
        conn.commit()


def audit(table: str, row_id: int, action: str, detail: str, actor: str) -> None:
    with connect() as conn:
        conn.execute(
            "INSERT INTO audit_log(table_name, row_id, action, detail, actor, created_at) VALUES (?,?,?,?,?,?)",
            (table, row_id, action, detail, actor, now_iso()),
        )
        conn.commit()
