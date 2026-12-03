# -*- coding: utf-8 -*-
"""
vivo 云服务 · 查找设备 复刻（后端）

启动：
    python app.py
然后浏览器打开 http://127.0.0.1:8099/，使用系统账户登录后进入 /console

接口一览（全部转调 vivo_find.VivoFind）：
    GET  /api/status                 会话状态
    POST /api/login/start            启动浏览器登录（Playwright + 本机 Chrome）
    GET  /api/login/state            登录进度
    POST /api/login/import           手动粘贴 Cookie
    POST /api/login/clear            清除会话
    GET  /api/login/authorize-url    官方授权 / 登出 URL

    POST /api/passport/login         账号密码登录（AES+RSA 加密，10110 时需滑块）
    POST /api/passport/sms/send      短信验证码发送
    POST /api/passport/sms/login     短信验证码登录
    GET  /api/passport/captcha       顶象 sdkParams（前端渲染滑块）
    POST /api/passport/reset         重置 passport 会话

    GET  /api/devices?refresh=1      设备列表（含在线轮询）
    GET  /api/devicestatus           单设备状态（按类型走 phone/iot/family）
    GET  /api/extro                  能力探测
    POST /api/locate                 定位（operate + polling 全流程）
    GET  /api/track?emmcId=          轨迹
    GET  /api/history?emmcId=&cursor= 历史位置（分页）
    POST /api/command                operate 指令 / cancelClear / removeWearable / close
    POST /api/close                  关机
    POST /api/remove                 移除 IoT 设备
    POST /api/cancelclear            撤销清除
    POST /api/precheck               风险预检
    GET  /api/commands?emmcId=       指令记录
    GET  /api/pictures?emmcId=       远程拍照
    GET  /api/lostmsg?emmcId=        丢失模式留言
    GET  /api/snappassword?emmcId=   抓拍密码
    GET  /api/remind?emmcId=         在线提醒状态
    POST /api/remind/update          更新提醒联系人
    POST /api/remind/close           关闭在线提醒

    POST /api/auth/precheck          /findphone/auth 二次验证预检
    POST /api/auth/sendcode          sendVerifyCodeV2
    POST /api/auth/verifycode        checkVerifyCodeV2
    POST /api/auth/password          checkPasswordV2
    POST /api/auth/captcha/sdk       captcha/getSdkUrl
    POST /api/auth/captcha/verify    captcha/verify
    POST /api/auth/captcha/risk      checkRisk
    GET  /api/account                账号信息
    GET  /api/meta                   指令名表

    GET  /api/family/members         家庭成员（/share/web/* 密文通道）
    GET  /api/family/member?openid=  成员详情 + 位置提醒记录
    GET  /api/family/track?openid=   成员轨迹
    POST /api/family/remove          移除共享成员
    POST /api/family/child-device    指定「代表孩子位置」的设备

    GET  /api/share/sources          可分享的位置来源（share_link.LocationSource）
    GET  /api/share/targets          来源下可分享的目标
    GET  /api/share/location         目标当前位置（含 GCJ02 + 高德链接）
    GET  /api/share/link             分享链接（PC 出二维码 / 手机跳高德）
    GET  /api/share/qr?data=         二维码 SVG
"""
from __future__ import annotations

import json
import os
import sys
import threading
import time
import traceback
import uuid
from typing import Any, Dict
from urllib.parse import urlencode

from flask import Flask, g, jsonify, make_response, redirect, request, send_from_directory, session

import login_browser
import mock_api
import share_link
import vivo_find
import vivo_passport
import vivo_share
import xiaomi_share
import xiaomi_session
import xiaomi_auth
import home_cache
import huawei_cloud
import huawei_login
import tenant_store
from vivo_find import ApiError, SESSION, VivoFind
from vivo_share import SHARE

HERE = os.path.dirname(os.path.abspath(__file__))
WEB = os.path.join(HERE, "web")

app = Flask(__name__, static_folder=None)
app.secret_key = os.environ.get("VIVO_ENTRY_SECRET") or tenant_store.app_secret()
BROWSER_LOGIN_AVAILABLE = not sys.platform.startswith("linux")
api = VivoFind()


def _vivo_session_for_account(account: Dict[str, Any]):
    path = tenant_store.account_session_path(account["id"])
    active = vivo_find.Session(session_file=path, load=False)
    stored = tenant_store.vivo_auth_session(account["id"])
    raw = (stored or {}).get("auth_cookies_json") or ""
    if raw:
        try:
            cookies = json.loads(raw)
            if isinstance(cookies, list):
                active.cookies = cookies
                active.saved_at = (stored or {}).get("session_saved_at") or 0
                active.source = "database"
                return active
        except (TypeError, ValueError):
            pass
    active.load()
    if active.cookies:
        tenant_store.save_vivo_auth(account["user_id"], account["id"], active.cookies,
                                    saved_at=active.saved_at or None)
    return active


def _persist_active_vivo_session() -> bool:
    account = getattr(g, "active_account", None)
    user = getattr(g, "user", None)
    if not account or account.get("provider") != "vivo" or not user:
        return False
    return tenant_store.save_vivo_auth(user["id"], account["id"], SESSION.cookies,
                                       saved_at=SESSION.saved_at or None)


def _migrate_legacy_session():
    admin_name = os.environ.get("VIVO_ADMIN_USERNAME", "admin").strip() or "admin"
    admin = tenant_store.user_by_name(admin_name)
    if not admin or admin.get("role") != "admin":
        admins = [user for user in tenant_store.list_users() if user["role"] == "admin"]
        admin = tenant_store.user_by_id(admins[0]["id"]) if len(admins) == 1 else None
    if not admin:
        return
    accounts = tenant_store.list_accounts(admin["id"])
    vivo_accounts = [account for account in accounts if account["provider"] == "vivo"]
    if len(vivo_accounts) > 1:
        return
    account = vivo_accounts[0] if vivo_accounts else tenant_store.ensure_vivo_account(admin["id"])
    stored = tenant_store.vivo_auth_session(account["id"])
    if (stored or {}).get("auth_cookies_json"):
        return
    session_file = tenant_store.account_session_path(account["id"])
    if vivo_find.Session(session_file=session_file).has_login_cookie():
        return
    legacy = vivo_find.Session()
    if not legacy.has_login_cookie():
        return
    vivo_find.Session(session_file=session_file, load=False).save(legacy.cookies, source="legacy-session-migration")


_migrate_legacy_session()

CMD_NAMES = {
    1: "定位",
    2: "响铃（播放声音）",
    4: "锁定屏幕",
    5: "数据备份",
    6: "清除数据",
    9: "关闭丢失模式",
    16: "停止穿戴响铃",
    17: "上线提醒",
    19: "风险检查",
}


def ok(payload: Any = None, **extra):
    body = {"ok": True}
    if payload is not None:
        body["data"] = payload
    body.update(extra)
    return jsonify(body)


def fail(msg: str, code: Any = -1, **extra):
    body = {"ok": False, "code": code, "msg": msg}
    body.update(extra)
    return jsonify(body)


def call(fn, *args, **kwargs):
    try:
        return fn(*args, **kwargs), None
    except ApiError as exc:
        return None, exc
    except Exception as exc:  # noqa: BLE001
        traceback.print_exc()
        return None, ApiError("EXC", str(exc))


# --------------------------------------------------------------------------- #
# 静态页面
# --------------------------------------------------------------------------- #
@app.get("/")
def index():
    if session.get("site_user_id"):
        return redirect("/console")
    return send_from_directory(WEB, "entry.html")


@app.get("/api/site/setup-status")
def site_setup_status():
    return ok({"initialized": tenant_store.has_users()})


@app.post("/api/site/initialize")
def site_initialize():
    body = request.get_json(silent=True) or {}
    username = str(body.get("username") or "").strip()
    password = str(body.get("password") or "")
    if not username or len(username) > 64:
        return fail("账号不能为空且不能超过 64 个字符")
    if len(password) < 8:
        return fail("密码至少需要 8 位")
    try:
        user = tenant_store.initialize_admin(username, password)
    except ValueError as exc:
        return fail(str(exc), 409)
    session.clear()
    session["site_user_id"] = user["id"]
    account = tenant_store.ensure_vivo_account(user["id"])
    session["active_account_id"] = account["id"]
    return ok({"redirect": "/console", "user": {"username": user["username"], "role": user["role"]}})


@app.post("/api/site/login")
def site_login():
    body = request.get_json(silent=True) or {}
    user = tenant_store.authenticate((body.get("username") or "").strip(),
                                     str(body.get("password") or ""))
    if not user:
        return fail("账号或密码错误", 401)
    session.clear()
    session["site_user_id"] = user["id"]
    account = tenant_store.ensure_vivo_account(user["id"])
    session["active_account_id"] = account["id"]
    return ok({"redirect": "/console", "user": {"username": user["username"], "role": user["role"]}})


@app.post("/api/site/logout")
def site_logout():
    session.clear()
    return ok({"redirect": "/"})


@app.get("/api/site/me")
def site_me():
    user = getattr(g, "user", None)
    return ok({"username": user["username"], "role": user["role"]})


@app.get("/console")
@app.get("/index.html")
def console():
    user = getattr(g, "user", None)
    if not user:
        return redirect("/")
    with open(os.path.join(WEB, "index.html"), "r", encoding="utf-8") as fh:
        page = fh.read()
    admin = ('<button id="btnWholeAdmin" class="ghost" onclick="location.href=\'/admin\'">整站管理</button>'
             if user["role"] == "admin" else "")
    return make_response(page.replace("<!-- SERVER_ADMIN_ACTION -->", admin))


@app.get("/admin")
@app.get("/admin.html")
def admin_page():
    user = getattr(g, "user", None)
    if not user or user["role"] != "admin":
        return redirect("/console" if user else "/")
    return send_from_directory(WEB, "admin.html")


