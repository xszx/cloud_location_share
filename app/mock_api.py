# -*- coding: utf-8 -*-
"""本地演示后端（不需要 vivo 账号）

启用方式（二选一）：

    python app.py --demo
    set VIVO_MOCK=1 && python app.py          # PowerShell: $env:VIVO_MOCK=1

启用后 app.py 会在 before_request 里拦下所有 /api/*，用下面这份
mock_devices.json 编造响应，前端可以完整点一遍（设备列表 / 定位 / 轨迹 /
历史 / 响铃 / 锁定 / 清除 / 关机 / 上线提醒 / 二次验证）。

设备信息全部来自 app/data/mock_devices.json，文件不存在时自动写一份示例。
注意：这只是本地假数据，不会访问 webcloud.vivo.com.cn。
"""
from __future__ import annotations

import json
import os
import sys
import time
from typing import Any, Dict, List
from urllib.parse import urlencode

from flask import g, jsonify, request, session

HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(HERE, "data")
MOCK_FILE = os.path.join(DATA, "mock_devices.json")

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

DEFAULT_CONFIG: Dict[str, Any] = {
    "requireAuth": False,
    "devices": [
        {
            "emmcId": "EMMC-DEMO-0001",
            "imei": "860000000000001",
            "model": "vivo X100 Pro",
            "deviceName": "我的 X100 Pro",
            "deviceType": 1,
            "version": "3",
            "online": 1,
            "battery": 76,
            "charging": 1,
            "wifi": "HomeWiFi",
            "lostModeStatus": 0,
            "ringStatus": 0,
            "location": {
                "longitude": 116.397128,
                "latitude": 39.916527,
                "locationDesc": "北京市东城区东长安街",
            },
        },
        {
            "emmcId": "EMMC-DEMO-WATCH",
            "imei": "",
            "iotMac": "AA:BB:CC:DD:EE:FF",
            "model": "vivo WATCH 3",
            "deviceName": "我的手表",
            "deviceType": 3,
            "version": "4",
            "online": 0,
            "battery": 54,
            "charging": 0,
            "wifi": "",
            "location": {
                "longitude": 116.407526,
                "latitude": 39.90403,
                "locationDesc": "北京市东城区东华门街道",
            },
        },
        {
            "emmcId": "EMMC-DEMO-FAMILY",
            "imei": "860000000000009",
            "model": "vivo S19",
            "deviceName": "妈妈的手机",
            "deviceType": 1,
            "version": "3",
            "online": 1,
            "battery": 41,
            "charging": 0,
            "wifi": "CMCC-5G",
            "memberOpenid": "MOCK-OPENID-MOM",
            "location": {
                "longitude": 121.473701,
                "latitude": 31.230416,
                "locationDesc": "上海市黄浦区人民广场",
            },
        },
    ],
    # /share/web/contact/queryAllContacts 的成员（演示数据）
    # sharedBy: 1 = 我共享给对方，2 = 对方共享给我
    # relationship: 1 = 家庭成员（官方在名字旁画家庭图标）
    # onlineStatus: 2 = 在线，其它按离线处理
    "familyMembers": [
        {
            "openid": "MOCK-OPENID-MOM",
            "nickname": "妈妈",
            "remark": "妈妈",
            "avatar": "",
            "relationship": 1,
            "sharedBy": 2,
            "onlineStatus": 2,
            "supportGeofence": 1,
            "hasIdentifyDevice": 1,
            "accountRole": 1,
            "location": {
                "longitude": 121.473701,
                "latitude": 31.230416,
                "locationDesc": "上海市黄浦区人民广场",
            },
            "events": [
                {
                    "id": "EV-1",
                    "action": "到达",
                    "poi": "上海市黄浦区人民广场",
                    "geofenceRadius": 500,
                    "ctime": "2026-11-29 09:12:00",
                    "remark": "到公司",
                    "nickName": "妈妈",
                },
                {
                    "id": "EV-2",
                    "action": "离开",
                    "poi": "上海市静安区南京西路",
                    "geofenceRadius": 800,
                    "ctime": "2026-11-28 20:41:00",
                    "remark": "离开家",
                    "nickName": "妈妈",
                },
            ],
        },
        {
            "openid": "MOCK-OPENID-DAD",
            "nickname": "爸爸",
            "remark": "爸爸",
            "avatar": "",
            "relationship": 1,
            "sharedBy": 1,
            "onlineStatus": 1,
            "supportGeofence": 0,
            "hasIdentifyDevice": 0,
            "accountRole": 1,
            # sharedBy=1（我共享给对方）时服务端不会下发对方位置，这里也留空
            "location": {},
            "events": [],
        },
        {
            "openid": "MOCK-OPENID-KID",
            "nickname": "小明",
            "remark": "小明（孩子）",
            "avatar": "",
            "relationship": 1,
            "sharedBy": 2,
            "onlineStatus": 2,
            "supportGeofence": 0,
            "hasIdentifyDevice": 1,
            "accountRole": 2,
            "location": {
                "longitude": 120.15507,
                "latitude": 30.274085,
                "locationDesc": "浙江省杭州市西湖区",
            },
            "childDevices": [
                {
                    "emmcId": "EMMC-KID-WATCH",
                    "imei": "",
                    "model": "vivo WATCH 3（孩子）",
                    "version": "4",
                    "deviceType": 3,
                    "asBindDevice": True,
                },
                {
                    "emmcId": "EMMC-KID-PHONE",
                    "imei": "860000000000077",
                    "model": "vivo Y100（孩子）",
                    "version": "3",
                    "deviceType": 1,
                    "asBindDevice": False,
                },
            ],
            "events": [
                {
                    "id": "EV-3",
                    "action": "到达",
                    "poi": "杭州市西湖区文三路小学",
                    "geofenceRadius": 300,
                    "ctime": "2026-11-29 07:55:00",
                    "remark": "到校",
                    "nickName": "小明（孩子）",
                }
            ],
        },
    ],
}


