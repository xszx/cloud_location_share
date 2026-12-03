# -*- coding: utf-8 -*-
"""Persistent site users, linked provider accounts, proxy pool and share links."""
from __future__ import annotations

import json
import os
import sqlite3
import time
import uuid
from typing import Any, Dict, List, Optional

from werkzeug.security import check_password_hash, generate_password_hash

HERE = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(HERE, "data")
DB_PATH = os.path.join(DATA_DIR, "tenants.sqlite3")
ACCOUNT_DIR = os.path.join(DATA_DIR, "accounts")
os.makedirs(ACCOUNT_DIR, exist_ok=True)


def _db():
    conn = sqlite3.connect(DB_PATH, timeout=20)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def initialize():
    os.makedirs(DATA_DIR, exist_ok=True)
    with _db() as db:
        db.executescript("""
        CREATE TABLE IF NOT EXISTS users (
          id TEXT PRIMARY KEY, username TEXT NOT NULL UNIQUE,
          password_hash TEXT NOT NULL, role TEXT NOT NULL DEFAULT 'user',
          enabled INTEGER NOT NULL DEFAULT 1, created_at REAL NOT NULL
        );
        CREATE TABLE IF NOT EXISTS provider_accounts (
          id TEXT PRIMARY KEY, user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
          provider TEXT NOT NULL, display_name TEXT NOT NULL, login_hint TEXT NOT NULL DEFAULT '',
          cookie_text TEXT NOT NULL DEFAULT '', created_at REAL NOT NULL,
          session_saved_at REAL NOT NULL DEFAULT 0, auth_cookies_json TEXT NOT NULL DEFAULT ''
        );
        CREATE TABLE IF NOT EXISTS xiaomi_profile_bindings (
          account_id TEXT PRIMARY KEY REFERENCES provider_accounts(id) ON DELETE CASCADE,
          profile_key TEXT NOT NULL UNIQUE
        );
        CREATE TABLE IF NOT EXISTS xiaomi_auth_sessions (
          account_id TEXT PRIMARY KEY REFERENCES provider_accounts(id) ON DELETE CASCADE,
          cookies_json TEXT NOT NULL, updated_at REAL NOT NULL
        );
        CREATE TABLE IF NOT EXISTS home_cache (
          user_id TEXT NOT NULL, account_id TEXT NOT NULL REFERENCES provider_accounts(id) ON DELETE CASCADE,
          provider TEXT NOT NULL, kind TEXT NOT NULL, data_json TEXT NOT NULL DEFAULT '{}',
          fetched_at REAL NOT NULL DEFAULT 0, requested_at REAL NOT NULL DEFAULT 0,
          PRIMARY KEY(user_id, account_id, provider, kind)
        );
        CREATE TABLE IF NOT EXISTS home_jobs (
          user_id TEXT NOT NULL, account_id TEXT NOT NULL REFERENCES provider_accounts(id) ON DELETE CASCADE,
          provider TEXT NOT NULL, kind TEXT NOT NULL, target_id TEXT NOT NULL DEFAULT '',
          job_id TEXT NOT NULL, state TEXT NOT NULL, started_at REAL NOT NULL, finished_at REAL,
          error TEXT NOT NULL DEFAULT '', passive INTEGER NOT NULL DEFAULT 0,
          PRIMARY KEY(user_id, account_id, provider, kind, target_id)
        );
        CREATE TABLE IF NOT EXISTS home_remarks (
          user_id TEXT NOT NULL, account_id TEXT NOT NULL REFERENCES provider_accounts(id) ON DELETE CASCADE,
          provider TEXT NOT NULL, kind TEXT NOT NULL, target_id TEXT NOT NULL,
          remark TEXT NOT NULL, updated_at REAL NOT NULL,
          PRIMARY KEY(user_id, account_id, provider, kind, target_id)
        );
        CREATE TABLE IF NOT EXISTS proxy_pool (
          id TEXT PRIMARY KEY, name TEXT NOT NULL, url TEXT NOT NULL UNIQUE,
          enabled INTEGER NOT NULL DEFAULT 1, request_count INTEGER NOT NULL DEFAULT 0,
          last_used REAL NOT NULL DEFAULT 0, created_at REAL NOT NULL
        );
        CREATE TABLE IF NOT EXISTS share_links (
          id TEXT PRIMARY KEY, user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
          label TEXT NOT NULL, items_json TEXT NOT NULL, created_at REAL NOT NULL
        );
        CREATE TABLE IF NOT EXISTS share_groups (
          id TEXT PRIMARY KEY, user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
          name TEXT NOT NULL, items_json TEXT NOT NULL DEFAULT '[]', created_at REAL NOT NULL
        );
        """)
        account_columns = {row[1] for row in db.execute("PRAGMA table_info(provider_accounts)")}
        if "session_saved_at" not in account_columns:
            db.execute("ALTER TABLE provider_accounts ADD COLUMN session_saved_at REAL NOT NULL DEFAULT 0")
        for column, column_type in (("provider_uid", "TEXT NOT NULL DEFAULT ''"),
                                    ("profile_nickname", "TEXT NOT NULL DEFAULT ''"),
                                    ("profile_avatar", "TEXT NOT NULL DEFAULT ''"),
                                    ("safe_phone", "TEXT NOT NULL DEFAULT ''"),
                                    ("safe_email", "TEXT NOT NULL DEFAULT ''"),
                                    ("auth_cookies_json", "TEXT NOT NULL DEFAULT ''")):
            if column not in account_columns:
                db.execute("ALTER TABLE provider_accounts ADD COLUMN %s %s" % (column, column_type))