@app.get("/<path:name>")
def static_files(name: str):
    if name in ("index.html", "console"):
        return console()
    full = os.path.join(WEB, name)
    if os.path.isfile(full):
        return send_from_directory(WEB, name)
    return send_from_directory(WEB, "entry.html"), 404


# --------------------------------------------------------------------------- #
# 会话 / 登录
# --------------------------------------------------------------------------- #
@app.get("/api/status")
def status():
    info = SESSION.snapshot()
    logged = bool(info["has_login_cookie"])
    note = ""
    with tenant_store._db() as db:
        has_cache = bool(db.execute("SELECT 1 FROM home_cache WHERE user_id=? AND fetched_at>0 LIMIT 1", (g.user["id"],)).fetchone())
    return ok(info, logged=logged, note=note,
              hasXiaomiAccounts=any(a["provider"] == "xiaomi" and a.get("cookie_text")
                                    for a in tenant_store.list_accounts(g.user["id"])),
              hasHuaweiAccounts=any(a["provider"] == "huawei" and a.get("cookie_text")
                                    for a in tenant_store.list_accounts(g.user["id"])),
              hasVivoAccounts=any(a["provider"] == "vivo" and
                                  _vivo_session_for_account(a).has_login_cookie()
                                  for a in tenant_store.list_accounts(g.user["id"])),
              hasCachedAccounts=has_cache,
              browserLoginAvailable=BROWSER_LOGIN_AVAILABLE,
              user={"id": g.user["id"], "username": g.user["username"], "role": g.user["role"]},
              activeAccountId=session.get("active_account_id"),
              base=vivo_find.BASE, origin=vivo_find.ORIGIN)


@app.post("/api/login/start")
def login_start():
    if not BROWSER_LOGIN_AVAILABLE:
        return fail("Linux 服务端不支持启动本机浏览器登录，请使用账号密码、短信或导入 Cookie", 403)
    body = request.get_json(silent=True) or {}
    headless = bool(body.get("headless", False))
    timeout = int(body.get("timeout", 300))
    account = tenant_store.get_account(g.user["id"], session.get("active_account_id", ""))
    if not account or account["provider"] != "vivo":
        return fail("请先选择一个 vivo 账户", 400)
    profile = os.path.join(os.path.dirname(tenant_store.account_session_path(account["id"])), "chrome-profile")
    st = login_browser.start(headless=headless, timeout_sec=timeout, profile_dir=profile,
                             session_file=tenant_store.account_session_path(account["id"]),
                             state_key=account["id"])
    return ok(st)


@app.get("/api/login/state")
def login_state():
    st = login_browser.state(session.get("active_account_id", "default"))
    if st.get("step") == "done":
        SESSION.load()
        if session.get("browser_refresh_stamp") != st.get("finished_at"):
            session["browser_refresh_stamp"] = st.get("finished_at")
            account_info = api.query_account() if SESSION.has_login_cookie() else {}
            if str(account_info.get("code")) == "0":
                _persist_active_vivo_session()
                _refresh_account_after_login(g.user["id"], g.active_account["id"])
    return ok(st)


@app.post("/api/login/import")
def login_import():
    body = request.get_json(silent=True) or {}
    raw = body.get("cookies") or ""
    try:
        n = SESSION.importer(raw)
    except Exception as exc:  # noqa: BLE001
        return fail("Cookie 解析失败：%s" % exc)
    if not n:
        return fail("没有解析到任何 Cookie")
    d = api.query_account()
    if str(d.get("code")) == "0":
        _persist_active_vivo_session()
        _refresh_account_after_login(g.user["id"], g.active_account["id"])
    return ok(
        {"count": n, "account_code": d.get("code"), "account_msg": d.get("msg")},
        logged=d.get("code") == 0,
    )


@app.post("/api/login/clear")
def login_clear():
    SESSION.save([], source="cleared")
    _persist_active_vivo_session()
    return ok({"count": 0})


@app.get("/api/account")
def account():
    d = api.query_account()
    return ok(d)


@app.get("/api/login/authorize-url")
def authorize_url():
    return ok(
        {
            "authorize": vivo_find.PASSPORT_AUTHORIZE,
            "logout": vivo_find.PASSPORT_LOGOUT,
        }
    )


# --------------------------------------------------------------------------- #
# passport HTTP 登录（密码 / 短信 + 顶象滑块 ticket）
# --------------------------------------------------------------------------- #
_passport_lock = threading.Lock()
_passport_clients: Dict[str, Any] = {}


def _passport_client():
    account_id = session.get("active_account_id", "default")
    if account_id not in _passport_clients:
        _passport_clients[account_id] = vivo_passport.PassportClient()
    return _passport_clients[account_id]


def _passport_apply(result: Dict[str, Any]):
    """登录成功后把 Cookie 落到本地会话，并回写查询结果"""
    fin = _passport_client().finish(result)
    if fin.get("cookies"):
        SESSION.save(fin["cookies"], source="passport-http")
    acct = api.query_account()
    if str(acct.get("code")) == "0":
        _persist_active_vivo_session()
        _refresh_account_after_login(g.user["id"], g.active_account["id"])
    return ok(
        {
            "login": {k: result.get(k) for k in ("code", "msg", "i18n")},
            "finish": {k: fin.get(k) for k in ("ok", "multiDomain", "setOk", "setFail", "names")},
            "account_code": acct.get("code"),
            "account_msg": acct.get("msg"),
        },
        logged=acct.get("code") == 0,
    )


@app.post("/api/passport/login")
def passport_login():
    """账号密码登录；code=10110 时返回 need_slider，前端用顶象 SDK 取 ticket 后重试"""
    body = request.get_json(silent=True) or {}
    account = (body.get("account") or "").strip()
    password = body.get("password") or ""
    if not account or not password:
        return fail("请填写账号和密码")
    with _passport_lock:
        res = _passport_client().login_password(
            account,
            password,
            area_code=body.get("areaCode") or "86",
            ticket=body.get("ticket") or "",
            random_num=body.get("randomNum") or "",
            const_id=body.get("constID") or "",
        )
    if res.get("code") != 0:
        return ok(
            {
                "code": res.get("code"),
                "msg": res.get("msg"),
                "need_slider": bool(res.get("need_slider")),
                "scene": "accountLogin",
            },
            logged=False,
        )
    return _passport_apply(res)


@app.post("/api/passport/sms/send")
def passport_sms_send():
    body = request.get_json(silent=True) or {}
    phone = (body.get("phone") or "").strip()
    if not phone:
        return fail("请填写手机号")
    with _passport_lock:
        res = _passport_client().sms_send(
            phone,
            area_code=body.get("areaCode") or "86",
            ticket=body.get("ticket") or "",
            random_num=body.get("randomNum") or "",
            const_id=body.get("constID") or "",
        )
    return ok(
        {
            "code": res.get("code"),
            "msg": res.get("msg"),
            "need_slider": bool(res.get("need_slider")),
            "scene": "smsLogin",
        },
        sent=res.get("code") == 0,
    )


@app.post("/api/passport/sms/login")
def passport_sms_login():
    body = request.get_json(silent=True) or {}
    phone = (body.get("phone") or "").strip()
    code = (body.get("code") or "").strip()
    if not phone or not code:
        return fail("请填写手机号和验证码")
    with _passport_lock:
        res = _passport_client().sms_login(
            phone,
            code,
            area_code=body.get("areaCode") or "86",
            ticket=body.get("ticket") or "",
            random_num=body.get("randomNum") or "",
            const_id=body.get("constID") or "",
        )
    if res.get("code") != 0:
        return ok(
            {
                "code": res.get("code"),
                "msg": res.get("msg"),
                "need_slider": bool(res.get("need_slider")),
                "scene": "smsLogin",
            },
            logged=False,
        )
    return _passport_apply(res)


@app.get("/api/passport/captcha")
def passport_captcha():
    """返回构造 VivoCaptcha 所需的 sdkParams（前端用它渲染顶象滑块）"""
    scene = request.args.get("scene") or "smsLogin"
    return ok(
        {
            "sdkUrl": vivo_passport.CAPTCHA_SDK_URL,
            "params": vivo_passport.captcha_params(scene),
        }
    )


@app.post("/api/passport/reset")
def passport_reset():
    with _passport_lock:
        _passport_clients[session.get("active_account_id", "default")] = vivo_passport.PassportClient()
    return ok({"reset": True})


# --------------------------------------------------------------------------- #
# 设备
# --------------------------------------------------------------------------- #
@app.get("/api/home/cache/<kind>")
def home_cached(kind):
    if kind not in ("devices", "family"):
        return fail("未知列表类型", 404)
    return ok(home_cache.cached(g.user["id"], kind))


@app.put("/api/home/remark")
def home_remark():
    body = request.get_json(silent=True) or {}
    try:
        remark = home_cache.set_remark(g.user["id"], str(body.get("accountId") or ""),
                                       str(body.get("kind") or ""), str(body.get("targetId") or ""),
                                       body.get("remark", ""))
        return ok({"remark": remark})
    except ValueError as exc:
        return fail(str(exc))


@app.post("/api/home/refresh")
def home_refresh():
    body = request.get_json(silent=True) or {}
    kind = str(body.get("kind") or "")
    account_id = str(body.get("accountId") or "")
    target_id = str(body.get("targetId") or "")
    if kind not in home_cache.KINDS:
        return fail("未知任务类型")
    if kind in ("devices", "family"):
        accounts = tenant_store.list_accounts(g.user["id"])
        if account_id:
            accounts = [a for a in accounts if a["id"] == account_id]
    else:
        account = tenant_store.get_account(g.user["id"], account_id)
        accounts = [account] if account else []
    if not accounts:
        return fail("账户不存在")
    jobs = []
    for account in accounts:
        if account["provider"] in ("xiaomi", "huawei") and not account.get("cookie_text"):
            continue
        if account["provider"] == "vivo" and not DEMO and not _vivo_session_for_account(account).has_login_cookie():
            continue
        try:
            jobs.append(home_cache.schedule(g.user["id"], account, kind, target_id, passive=False))
        except ValueError as exc:
            return fail(str(exc))
    return ok({"jobs": jobs})