# --------------------------------------------------------------------------- #
# 配置
# --------------------------------------------------------------------------- #
_CACHE: Dict[str, Any] = {"cfg": None, "mtime": 0.0}


def enabled() -> bool:
    if "--demo" in sys.argv:
        return True
    return (os.environ.get("VIVO_MOCK") or "").strip().lower() in (
        "1", "true", "yes", "on",
    )


def load_config(create: bool = True) -> Dict[str, Any]:
    """读取 mock_devices.json；文件被改动时自动重新加载（按 mtime 判断）。

    返回的对象在内存里复用，所以 remindOn 这类运行时状态能保留。
    """
    try:
        mtime = os.path.getmtime(MOCK_FILE)
    except OSError:
        mtime = 0.0
    cached = _CACHE.get("cfg")
    if cached is not None and mtime and _CACHE.get("mtime") == mtime:
        return cached

    cfg = None
    if mtime:
        try:
            with open(MOCK_FILE, "r", encoding="utf-8") as fh:
                raw = json.load(fh)
            if isinstance(raw, dict) and raw.get("devices"):
                cfg = raw
        except Exception:
            cfg = None
    if cfg is None:
        cfg = json.loads(json.dumps(DEFAULT_CONFIG))
        if create:
            try:
                os.makedirs(DATA, exist_ok=True)
                with open(MOCK_FILE, "w", encoding="utf-8") as fh:
                    json.dump(cfg, fh, ensure_ascii=False, indent=2)
                    fh.write("\n")
                mtime = os.path.getmtime(MOCK_FILE)
            except Exception:
                pass
    _CACHE["cfg"] = cfg
    _CACHE["mtime"] = mtime
    return cfg


def kind_of(dev: Dict[str, Any]) -> str:
    if dev.get("kind"):
        return str(dev["kind"])
    if dev.get("memberOpenid") or dev.get("_family"):
        return "family"
    if dev.get("iotMac"):
        return "iot"
    try:
        dt = int(dev.get("deviceType") or 0)
    except (TypeError, ValueError):
        dt = 0
    if dt in (3, 4, 6, 7) and not dev.get("emmcId"):
        return "iot"
    return "phone"