def has_users() -> bool:
    with _db() as db:
        return db.execute("SELECT 1 FROM users LIMIT 1").fetchone() is not None


def initialize_admin(username: str, password: str) -> Dict[str, Any]:
    user_id = str(uuid.uuid4())
    with _db() as db:
        db.execute("BEGIN IMMEDIATE")
        if db.execute("SELECT 1 FROM users LIMIT 1").fetchone():
            raise ValueError("系统账户已初始化")
        db.execute(
            "INSERT INTO users(id,username,password_hash,role,created_at) VALUES(?,?,?,?,?)",
            (user_id, username.strip(), generate_password_hash(password), "admin", time.time()),
        )
    return user_by_id(user_id) or {}


def _row(row):
    return dict(row) if row else None


def user_by_name(username: str) -> Optional[Dict[str, Any]]:
    with _db() as db:
        return _row(db.execute("SELECT * FROM users WHERE username=?", (username,)).fetchone())


def user_by_id(user_id: str) -> Optional[Dict[str, Any]]:
    with _db() as db:
        return _row(db.execute("SELECT * FROM users WHERE id=? AND enabled=1", (user_id,)).fetchone())


def authenticate(username: str, password: str) -> Optional[Dict[str, Any]]:
    user = user_by_name(username)
    if not user or not user["enabled"] or not check_password_hash(user["password_hash"], password):
        return None
    return user


def create_user(username: str, password: str, role: str = "user") -> Dict[str, Any]:
    user_id = str(uuid.uuid4())
    with _db() as db:
        db.execute(
            "INSERT INTO users(id,username,password_hash,role,created_at) VALUES(?,?,?,?,?)",
            (user_id, username.strip(), generate_password_hash(password), "admin" if role == "admin" else "user", time.time()),
        )
    return user_by_id(user_id) or {}


def change_password(user_id: str, password: str) -> None:
    with _db() as db:
        db.execute("UPDATE users SET password_hash=? WHERE id=?",
                   (generate_password_hash(password), user_id))


def list_users() -> List[Dict[str, Any]]:
    with _db() as db:
        return [dict(r) for r in db.execute(
            "SELECT u.id,u.username,u.role,u.enabled,u.created_at,"
            "(SELECT COUNT(*) FROM provider_accounts a WHERE a.user_id=u.id) AS account_count "
            "FROM users u ORDER BY u.created_at DESC").fetchall()]


def delete_user(user_id: str) -> bool:
    accounts = list_accounts(user_id)
    with _db() as db:
        cur = db.execute("DELETE FROM users WHERE id=? AND role!='admin'", (user_id,))
        deleted = cur.rowcount > 0
    if deleted:
        for account in accounts:
            path = account_session_path(account["id"])
            try:
                os.remove(path)
                os.rmdir(os.path.dirname(path))
            except OSError:
                pass
    return deleted


def set_user_enabled(user_id: str, enabled: bool) -> None:
    with _db() as db:
        db.execute("UPDATE users SET enabled=? WHERE id=? AND role!='admin'",
                   (int(enabled), user_id))


def account_session_path(account_id: str) -> str:
    folder = os.path.join(ACCOUNT_DIR, account_id)
    os.makedirs(folder, exist_ok=True)
    return os.path.join(folder, "session.json")