@app.get("/api/home/tasks")
def home_tasks():
    ids = [x for x in request.args.get("ids", "").split(",") if x]
    return ok({"jobs": home_cache.job_status(g.user["id"], ids)})


@app.get("/api/home/xiaomi/<kind>")
def xiaomi_home(kind):
    if kind not in ("devices", "family"):
        return fail("未知列表类型", 404)
    items, errors = [], []
    for account in tenant_store.list_accounts(g.user["id"]):
        if account["provider"] != "xiaomi":
            continue
        try:
            _, proxy = tenant_store.next_proxy()
            if kind == "devices":
                rows = xiaomi_session.call(account, lambda cookie: xiaomi_share.devices_raw(cookie, proxy), proxy)
                items.extend(xiaomi_share.normalize_device(row, account["id"]) for row in rows if row.get("fid"))
            else:
                rows = xiaomi_session.call(account, lambda cookie: xiaomi_share.family_raw(cookie, proxy), proxy)
                items.extend(xiaomi_share.normalize_member(row, account["id"]) for row in rows
                             if isinstance(row.get("userInfo"), dict) and row["userInfo"].get("userId") is not None)
        except ValueError as exc:
            errors.append({"account": account["display_name"], "message": str(exc)})
    return ok({"items": items, "errors": errors})


@app.get("/api/home/xiaomi/member")
def xiaomi_home_member():
    account = tenant_store.get_account(g.user["id"], request.args.get("accountId", ""))
    user_id = request.args.get("userId", "").strip()
    if not account or account["provider"] != "xiaomi" or not user_id:
        return fail("账号或成员不存在", 404)
    try:
        _, proxy = tenant_store.next_proxy()
        row = xiaomi_session.call(account, lambda cookie: xiaomi_share.member_status(
            cookie, user_id, proxy, refresh=request.args.get("refresh") == "1"), proxy)
        return ok({"member": xiaomi_share.normalize_member(row, account["id"])})
    except ValueError as exc:
        return fail(str(exc))


@app.get("/api/devices")
def devices():
    full = request.args.get("full", "0") == "1"
    d, err = call(api.devices_all) if full else call(api.devices, 0)
    if err:
        return fail(err.msg, err.code)
    payload = d.get("data") or {}
    return ok(payload, code=d.get("code"), msg=d.get("msg"), raw=d)


@app.get("/api/devicestatus")
def devicestatus():
    emmc = request.args.get("emmcId", "")
    imei = request.args.get("imei", "")
    round_no = int(request.args.get("round") or 0)
    d, err = call(api.devices, 0)
    if err:
        return fail(err.msg, err.code)
    payload = d.get("data") or {}
    dev = pick(flatten_devices(payload), emmc, imei)
    if not dev:
        return fail("设备不存在")
    st, err = call(api.devicestatus_any, dev, round_no)
    if err:
        return fail(err.msg, err.code)
    return ok(st)


@app.get("/api/extro")
def extro():
    emmc = request.args.get("emmcId", "")
    imei = request.args.get("imei", "")
    dev, rerr = resolve_device(emmc, imei)
    if dev is None:
        return fail_from(rerr)
    d, err = call(api.extro_info_any, dev)
    if err:
        return fail(err.msg, err.code)
    return ok(d)


def flatten_devices(payload: Dict[str, Any]) -> list:
    """把 devices 响应里的四类设备展平，并给家庭共享设备补 memberOpenid"""
    devs = list(payload.get("myDevices") or []) + list(payload.get("iotDevices") or [])
    for group in payload.get("memberDeviceListResults") or []:
        owner = group.get("memberOpenid") or group.get("openid") or ""
        for dev in group.get("devices") or []:
            if owner and not dev.get("memberOpenid"):
                dev = dict(dev)
                dev["memberOpenid"] = owner
                dev["_family"] = True
            devs.append(dev)
    devs += list(payload.get("myUnopenedDevices") or [])
    for dev in devs:
        dev.setdefault("_kind", VivoFind.kind(dev))
    return devs


def pick(devs, emmc: str, imei: str):
    for dev in devs:
        if emmc and dev.get("emmcId") == emmc:
            return dev
        if imei and dev.get("imei") == imei:
            return dev
    return None


def resolve_device(emmc: str = "", imei: str = ""):
    """取设备；失败时返回 (None, ApiError)，保留上游错误码

    原来只返回 msg 字符串，会把 21005（登录失效）压成 -1，
    前端 api() 就没法触发「重新登录」逻辑。
    """
    obj, err = call(api.devices, 0)
    if err:
        return None, err
    payload = obj.get("data") or {}
    dev = pick(flatten_devices(payload), emmc, imei)
    if not dev:
        return None, ApiError(-1, "设备不存在，请刷新设备列表")
    return dev, None


def fail_from(err: ApiError):
    return fail(err.msg, err.code)


# --------------------------------------------------------------------------- #
# 定位（operate cmdType=1 + polling 轮询）
# --------------------------------------------------------------------------- #
@app.post("/api/locate")
def locate():
    body = request.get_json(silent=True) or {}
    emmc = body.get("emmcId", "")
    imei = body.get("imei", "")
    max_polls = int(body.get("maxPolls", 30))
    dev, rerr = resolve_device(emmc, imei)
    if dev is None:
        return fail_from(rerr)

    start, err = call(api.operate_any, dev, 1)
    if err:
        return fail(err.msg, err.code)

    code = start.get("code")
    data = start.get("data") or {}
    result: Dict[str, Any] = {
        "device": {k: dev.get(k) for k in ("emmcId", "imei", "model", "deviceName", "version")},
        "start": start,
        "polls": [],
        "rounds": 0,
    }
    if code != 0:
        result["error"] = {"code": code, "msg": start.get("msg") or "发起定位失败"}
        return ok(result)

    pre = data.get("preLocation")
    if pre and pre.get("longitude"):
        result["position"] = {
            "longitude": pre.get("longitude"),
            "latitude": pre.get("latitude"),
            "time": pre.get("time"),
            "locationDesc": pre.get("locationDesc"),
            "offline": True,
            "serverTime": data.get("serverTime"),
        }

    cmd_id = data.get("cmdId")
    round_no = 0
    last: Dict[str, Any] = {}
    for _ in range(max_polls):
        poll, err = call(api.polling_any, dev, cmd_id, round_no)
        if err:
            result["polls"].append({"error": err.msg, "code": err.code})
            break
        last = poll
        pdata = poll.get("data") or {}
        result["polls"].append(
            {
                "round": pdata.get("round"),
                "execStatus": pdata.get("execStatus"),
                "errorCode": pdata.get("errorCode"),
                "interval": pdata.get("interval"),
            }
        )
        result["rounds"] += 1
        exec_status = int(pdata.get("execStatus") or 0)
        if exec_status == 2:
            loc = pdata.get("location") or {}
            result["position"] = {
                "longitude": loc.get("longitude"),
                "latitude": loc.get("latitude"),
                "time": loc.get("time"),
                "locationDesc": loc.get("locationDesc"),
                "offline": False,
            }
            result["signalInfo"] = pdata.get("signalInfo") or {}
            result["batteryInfo"] = pdata.get("batteryInfo") or {}
            if pdata.get("smsPermission") is False:
                result["smsPermissionDenied"] = True
            break
        nxt = pdata.get("round")
        if nxt in (None, -1):
            if pdata.get("preLocation"):
                pre = pdata["preLocation"]
                if pre.get("longitude"):
                    result["position"] = {
                        "longitude": pre.get("longitude"),
                        "latitude": pre.get("latitude"),
                        "time": pre.get("time"),
                        "locationDesc": pre.get("locationDesc"),
                        "offline": True,
                        "serverTime": pdata.get("serverTime"),
                    }
            result["finalStatus"] = exec_status
            result["finalErrorCode"] = pdata.get("errorCode")
            break
        wait = float(pdata.get("interval") or 1)
        round_no = nxt
        time.sleep(min(wait, 5.0))
    result["last"] = last
    return ok(result)


# --------------------------------------------------------------------------- #
# 轨迹 / 历史
# --------------------------------------------------------------------------- #
@app.get("/api/track")
def track():
    emmc = request.args.get("emmcId", "")
    imei = request.args.get("imei", "")
    dev, rerr = resolve_device(emmc, imei)
    if dev is None:
        return fail_from(rerr)
    d, err = call(api.track_any, dev)
    if err:
        return fail(err.msg, err.code)
    data = d.get("data") or {}
    pts = data.get("locationList") or []
    # 官方前端会 reverse()，把最新放到末尾
    pts = list(reversed(pts))
    return ok({"points": pts, "raw": d})


@app.get("/api/history")
def history():
    emmc = request.args.get("emmcId", "")
    imei = request.args.get("imei", "")
    cursor = int(request.args.get("cursor") or 0)
    page_size = int(request.args.get("pageSize") or 100)
    dev, rerr = resolve_device(emmc, imei)
    if dev is None:
        return fail_from(rerr)
    d, err = call(api.history_any, dev, cursor, page_size)
    if err:
        return fail(err.msg, err.code)
    return ok(d)


