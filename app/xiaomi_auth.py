"""Xiaomi QR login and service-token renewal using domain-scoped cookies."""
import base64
import http.cookiejar
import json
import secrets
import threading
import time
from urllib.parse import parse_qs, urljoin, urlsplit

import requests

import tenant_store
import xiaomi_share

BASE = "https://i.mi.com"
ACCOUNT = "https://account.xiaomi.com"
FOLLOW_UP = BASE + "/find/fe/sharer"
_jobs = {}
_jobs_lock = threading.Lock()


def _safe_url(url):
    u = urlsplit(url)
    host = (u.hostname or "").lower()
    if u.scheme != "https" or u.username or u.password or u.port not in (None, 443):
        raise ValueError("小米认证地址无效")
    if host != "i.mi.com" and host != "xiaomi.com" and not host.endswith(".xiaomi.com"):
        raise ValueError("小米认证地址不受信任")
    return url


def _get(session, url, **kwargs):
    for _ in range(12):
        response = session.get(_safe_url(url), allow_redirects=False, timeout=kwargs.get("timeout", 20),
                               params=kwargs.pop("params", None))
        if response.status_code not in (301, 302, 303, 307, 308):
            return response
        target = response.headers.get("Location")
        if not target:
            raise ValueError("小米认证跳转缺少地址")
        url = urljoin(response.url, target)
    raise ValueError("小米认证跳转次数过多")


def _json(response):
    try:
        return json.loads(response.text.split("&&&START&&&", 1)[-1])
    except ValueError as exc:
        raise ValueError("小米认证服务返回了无效数据") from exc


def cookie_header(session):
    request = requests.Request("GET", BASE + "/find/v2/share/member/status/list")
    return session.prepare_request(request).headers.get("Cookie", "")


def serialize(session):
    return json.dumps([{k: getattr(c, k) for k in (
        "version", "name", "value", "port", "port_specified", "domain", "domain_specified",
        "domain_initial_dot", "path", "path_specified", "secure", "expires", "discard", "comment", "comment_url", "rfc2109")}
        | {"rest": c._rest} for c in session.cookies], ensure_ascii=False)


def deserialize(raw, proxy_url=None):
    session = requests.Session()
    if proxy_url:
        session.proxies.update({"http": proxy_url, "https": proxy_url})
    for data in json.loads(raw):
        if not isinstance(data, dict):
            raise ValueError("小米登录信息格式无效")
        session.cookies.set_cookie(http.cookiejar.Cookie(**data))
    return session


def _entry(session):
    response = _get(session, BASE + "/api/user/login", params={"followUp": FOLLOW_UP, "_locale": "zh_CN"})
    response.raise_for_status()
    data = _json(response).get("data") or {}
    login_url = data.get("loginUrl")
    if not login_url:
        raise ValueError("无法获取小米登录入口")
    return _get(session, login_url)


def renew(raw, expected_id, proxy_url=None):
    try:
        session = deserialize(raw, proxy_url)
        before = xiaomi_values(cookie_header(session))
        _entry(session)
        header = cookie_header(session)
        after = xiaomi_values(header)
        if not after.get("serviceToken") or after.get("serviceToken") == before.get("serviceToken"):
            raise xiaomi_share.SessionExpired("小米长期登录信息已失效，请重新扫码")
        if not expected_id or after.get("userId") != expected_id:
            raise xiaomi_share.SessionExpired("小米续期账号不匹配，请重新扫码")
        return header, serialize(session)
    except requests.RequestException as exc:
        raise ValueError("小米会话续期网络失败，请稍后重试") from exc


def xiaomi_values(text):
    return dict(part.strip().split("=", 1) for part in text.split(";") if "=" in part)


def fetch_profile(session, expected_id):
    response = _get(session, ACCOUNT + "/pass2/security/home", timeout=10)
    response.raise_for_status()
    payload = _json(response)
    data = payload.get("data")
    if payload.get("code") not in (0, "0") or not isinstance(data, dict):
        raise ValueError("无法获取小米账号资料")
    uid = str(data.get("userId") or "")
    if not uid or not expected_id or uid != str(expected_id):
        raise ValueError("小米账号资料与云服务账号不一致")
    avatar = str(data.get("icon") or "")
    if urlsplit(avatar).scheme != "https":
        avatar = ""
    return {"uid": uid, "nickname": str(data.get("nickName") or ""), "avatar": avatar,
            "phone": str(data.get("safePhone") or ""), "email": str(data.get("safeEmail") or "")}


