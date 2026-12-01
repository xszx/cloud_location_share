"""Xiaomi Cloud find-device and family read APIs."""
import json
import time
import requests

BASE = "https://i.mi.com"


class SessionExpired(ValueError):
    pass


def _get(cookie, path, proxy_url=None, **params):
    if not cookie or "\n" in cookie or "\r" in cookie:
        raise ValueError("小米 Cookie 无效，请重新填写")
    params["ts"] = int(time.time() * 1000)
    proxies = {"http": proxy_url, "https": proxy_url} if proxy_url else None
    try:
        response = requests.get(BASE + path, params=params,
                                headers={"Cookie": cookie, "Referer": BASE + "/find/fe/sharer"},
                                proxies=proxies, timeout=15, allow_redirects=False)
    except requests.RequestException as exc:
        raise ValueError("无法连接小米云服务") from exc
    if response.status_code == 401 or 300 <= response.status_code < 400:
        raise SessionExpired("小米登录已失效，请重新登录")
    if response.status_code == 403:
        raise ValueError("小米云服务拒绝访问（HTTP 403）")
    if not response.ok:
        raise ValueError("小米云服务请求失败（HTTP %s）" % response.status_code)
    try:
        payload = response.json()
    except ValueError as exc:
        raise ValueError("小米云服务返回了无效数据") from exc
    if not isinstance(payload, dict) or payload.get("code", 0) not in (0, "0"):
        raise ValueError("小米云服务返回错误（%s）" % (payload.get("code") if isinstance(payload, dict) else "格式无效"))
    data = payload.get("data", payload)
    if not isinstance(data, dict):
        raise ValueError("小米云服务返回格式无法识别")
    return data


def _pages(cookie, path, key, proxy_url=None, initial=0, device=False):
    token, seen, result = initial, set(), []
    for _ in range(100):
        data = _get(cookie, path, proxy_url, **({"token": token} if token is not None else {}))
        rows = data.get(key)
        if not isinstance(rows, list):
            raise ValueError("小米云服务返回的列表格式无法识别")
        result.extend(x for x in rows if isinstance(x, dict))
        if (device and not data.get("nextToken")) or (not device and not data.get("hasMore")):
            return result
        token = data.get("nextToken")
        if token is None or str(token) in seen:
            raise ValueError("小米列表分页异常")
        seen.add(str(token))
    raise ValueError("小米列表分页过多")


def family_raw(cookie, proxy_url=None):
    return _pages(cookie, "/find/v2/share/member/status/list", "userList", proxy_url)


def devices_raw(cookie, proxy_url=None):
    return _pages(cookie, "/find/v3/device/status/list", "deviceList", proxy_url, initial=None, device=True)


def member_status(cookie, user_id, proxy_url=None, refresh=False):
    return _get(cookie, "/find/v2/share/member/status", proxy_url,
                targetUserId=user_id, syncMode=2 if refresh else 0)


def device_status(cookie, user_id, fid, proxy_url=None, refresh=False):
    return _get(cookie, "/find/v3/device/status", proxy_url,
                targetUserId=user_id, targetFid=fid, syncMode=2 if refresh else 0)


def ring(cookie, user_id, fid, component_id, proxy_url=None):
    values = dict(part.strip().split("=", 1) for part in cookie.split(";") if "=" in part)
    if not values.get("serviceToken"):
        raise SessionExpired("小米登录已失效，请重新登录")
    proxies = {"http": proxy_url, "https": proxy_url} if proxy_url else None
    try:
        response = requests.post(BASE + "/find/v2/device/command/send",
                                 data={"targetUserId": user_id, "targetFid": fid,
                                       "targetComponentId": component_id, "commandType": 6,
                                       "fromDeviceName": "", "serviceToken": values["serviceToken"]},
                                 headers={"Cookie": cookie, "Origin": BASE, "Referer": BASE + "/find/fe/sharer"},
                                 proxies=proxies, timeout=10, allow_redirects=False)
    except requests.RequestException as exc:
        raise ValueError("无法连接小米云服务") from exc
    if response.status_code == 401:
        raise SessionExpired("小米登录已失效，请重新登录")
    if not response.ok or 300 <= response.status_code < 400:
        raise ValueError("响铃请求失败（HTTP %s）" % response.status_code)
    try:
        data = response.json()
    except ValueError as exc:
        raise ValueError("响铃响应无效") from exc
    if not isinstance(data, dict) or data.get("code") not in (0, "0"):
        raise ValueError("小米响铃请求未成功")
    if isinstance(data.get("data"), dict) and data["data"].get("verifyRequired"):
        raise ValueError("小米响铃需要在官方页面完成验证")
    return data