# --------------------------------------------------------------------------- #
# 指令
# --------------------------------------------------------------------------- #
@app.post("/api/command")
def command():
    body = request.get_json(silent=True) or {}
    emmc = body.get("emmcId", "")
    imei = body.get("imei", "")
    raw_type = body.get("cmdType", None)
    cmd_type = 0 if raw_type in ("close", 0, "0") else int(raw_type or -1)
    action = body.get("action") or ""
    # 关机的 cmdType 是 0（不是合法 operate 指令），官方走 /findphone/closeDevice。
    # 前端可能只传 cmdType=0 / "close"，这里统一改写成 action="close"。
    if cmd_type == 0 and not action:
        action = "close"
    sequence_no = body.get("sequenceNo") or ""
    extra = body.get("extra") or {}
    dev, rerr = resolve_device(emmc, imei)
    if dev is None:
        return fail_from(rerr)
    if cmd_type < 0 and not action:
        return fail("缺少 cmdType")

    # ---- 非 operate 类的特殊动作 ----
    if action == "cancelClear":
        d, err = call(api.cancel_clear, dev, sequence_no)
    elif action == "removeWearable":
        d, err = call(api.remove_iot, dev, sequence_no)
    elif action == "close":
        d, err = call(api.close_device, dev, sequence_no)
    else:
        if cmd_type < 0:
            return fail("缺少 cmdType")
        params: Dict[str, Any] = {"operateVersion": 1}
        if sequence_no:
            params["sequenceNo"] = sequence_no
        for k in ("returnTel", "returnMsg", "smsNotice", "nationCode", "ticket", "constID"):
            if k == "ticket" or k == "constID":
                if body.get(k):
                    params[k] = body[k]
                continue
            if k in extra:
                params[k] = extra[k]
        d, err = call(api.operate_any, dev, cmd_type, **params)
    if err:
        return fail(err.msg, err.code)
    return ok(
        {
            "code": d.get("code"),
            "msg": d.get("msg"),
            # 403 的验证要素（needIdentityVerification / sequenceNo ...）在 data 里，
            # 摊到顶层，前端弹验证框时直接取，不用再翻 raw。
            "data": d.get("data") or {},
            "cmdId": (d.get("data") or {}).get("cmdId"),
            "cmdType": cmd_type,
            "action": action,
            "kind": VivoFind.kind(dev),
            "cmdName": CMD_NAMES.get(cmd_type, action or str(cmd_type)),
            "raw": d,
        }
    )


@app.post("/api/close")
def close_phone():
    body = request.get_json(silent=True) or {}
    dev, rerr = resolve_device(body.get("emmcId", ""), body.get("imei", ""))
    if dev is None:
        return fail_from(rerr)
    d, err = call(api.close_device, dev, body.get("sequenceNo") or "")
    if err:
        return fail(err.msg, err.code)
    return ok(d)


@app.post("/api/remove")
def remove_wearable():
    """移除 IoT 设备（手表 / 耳机）"""
    body = request.get_json(silent=True) or {}
    dev, rerr = resolve_device(body.get("emmcId", ""), body.get("imei", ""))
    if dev is None:
        return fail_from(rerr)
    if VivoFind.kind(dev) != "iot":
        return fail("仅 IoT 设备支持移除")
    d, err = call(api.remove_iot, dev, body.get("sequenceNo") or "")
    if err:
        return fail(err.msg, err.code)
    return ok(d)


@app.post("/api/cancelclear")
def cancel_clear():
    body = request.get_json(silent=True) or {}
    dev, rerr = resolve_device(body.get("emmcId", ""), body.get("imei", ""))
    if dev is None:
        return fail_from(rerr)
    d, err = call(api.cancel_clear, dev, body.get("sequenceNo") or "")
    if err:
        return fail(err.msg, err.code)
    return ok(d)


# --------------------------------------------------------------------------- #
# 在线提醒（上线通知）
# --------------------------------------------------------------------------- #
@app.get("/api/remind")
def remind_get():
    dev, rerr = resolve_device(request.args.get("emmcId", ""), request.args.get("imei", ""))
    if dev is None:
        return fail_from(rerr)
    d, err = call(api.remind_info, dev)
    if err:
        return fail(err.msg, err.code)
    return ok(d)


@app.post("/api/remind/close")
def remind_close():
    body = request.get_json(silent=True) or {}
    dev, rerr = resolve_device(body.get("emmcId", ""), body.get("imei", ""))
    if dev is None:
        return fail_from(rerr)
    d, err = call(api.remind_close, dev)
    if err:
        return fail(err.msg, err.code)
    return ok(d)


@app.post("/api/remind/update")
def remind_update():
    """更新提醒联系人。contactType: 0=电话 1=邮箱"""
    body = request.get_json(silent=True) or {}
    dev, rerr = resolve_device(body.get("emmcId", ""), body.get("imei", ""))
    if dev is None:
        return fail_from(rerr)
    params = {}
    for k in ("contactInformation", "contactType", "nationCode"):
        if body.get(k) is not None:
            params[k] = body[k]
    if not params:
        return fail("缺少联系人参数")
    d, err = call(api.remind_update, dev, **params)
    if err:
        return fail(err.msg, err.code)
    return ok(d)


@app.post("/api/precheck")
def precheck():
    """指令风险预检：0 = 直接执行；403 = 需要二次验证（返回 sequenceNo 等）"""
    body = request.get_json(silent=True) or {}
    cmd_type = int(body.get("cmdType") or 0)
    dev, rerr = resolve_device(body.get("emmcId", ""), body.get("imei", ""))
    if dev is None:
        return fail_from(rerr)
    d, err = call(api.operate_check_any, dev, cmd_type)
    if err:
        return fail(err.msg, err.code)
    return ok({"code": d.get("code"), "msg": d.get("msg"), "data": d.get("data") or {}})


@app.get("/api/commands")
def commands():
    dev, rerr = resolve_device(request.args.get("emmcId", ""), request.args.get("imei", ""))
    if dev is None:
        return fail_from(rerr)
    d, err = call(api.commands_any, dev)
    if err:
        return fail(err.msg, err.code)
    return ok(d)


@app.get("/api/pictures")
def pictures():
    dev, rerr = resolve_device(request.args.get("emmcId", ""), request.args.get("imei", ""))
    if dev is None:
        return fail_from(rerr)
    d, err = call(api.pictures_any, dev)
    if err:
        return fail(err.msg, err.code)
    return ok(d)


@app.get("/api/lostmsg")
def lostmsg():
    dev, rerr = resolve_device(request.args.get("emmcId", ""), request.args.get("imei", ""))
    if dev is None:
        return fail_from(rerr)
    d, err = call(api.lost_msg_any, dev)
    if err:
        return fail(err.msg, err.code)
    return ok(d)


@app.get("/api/snappassword")
def snappassword():
    dev, rerr = resolve_device(request.args.get("emmcId", ""), request.args.get("imei", ""))
    if dev is None:
        return fail_from(rerr)
    d, err = call(api.snap_password_any, dev)
    if err:
        return fail(err.msg, err.code)
    return ok(d)


# --------------------------------------------------------------------------- #
# 二次验证
# --------------------------------------------------------------------------- #
@app.post("/api/auth/precheck")
def auth_precheck():
    body = request.get_json(silent=True) or {}
    dev, rerr = resolve_device(body.get("emmcId", ""), body.get("imei", ""))
    if dev is None:
        return fail_from(rerr)
    d, err = call(api.auth_precheck_any, dev)
    if err:
        return fail(err.msg, err.code)
    return ok({"code": d.get("code"), "data": d.get("data") or {}, "raw": d})


@app.post("/api/auth/sendcode")
def auth_sendcode():
    body = request.get_json(silent=True) or {}
    seq = body.get("sequenceNo") or ""
    account_type = int(body.get("accountType") or 1)
    if not seq:
        return fail("缺少 sequenceNo")
    d, err = call(api.send_verify_code, seq, account_type)
    if err:
        return fail(err.msg, err.code)
    return ok(d)


@app.post("/api/auth/verifycode")
def auth_verifycode():
    body = request.get_json(silent=True) or {}
    dev = None
    if body.get("emmcId"):
        dev, _rerr = resolve_device(body.get("emmcId", ""), body.get("imei", ""))
    d, err = call(
        api.check_verify_code,
        body.get("sequenceNo") or "",
        body.get("verifyCode") or "",
        int(body.get("accountType") or 1),
        body.get("ticket") or "",
        body.get("constID") or "",
        dev,
    )
    if err:
        return fail(err.msg, err.code)
    return ok(d)


@app.post("/api/auth/password")
def auth_password():
    body = request.get_json(silent=True) or {}
    dev = None
    if body.get("emmcId"):
        dev, _rerr = resolve_device(body.get("emmcId", ""), body.get("imei", ""))
    d, err = call(
        api.check_password,
        body.get("sequenceNo") or "",
        body.get("password") or "",
        body.get("ticket") or "",
        body.get("constID") or "",
        dev,
    )
    if err:
        return fail(err.msg, err.code)
    return ok(d)


@app.post("/api/auth/captcha/sdk")
def captcha_sdk():
    body = request.get_json(silent=True) or {}
    seq = body.get("sequenceNo") or vivo_find.new_uuid()
    d, err = call(api.captcha_sdk, seq)
    if err:
        return fail(err.msg, err.code)
    payload = d.get("data") or {}
    if isinstance(payload.get("url"), str):
        try:
            payload["url"] = json.loads(payload["url"])
        except Exception:
            pass
    return ok({"sequenceNo": seq, "data": payload, "raw": d})


@app.post("/api/auth/captcha/verify")
def captcha_verify():
    body = request.get_json(silent=True) or {}
    d, err = call(
        api.captcha_verify,
        body.get("sequenceNo") or "",
        body.get("ticket") or "",
        body.get("constID") or "",
    )
    if err:
        return fail(err.msg, err.code)
    return ok(d)


@app.post("/api/auth/captcha/risk")
def captcha_risk():
    body = request.get_json(silent=True) or {}
    d, err = call(api.check_risk, body.get("sliderNo") or "")
    if err:
        return fail(err.msg, err.code)
    return ok(d)


