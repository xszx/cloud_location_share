"""Persistent home-page cache and cross-process refresh leases."""
import json
import os
import subprocess
import sys
import threading
import time
import uuid
from contextlib import contextmanager

import tenant_store

STALE_SECONDS = 6 * 60 * 60
TASK_SECONDS = 9.5
LEASE_SECONDS = 15
KINDS = ("devices", "family", "device-location", "member-location", "ring")
DEMO = False


@contextmanager
def _db():
    db = tenant_store._db()
    try:
        db.execute("PRAGMA busy_timeout=1000")
        with db:
            yield db
    finally:
        db.close()


def _is_worker():
    return os.environ.get("HOME_REFRESH_WORKER") == "1"


def schedule(user_id, account, kind, target_id="", passive=False):
    if kind not in KINDS or (kind in ("devices", "family")) != (not target_id):
        raise ValueError("刷新任务参数无效")
    if account["user_id"] != user_id or account["provider"] not in ("vivo", "xiaomi", "huawei"):
        raise ValueError("账户不存在")
    now = time.time()
    key = (user_id, account["id"], account["provider"], kind, target_id)
    with _db() as db:
        db.execute("BEGIN IMMEDIATE")
        old = db.execute("SELECT job_id,state,started_at,finished_at FROM home_jobs WHERE user_id=? AND account_id=? AND provider=? AND kind=? AND target_id=?", key).fetchone()
        if old and old["state"] == "running" and now - old["started_at"] < LEASE_SECONDS:
            return old["job_id"]
        if kind == "ring" and account["provider"] == "huawei" and old and old["state"] == "success" and old["finished_at"] and now - old["finished_at"] < 30:
            raise ValueError("华为设备响铃请求过于频繁，请稍后再试")
        job_id = str(uuid.uuid4())
        db.execute("INSERT INTO home_jobs(user_id,account_id,provider,kind,target_id,job_id,state,started_at,passive) "
                   "VALUES(?,?,?,?,?,?,'running',?,?) ON CONFLICT(user_id,account_id,provider,kind,target_id) DO UPDATE SET "
                   "job_id=excluded.job_id,state='running',started_at=excluded.started_at,finished_at=NULL,error='',passive=excluded.passive",
                   (*key, job_id, now, int(passive)))
        if kind in ("devices", "family"):
            db.execute("INSERT INTO home_cache(user_id,account_id,provider,kind,requested_at) VALUES(?,?,?,?,?) "
                       "ON CONFLICT(user_id,account_id,provider,kind) DO UPDATE SET requested_at=excluded.requested_at",
                       (*key[:4], now))
    threading.Thread(target=_run, args=(key, job_id, passive), daemon=True).start()
    return job_id


