# -*- coding: utf-8 -*-
from __future__ import annotations
import secrets
from db import connect, ensure_db

_SESSIONS: dict[str, dict] = {}
PASS = 'cheesecave'


def ensure_users() -> None:
    ensure_db()
    with connect() as conn:
        # 洛林（lorraine）是木箱签发页的拆签操作席；与 dispatcher 同为可写角色。
        for username, role in (
            ("dispatcher", "dispatcher"),
            ("observer", "observer"),
            ("lorraine", "dispatcher"),
        ):
            conn.execute(
                "INSERT OR IGNORE INTO users(username, password, role) VALUES (?,?,?)",
                (username, PASS, role),
            )
        conn.commit()


def login(username: str, password: str) -> str | None:
    with connect() as conn:
        row = conn.execute(
            "SELECT username, role, password FROM users WHERE username=?",
            (username,),
        ).fetchone()
    if not row or row["password"] != password:
        return None
    token = secrets.token_hex(16)
    _SESSIONS[token] = {"username": row["username"], "role": row["role"]}
    return token


def user_of(token: str | None) -> dict | None:
    if not token:
        return None
    return _SESSIONS.get(token)