# --------------------------------------------------------------------------- #
# 家庭位置共享（/share/web/*，MaodunCipher 密文通道）
# --------------------------------------------------------------------------- #
def family_devices_by_owner():
    """按 memberOpenid 归组「家庭共享设备」

    官方把家人共享给我的设备放在 ``memberDeviceListResults[{memberOpenid, devices}]``；
    同一个人在 /share/web 里用 openid 标识，两边可以对齐。
    """
    out: Dict[str, list] = {}
    obj, err = call(api.devices, 0)
    if err:
        return out, err
    payload = obj.get("data") or {}
    for group in payload.get("memberDeviceListResults") or []:
        owner = group.get("memberOpenid") or group.get("openid") or ""
        if not owner:
            continue
        for dev in group.get("devices") or []:
            if not isinstance(dev, dict):
                continue
            item = dict(dev)
            item["memberOpenid"] = owner
            item["_family"] = True
            item["kind"] = VivoFind.kind(item)
            out.setdefault(owner, []).append(item)
    return out, None


@app.get("/api/family/members")
def family_members():
    """家庭成员 + 位置共享状态

    主接口是 ``POST /share/web/contact/queryAllContacts``；但如果该账号没开通
    「共享位置」，这里退化成「只用设备列表里的家庭共享设备」拼一份名单，
    保证「家庭」标签页仍然能看到成员和他们的设备。
    """
    dev_map, derr = family_devices_by_owner()
    if derr:
        return fail_from(derr)

    init, _ = call(SHARE.web_init)
    role = ((init or {}).get("data") or {}).get("accountRole")

    raw, serr = call(SHARE.contacts)
    members = []
    share_ok = False
    if not serr and (raw or {}).get("code") == 0:
        share_ok = True
        members = vivo_share.normalize_members((raw or {}).get("data") or {})
    elif serr and serr.code in (21005, "EXC"):
        return fail_from(serr)

    seen = {m["openid"] for m in members if m.get("openid")}
    # 设备列表里有、共享名单里没有的成员也补上（例如对方只共享了设备）
    for openid, devs in dev_map.items():
        if openid in seen:
            continue
        members.append(
            {
                "openid": openid,
                "nickname": (devs[0].get("deviceName") or "家人"),
                "remark": "",
                "avatar": "",
                "relationship": 0,
                "sharedBy": None,
                "sharedByText": "仅共享设备",
                "sharedToMe": True,
                "online": devs[0].get("online"),
                "onlineText": "在线" if str(devs[0].get("online")) in ("1", "True")
                else "离线",
                "location": {
                    "longitude": (devs[0].get("location") or {}).get("longitude"),
                    "latitude": (devs[0].get("location") or {}).get("latitude"),
                    "time": (devs[0].get("location") or {}).get("time"),
                    "locationDesc": (devs[0].get("location") or {}).get("locationDesc") or "",
                    "hasLocation": bool((devs[0].get("location") or {}).get("longitude")),
                },
                "supportGeofence": None,
                "hasIdentifyDevice": None,
                "accountRole": None,
                "hasGuard": None,
            }
        )

    for m in members:
        m["devices"] = dev_map.get(m.get("openid"), [])

    return ok(
        {
            "accountRole": role,
            "shareEnabled": share_ok,
            "members": members,
        },
        code=(raw or {}).get("code"),
        msg=(raw or {}).get("msg"),
    )


@app.get("/api/family/member")
def family_member():
    """单个成员：位置 + 设备 + 位置提醒记录"""
    openid = request.args.get("openid", "").strip()
    if not openid:
        return fail("缺少 openid")

    d, err = call(SHARE.contact, openid)
    dev_map, derr = family_devices_by_owner()
    if derr:
        return fail_from(derr)

    member: Dict[str, Any] = {}
    if err:
        return fail_from(err)
    if (d or {}).get("code") != 0:
        # 服务端明确报错（target 为空 / 成员不存在等），别假装成功
        return fail(
            (d or {}).get("msg") or "成员详情获取失败",
            (d or {}).get("code"),
        )
    payload = (d or {}).get("data") or {}
    # querySingleContacts 把成员字段摊在 data 顶层
    if "shareInfo" in payload or "lastLocation" in payload:
        member = vivo_share.normalize_member(payload)
    else:
        member = vivo_share.normalize_member(payload.get("contact") or {})
    member.setdefault("openid", openid)

    devs = dev_map.get(openid, [])
    child: list = []
    cdev, cerr = call(SHARE.child_devices, openid)
    if not cerr and (cdev or {}).get("code") == 0:
        rows = (cdev or {}).get("data") or []
        if isinstance(rows, dict):
            rows = list(rows.values())
        child = [vivo_share.device_of_child(x) for x in rows if isinstance(x, dict)]
    member["childDevices"] = child
    member["devices"] = devs or [
        vivo_share.family_dev(openid, c) for c in child if c.get("emmcId")
    ]

    events: list = []
    ev, eerr = call(SHARE.events, openid, 1, 50)
    if not eerr and (ev or {}).get("code") == 0:
        rows = ((ev or {}).get("data") or {}).get("rows") or []
        for row in rows:
            if not isinstance(row, dict):
                continue
            # 字段名照抄官方 pc-FindPhone-Share-PositionHistory-vue.js：
            # {id, ctime, action(到达/离开), poi, remark, geofenceRadius, nickName}
            events.append(
                {
                    "id": row.get("id"),
                    "action": row.get("action") or "",
                    "poi": row.get("poi") or "",
                    "geofenceRadius": row.get("geofenceRadius"),
                    "ctime": row.get("ctime"),
                    "remark": row.get("remark") or "",
                    "nickName": row.get("nickName") or "",
                }
            )

    return ok(
        {
            "member": member,
            "events": events,
            "raw": d if not err else None,
        },
        code=(d or {}).get("code"),
        msg=(d or {}).get("msg"),
    )


@app.get("/api/family/track")
def family_track():
    """成员的轨迹（官方 pc-FindPhone-Share-Tracks：familyPositionTrack）

    参数优先用前端指定的 emmcId（孩子账号下多台设备时可以切换），
    找不到就退回「成员共享给我的第一台设备」。
    """
    openid = request.args.get("openid", "").strip()
    emmc = request.args.get("emmcId", "").strip()
    if not openid:
        return fail("缺少 openid")

    dev: Dict[str, Any] = {}
    if emmc:
        cdev, cerr = call(SHARE.child_devices, openid)
        if not cerr and (cdev or {}).get("code") == 0:
            rows = (cdev or {}).get("data") or []
            if isinstance(rows, dict):
                rows = list(rows.values())
            for row in rows:
                if isinstance(row, dict) and row.get("emmcId") == emmc:
                    dev = vivo_share.family_dev(openid, vivo_share.device_of_child(row))
                    break
    if not dev:
        dev_map, derr = family_devices_by_owner()
        if derr:
            return fail_from(derr)
        devs = dev_map.get(openid) or []
        if devs:
            d0 = devs[0]
            dev = vivo_share.family_dev(
                openid,
                {
                    "emmcId": d0.get("emmcId", ""),
                    "imei": d0.get("imei", ""),
                    "model": d0.get("model", ""),
                    "version": d0.get("version", ""),
                },
            )
    if not dev or not dev.get("emmcId"):
        return fail("该成员没有可用于查询轨迹的设备")
    if request.args.get("imei"):
        dev["imei"] = request.args.get("imei", "")

    d, err = call(api.track_any, dev)
    if err:
        return fail_from(err)
    data = (d or {}).get("data") or {}
    pts = data.get("locationList") or []
    pts = list(reversed(pts))
    return ok({"points": pts, "device": dev, "raw": d},
              code=(d or {}).get("code"), msg=(d or {}).get("msg"))


@app.post("/api/family/remove")
def family_remove():
    """移除共享成员（对方不再看到我的位置，我也看不到对方）"""
    body = request.get_json(silent=True) or {}
    openid = (body.get("openid") or "").strip()
    if not openid:
        return fail("缺少 openid")
    d, err = call(SHARE.remove_share, openid)
    if err:
        return fail_from(err)
    return ok(d)


@app.post("/api/family/child-device")
def family_child_device():
    """孩子账号下多个设备时，指定「代表孩子位置」的那台"""
    body = request.get_json(silent=True) or {}
    openid = (body.get("openid") or "").strip()
    emmc = (body.get("emmcId") or "").strip()
    if not openid or not emmc:
        return fail("缺少 openid / emmcId")
    d, err = call(SHARE.switch_child_device, openid, emmc)
    if err:
        return fail_from(err)
    return ok(d)


# --------------------------------------------------------------------------- #
# 定位分享（抽象层在 share_link.py：vivo 家人共享是其中一个 LocationSource）
# --------------------------------------------------------------------------- #
@app.get("/api/share/sources")
def share_sources():
    """可用的位置来源（以后接小米 / OPPO 时注册一个新 LocationSource 即可）"""
    return ok({"sources": share_link.describe_all(),
               "default": share_link.DEFAULT_SOURCE})


@app.get("/api/share/targets")
def share_targets():
    src = share_link.get(request.args.get("source", ""))
    targets = src.targets()
    return ok({"source": src.describe(), "targets": targets})


@app.get("/api/share/location")
def share_location():
    target = (request.args.get("id") or "").strip()
    if not target:
        return fail("缺少 id")
    src = share_link.get(request.args.get("source", ""))
    data, err = call(src.location, target)
    if err:
        return fail_from(err)
    return ok(data)


def _is_mobile_ua(ua: str) -> bool:
    return share_link.is_mobile_ua(ua)


@app.get("/api/share/link")
def share_link_info():
    """分享用链接：PC 出二维码（指向精简共享页），手机给高德 App 直达链接"""
    target = (request.args.get("id") or "").strip()
    if not target:
        return fail("缺少 id")
    src = share_link.get(request.args.get("source", ""))
    data, err = call(
        share_link.build_share_payload,
        src,
        target,
        request.headers.get("User-Agent", ""),
    )
    if err:
        return fail_from(err)
    return ok(data)