def ensure_vivo_account(user_id: str) -> Dict[str, Any]:
    for item in list_accounts(user_id):
        if item["provider"] == "vivo":
            return item
    return create_account(user_id, "vivo", "vivo 账号", "默认账号")


def app_secret() -> bytes:
    path = os.path.join(DATA_DIR, "app.secret")
    os.makedirs(DATA_DIR, exist_ok=True)
    try:
        with open(path, "rb") as fh:
            return fh.read()
    except OSError:
        value = os.urandom(48)
        try:
            with open(path, "xb") as fh:
                fh.write(value)
            return value
        except FileExistsError:
            with open(path, "rb") as fh:
                return fh.read()


def create_account(user_id: str, provider: str, display_name: str,
                   login_hint: str = "", cookie_text: str = "") -> Dict[str, Any]:
    account_id = str(uuid.uuid4())
    provider = provider.strip().lower()
    if provider not in ("vivo", "xiaomi", "huawei"):
        raise ValueError("暂不支持该平台")
    now = time.time()
    with _db() as db:
        db.execute(
            "INSERT INTO provider_accounts(id,user_id,provider,display_name,login_hint,cookie_text,created_at,session_saved_at) "
            "VALUES(?,?,?,?,?,?,?,?)",
            (account_id, user_id, provider, display_name.strip() or provider,
             login_hint.strip(), cookie_text, now, now),
        )
    return get_account(user_id, account_id) or {}


def get_account(user_id: str, account_id: str) -> Optional[Dict[str, Any]]:
    with _db() as db:
        return _row(db.execute(
            "SELECT * FROM provider_accounts WHERE user_id=? AND id=?", (user_id, account_id)
        ).fetchone())


def account_by_id(account_id: str) -> Optional[Dict[str, Any]]:
    with _db() as db:
        return _row(db.execute("SELECT * FROM provider_accounts WHERE id=?", (account_id,)).fetchone())


def list_accounts(user_id: str) -> List[Dict[str, Any]]:
    with _db() as db:
        return [dict(r) for r in db.execute(
            "SELECT * FROM provider_accounts WHERE user_id=? ORDER BY created_at", (user_id,)
        ).fetchall()]


def list_all_accounts() -> List[Dict[str, Any]]:
    with _db() as db:
        return [dict(r) for r in db.execute(
            "SELECT a.*,u.username FROM provider_accounts a JOIN users u ON u.id=a.user_id "
            "ORDER BY a.created_at DESC").fetchall()]


def delete_account(user_id: str, account_id: str) -> bool:
    with _db() as db:
        cur = db.execute("DELETE FROM provider_accounts WHERE user_id=? AND id=?", (user_id, account_id))
    path = account_session_path(account_id)
    try:
        os.remove(path)
        os.rmdir(os.path.dirname(path))
    except OSError:
        pass
    return cur.rowcount > 0


def update_account_cookie(account_id: str, cookie_text: str) -> None:
    with _db() as db:
        account = db.execute("SELECT provider,cookie_text FROM provider_accounts WHERE id=?", (account_id,)).fetchone()
        if account and account["provider"] == "xiaomi":
            def uid(value):
                return next((part.strip().split("=", 1)[1] for part in value.split(";")
                             if part.strip().startswith("userId=")), "")
            if not uid(cookie_text) or uid(cookie_text) != uid(account["cookie_text"]):
                db.execute("UPDATE provider_accounts SET provider_uid='',profile_nickname='',profile_avatar='',safe_phone='',safe_email='' WHERE id=?", (account_id,))
        db.execute("UPDATE provider_accounts SET cookie_text=?,session_saved_at=? WHERE id=?",
                   (cookie_text, time.time(), account_id))
        db.execute("DELETE FROM xiaomi_auth_sessions WHERE account_id=?", (account_id,))


def save_vivo_auth(user_id: str, account_id: str, cookies: list, saved_at: Optional[float] = None) -> bool:
    cookies_json = json.dumps(cookies, ensure_ascii=False, separators=(",", ":"))
    with _db() as db:
        cur = db.execute(
            "UPDATE provider_accounts SET auth_cookies_json=?,session_saved_at=? "
            "WHERE id=? AND user_id=? AND provider='vivo'",
            (cookies_json, saved_at or time.time(), account_id, user_id),
        )
        return cur.rowcount == 1