def location(rows):
    choices = []
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        for point in row.get("gpsInfoTransformed") or []:
            if isinstance(point, dict) and point.get("coordinateType") == "autonavi" and point.get("longitude") is not None and point.get("latitude") is not None:
                choices.append((point.get("clientUpdateTime") or row.get("clientUpdateTime") or 0, point))
    if not choices:
        return {"hasLocation": False}
    timestamp, point = max(choices, key=lambda x: x[0])
    return {"longitude": point["longitude"], "latitude": point["latitude"],
            "time": timestamp, "locationDesc": point.get("address") or "", "hasLocation": True,
            "coordinate": "gcj02"}


def normalize_member(item, account_id):
    info = item.get("userInfo") or {}
    user_id = str(info.get("userId") or "")
    loc = location(item.get("locationList"))
    return {"openid": "xiaomi:%s:%s" % (account_id, user_id), "targetUserId": user_id,
            "accountId": account_id, "provider": "xiaomi", "nickname": info.get("nickname") or "家人",
            "avatar": "", "location": loc, "sharedToMe": loc["hasLocation"],
            "sharedBy": 2 if loc["hasLocation"] else None, "sharedByText": "小米家庭成员",
            "onlineText": "定位中" if item.get("isLocating") else "未知", "devices": []}


def normalize_device(item, account_id):
    fid, user_id = str(item.get("fid") or ""), str(item.get("userId") or "")
    components = item.get("componentList") or []
    rows = [row for component in components if isinstance(component, dict)
            for row in (component.get("locationList") or [])]
    model_info = (item.get("componentModelInfo") or {}).get("0") or {}
    names = model_info.get("modelName") or {}
    model = names.get("zhCN") or names.get("defaultName") or "小米设备" if isinstance(names, dict) else str(names)
    if isinstance(model, str) and model.startswith("{"):
        try:
            model = json.loads(model).get("modelName") or "小米设备"
        except ValueError:
            pass
    online = any(c.get("online") is True for c in components if isinstance(c, dict))
    batteries = [c.get("batteryInfo") for c in components if isinstance(c, dict) and isinstance(c.get("batteryInfo"), dict)
                 and isinstance(c["batteryInfo"].get("level"), (int, float)) and 0 <= c["batteryInfo"]["level"] <= 100]
    battery = min(batteries, key=lambda b: b["level"]) if batteries else {}
    ring_component = next((c.get("componentId") for c in components if isinstance(c, dict)
                           and 6 in (c.get("supportCmds") or []) and c.get("componentId") is not None), None)
    return {"emmcId": "xiaomi:%s:%s:%s" % (account_id, user_id, fid), "fid": fid,
            "targetUserId": user_id, "accountId": account_id, "provider": "xiaomi",
            "deviceName": item.get("deviceName") or model, "model": model, "online": 1 if online else 0,
            "battery": battery.get("level"), "charging": bool(battery.get("charging")),
            "batteryTime": battery.get("clientUpdateTime"), "ringComponentId": ring_component,
            "kind": "xiaomi", "location": location(rows)}


def members(cookie, proxy_url=None):
    return [{"id": str(info["userId"]), "name": info.get("nickname") or "家人", "subtitle": "家庭成员"}
            for item in family_raw(cookie, proxy_url)
            if isinstance((info := item.get("userInfo")), dict) and info.get("userId") is not None]