@app.get("/api/share/qr")
def share_qr():
    """二维码（SVG）。没装 qrcode 包时回 501，前端降级成纯链接"""
    data = (request.args.get("data") or "").strip()
    if not data:
        return fail("缺少 data")
    svg = share_link.render_qr_svg(data)
    if svg is None:
        return fail("服务端没有安装 qrcode（pip install qrcode）", 501)
    return app.response_class(svg, mimetype="image/svg+xml",
                              headers={"Cache-Control": "no-store"})


@app.get("/api/meta")
def meta():
    return ok({"cmdNames": CMD_NAMES})


def _session_for_account(account: Dict[str, Any]):
    if account.get("provider") == "vivo":
        active = _vivo_session_for_account(account)
    else:
        active = vivo_find.Session(load=False)
    _, active.proxy_url = tenant_store.next_proxy()
    return active


def _require_admin():
    if getattr(g, "user", {}).get("role") != "admin":
        return fail("需要管理员权限", 403)
    return None


@app.get("/api/accounts")
def tenant_accounts():
    rows = []
    for account in tenant_store.list_accounts(g.user["id"]):
        row = {k: v for k, v in account.items() if k not in ("cookie_text", "auth_cookies_json")}
        row["active"] = account["id"] == session.get("active_account_id")
        row.update(_account_summary(account))
        rows.append(row)
    return ok({"accounts": rows})


def _account_summary(account: Dict[str, Any]) -> Dict[str, Any]:
    summary = {"deviceCount": 0, "familyCount": 0, "cookieCount": 0,
               "savedAt": None, "remainingDays": 0, "supportsAutoRefresh": False,
               "authStatus": "invalid"}
    if account["provider"] == "huawei":
        summary["savedAt"] = account.get("session_saved_at") or None
        if account.get("cookie_text"):
            try:
                _, proxy = tenant_store.next_proxy()
                huawei_cloud.HuaweiCloud(account["cookie_text"], proxy).list_devices()
                summary["authStatus"] = "valid"
            except Exception as exc:
                summary["authStatus"] = "invalid" if "登录已失效" in str(exc) else "unknown"
        with tenant_store._db() as db:
            for row in db.execute("SELECT kind,data_json FROM home_cache WHERE user_id=? AND account_id=? AND provider=?",
                                  (account["user_id"], account["id"], "huawei")):
                summary["deviceCount" if row["kind"] == "devices" else "familyCount"] = len(json.loads(row["data_json"]).get("items", []))
        return summary
    if account["provider"] != "vivo":
        summary["familyCount"] = None
        summary["supportsAutoRefresh"] = bool(
            tenant_store.xiaomi_auth_cookies(account["id"])
            or tenant_store.xiaomi_profile_binding(account["id"]) == "legacy"
            or os.path.isdir(os.path.join(os.path.dirname(tenant_store.account_session_path(account["id"])), "xiaomi-profile"))
        )
        summary["cookieCount"] = len([x for x in account.get("cookie_text", "").split(";") if "=" in x])
        summary["cookieNames"] = [x.split("=", 1)[0].strip() for x in account.get("cookie_text", "").split(";") if "=" in x]
        summary["savedAt"] = account.get("session_saved_at") or None
        if account.get("cookie_text"):
            try:
                _, proxy = tenant_store.next_proxy()
                xiaomi_share.family_raw(account["cookie_text"], proxy)
                summary["authStatus"] = "valid"
            except xiaomi_share.SessionExpired:
                summary["authStatus"] = "invalid"
            except Exception as exc:
                summary["authStatus"] = "invalid" if "登录已失效" in str(exc) or "Cookie 无效" in str(exc) else "unknown"
        if summary["savedAt"]:
            summary["remainingDays"] = max(0, int(30 - (time.time() - summary["savedAt"]) / 86400))
        with tenant_store._db() as db:
            for row in db.execute("SELECT kind,data_json FROM home_cache WHERE user_id=? AND account_id=? AND provider=?",
                                  (account["user_id"], account["id"], "xiaomi")):
                summary["deviceCount" if row["kind"] == "devices" else "familyCount"] = len(json.loads(row["data_json"]).get("items", []))
        return summary
    if DEMO:
        cfg = mock_api.load_config()
        summary["authStatus"] = "valid"
        summary["deviceCount"] = len(cfg.get("devices") or [])
        summary["familyCount"] = len(cfg.get("familyMembers") or [])
        return summary
    active = _session_for_account(account)
    snap = active.snapshot()
    summary.update({"cookieCount": snap["count"], "savedAt": active.saved_at,
                    "cookieNames": snap["names"]})
    if active.saved_at:
        summary["remainingDays"] = max(0, int(30 - (time.time() - active.saved_at) / 86400))
    if snap["has_login_cookie"]:
        token = vivo_find.use_session_for_request(active)
        try:
            response = api.query_account()
            code = response.get("code")
            summary["authStatus"] = "valid" if str(code) == "0" else (
                "invalid" if code in (20005, 21005, 401, 403, "20005", "21005", "401", "403") else "unknown"
            )
        except Exception:
            summary["authStatus"] = "unknown"
        finally:
            vivo_find.reset_request_session(token)
    with tenant_store._db() as db:
        for row in db.execute("SELECT kind,data_json FROM home_cache WHERE user_id=? AND account_id=? AND provider=?",
                              (account["user_id"], account["id"], "vivo")):
            summary["deviceCount" if row["kind"] == "devices" else "familyCount"] = len(json.loads(row["data_json"]).get("items", []))
    return summary


def _store_valid_vivo_cookie(user_id: str, account: Dict[str, Any], cookie_text: str) -> int:
    candidate = vivo_find.Session(
        session_file=tenant_store.account_session_path(account["id"]), load=False
    )
    count = candidate.importer(cookie_text, persist=False)
    if not count or not candidate.has_login_cookie():
        raise ValueError("Cookie 中没有有效的 Vivo 登录凭据")
    token = vivo_find.use_session_for_request(candidate)
    try:
        result = api.query_account()
    finally:
        vivo_find.reset_request_session(token)
    if str(result.get("code")) != "0":
        raise ValueError(result.get("msg") or "Vivo Cookie 校验失败，请确认 Cookie 尚未过期")
    if not tenant_store.save_vivo_auth(user_id, account["id"], candidate.cookies,
                                       saved_at=candidate.saved_at):
        raise ValueError("账户已变更，Cookie 未保存")
    try:
        candidate.save(candidate.cookies, source="account-update")
    except OSError:
        app.logger.exception("Unable to write Vivo compatibility session file for %s", account["id"])
    return count


def _validate_huawei_cookie(cookie_text: str) -> None:
    _, proxy = tenant_store.next_proxy()
    huawei_cloud.HuaweiCloud(cookie_text, proxy).list_devices()


@app.post("/api/huawei/qr")
def huawei_qr_start():
    body = request.get_json(silent=True) or {}
    try:
        _, proxy = tenant_store.next_proxy()
        job_id = huawei_login.start(g.user["id"], str(body.get("accountId") or ""),
                                    str(body.get("displayName") or "").strip(),
                                    str(body.get("loginHint") or "").strip(), proxy)
        result = huawei_login.status(g.user["id"], job_id)
        result["jobId"] = job_id
        response = ok(result)
        response.headers["Cache-Control"] = "no-store"
        return response
    except ValueError as exc:
        return fail(str(exc))


@app.get("/api/huawei/qr/<job_id>")
def huawei_qr_status(job_id):
    result = huawei_login.status(g.user["id"], job_id)
    if result is None:
        return fail("扫码会话不存在或已过期", 404)
    response = ok(result)
    response.headers["Cache-Control"] = "no-store"
    return response


@app.delete("/api/huawei/qr/<job_id>")
def huawei_qr_cancel(job_id):
    result = huawei_login.status(g.user["id"], job_id, cancel=True)
    return ok(result) if result is not None else fail("扫码会话不存在", 404)


@app.post("/api/xiaomi/qr")
def xiaomi_qr_start():
    body = request.get_json(silent=True) or {}
    try:
        _, proxy = tenant_store.next_proxy()
        job_id = xiaomi_auth.start(g.user["id"], str(body.get("accountId") or ""),
                                   str(body.get("displayName") or "").strip(),
                                   str(body.get("loginHint") or "").strip(), proxy)
        result = xiaomi_auth.status(g.user["id"], job_id)
        result["jobId"] = job_id
        response = ok(result)
        response.headers["Cache-Control"] = "no-store"
        return response
    except ValueError as exc:
        return fail(str(exc))


@app.get("/api/xiaomi/qr/<job_id>")
def xiaomi_qr_status(job_id):
    result = xiaomi_auth.status(g.user["id"], job_id)
    if result is None:
        return fail("扫码会话不存在或已过期", 404)
    response = ok(result)
    response.headers["Cache-Control"] = "no-store"
    return response


@app.delete("/api/xiaomi/qr/<job_id>")
def xiaomi_qr_cancel(job_id):
    result = xiaomi_auth.status(g.user["id"], job_id, cancel=True)
    return ok(result) if result is not None else fail("扫码会话不存在", 404)


@app.post("/api/accounts")
def add_tenant_account():
    body = request.get_json(silent=True) or {}
    provider = (body.get("provider") or "").strip().lower()
    cookie_text = (body.get("cookie") or "").strip()
    if provider not in ("vivo", "xiaomi", "huawei") or not cookie_text:
        return fail("请选择平台并填写 Cookie")
    try:
        if provider == "huawei":
            _validate_huawei_cookie(cookie_text)
        account = tenant_store.create_account(
            g.user["id"], provider, body.get("displayName") or provider,
            body.get("loginHint") or "", cookie_text if provider in ("xiaomi", "huawei") else "",
        )
        if provider == "vivo":
            try:
                _store_valid_vivo_cookie(g.user["id"], account, cookie_text)
            except Exception:
                tenant_store.delete_account(g.user["id"], account["id"])
                raise
        if provider == "vivo":
            session["active_account_id"] = account["id"]
        profile_warning = _populate_xiaomi_profile(account, cookie_text) if provider == "xiaomi" else ""
        account = tenant_store.get_account(g.user["id"], account["id"])
        _refresh_account_after_login(g.user["id"], account["id"])
        return ok({"account": {k: v for k, v in account.items() if k not in ("cookie_text", "auth_cookies_json")}, "profileWarning": profile_warning})
    except Exception as exc:
        return fail("账户关联失败：%s" % exc)