def vivo_auth_session(account_id: str) -> Optional[Dict[str, Any]]:
    with _db() as db:
        row = db.execute(
            "SELECT auth_cookies_json,session_saved_at FROM provider_accounts WHERE id=? AND provider='vivo'",
            (account_id,),
        ).fetchone()
    return dict(row) if row else None


def replace_account_cookie_if_unchanged(account_id: str, previous: str, cookie_text: str) -> bool:
    with _db() as db:
        result = db.execute("UPDATE provider_accounts SET cookie_text=?,session_saved_at=? WHERE id=? AND cookie_text=?",
                            (cookie_text, time.time(), account_id, previous))
        return result.rowcount == 1


def xiaomi_profile_binding(account_id: str) -> str:
    with _db() as db:
        row = db.execute("SELECT profile_key FROM xiaomi_profile_bindings WHERE account_id=?", (account_id,)).fetchone()
        return row[0] if row else ""


def xiaomi_auth_cookies(account_id: str):
    with _db() as db:
        row = db.execute("SELECT cookies_json FROM xiaomi_auth_sessions WHERE account_id=?", (account_id,)).fetchone()
        return row[0] if row else None


def save_xiaomi_auth(user_id: str, account_id: str, previous_cookie: str, previous_auth: str, cookie_text: str, cookies_json: str) -> bool:
    with _db() as db:
        db.execute("BEGIN IMMEDIATE")
        auth = db.execute("SELECT cookies_json FROM xiaomi_auth_sessions WHERE account_id=?", (account_id,)).fetchone()
        if not auth or auth[0] != previous_auth:
            return False
        result = db.execute("UPDATE provider_accounts SET cookie_text=?,session_saved_at=? WHERE id=? AND user_id=? AND provider='xiaomi' AND cookie_text=?",
                            (cookie_text, time.time(), account_id, user_id, previous_cookie))
        if result.rowcount != 1:
            return False
        db.execute("INSERT INTO xiaomi_auth_sessions(account_id,cookies_json,updated_at) VALUES(?,?,?) "
                   "ON CONFLICT(account_id) DO UPDATE SET cookies_json=excluded.cookies_json,updated_at=excluded.updated_at",
                   (account_id, cookies_json, time.time()))
        return True


def update_account_profile(user_id: str, account_id: str, display_name: str, login_hint: str) -> bool:
    with _db() as db:
        cur = db.execute(
            "UPDATE provider_accounts SET display_name=?,login_hint=? WHERE user_id=? AND id=?",
            (display_name.strip(), login_hint.strip(), user_id, account_id),
        )
        return cur.rowcount > 0


def save_xiaomi_profile(user_id: str, account_id: str, profile: dict) -> bool:
    with _db() as db:
        result = db.execute(
            "UPDATE provider_accounts SET provider_uid=?,profile_nickname=?,profile_avatar=?,safe_phone=?,safe_email=?, "
            "display_name=CASE WHEN display_name IN ('xiaomi','小米账号','') THEN ? ELSE display_name END, "
            "login_hint=CASE WHEN login_hint='' THEN ? ELSE login_hint END "
            "WHERE id=? AND user_id=? AND provider='xiaomi'",
            (profile['uid'], profile['nickname'], profile['avatar'], profile['phone'], profile['email'],
             profile['nickname'] or '小米账号', profile['uid'], account_id, user_id))
        return result.rowcount == 1


def add_proxy(name: str, url: str) -> Dict[str, Any]:
    proxy_id = str(uuid.uuid4())
    with _db() as db:
        db.execute("INSERT INTO proxy_pool(id,name,url,created_at) VALUES(?,?,?,?)",
                   (proxy_id, name.strip() or url, url.strip(), time.time()))
        return dict(db.execute("SELECT * FROM proxy_pool WHERE id=?", (proxy_id,)).fetchone())


def list_proxies() -> List[Dict[str, Any]]:
    with _db() as db:
        return [dict(r) for r in db.execute("SELECT * FROM proxy_pool ORDER BY created_at").fetchall()]


def delete_proxy(proxy_id: str) -> bool:
    with _db() as db:
        cur = db.execute("DELETE FROM proxy_pool WHERE id=?", (proxy_id,))
        return cur.rowcount > 0


def set_proxy_enabled(proxy_id: str, enabled: bool) -> None:
    with _db() as db:
        db.execute("UPDATE proxy_pool SET enabled=? WHERE id=?", (int(enabled), proxy_id))