def profile_from_cookie(cookie, proxy_url=None):
    values = xiaomi_values(cookie)
    session = requests.Session()
    if proxy_url:
        session.proxies.update({"http": proxy_url, "https": proxy_url})
    for name in ("userId", "cUserId", "passToken", "deviceId", "passInfo", "passport_slh", "passport_ph"):
        if values.get(name):
            session.cookies.set(name, values[name], domain="account.xiaomi.com", path="/", secure=True)
    return fetch_profile(session, values.get("userId"))


def start(user_id, account_id="", display_name="", login_hint="", proxy_url=None):
    if account_id:
        account = tenant_store.get_account(user_id, account_id)
        if not account or account["provider"] != "xiaomi":
            raise ValueError("小米账户不存在")
    session = requests.Session()
    if proxy_url:
        session.proxies.update({"http": proxy_url, "https": proxy_url})
    try:
        landed = _entry(session)
        query = parse_qs(urlsplit(landed.url).query, keep_blank_values=True)
        qs = query.get("qs", [""])[0]
        inner = parse_qs(qs.lstrip("?"), keep_blank_values=True)
        def param(name, default=""):
            return query.get(name, inner.get(name, [default]))[0]
        params = {"_qrsize": 300, "qs": qs, "callback": param("callback"), "sid": param("sid", "i.mi.com"),
                  "_hasLogo": "false", "_locale": param("_locale", "zh_CN"), "_dc": int(time.time() * 1000)}
        for name in ("serviceParam", "_group"):
            if param(name):
                params[name] = param(name)
        response = _get(session, ACCOUNT + "/longPolling/loginUrl", params=params)
        response.raise_for_status()
        payload = _json(response)
        if payload.get("code") != 0 or not payload.get("qr") or not payload.get("lp"):
            raise ValueError("无法获取小米登录二维码")
        qr = _get(session, payload["qr"])
        qr.raise_for_status()
        if not qr.content.startswith(b"\x89PNG\r\n\x1a\n") or len(qr.content) > 1024 * 1024:
            raise ValueError("小米二维码图片无效")
        lp = _safe_url(payload["lp"])
    except requests.RequestException as exc:
        raise ValueError("无法连接小米登录服务") from exc
    ttl = max(1, min(int(payload.get("timeout") or 300), 300))
    job_id = secrets.token_urlsafe(24)
    job = {"owner": user_id, "account_id": account_id, "display_name": display_name,
           "login_hint": login_hint, "state": "pending", "expires": time.time() + ttl,
           "qr": base64.b64encode(qr.content).decode("ascii"), "session": session, "lp": lp,
           "proxy": proxy_url}
    with _jobs_lock:
        for key, old in list(_jobs.items()):
            if old["expires"] + 300 < time.time():
                del _jobs[key]
        if sum(j["owner"] == user_id and j["state"] == "pending" for j in _jobs.values()) >= 3:
            raise ValueError("已有扫码登录正在进行，请稍后重试")
        _jobs[job_id] = job
    threading.Thread(target=_poll, args=(job_id,), daemon=True).start()
    return job_id