@app.put("/api/accounts/<account_id>")
def update_tenant_account(account_id: str):
    account = tenant_store.get_account(g.user["id"], account_id)
    if not account:
        return fail("账户不存在", 404)
    body = request.get_json(silent=True) or {}
    cookie_text = str(body.get("cookie") or "").strip()
    if not cookie_text:
        return fail("请填写新的 Cookie")
    try:
        if account["provider"] == "vivo":
            _store_valid_vivo_cookie(g.user["id"], account, cookie_text)
        else:
            if account["provider"] == "huawei":
                _validate_huawei_cookie(cookie_text)
            tenant_store.update_account_cookie(account_id, cookie_text)
        tenant_store.update_account_profile(
            g.user["id"], account_id,
            str(body.get("displayName") or account["display_name"]),
            str(body.get("loginHint") or account["login_hint"]),
        )
        profile_warning = _populate_xiaomi_profile(account, cookie_text) if account["provider"] == "xiaomi" else ""
        _refresh_account_after_login(g.user["id"], account_id)
        return ok({"updated": True, "profileWarning": profile_warning})
    except ValueError as exc:
        return fail(str(exc))
    except Exception as exc:
        return fail("更新账户失败：%s" % exc)


def _populate_xiaomi_profile(account, cookie_text):
    try:
        _, proxy = tenant_store.next_proxy()
        profile = xiaomi_auth.profile_from_cookie(cookie_text, proxy)
        tenant_store.save_xiaomi_profile(account["user_id"], account["id"], profile)
        return ""
    except (ValueError, xiaomi_auth.requests.RequestException):
        return "登录信息已保存，但未能获取小米账号资料；请使用小米扫码登录。"


@app.post("/api/accounts/<account_id>/activate")
def activate_tenant_account(account_id: str):
    account = tenant_store.get_account(g.user["id"], account_id)
    if not account:
        return fail("账户不存在", 404)
    session["active_account_id"] = account_id
    return ok({"accountId": account_id})


@app.delete("/api/accounts/<account_id>")
def remove_tenant_account(account_id: str):
    if not tenant_store.delete_account(g.user["id"], account_id):
        return fail("账户不存在", 404)
    if session.get("active_account_id") == account_id:
        remaining = tenant_store.ensure_vivo_account(g.user["id"])
        session["active_account_id"] = remaining["id"]
    return ok({"deleted": True})


@app.get("/api/accounts/<account_id>/targets")
def tenant_account_targets(account_id: str):
    account = tenant_store.get_account(g.user["id"], account_id)
    if not account:
        return fail("账户不存在", 404)
    source_key = request.args.get("source") or account["provider"] + "-device"
    allowed = (account["provider"] + "-device", account["provider"] + "-family")
    if source_key not in allowed:
        return fail("来源与账户平台不匹配")
    is_family = source_key.endswith("family")
    cached = home_cache.cached(g.user["id"], "family" if is_family else "devices")
    targets = []
    for item in cached["items"]:
        if item.get("accountId") != account_id:
            continue
        target_id = item.get("openid") if is_family else item.get("emmcId")
        targets.append({"id": target_id, "name": item.get("remarkName") or item.get("nickname") or item.get("deviceName") or item.get("model") or "未命名",
                        "subtitle": "家庭成员" if is_family else item.get("model") or "",
                        "hasLocation": bool((item.get("location") or {}).get("longitude"))})
    return ok({"targets": targets, "source": source_key, "jobs": cached["jobs"]})


@app.post("/api/account/password")
def update_site_password():
    body = request.get_json(silent=True) or {}
    password = str(body.get("password") or "")
    if len(password) < 8:
        return fail("密码至少需要 8 位")
    tenant_store.change_password(g.user["id"], password)
    return ok({"changed": True})


@app.get("/api/share-links")
def user_share_links():
    return ok({"shares": tenant_store.list_shares(g.user["id"])})


def _normalize_share_items(user_id: str, items: Any) -> List[Dict[str, Any]]:
    if not isinstance(items, list) or not items:
        raise ValueError("至少选择一个分享对象")
    out = []
    target_cache: Dict[tuple, set] = {}
    for item in items:
        if not isinstance(item, dict):
            raise ValueError("分享对象无效")
        account_id = str(item.get("accountId") or "")
        account = tenant_store.get_account(user_id, account_id)
        source = str(item.get("source") or "")
        target_id = str(item.get("id") or "")
        if not account:
            raise ValueError("分享账户不存在或不属于当前登录用户，请刷新页面后重试")
        provider = account.get("provider") or ""
        if source not in (provider + "-device", provider + "-family"):
            raise ValueError("分享对象的平台与关联账户不匹配，请刷新页面后重试")
        if not target_id:
            raise ValueError("分享对象缺少设备或成员标识，请刷新列表后重试")
        key = (account_id, source)
        if key not in target_cache:
            is_family = source.endswith("-family")
            cache_kind = "family" if is_family else "devices"
            identifier = "openid" if is_family else "emmcId"
            with tenant_store._db() as db:
                row = db.execute("SELECT data_json FROM home_cache WHERE user_id=? AND account_id=? AND provider=? AND kind=?",
                                 (user_id, account_id, provider, cache_kind)).fetchone()
            cached_items = json.loads(row[0] if row else "{}").get("items", [])
            target_cache[key] = {str(x.get(identifier) or "") for x in cached_items if isinstance(x, dict)}
        if target_id not in target_cache[key]:
            raise ValueError("所选对象不属于关联账户，或已不再共享")
        out.append({"accountId": account_id, "provider": provider, "source": source, "id": target_id,
                    "name": str(item.get("name") or item.get("label") or "位置")[:100]})
    return out


@app.post("/api/share-links")
def create_user_share_link():
    body = request.get_json(silent=True) or {}
    try:
        items = _normalize_share_items(g.user["id"], body.get("items"))
        share = tenant_store.create_share(g.user["id"],
                                          str(body.get("label") or items[0]["name"])[:100], items)
        return ok({"uuid": share["id"]})
    except ValueError as exc:
        return fail(str(exc))


@app.post("/api/share-links/<share_id>/reset")
def reset_user_share_link(share_id: str):
    share = tenant_store.reset_share(g.user["id"], share_id)
    if not share:
        return fail("分享链接不存在", 404)
    return ok({"uuid": share["id"]})


@app.delete("/api/share-links/<share_id>")
def delete_user_share_link(share_id: str):
    if not tenant_store.delete_share(g.user["id"], share_id):
        return fail("分享链接不存在", 404)
    return ok({"deleted": True})


@app.route("/api/share-groups", methods=["GET", "POST"])
def user_share_groups():
    if request.method == "GET":
        return ok({"groups": tenant_store.list_groups(g.user["id"])})
    body = request.get_json(silent=True) or {}
    group_name = str(body.get("name") or "").strip()
    if not group_name:
        return fail("请填写分组名称")
    try:
        items = _normalize_share_items(g.user["id"], body.get("items"))
        group = tenant_store.save_group(g.user["id"], str(body.get("id") or ""),
                                        group_name, items)
        return ok({"group": group})
    except ValueError as exc:
        return fail(str(exc))


@app.delete("/api/share-groups/<group_id>")
def delete_user_share_group(group_id: str):
    if not tenant_store.delete_group(g.user["id"], group_id):
        return fail("分组不存在", 404)
    return ok({"deleted": True})


@app.post("/api/share-groups/<group_id>/share")
def share_user_group(group_id: str):
    group = next((x for x in tenant_store.list_groups(g.user["id"]) if x["id"] == group_id), None)
    if not group:
        return fail("分组不存在", 404)
    share = tenant_store.create_share(g.user["id"], group["name"], group["items"])
    return ok({"uuid": share["id"]})