def find_device(emmc: str, imei: str = "") -> Dict[str, Any]:
    cfg = load_config()
    for dev in cfg.get("devices") or []:
        if emmc and dev.get("emmcId") == emmc:
            return dev
        if imei and dev.get("imei") == imei:
            return dev
    return {}


# --------------------------------------------------------------------------- #
# 组装响应
# --------------------------------------------------------------------------- #
def _now_ms() -> int:
    return int(time.time() * 1000)


def _loc(dev: Dict[str, Any]) -> Dict[str, Any]:
    loc = dict(dev.get("location") or {})
    if not loc.get("longitude"):
        loc = {"longitude": 116.397128, "latitude": 39.916527,
               "locationDesc": "北京市东城区东长安街"}
    loc.setdefault("time", _now_ms())
    return loc


def _track_points(dev: Dict[str, Any]) -> List[Dict[str, Any]]:
    pts = dev.get("track")
    if pts:
        base = _now_ms()
        out = []
        for i, p in enumerate(pts):
            if isinstance(p, (list, tuple)):
                lng, lat = p[0], p[1]
            else:
                lng, lat = p.get("longitude"), p.get("latitude")
            out.append({"longitude": lng, "latitude": lat,
                        "time": base - (len(pts) - i) * 600000,
                        "locationDesc": p.get("locationDesc") if isinstance(p, dict) else ""})
        return out
    loc = _loc(dev)
    base = _now_ms()
    return [
        {"longitude": loc["longitude"] - 0.004, "latitude": loc["latitude"] - 0.003,
         "time": base - 3600000, "locationDesc": "模拟轨迹点 1"},
        {"longitude": loc["longitude"] - 0.002, "latitude": loc["latitude"] - 0.001,
         "time": base - 1800000, "locationDesc": "模拟轨迹点 2"},
        {"longitude": loc["longitude"], "latitude": loc["latitude"],
         "time": base, "locationDesc": loc.get("locationDesc") or "模拟轨迹点 3"},
    ]


def _history(dev: Dict[str, Any]) -> List[Dict[str, Any]]:
    items = dev.get("history")
    base = _now_ms()
    if items:
        out = []
        for i, p in enumerate(items):
            out.append({
                "cmdId": p.get("cmdId", 1000 + i),
                "longitude": p.get("longitude"),
                "latitude": p.get("latitude"),
                "time": p.get("time", base - (len(items) - i) * 7200000),
                "locationDesc": p.get("locationDesc", ""),
            })
        return out
    loc = _loc(dev)
    return [
        {"cmdId": 1001, "longitude": loc["longitude"] - 0.005,
         "latitude": loc["latitude"] - 0.004, "time": base - 7200000,
         "locationDesc": "模拟历史位置 1"},
        {"cmdId": 1002, "longitude": loc["longitude"],
         "latitude": loc["latitude"], "time": base - 3600000,
         "locationDesc": loc.get("locationDesc") or "模拟历史位置 2"},
    ]


def _device_payload(cfg: Dict[str, Any]) -> Dict[str, Any]:
    phones, iot, family_groups = [], [], {}
    for dev in cfg.get("devices") or []:
        k = kind_of(dev)
        d = dict(dev)
        if not d.get("location"):
            d["location"] = _loc(dev)
        d.setdefault("utime", _now_ms())
        if k == "iot":
            iot.append(d)
        elif k == "family":
            owner = d.get("memberOpenid") or "MOCK-OPENID"
            family_groups.setdefault(owner, []).append(d)
        else:
            phones.append(d)
    return {
        "round": -1,
        "interval": 1,
        "serverTime": _now_ms(),
        "myDevices": phones,
        "myUnopenedDevices": [],
        "iotDevices": iot,
        "memberDeviceListResults": [
            {"memberOpenid": owner, "devices": devs}
            for owner, devs in family_groups.items()
        ],
    }


