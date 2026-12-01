"""QR login through Huawei's official login page in an isolated browser."""
import json
import secrets
import threading
import time
from urllib.parse import urlsplit

import huawei_cloud
import tenant_store

_jobs = {}
_lock = threading.Lock()


def start(owner, account_id="", display_name="", login_hint="", proxy=None):
    if account_id:
        account = tenant_store.get_account(owner, account_id)
        if not account or account["provider"] != "huawei":
            raise ValueError("华为账户不存在")
    job_id = secrets.token_urlsafe(24)
    job = {"owner": owner, "accountId": account_id, "displayName": display_name,
           "loginHint": login_hint, "proxy": proxy, "state": "starting", "expires": time.time()+300}
    with _lock:
        for key, old in list(_jobs.items()):
            if old["expires"] + 300 < time.time():
                del _jobs[key]
        if sum(x["owner"] == owner and x["state"] in ("starting", "pending") for x in _jobs.values()) >= 2:
            raise ValueError("已有华为扫码登录正在进行")
        _jobs[job_id] = job
    threading.Thread(target=_worker, args=(job,), daemon=True).start()
    return job_id


def status(owner, job_id, cancel=False):
    with _lock:
        job = _jobs.get(job_id)
        if not job or job["owner"] != owner:
            return None
        if job["state"] in ("starting", "pending") and time.time() >= job["expires"]:
            job["state"] = "expired"
        if cancel and job["state"] in ("starting", "pending"):
            job["state"] = "cancelled"
        result = {"state": job["state"], "expiresAt": int(job["expires"] * 1000)}
        if job["state"] == "pending":
            result["qr"] = job.get("qr")
        if job.get("message"):
            result["message"] = job["message"]
        if job.get("savedAccountId"):
            result["accountId"] = job["savedAccountId"]
        return result


def _save(job, raw, uid):
    owner, target = job["owner"], job["accountId"]
    with tenant_store._db() as db:
        db.execute("BEGIN IMMEDIATE")
        accounts = db.execute("SELECT * FROM provider_accounts WHERE user_id=? AND provider='huawei'", (owner,)).fetchall()
        def account_uid(account):
            try:
                values, _, stored_uid = huawei_cloud.cookie_values(account["cookie_text"])
                return stored_uid or values.get("USER_ID") or values.get("userId") or values.get("uid") or ""
            except ValueError:
                return ""
        selected = next((a for a in accounts if a["id"] == target), None) if target else next(
            (a for a in accounts if account_uid(a) == uid), None)
        if target and (not selected or not account_uid(selected) or account_uid(selected) != uid):
            raise ValueError("扫码账号与原华为账号不一致，或原账号缺少用户标识")
        now = time.time()
        if selected:
            account_id = selected["id"]
            db.execute("UPDATE provider_accounts SET cookie_text=?,session_saved_at=? WHERE id=? AND user_id=?", (raw, now, account_id, owner))
        else:
            import uuid
            account_id = str(uuid.uuid4())
            db.execute("INSERT INTO provider_accounts(id,user_id,provider,display_name,login_hint,cookie_text,created_at,session_saved_at) VALUES(?,?,?,?,?,?,?,?)",
                       (account_id, owner, "huawei", job["displayName"] or "华为账号", job["loginHint"] or uid, raw, now, now))
    return account_id


def _worker(job):
    try:
        from playwright.sync_api import sync_playwright
        with sync_playwright() as playwright:
            options = {"channel": "chrome", "headless": True}
            if job["proxy"]:
                options["proxy"] = {"server": job["proxy"]}
            browser = playwright.chromium.launch(**options)
            try:
                context = browser.new_context(locale="zh-CN", viewport={"width": 1280, "height": 800})
                page = context.new_page()
                tokens = {}
                def observe(request):
                    if urlsplit(request.url).hostname == "cloud.huawei.com":
                        headers = request.headers
                        for key in ("csrftoken", "x-csrf-token", "userid"):
                            if headers.get(key):
                                tokens[key] = headers[key]
                page.on("request", observe)
                page.goto(huawei_cloud.REFERER, wait_until="domcontentloaded", timeout=30000)
                deadline = min(job["expires"], time.time()+45)
                frame = None
                while time.time() < deadline:
                    with _lock:
                        if job["state"] == "cancelled":
                            return
                    frame = next((f for f in page.frames if urlsplit(f.url).hostname == "id1.cloud.huawei.com" and "cloudIframeLogin" in f.url), None)
                    if frame and frame.get_by_text("扫码登录", exact=False).count():
                        break
                    page.wait_for_timeout(500)
                if not frame:
                    raise ValueError("未找到华为扫码登录页面")
                frame.get_by_text("扫码登录", exact=False).first.click(timeout=10000)
                image = frame.locator('img[alt="Scan me!"]')
                image.wait_for(state="visible", timeout=15000)
                source = image.get_attribute("src") or ""
                if not source.startswith("data:image/png;base64,") or len(source) > 1500000:
                    raise ValueError("华为二维码格式无法识别")
                with _lock:
                    if job["state"] == "cancelled":
                        return
                    job.update(state="pending", qr=source.split(",", 1)[1])
                while time.time() < job["expires"]:
                    with _lock:
                        if job["state"] in ("cancelled", "expired"):
                            return
                    page.wait_for_timeout(2500)
                    cookies = context.cookies(huawei_cloud.BASE)
                    if not cookies:
                        continue
                    raw = json.dumps({"cookies": cookies, "csrf": tokens.get("csrftoken") or tokens.get("x-csrf-token") or "",
                                      "userId": tokens.get("userid") or ""}, ensure_ascii=False)
                    try:
                        client = huawei_cloud.HuaweiCloud(raw, job["proxy"])
                        client.bootstrap()
                        client.call("/findDevice/getMobileDeviceList", {"traceId": secrets.token_hex(8), "tabLocation": 2, "portalType": 0})
                    except ValueError:
                        continue
                    raw = json.dumps({"cookies": cookies, "csrf": client.csrf, "userId": client.uid}, ensure_ascii=False)
                    with _lock:
                        if job["state"] != "pending" or time.time() >= job["expires"]:
                            return
                        account_id = _save(job, raw, client.uid)
                        job.update(state="success", savedAccountId=account_id)
                        job.pop("qr", None)
                    try:
                        import home_cache
                        home_cache.refresh_lists(job["owner"], account_id)
                    except Exception:
                        pass
                    return
                with _lock:
                    if job["state"] == "pending":
                        job["state"] = "expired"
            finally:
                browser.close()
    except Exception as exc:
        with _lock:
            if job["state"] not in ("cancelled", "expired"):
                job.update(state="error", message=str(exc) if isinstance(exc, ValueError) else "华为扫码登录失败，请重试")