def next_proxy() -> tuple:
    with _db() as db:
        row = db.execute("SELECT id,url FROM proxy_pool WHERE enabled=1 ORDER BY last_used,created_at LIMIT 1").fetchone()
        if not row:
            return "", ""
        now = time.time()
        db.execute("UPDATE proxy_pool SET last_used=?,request_count=request_count+1 WHERE id=?", (now, row["id"]))
        return row["id"], row["url"]


def create_share(user_id: str, label: str, items: List[Dict[str, Any]]) -> Dict[str, Any]:
    share_id = str(uuid.uuid4())
    with _db() as db:
        db.execute("INSERT INTO share_links(id,user_id,label,items_json,created_at) VALUES(?,?,?,?,?)",
                   (share_id, user_id, label, json.dumps(items, ensure_ascii=False), time.time()))
    return get_share(user_id, share_id) or {}


def get_share(user_id: str, share_id: str) -> Optional[Dict[str, Any]]:
    with _db() as db:
        row = db.execute("SELECT * FROM share_links WHERE user_id=? AND id=?", (user_id, share_id)).fetchone()
    return _decode_items(row)


def public_share(share_id: str) -> Optional[Dict[str, Any]]:
    with _db() as db:
        row = db.execute("SELECT * FROM share_links WHERE id=?", (share_id,)).fetchone()
    return _decode_items(row)


def _decode_items(row):
    if not row:
        return None
    out = dict(row)
    out["items"] = json.loads(out.pop("items_json") or "[]")
    return out


def list_shares(user_id: str) -> List[Dict[str, Any]]:
    with _db() as db:
        rows = db.execute("SELECT * FROM share_links WHERE user_id=? ORDER BY created_at DESC", (user_id,)).fetchall()
    return [_decode_items(r) for r in rows]


def reset_share(user_id: str, share_id: str) -> Optional[Dict[str, Any]]:
    new_id = str(uuid.uuid4())
    with _db() as db:
        row = db.execute("SELECT label,items_json FROM share_links WHERE user_id=? AND id=?", (user_id, share_id)).fetchone()
        if not row:
            return None
        db.execute("DELETE FROM share_links WHERE id=?", (share_id,))
        db.execute("INSERT INTO share_links(id,user_id,label,items_json,created_at) VALUES(?,?,?,?,?)",
                   (new_id, user_id, row["label"], row["items_json"], time.time()))
    return get_share(user_id, new_id)


def delete_share(user_id: str, share_id: str) -> bool:
    with _db() as db:
        cur = db.execute("DELETE FROM share_links WHERE user_id=? AND id=?", (user_id, share_id))
        return cur.rowcount > 0


def save_group(user_id: str, group_id: str, name: str, items: List[Dict[str, Any]]) -> Dict[str, Any]:
    group_id = group_id or str(uuid.uuid4())
    with _db() as db:
        db.execute("INSERT INTO share_groups(id,user_id,name,items_json,created_at) VALUES(?,?,?,?,?) "
                   "ON CONFLICT(id) DO UPDATE SET name=excluded.name,items_json=excluded.items_json "
                   "WHERE share_groups.user_id=excluded.user_id",
                   (group_id, user_id, name.strip(), json.dumps(items, ensure_ascii=False), time.time()))
        row = db.execute("SELECT * FROM share_groups WHERE user_id=? AND id=?", (user_id, group_id)).fetchone()
    return _decode_items(row) or {}


def list_groups(user_id: str) -> List[Dict[str, Any]]:
    with _db() as db:
        rows = db.execute("SELECT * FROM share_groups WHERE user_id=? ORDER BY created_at DESC", (user_id,)).fetchall()
    return [_decode_items(r) for r in rows]


def delete_group(user_id: str, group_id: str) -> bool:
    with _db() as db:
        cur = db.execute("DELETE FROM share_groups WHERE user_id=? AND id=?", (user_id, group_id))
        return cur.rowcount > 0


def stats() -> Dict[str, int]:
    with _db() as db:
        return {
            "users": db.execute("SELECT COUNT(*) FROM users").fetchone()[0],
            "accounts": db.execute("SELECT COUNT(*) FROM provider_accounts").fetchone()[0],
            "shares": db.execute("SELECT COUNT(*) FROM share_links").fetchone()[0],
            "groups": db.execute("SELECT COUNT(*) FROM share_groups").fetchone()[0],
            "proxies": db.execute("SELECT COUNT(*) FROM proxy_pool").fetchone()[0],
        }


initialize()