def _status_payload(cfg: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "saved_at": time.time(),
        "source": "mock",
        "count": 3,
        "has_login_cookie": True,
        "has_csrftoken": True,
        "openid": "mockopenid...",
        "names": [
            "vivo_yun_csrftoken",
            "vivo_account_cookie_iqoo_vivotoken",
            "vivo_account_cookie_iqoo_openid",
        ],
    }


def _devicestatus(dev: Dict[str, Any]) -> Dict[str, Any]:
    k = kind_of(dev)
    vo = {
        "online": dev.get("online", 1),
        "ringStatus": dev.get("ringStatus", 0),
        "lostModeStatus": dev.get("lostModeStatus", 0),
        "supportRing": 1,
    }
    body = {
        "round": -1,
        "interval": 1,
        "serverTime": _now_ms(),
        "batteryInfo": {
            "batteryCapacity": dev.get("battery", 76),
            "isCharging": dev.get("charging", 0),
        },
        "signalInfo": {
            "wifiSSID": dev.get("wifi", ""),
            "simOperator": dev.get("simOperator", ""),
        },
    }
    body["iotDeviceVO" if k == "iot" else "deviceVO"] = vo
    return {"code": 0, "msg": "ok", "data": body}


def _need_auth(cfg: Dict[str, Any], cmd_type: Any) -> bool:
    if not cfg.get("requireAuth"):
        return False
    return str(cmd_type) in ("close", "0", "4", "5", "6", "9", "cancelClear")


def _auth_data(seq: str) -> Dict[str, Any]:
    return {
        "needIdentityVerification": True,
        "needSliderVerification": False,
        "supportIdentityVerificationType": 0,
        "sequenceNo": seq,
    }


