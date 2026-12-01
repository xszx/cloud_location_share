"""Renew a Xiaomi account from its authenticated browser profile when possible."""
import os
import threading
import time

import tenant_store
import xiaomi_auth
import xiaomi_share

_profile_lock = threading.Lock()


def _cookie_values(text):
    return dict(part.strip().split("=", 1) for part in text.split(";") if "=" in part)


def _browser_cookie(account, proxy_url):
    expected_id = _cookie_values(account.get("cookie_text", "")).get("userId")
    if not expected_id:
        raise xiaomi_share.SessionExpired("小米会话缺少用户 ID，请重新关联账号")
    account_profile = os.path.join(os.path.dirname(tenant_store.account_session_path(account["id"])), "xiaomi-profile")
    legacy_profile = os.path.join(tenant_store.DATA_DIR, "xiaomi-browser-profile")
    if os.path.isdir(account_profile):
        profile = account_profile
    elif tenant_store.xiaomi_profile_binding(account["id"]) == "legacy":
        profile = legacy_profile
    else:
        raise xiaomi_share.SessionExpired("小米登录已失效，账号未绑定浏览器会话，请重新登录")
    if not os.path.isdir(profile):
        raise xiaomi_share.SessionExpired("小米登录已失效，未找到可续期的浏览器会话，请重新登录")

    try:
        from playwright.sync_api import sync_playwright
        with sync_playwright() as playwright:
            options = {"channel": "chrome", "headless": True, "locale": "zh-CN", "timeout": 15000}
            if proxy_url:
                options["proxy"] = {"server": proxy_url}
            context = playwright.chromium.launch_persistent_context(profile, **options)
            try:
                def read_cookie():
                    cookies = context.cookies(xiaomi_share.BASE)
                    values = {c["name"]: c["value"] for c in cookies}
                    if values.get("userId") != expected_id:
                        raise xiaomi_share.SessionExpired("浏览器会话与小米账号不匹配，请重新关联账号")
                    return "; ".join("%s=%s" % (c["name"], c["value"]) for c in cookies)

                cookie = read_cookie()
                try:
                    xiaomi_share._get(cookie, "/find/v2/share/member/status/list", proxy_url, token=0)
                    return cookie
                except xiaomi_share.SessionExpired:
                    pass

                page = context.pages[0] if context.pages else context.new_page()
                page.goto(xiaomi_share.BASE + "/find/fe/sharer", wait_until="domcontentloaded", timeout=20000)
                deadline = time.monotonic() + 15
                while time.monotonic() < deadline:
                    page.wait_for_timeout(1000)
                    cookie = read_cookie()
                    try:
                        xiaomi_share._get(cookie, "/find/v2/share/member/status/list", proxy_url, token=0)
                        return cookie
                    except xiaomi_share.SessionExpired:
                        continue
                raise xiaomi_share.SessionExpired("小米账号需要重新登录或完成安全验证")
            finally:
                context.close()
    except xiaomi_share.SessionExpired:
        raise
    except Exception as exc:
        raise xiaomi_share.SessionExpired("无法自动续期小米会话，请检查浏览器是否正在使用该配置或重新登录") from exc


def call(account, operation, proxy_url=None):
    """Call an operation with the stored cookie; retry once after a confirmed 401."""
    original = account.get("cookie_text", "")
    try:
        return operation(original)
    except xiaomi_share.SessionExpired:
        pass
    with _profile_lock:
        current = tenant_store.account_by_id(account["id"])
        if not current or current["user_id"] != account["user_id"] or current["provider"] != "xiaomi":
            raise xiaomi_share.SessionExpired("小米账号已解除关联")
        latest = current.get("cookie_text", "")
        if latest != original:
            try:
                return operation(latest)
            except xiaomi_share.SessionExpired:
                pass
        stored_auth = tenant_store.xiaomi_auth_cookies(account["id"])
        if stored_auth:
            refreshed, cookies_json = xiaomi_auth.renew(stored_auth, _cookie_values(latest).get("userId"), proxy_url)
            result = operation(refreshed)
            if tenant_store.save_xiaomi_auth(account["user_id"], account["id"], latest, stored_auth, refreshed, cookies_json):
                _queue_refresh(account)
                return result
            current = tenant_store.account_by_id(account["id"])
            if not current or current["user_id"] != account["user_id"]:
                raise xiaomi_share.SessionExpired("小米账号已解除关联")
            return operation(current.get("cookie_text", ""))
        refreshed = _browser_cookie(current, proxy_url)
        if not tenant_store.replace_account_cookie_if_unchanged(account["id"], latest, refreshed):
            current = tenant_store.account_by_id(account["id"])
            if not current or current["user_id"] != account["user_id"]:
                raise xiaomi_share.SessionExpired("小米账号已解除关联")
            refreshed = current.get("cookie_text", "")
        else:
            _queue_refresh(account)
        return operation(refreshed)


def _queue_refresh(account):
    try:
        import home_cache
        home_cache.refresh_lists(account["user_id"], account["id"])
    except Exception:
        pass
