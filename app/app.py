# -*- coding: utf-8 -*-
"""
vivo 云服务 · 查找设备 复刻（后端）

启动：
    python app.py
然后浏览器打开 http://127.0.0.1:8099/，输入入口密码后进入 /console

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
import hmac
import os
import sys
import threading
import time
import traceback
import uuid
from typing import Any, Dict
from urllib.parse import urlencode

from flask import Flask, jsonify, redirect, request, send_from_directory, session

import login_browser
import mock_api
import share_link
import vivo_find
import vivo_passport
import vivo_share
from vivo_find import ApiError, SESSION, VivoFind
from vivo_share import SHARE

HERE = os.path.dirname(os.path.abspath(__file__))
WEB = os.path.join(HERE, "web")

app = Flask(__name__, static_folder=None)
app.secret_key = os.environ.get("VIVO_ENTRY_SECRET") or os.urandom(32)
ENTRY_PASSWORD = os.environ.get("VIVO_ENTRY_PASSWORD", "FindPhone@2026")
BROWSER_LOGIN_AVAILABLE = not sys.platform.startswith("linux")
api = VivoFind()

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
    if session.get("entry_unlocked"):
        return redirect("/console")
    return send_from_directory(WEB, "entry.html")


@app.post("/api/entry/unlock")
def entry_unlock():
    body = request.get_json(silent=True) or {}
    password = str(body.get("password") or "")
    if not hmac.compare_digest(password, ENTRY_PASSWORD):
        return fail("入口密码错误", 401)
    session.clear()
    session["entry_unlocked"] = True
    return ok({"redirect": "/console"})


@app.get("/console")
@app.get("/index.html")
def console():
    if not session.get("entry_unlocked"):
        return redirect("/")
    return send_from_directory(WEB, "index.html")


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
    logged = False
    note = ""
    if info["has_login_cookie"]:
        d = api.query_account()
        logged = d.get("code") == 0
        if not logged:
            note = d.get("msg") or ""
            info["account_code"] = d.get("code")
    return ok(info, logged=logged, note=note,
              browserLoginAvailable=BROWSER_LOGIN_AVAILABLE,
              base=vivo_find.BASE, origin=vivo_find.ORIGIN)


@app.post("/api/login/start")
def login_start():
    if not BROWSER_LOGIN_AVAILABLE:
        return fail("Linux 服务端不支持启动本机浏览器登录，请使用账号密码、短信或导入 Cookie", 403)
    body = request.get_json(silent=True) or {}
    headless = bool(body.get("headless", False))
    timeout = int(body.get("timeout", 300))
    st = login_browser.start(headless=headless, timeout_sec=timeout)
    return ok(st)


@app.get("/api/login/state")
def login_state():
    st = login_browser.state()
    if st.get("step") == "done":
        SESSION.load()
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
    return ok(
        {"count": n, "account_code": d.get("code"), "account_msg": d.get("msg")},
        logged=d.get("code") == 0,
    )


@app.post("/api/login/clear")
def login_clear():
    SESSION.save([], source="cleared")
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
_passport_client = vivo_passport.PassportClient()


def _passport_apply(result: Dict[str, Any]):
    """登录成功后把 Cookie 落到本地会话，并回写查询结果"""
    fin = _passport_client.finish(result)
    if fin.get("cookies"):
        SESSION.save(fin["cookies"], source="passport-http")
    acct = api.query_account()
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
        res = _passport_client.login_password(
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
        res = _passport_client.sms_send(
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
        res = _passport_client.sms_login(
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
    global _passport_client
    with _passport_lock:
        _passport_client = vivo_passport.PassportClient()
    return ok({"reset": True})


# --------------------------------------------------------------------------- #
# 设备
# --------------------------------------------------------------------------- #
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
    elif serr and serr.code == 21005:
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
        request.host_url,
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


# --------------------------------------------------------------------------- #
# 演示模式：--demo 或 VIVO_MOCK=1 时，所有 /api/* 都走本地假数据
# --------------------------------------------------------------------------- #
DEMO = mock_api.enabled()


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
    print("入口密码：由 VIVO_ENTRY_PASSWORD 设置；默认 FindPhone@2026")
    print("=" * 62)
    app.run(host=args.host, port=args.port, debug=False, threaded=True)