# --------------------------------------------------------------------------- #
# 分发
# --------------------------------------------------------------------------- #
def dispatch():
    if not request.path.startswith("/api/"):
        return None
    cfg = load_config()
    path = request.path
    body = request.get_json(silent=True) or {}

    def ok(payload: Any = None, **extra):
        out = {"ok": True}
        if payload is not None:
            out["data"] = payload
        out.update(extra)
        return jsonify(out)

    # ---- 会话 / 登录 ----
    if path == "/api/status":
        user = getattr(g, "user", {})
        return ok(_status_payload(cfg), logged=True, note="",
                  demo=True, browserLoginAvailable=not sys.platform.startswith("linux"),
                  user={"id": user.get("id"), "username": user.get("username"), "role": user.get("role")},
                  activeAccountId=session.get("active_account_id"),
                  base="mock://local", origin="mock://local")
    if path == "/api/login/start":
        if sys.platform.startswith("linux"):
            return jsonify({"ok": False, "code": 403,
                            "msg": "Linux 服务端不支持启动本机浏览器登录"}), 403
        return ok({"running": False, "step": "done", "message": "演示模式无需登录"})
    if path == "/api/login/state":
        return ok({"running": False, "step": "done", "message": "演示模式"})
    if path == "/api/login/import":
        return ok({"count": 3, "account_code": 0, "account_msg": "ok"}, logged=True)
    if path == "/api/login/clear":
        return ok({"count": 0})
    if path == "/api/account":
        return ok({"code": 0, "data": {"openid": "MOCK-OPENID", "nickname": "演示账号"}})
    if path == "/api/login/authorize-url":
        return ok({"authorize": "mock://authorize", "logout": "mock://logout"})
    if path.startswith("/api/passport/"):
        return ok({"code": 0, "msg": "ok", "need_slider": False, "login": {"code": 0}},
                  logged=True, sent=True)

    # ---- 设备 ----
    if path == "/api/devices":
        return ok(_device_payload(cfg))
    if path == "/api/devicestatus":
        dev = find_device(request.args.get("emmcId", ""), request.args.get("imei", ""))
        return ok(_devicestatus(dev) if dev else {"code": -1, "msg": "设备不存在"})
    if path == "/api/extro":
        return ok({"code": 0, "data": {"showLostTrack": True}})

    # ---- 定位 ----
    if path == "/api/locate":
        dev = find_device(body.get("emmcId", ""), body.get("imei", ""))
        loc = _loc(dev)
        return ok({
            "device": {k: dev.get(k) for k in ("emmcId", "imei", "model", "deviceName")},
            "start": {"code": 0, "data": {"cmdId": 9001}},
            "polls": [
                {"round": 0, "execStatus": 1, "interval": 1},
                {"round": -1, "execStatus": 2},
            ],
            "rounds": 2,
            "position": {
                "longitude": loc["longitude"],
                "latitude": loc["latitude"],
                "time": loc.get("time"),
                "locationDesc": loc.get("locationDesc"),
                "offline": False,
            },
            "batteryInfo": {"batteryCapacity": dev.get("battery", 76),
                            "isCharging": dev.get("charging", 0)},
            "signalInfo": {"wifiSSID": dev.get("wifi", "")},
        })
    if path == "/api/track":
        dev = find_device(request.args.get("emmcId", ""), request.args.get("imei", ""))
        return ok({"points": _track_points(dev), "raw": {"code": 0}})
    if path == "/api/history":
        dev = find_device(request.args.get("emmcId", ""), request.args.get("imei", ""))
        return ok({"code": 0, "data": {"hasMore": False, "locationList": _history(dev)}})

    # ---- 指令 ----
    if path == "/api/precheck":
        cmd_type = body.get("cmdType")
        if _need_auth(cfg, cmd_type):
            return ok({"code": 403, "msg": "需要验证",
                       "data": _auth_data("MOCK-SEQ-PRE")})
        return ok({"code": 0, "msg": "ok", "data": {}})

    if path == "/api/command":
        raw_type = body.get("cmdType")
        action = body.get("action") or ""
        if raw_type in ("close", 0, "0") and not action:
            action = "close"
        try:
            cmd_type = 0 if action == "close" else int(raw_type or 0)
        except (TypeError, ValueError):
            cmd_type = 0
        dev = find_device(body.get("emmcId", ""), body.get("imei", ""))
        key = action or cmd_type
        if _need_auth(cfg, key) and not body.get("sequenceNo"):
            return ok({"code": 403, "msg": "需要验证", "data": _auth_data("MOCK-SEQ-1"),
                       "action": action, "cmdType": cmd_type,
                       "kind": kind_of(dev), "cmdName": CMD_NAMES.get(cmd_type, action)})
        return ok({
            "code": 0,
            "msg": "ok",
            "data": {"cmdId": 9000 + (cmd_type % 100)},
            "cmdId": 9000 + (cmd_type % 100),
            "cmdType": cmd_type,
            "action": action,
            "kind": kind_of(dev),
            "cmdName": CMD_NAMES.get(cmd_type, action or str(cmd_type)),
        })
    if path in ("/api/close", "/api/remove", "/api/cancelclear"):
        return ok({"code": 0, "msg": "ok", "data": {}})

    # ---- 在线提醒 ----
    if path == "/api/remind":
        return ok({"code": 0, "data": {
            "remind": 1 if cfg.get("remindOn") else 0,
            "contactInformation": cfg.get("remindContact", "13800138000"),
            "contactType": 0,
            "nationCode": "86",
        }})
    if path == "/api/remind/close":
        cfg["remindOn"] = False
        return ok({"code": 0, "msg": "ok"})
    if path == "/api/remind/update":
        cfg["remindOn"] = True
        if body.get("contactInformation"):
            cfg["remindContact"] = body["contactInformation"]
        return ok({"code": 0, "msg": "ok"})

    # ---- 家庭位置共享（/share/web/*） ----
    if path == "/api/family/members":
        members = cfg.get("familyMembers") or []
        out = []
        for m in members:
            loc = dict(m.get("location") or {})
            # 服务端只在真有位置时才下发 lastLocation.ctime，没坐标就不要编时间
            if loc.get("longitude"):
                loc.setdefault("time", _now_ms() - 1200000)
            online = m.get("onlineStatus")
            out.append({
                "openid": m.get("openid"),
                "nickname": m.get("remark") or m.get("nickname") or "家人",
                "remark": m.get("remark") or "",
                "avatar": m.get("avatar") or "",
                "relationship": m.get("relationship") or 0,
                "sharedBy": m.get("sharedBy"),
                "sharedByText": {1: "我共享给对方", 2: "对方共享给我",
                                 9: "对方已把我移出"}.get(m.get("sharedBy"), "未知"),
                "sharedToMe": m.get("sharedBy") == 2,
                "online": online,
                "onlineText": "在线" if online == 2 else "离线",
                "location": {
                    "longitude": loc.get("longitude"),
                    "latitude": loc.get("latitude"),
                    "time": loc.get("time"),
                    "locationDesc": loc.get("locationDesc") or "",
                    "hasLocation": bool(loc.get("longitude")),
                },
                "supportGeofence": m.get("supportGeofence"),
                "hasIdentifyDevice": m.get("hasIdentifyDevice"),
                "accountRole": m.get("accountRole"),
                "hasGuard": m.get("hasGuard"),
                # 孩子账号：代表孩子位置的在用设备（官方 ShareDetail 会 5s 轮询一次）
                "childDevices": m.get("childDevices") or [],
                "devices": [d for d in (cfg.get("devices") or [])
                            if d.get("memberOpenid") == m.get("openid")],
            })
        return ok({"accountRole": 1, "shareEnabled": True, "members": out},
                  code=0, msg="ok")

    if path == "/api/family/member":
        openid = request.args.get("openid", "")
        m = next((x for x in cfg.get("familyMembers") or []
                  if x.get("openid") == openid), None)
        if not m:
            return ok({"code": -1, "msg": "成员不存在"}, code=-1, msg="成员不存在")
        loc = dict(m.get("location") or {})
        if loc.get("longitude"):
            loc.setdefault("time", _now_ms() - 1200000)
        online = m.get("onlineStatus")
        member = {
            "openid": m.get("openid"),
            "nickname": m.get("remark") or m.get("nickname") or "家人",
            "remark": m.get("remark") or "",
            "avatar": m.get("avatar") or "",
            "relationship": m.get("relationship") or 0,
            "sharedBy": m.get("sharedBy"),
            "sharedByText": {1: "我共享给对方", 2: "对方共享给我",
                             9: "对方已把我移出"}.get(m.get("sharedBy"), "未知"),
            "sharedToMe": m.get("sharedBy") == 2,
            "online": online,
            "onlineText": "在线" if online == 2 else "离线",
            "location": {
                "longitude": loc.get("longitude"),
                "latitude": loc.get("latitude"),
                "time": loc.get("time"),
                "locationDesc": loc.get("locationDesc") or "",
                "hasLocation": bool(loc.get("longitude")),
            },
            "supportGeofence": m.get("supportGeofence"),
            "hasIdentifyDevice": m.get("hasIdentifyDevice"),
            "accountRole": m.get("accountRole"),
            "hasGuard": m.get("hasGuard"),
            "childDevices": m.get("childDevices") or [],
            "devices": [d for d in (cfg.get("devices") or [])
                        if d.get("memberOpenid") == m.get("openid")],
        }
        return ok({"member": member, "events": m.get("events") or [],
                   "raw": {"code": 0}}, code=0, msg="ok")

    if path == "/api/family/remove":
        return ok({"code": 0, "msg": "ok", "data": {}})

    if path == "/api/family/track":
        openid = request.args.get("openid", "")
        m = next((x for x in cfg.get("familyMembers") or []
                  if x.get("openid") == openid), None)
        if not m:
            return ok({"code": -1, "msg": "成员不存在"}, code=-1, msg="成员不存在")
        loc = dict(m.get("location") or {})
        base = _now_ms()
        pts = [
            {"longitude": (loc.get("longitude") or 116.397) - 0.006,
             "latitude": (loc.get("latitude") or 39.916) - 0.004,
             "time": base - 3600000, "locationDesc": "模拟轨迹点 1"},
            {"longitude": (loc.get("longitude") or 116.397) - 0.003,
             "latitude": (loc.get("latitude") or 39.916) - 0.002,
             "time": base - 1800000, "locationDesc": "模拟轨迹点 2"},
            {"longitude": loc.get("longitude"), "latitude": loc.get("latitude"),
             "time": base, "locationDesc": loc.get("locationDesc") or "模拟轨迹点 3"},
        ]
        return ok({"points": pts,
                   "device": {"emmcId": request.args.get("emmcId") or "MOCK-KID",
                              "memberOpenid": openid, "kind": "family"},
                   "raw": {"code": 0}}, code=0, msg="ok")

    if path == "/api/family/child-device":
        return ok({"code": 0, "msg": "ok", "data": {}})

    # ---- 定位分享（share_link.LocationSource 的四个接口） ----
    if path == "/api/share/sources":
        return ok({"sources": [
            {"key": "vivo-family", "label": "vivo 家人共享", "provider": "vivo",
             "coordinate": "bd09"},
            {"key": "vivo-device", "label": "查找设备", "provider": "vivo",
             "coordinate": "bd09"},
            {"key": "mock-device", "label": "演示设备", "provider": "mock",
             "coordinate": "bd09"},
        ], "default": "vivo-family"})

    if path == "/api/share/targets":
        src = request.args.get("source") or "vivo-family"
        targets = []
        if src in ("mock-device", "vivo-device"):
            for d in cfg.get("devices") or []:
                loc = dict(d.get("location") or {})
                on = str(d.get("online")) in ("1", "True")
                targets.append({
                    "id": d.get("emmcId"),
                    "name": d.get("deviceName") or d.get("model") or d.get("emmcId"),
                    "subtitle": d.get("model") or "",
                    "avatar": "",
                    "online": on, "onlineText": "在线" if on else "离线",
                    "hasLocation": bool(loc.get("longitude")),
                    "time": loc.get("time") or (_now_ms() - 600000
                                                if loc.get("longitude") else None),
                })
        else:
            src = "vivo-family"
            for m in cfg.get("familyMembers") or []:
                loc = dict(m.get("location") or {})
                on = m.get("onlineStatus") == 2
                targets.append({
                    "id": m.get("openid"),
                    "name": m.get("remark") or m.get("nickname"),
                    "subtitle": {1: "我共享给对方", 2: "对方共享给我",
                                 9: "对方已把我移出"}.get(m.get("sharedBy"), ""),
                    "avatar": "",
                    "online": on, "onlineText": "在线" if on else "离线",
                    "hasLocation": bool(loc.get("longitude")),
                    "time": loc.get("time") or (_now_ms() - 1200000
                                                if loc.get("longitude") else None),
                })
        label = ("查找设备" if src == "vivo-device"
                 else "演示设备" if src == "mock-device" else "vivo 家人共享")
        return ok({"source": {"key": src, "label": label, "provider": "mock",
                              "coordinate": "bd09"},
                   "targets": targets})

    if path in ("/api/share/location", "/api/share/link"):
        src = request.args.get("source") or "vivo-family"
        tid = request.args.get("id") or ""
        loc, name, online, reason = {}, "", False, ""
        if src in ("mock-device", "vivo-device"):
            d = find_device(tid)
            if not d:
                return ok({"code": -1, "msg": "设备不存在"}, code=-1, msg="设备不存在")
            loc = dict(d.get("location") or {})
            name = d.get("deviceName") or d.get("model") or tid
            online = str(d.get("online")) in ("1", "True")
            reason = "" if loc.get("longitude") else "设备没有上报位置"
        else:
            m = next((x for x in cfg.get("familyMembers") or []
                      if x.get("openid") == tid), None)
            if not m:
                return ok({"code": -1, "msg": "成员不存在"}, code=-1, msg="成员不存在")
            loc = dict(m.get("location") or {})
            name = m.get("remark") or m.get("nickname") or tid
            online = m.get("onlineStatus") == 2
            if not loc.get("longitude"):
                reason = ("对方未与您共享位置" if m.get("sharedBy") == 1
                          else "对方的设备未联网或已关机")
        has = bool(loc.get("longitude"))
        import share_link as _sl
        gcj = {}
        amap = ""
        if has:
            gx, gy = _sl.bd09_to_gcj02(float(loc["longitude"]), float(loc["latitude"]))
            gcj = {"longitude": round(gx, 6), "latitude": round(gy, 6),
                   "coordinate": "gcj02"}
            amap = _sl.amap_url(gx, gy, name, loc.get("locationDesc") or "")
        now = _now_ms()
        data = {
            "source": src,
            "target": {"id": tid, "name": name, "avatar": ""},
            "hasLocation": has,
            "longitude": loc.get("longitude"),
            "latitude": loc.get("latitude"),
            "coordinate": "bd09",
            "gcj": gcj,
            "time": loc.get("time") or (now - 600000 if has else None),
            "locationDesc": loc.get("locationDesc") or "",
            "online": online,
            "onlineText": "在线" if online else "离线",
            "reason": reason,
            "amapUrl": amap,
            "refreshTime": now,
        }
        if path == "/api/share/location":
            return ok(data)
        base = request.host_url.rstrip("/")
        return ok({
            "source": src,
            "amapUrl": amap,
            "shareUrl": "%s/share.html?%s" % (
                base, urlencode({"source": src, "id": tid, "name": name})
            ),
            "isMobile": False,
            "name": name,
            "hasLocation": has,
            "location": data,
        })

    if path == "/api/share/qr":
        from flask import Response

        data = request.args.get("data") or ""
        try:
            import io

            import qrcode
            import qrcode.image.svg

            img = qrcode.make(data, image_factory=qrcode.image.svg.SvgPathImage,
                              box_size=10, border=2)
            buf = io.BytesIO()
            img.save(buf)
            return Response(buf.getvalue(), mimetype="image/svg+xml")
        except Exception:  # noqa: BLE001
            return ok({"code": 501, "msg": "qrcode 未安装"}, code=501)

    # ---- 其他只读 ----
    if path == "/api/commands":
        return ok({"code": 0, "data": {"commands": [
            {"cmdType": 1, "time": _now_ms() - 1800000, "status": 2},
            {"cmdType": 2, "time": _now_ms() - 3600000, "status": 2},
        ]}})
    if path == "/api/pictures":
        return ok({"code": 0, "data": {"pictures": [
            {"url": "https://example.com/mock-photo-1.jpg",
             "time": _now_ms() - 600000},
        ]}})
    if path == "/api/lostmsg":
        return ok({"code": 0, "data": {"lostMsg": "演示留言"}})
    if path == "/api/snappassword":
        return ok({"code": 0, "data": {"snapPassword": "0000"}})

    # ---- 二次验证 ----
    if path == "/api/auth/precheck":
        return ok({"code": 403, "data": _auth_data("MOCK-SEQ-2")})
    if path in ("/api/auth/sendcode", "/api/auth/verifycode", "/api/auth/password"):
        return ok({"code": 0, "msg": "ok"})
    if path == "/api/auth/captcha/sdk":
        import vivo_passport
        return ok({"sequenceNo": body.get("sequenceNo") or "MOCK-SEQ-3",
                   "data": {"url": {"sdkUrl": vivo_passport.CAPTCHA_SDK_URL,
                                    "sdkParams": vivo_passport.captcha_params("findphone"),
                                    "randomNum": "mock"}}})
    if path in ("/api/auth/captcha/verify", "/api/auth/captcha/risk"):
        return ok({"code": 0, "data": {"riskLevel": 0}})

    if path == "/api/meta":
        return ok({"cmdNames": {str(k): v for k, v in CMD_NAMES.items()}})

    return ok({"code": 0, "msg": "mock: 未实现的接口 " + path,
               "data": {"mock": True}})