@app.get("/api/public/share/<share_id>")
def public_share_detail(share_id: str):
    share = tenant_store.public_share(share_id)
    if not share:
        return fail("分享链接已失效", 404)
    refresh_jobs = []
    for item in share["items"]:
        account = tenant_store.account_by_id(item.get("accountId", ""))
        if not account or account.get("user_id") != share.get("user_id"):
            continue
        kind = "family" if str(item.get("source") or "").endswith("-family") else "devices"
        task_kind = "member-location" if kind == "family" else "device-location"
        try:
            refresh_jobs.append(home_cache.schedule(account["user_id"], account, task_kind,
                                                    str(item.get("id") or ""), passive=False))
        except (ValueError, OSError):
            pass
    deadline = time.monotonic() + 9.5
    while refresh_jobs and time.monotonic() < deadline:
        statuses = home_cache.job_status(share["user_id"], refresh_jobs)
        if not statuses or all(row["state"] != "running" for row in statuses):
            break
        time.sleep(0.15)
    results = []
    for item in share["items"]:
        account = tenant_store.account_by_id(item["accountId"])
        if not account or account.get("user_id") != share.get("user_id"):
            continue
        if DEMO and account["provider"] == "vivo":
            cfg = mock_api.load_config()
            if item["source"] == "vivo-family":
                raw = next((m for m in cfg.get("familyMembers") or [] if m.get("openid") == item["id"]), None)
                if not raw:
                    continue
                position = raw.get("location") or {}
                name = item["name"] or raw.get("remark") or raw.get("nickname") or "家人"
                online = raw.get("onlineStatus") == 2
                reason = "" if position.get("longitude") else "对方的设备未联网或已关机"
            else:
                raw = mock_api.find_device(item["id"])
                if not raw:
                    continue
                position = raw.get("location") or {}
                name = item["name"] or raw.get("deviceName") or raw.get("model") or item["id"]
                online = str(raw.get("online")) in ("1", "True")
                reason = "" if position.get("longitude") else "设备还没有上报位置"
            lng, lat = position.get("longitude"), position.get("latitude")
            has = bool(lng and lat)
            if has:
                glng, glat = share_link.to_gcj02(float(lng), float(lat), "bd09")
                gcj = {"longitude": round(glng, 6), "latitude": round(glat, 6), "coordinate": "gcj02"}
                amap = share_link.amap_url(glng, glat, name, position.get("locationDesc") or "")
            else:
                gcj, amap = {}, ""
            location = {"source": item["source"], "target": {"id": item["id"], "name": name},
                        "hasLocation": has, "longitude": lng, "latitude": lat, "coordinate": "bd09",
                        "gcj": gcj, "time": position.get("time"),
                        "locationDesc": position.get("locationDesc") or "", "online": online,
                        "onlineText": "在线" if online else "离线", "reason": reason,
                        "amapUrl": amap, "refreshTime": int(time.time()*1000)}
            results.append({"id": item["id"], "name": name, "source": item["source"],
                            "location": location, "error": ""})
            continue
        is_family = str(item.get("source") or "").endswith("-family")
        kind = "family" if is_family else "devices"
        identifier = "openid" if is_family else "emmcId"
        with tenant_store._db() as db:
            row = db.execute("SELECT data_json FROM home_cache WHERE user_id=? AND account_id=? AND provider=? AND kind=?",
                             (share["user_id"], account["id"], account["provider"], kind)).fetchone()
        cached = json.loads(row[0] if row else "{}").get("items", [])
        raw = next((entry for entry in cached if isinstance(entry, dict)
                    and str(entry.get(identifier) or "") == str(item.get("id") or "")), None)
        if not raw:
            continue
        position = raw.get("location") if isinstance(raw.get("location"), dict) else {}
        name = item.get("name") or raw.get("remarkName") or raw.get("nickname") or raw.get("deviceName") or raw.get("model") or "位置"
        lng, lat = position.get("longitude"), position.get("latitude")
        try:
            has = lng is not None and lat is not None and float(lng) != 0 and float(lat) != 0
        except (TypeError, ValueError):
            has = False
        coordinate = position.get("coordinate") or ("bd09" if account["provider"] == "vivo" else "gcj02")
        gcj, amap = {}, ""
        if has:
            glng, glat = share_link.to_gcj02(float(lng), float(lat), coordinate)
            gcj = {"longitude": round(glng, 6), "latitude": round(glat, 6), "coordinate": "gcj02"}
            amap = share_link.amap_url(glng, glat, name, position.get("locationDesc") or "")
        online = str(raw.get("onlineText") or raw.get("online") or "").lower() in ("在线", "1", "true", "2")
        location = {"source": item["source"], "target": {"id": item["id"], "name": name},
                    "hasLocation": has, "longitude": lng, "latitude": lat, "coordinate": coordinate,
                    "gcj": gcj, "time": position.get("time"), "locationDesc": position.get("locationDesc") or "",
                    "online": online, "onlineText": "在线" if online else "离线",
                    "reason": "" if has else ("对方的设备未联网或已关机" if is_family else "设备还没有上报位置"),
                    "amapUrl": amap, "refreshTime": int(time.time() * 1000)}
        results.append({"id": item["id"], "name": name, "source": item["source"],
                        "location": location, "error": ""})
    return ok({"label": share["label"], "targets": results})


@app.get("/api/admin/stats")
def admin_stats():
    denied = _require_admin()
    return denied or ok(tenant_store.stats())


@app.route("/api/admin/users", methods=["GET", "POST"])
def admin_users():
    denied = _require_admin()
    if denied:
        return denied
    if request.method == "GET":
        return ok({"users": tenant_store.list_users()})
    body = request.get_json(silent=True) or {}
    username, password = (body.get("username") or "").strip(), str(body.get("password") or "")
    if not username or len(password) < 8:
        return fail("请填写用户名，密码至少 8 位")
    try:
        user = tenant_store.create_user(username, password)
        return ok({"user": {k: user[k] for k in ("id", "username", "role", "enabled", "created_at")}})
    except Exception:
        return fail("用户名已存在或账户创建失败")


@app.delete("/api/admin/users/<user_id>")
def admin_delete_user(user_id: str):
    denied = _require_admin()
    if denied:
        return denied
    if not tenant_store.delete_user(user_id):
        return fail("用户不存在或不能删除管理员", 404)
    return ok({"deleted": True})


@app.get("/api/admin/accounts")
def admin_accounts():
    denied = _require_admin()
    if denied:
        return denied
    return ok({"accounts": [{k: v for k, v in a.items() if k not in ("cookie_text", "auth_cookies_json")}
                            for a in tenant_store.list_all_accounts()]})


@app.route("/api/admin/proxies", methods=["GET", "POST"])
def admin_proxies():
    denied = _require_admin()
    if denied:
        return denied
    if request.method == "GET":
        return ok({"proxies": tenant_store.list_proxies()})
    body = request.get_json(silent=True) or {}
    url = str(body.get("url") or "").strip()
    if not url.startswith(("http://", "https://")):
        return fail("代理地址必须以 http:// 或 https:// 开头")
    try:
        return ok({"proxy": tenant_store.add_proxy(str(body.get("name") or ""), url)})
    except Exception:
        return fail("代理地址已存在或添加失败")


@app.patch("/api/admin/proxies/<proxy_id>")
def admin_proxy_toggle(proxy_id: str):
    denied = _require_admin()
    if denied:
        return denied
    body = request.get_json(silent=True) or {}
    tenant_store.set_proxy_enabled(proxy_id, bool(body.get("enabled")))
    return ok({"updated": True})


@app.delete("/api/admin/proxies/<proxy_id>")
def admin_proxy_delete(proxy_id: str):
    denied = _require_admin()
    if denied:
        return denied
    if not tenant_store.delete_proxy(proxy_id):
        return fail("代理不存在", 404)
    return ok({"deleted": True})


# --------------------------------------------------------------------------- #
# 演示模式：--demo 或 VIVO_MOCK=1 时，所有 /api/* 都走本地假数据
# --------------------------------------------------------------------------- #
DEMO = mock_api.enabled()
home_cache.DEMO = DEMO


def _refresh_account_after_login(user_id, account_id):
    try:
        home_cache.refresh_lists(user_id, account_id)
    except Exception:
        app.logger.exception("Unable to schedule account refresh")


@app.before_request
def _load_tenant_context():
    path = request.path
    if (path in ("/", "/entry.html", "/share.html", "/api/site/login",
                 "/api/site/setup-status", "/api/site/initialize", "/api/share/qr")
            or path.startswith("/api/public/share/") or path.startswith("/vendor/")):
        return None
    user_id = session.get("site_user_id")
    user = tenant_store.user_by_id(user_id) if user_id else None
    if not user:
        session.clear()
        if path.startswith("/api/"):
            return fail("请先登录系统", 401)
        if path in ("/console", "/index.html", "/admin", "/admin.html"):
            return redirect("/")
        return None
    g.user = user
    account_id = session.get("active_account_id")
    account = tenant_store.get_account(user["id"], account_id) if account_id else None
    if not account:
        account = tenant_store.ensure_vivo_account(user["id"])
        session["active_account_id"] = account["id"]
    if path.startswith("/api/home/") or path in ("/api/status", "/api/accounts"):
        active = (_vivo_session_for_account(account)
                  if account.get("provider") == "vivo" else vivo_find.Session(load=False))
    else:
        active = _session_for_account(account)
    g.active_account = account
    g.tenant_session_token = vivo_find.use_session_for_request(active)
    return None


@app.teardown_request
def _reset_tenant_context(_error=None):
    token = getattr(g, "tenant_session_token", None)
    if token is not None:
        vivo_find.reset_request_session(token)


@app.before_request
def _demo_short_circuit():
    if not DEMO:
        return None
    if request.method == "OPTIONS":
        return None
    resp = mock_api.dispatch()
    if resp is not None:
        return resp
    return None


def _parse_args():
    import argparse

    p = argparse.ArgumentParser(
        description="vivo 云服务 · 查找设备 复刻（本地 Flask 服务）",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "示例：\n"
            "  python app.py                 真实模式：需要先登录 vivo 账号\n"
            "  python app.py --demo          演示模式：用 app/data/mock_devices.json\n"
            "  python app.py --demo --port 9000\n"
            "  $env:VIVO_MOCK=1; python app.py   （等价于 --demo）\n"
        ),
    )
    p.add_argument("--demo", action="store_true",
                   help="演示模式：设备/定位/指令全部用本地假数据，不连 vivo")
    p.add_argument("--host", default="127.0.0.1", help="监听地址（默认 127.0.0.1）")
    p.add_argument("--port", type=int, default=8099, help="端口（默认 8099）")
    return p.parse_args()


if __name__ == "__main__":
    args = _parse_args()
    if args.demo:
        DEMO = True
        home_cache.DEMO = True
    print("=" * 62)
    if DEMO:
        cfg = mock_api.load_config()
        names = [d.get("deviceName") or d.get("model") for d in cfg.get("devices") or []]
        print("模式：演示（DEMO）—— 不访问 webcloud.vivo.com.cn")
        print("设备配置：" + mock_api.MOCK_FILE)
        print("设备清单：" + "、".join(str(n) for n in names))
        if cfg.get("requireAuth"):
            print("二次验证：已开启（关机/锁定/清除等会走 403 → 验证弹窗）")
    else:
        print("模式：真实 —— 需要先登录 vivo 账号（页面右上角「登录」）")
    print("入口：" + "http://%s:%d/" % (args.host, args.port))
    print("首次启动时请在网页设置系统管理员账号与密码（账号默认为 admin）")
    print("=" * 62)
    app.run(host=args.host, port=args.port, debug=False, threaded=True)