def _run(key, job_id, passive):
    deadline = time.monotonic() + TASK_SECONDS
    error = "刷新失败"
    result = None
    renewed = False
    attempts = 2 if passive else 1
    for attempt in range(attempts):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            error = "刷新超时（10 秒）"
            break
        timeout = min(remaining, TASK_SECONDS / 2 if passive and attempt == 0 else remaining)
        try:
            env = dict(os.environ, HOME_REFRESH_WORKER="1", PYTHONUTF8="1")
            if DEMO:
                env["VIVO_MOCK"] = "1"
            result_process = subprocess.run(
                [sys.executable, os.path.join(os.path.dirname(__file__), "home_fetch.py")],
                input=json.dumps({"userId": key[0], "accountId": key[1], "provider": key[2],
                                  "kind": key[3], "targetId": key[4]}),
                capture_output=True, text=True, encoding="utf-8", timeout=timeout, env=env,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            if result_process.returncode != 0:
                error = "刷新请求失败"
                continue
            data = json.loads(result_process.stdout)
            if data.get("ok"):
                result = data.get("data")
                renewed = bool(data.get("renewed"))
                break
            error = str(data.get("message") or error)[:200]
        except subprocess.TimeoutExpired:
            error = "刷新超时（10 秒）" if not passive or attempt else "刷新请求超时"
        except (OSError, ValueError):
            error = "刷新请求失败"
    if _finish(key, job_id, result, error) and renewed:
        try:
            account = tenant_store.get_account(key[0], key[1])
            if account and key[3] in ("devices", "family"):
                schedule(key[0], account, "family" if key[3] == "devices" else "devices", passive=True)
            elif account:
                refresh_lists(key[0], key[1])
        except Exception:
            pass


def _finish(key, job_id, result, error):
    with _db() as db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT state FROM home_jobs WHERE user_id=? AND account_id=? AND provider=? AND kind=? AND target_id=? AND job_id=?", (*key, job_id)).fetchone()
        if not row or row["state"] != "running":
            return
        now = time.time()
        if result is not None and key[3] in ("devices", "family"):
            db.execute("UPDATE home_cache SET data_json=?,fetched_at=? WHERE user_id=? AND account_id=? AND provider=? AND kind=?",
                       (json.dumps(result, ensure_ascii=False), now, *key[:4]))
        elif result is not None and key[3] in ("device-location", "member-location"):
            kind = "devices" if key[3] == "device-location" else "family"
            cache_key = (*key[:3], kind)
            cached = db.execute("SELECT data_json FROM home_cache WHERE user_id=? AND account_id=? AND provider=? AND kind=?", cache_key).fetchone()
            if cached:
                data = json.loads(cached["data_json"])
                identifier = "emmcId" if kind == "devices" else "openid"
                for i, item in enumerate(data.get("items", [])):
                    if str(item.get(identifier) or "") == key[4]:
                        data["items"][i] = dict(item, **result.get("item", {}))
                        break
                db.execute("UPDATE home_cache SET data_json=? WHERE user_id=? AND account_id=? AND provider=? AND kind=?",
                           (json.dumps(data, ensure_ascii=False), *cache_key))
        db.execute("UPDATE home_jobs SET state=?,finished_at=?,error=? WHERE job_id=?",
                   ("success" if result is not None else "error", now, "" if result is not None else error, job_id))
        return True


def cached(user_id, kind, schedule_stale=True):
    items, jobs, errors = [], [], []
    with _db() as db:
        remarks = {(r["account_id"], r["provider"], r["target_id"]): r["remark"] for r in db.execute(
            "SELECT account_id,provider,target_id,remark FROM home_remarks WHERE user_id=? AND kind=?", (user_id, kind))}
    for account in tenant_store.list_accounts(user_id):
        if account["provider"] not in ("vivo", "xiaomi", "huawei"):
            continue
        eligible = account["provider"] == "vivo" or bool(account.get("cookie_text"))
        if account["provider"] == "vivo" and not DEMO:
            stored = account.get("auth_cookies_json") or ""
            if stored:
                try:
                    cookies = json.loads(stored)
                    names = {item.get("name") for item in cookies if isinstance(item, dict)}
                    eligible = bool(names.intersection(("vivo_yun_csrftoken", "vivo_account_cookie_iqoo_vivotoken")))
                except (TypeError, ValueError):
                    eligible = False
            else:
                import vivo_find
                eligible = vivo_find.Session(session_file=tenant_store.account_session_path(account["id"])).has_login_cookie()
        with _db() as db:
            row = db.execute("SELECT data_json,requested_at FROM home_cache WHERE user_id=? AND account_id=? AND provider=? AND kind=?",
                             (user_id, account["id"], account["provider"], kind)).fetchone()
            running = db.execute("SELECT job_id FROM home_jobs WHERE user_id=? AND account_id=? AND provider=? AND kind=? AND target_id='' AND state='running' AND started_at>?",
                                 (user_id, account["id"], account["provider"], kind, time.time()-LEASE_SECONDS)).fetchone()
        if row:
            identifier = "emmcId" if kind == "devices" else "openid"
            for item in json.loads(row["data_json"]).get("items", []):
                if not isinstance(item, dict):
                    continue
                note = remarks.get((account["id"], account["provider"], str(item.get(identifier) or "")), "")
                items.append(dict(item, remarkName=note) if note else item)
        if running:
            jobs.append(running["job_id"])
        elif eligible and schedule_stale and (not row or time.time() - row["requested_at"] >= STALE_SECONDS):
            try:
                jobs.append(schedule(user_id, account, kind, passive=True))
            except (ValueError, OSError) as exc:
                errors.append(str(exc))
    return {"items": items, "jobs": jobs, "errors": errors}


def set_remark(user_id, account_id, kind, target_id, remark):
    if kind not in ("devices", "family") or not account_id or not target_id:
        raise ValueError("备注目标无效")
    if not isinstance(remark, str) or len(remark.strip()) > 100:
        raise ValueError("备注不能超过 100 个字符")
    remark = remark.strip()
    with _db() as db:
        db.execute("BEGIN IMMEDIATE")
        account = db.execute("SELECT provider FROM provider_accounts WHERE id=? AND user_id=?", (account_id, user_id)).fetchone()
        if not account:
            raise ValueError("账户不存在")
        provider = account["provider"]
        row = db.execute("SELECT data_json FROM home_cache WHERE user_id=? AND account_id=? AND provider=? AND kind=?",
                         (user_id, account_id, provider, kind)).fetchone()
        identifier = "emmcId" if kind == "devices" else "openid"
        if not row or not any(isinstance(item, dict) and str(item.get(identifier) or "") == target_id
                              for item in json.loads(row["data_json"]).get("items", [])):
            raise ValueError("缓存中找不到该对象，请先刷新列表")
        key = (user_id, account_id, provider, kind, target_id)
        if remark:
            db.execute("INSERT INTO home_remarks(user_id,account_id,provider,kind,target_id,remark,updated_at) VALUES(?,?,?,?,?,?,?) "
                       "ON CONFLICT(user_id,account_id,provider,kind,target_id) DO UPDATE SET remark=excluded.remark,updated_at=excluded.updated_at",
                       (*key, remark, time.time()))
        else:
            db.execute("DELETE FROM home_remarks WHERE user_id=? AND account_id=? AND provider=? AND kind=? AND target_id=?", key)
    return remark


def refresh_lists(user_id, account_id=None):
    if _is_worker():
        return
    for account in tenant_store.list_accounts(user_id):
        if account_id and account["id"] != account_id:
            continue
        for kind in ("devices", "family"):
            schedule(user_id, account, kind, passive=True)


def job_status(user_id, job_ids):
    if not job_ids:
        return []
    with _db() as db:
        placeholders = ",".join("?" for _ in job_ids[:100])
        rows = db.execute("SELECT job_id,state,error,started_at FROM home_jobs WHERE user_id=? AND job_id IN (%s)" % placeholders,
                          (user_id, *job_ids[:100])).fetchall()
    now = time.time()
    return [{"id": r["job_id"], "state": "error" if r["state"] == "running" and now - r["started_at"] >= LEASE_SECONDS else r["state"],
             "error": r["error"] or ("刷新任务已中断" if r["state"] == "running" and now - r["started_at"] >= LEASE_SECONDS else "")} for r in rows]