def _poll(job_id):
    with _jobs_lock:
        job = _jobs.get(job_id)
    if not job:
        return
    try:
        while time.time() < job["expires"]:
            with _jobs_lock:
                if job["state"] != "pending":
                    return
            try:
                response = _get(job["session"], job["lp"], timeout=35)
            except (requests.Timeout, requests.ConnectionError):
                time.sleep(1)
                continue
            if response.status_code != 200 or not response.content:
                time.sleep(1)
                continue
            payload = _json(response)
            if not payload.get("location"):
                time.sleep(1)
                continue
            _get(job["session"], payload["location"]).raise_for_status()
            header = cookie_header(job["session"])
            values = xiaomi_values(header)
            user_id = str(values.get("userId") or payload.get("userId") or "")
            if values.get("userId") and payload.get("userId") and values["userId"] != str(payload["userId"]):
                raise ValueError("小米扫码账号不一致")
            if not values.get("userId") and user_id:
                job["session"].cookies.set("userId", user_id, domain="i.mi.com", path="/")
                header = cookie_header(job["session"])
            if not user_id or not values.get("serviceToken"):
                raise ValueError("小米扫码登录未返回完整会话")
            xiaomi_share._get(header, "/find/v2/share/member/status/list", job["proxy"], token=0)
            try:
                profile = fetch_profile(job["session"], user_id)
            except (ValueError, requests.RequestException):
                profile = None
            if not job["display_name"]:
                try:
                    devices = xiaomi_share._get(header, "/find/v3/device/status/list", job["proxy"])
                    own = next((x for x in devices.get("familyInfo", []) if isinstance(x, dict) and str(x.get("userId")) == user_id), {})
                    job["display_name"] = str(own.get("nickname") or "")
                except (ValueError, TypeError):
                    pass
            with _jobs_lock:
                if job["state"] != "pending" or time.time() >= job["expires"]:
                    return
                account_id = _save_account(job, user_id, header, serialize(job["session"]))
                if profile:
                    tenant_store.save_xiaomi_profile(job["owner"], account_id, profile)
                job.update(state="success", saved_account_id=account_id,
                           message="" if profile else "账号已关联，但未能获取小米账号资料")
                job.pop("qr", None)
            try:
                import home_cache
                home_cache.refresh_lists(job["owner"], account_id)
            except Exception:
                pass
            return
        with _jobs_lock:
            if job["state"] == "pending":
                job["state"] = "expired"
    except Exception as exc:
        with _jobs_lock:
            if job["state"] == "pending":
                message = str(exc) if isinstance(exc, ValueError) else "扫码登录失败，请重新获取二维码并重试"
                job.update(state="error", message=message)


def _save_account(job, user_id, header, cookies_json):
    owner, target = job["owner"], job["account_id"]
    with tenant_store._db() as db:
        db.execute("BEGIN IMMEDIATE")
        accounts = db.execute("SELECT * FROM provider_accounts WHERE user_id=? AND provider='xiaomi'", (owner,)).fetchall()
        selected = next((a for a in accounts if a["id"] == target), None) if target else next(
            (a for a in accounts if xiaomi_values(a["cookie_text"]).get("userId") == user_id), None)
        if target and (not selected or xiaomi_values(selected["cookie_text"]).get("userId") != user_id):
            raise ValueError("扫码账号与原账号不一致")
        now = time.time()
        if selected:
            account_id = selected["id"]
            db.execute("UPDATE provider_accounts SET cookie_text=?,session_saved_at=? WHERE id=? AND user_id=?",
                       (header, now, account_id, owner))
        else:
            import uuid
            account_id = str(uuid.uuid4())
            db.execute("INSERT INTO provider_accounts(id,user_id,provider,display_name,login_hint,cookie_text,created_at,session_saved_at) VALUES(?,?,?,?,?,?,?,?)",
                       (account_id, owner, "xiaomi", job["display_name"] or "小米账号", job["login_hint"] or user_id, header, now, now))
        db.execute("INSERT INTO xiaomi_auth_sessions(account_id,cookies_json,updated_at) VALUES(?,?,?) "
                   "ON CONFLICT(account_id) DO UPDATE SET cookies_json=excluded.cookies_json,updated_at=excluded.updated_at",
                   (account_id, cookies_json, now))
    return account_id


def status(user_id, job_id, cancel=False):
    with _jobs_lock:
        job = _jobs.get(job_id)
        if not job or job["owner"] != user_id:
            return None
        if job["state"] == "pending" and time.time() >= job["expires"]:
            job["state"] = "expired"
            job.pop("qr", None)
        if cancel and job["state"] == "pending":
            job["state"] = "cancelled"
            job.pop("qr", None)
        result = {"state": job["state"], "expiresAt": int(job["expires"] * 1000)}
        if job["state"] == "pending":
            result["qr"] = job.get("qr")
        if job.get("message"):
            result["message"] = job["message"]
        if job.get("saved_account_id"):
            result["accountId"] = job["saved_account_id"]
        return result
