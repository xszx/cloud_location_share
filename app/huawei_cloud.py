"""Huawei Cloud Find Device client, based on the official web API."""
import json
import os
import time
import uuid
from concurrent.futures import ThreadPoolExecutor

import requests
import share_link

BASE = "https://cloud.huawei.com"
REFERER = BASE + "/webFindPhone.html#/home"
USER_AGENT = ("Mozilla/5.0 (iPhone; CPU iPhone OS 17_5_1 like Mac OS X) "
              "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.4 Mobile/15E148 Safari/604.1")


def _object(value):
    if isinstance(value, dict):
        return value
    if isinstance(value, str):
        try:
            obj = json.loads(value)
            return obj if isinstance(obj, dict) else {}
        except ValueError:
            return {}
    return {}


def cookie_values(raw):
    if not raw:
        raise ValueError("华为 Cookie 无效，请重新填写")
    if raw.lstrip().startswith("{"):
        data = _object(raw)
        cookies = data.get("cookies")
        if isinstance(cookies, list):
            values = {str(c["name"]): str(c.get("value", "")) for c in cookies
                      if isinstance(c, dict) and c.get("name") and
                      (str(c.get("domain") or "").lstrip(".") in ("huawei.com", "cloud.huawei.com"))}
            return values, str(data.get("csrf") or ""), str(data.get("userId") or "")
        return {str(k): str(v) for k, v in data.items()}, "", ""
    if "\r" in raw or "\n" in raw:
        raise ValueError("华为 Cookie 格式无效")
    if raw.lower().startswith("cookie:"):
        raw = raw[7:].strip()
    return dict(part.strip().split("=", 1) for part in raw.split(";") if "=" in part), "", ""


class HuaweiCloud:
    def __init__(self, raw, proxy_url=None):
        self.cookies, csrf, uid = cookie_values(raw)
        if not self.cookies:
            raise ValueError("没有解析到华为 Cookie")
        self.csrf = csrf or next((self.cookies[x] for x in ("CSRFToken", "hicloud_csrf", "csrfToken", "XSRF-TOKEN", "csrf-token", "_csrf") if self.cookies.get(x)), "")
        self.uid = uid or next((self.cookies[x] for x in ("USER_ID", "userId", "uid") if self.cookies.get(x)), "")
        self.proxy = {"http": proxy_url, "https": proxy_url} if proxy_url else None

    def headers(self):
        result = {"Content-Type": "application/json;charset=UTF-8", "Accept": "application/json, text/plain, */*",
                  "X-Requested-With": "XMLHttpRequest", "Origin": BASE, "Referer": REFERER,
                  "User-Agent": USER_AGENT, "Accept-Language": "zh-CN,zh;q=0.9", "x-hw-framework-type": "web"}
        if self.csrf:
            result.update({"CSRFToken": self.csrf, "X-CSRF-Token": self.csrf})
        if self.uid:
            result["userId"] = self.uid
        return result

    def _request(self, method, path, **kwargs):
        try:
            response = requests.request(method, BASE + path, headers=kwargs.pop("headers", self.headers()),
                                        cookies=self.cookies, proxies=self.proxy, timeout=3, allow_redirects=False, **kwargs)
        except requests.RequestException as exc:
            raise ValueError("无法连接华为云服务") from exc
        if response.status_code in (401, 403) or 300 <= response.status_code < 400:
            raise ValueError("华为登录已失效，请更新 Cookie 或重新扫码")
        if not response.ok:
            raise ValueError("华为云请求失败（HTTP %s）" % response.status_code)
        return response

    def _json(self, response):
        try:
            data = response.json()
        except ValueError as exc:
            raise ValueError("华为云未返回有效数据，请检查登录状态") from exc
        if not isinstance(data, dict):
            raise ValueError("华为云返回格式无效")
        if str(data.get("code", 0)) == "990":
            raise ValueError("华为登录已失效，请更新 Cookie 或重新扫码")
        return data

    def bootstrap(self):
        if not self.uid:
            data = self._json(self._request("POST", "/findDevice/getHomeData", json={}))
            if str(data.get("code", 0)) != "0":
                raise ValueError("华为账号信息获取失败")
            self.uid = str(data.get("userid") or data.get("userId") or "")
        if not self.csrf:
            response = self._request("GET", "/heartbeatCheck", params={"checkType": 1, "traceId": uuid.uuid4().hex})
            self.csrf = response.headers.get("CSRFToken") or response.headers.get("X-CSRF-Token") or ""
        if not self.uid:
            raise ValueError("华为会话缺少用户标识，请重新登录")

    def call(self, path, body, extra_headers=None, allow_codes=("0",)):
        headers = self.headers()
        if extra_headers:
            headers.update(extra_headers)
        data = self._json(self._request("POST", path, json=body, headers=headers))
        if str(data.get("code", "")) not in allow_codes:
            raise ValueError("华为云接口请求失败（%s）" % str(data.get("code", "未知"))[:30])
        return data

    def list_devices(self):
        self.bootstrap()
        own = self.call("/findDevice/getMobileDeviceList", {"traceId": uuid.uuid4().hex, "tabLocation": 2, "portalType": 0})
        shared = self.call("/findDevice/getShareGrantInfo", {"traceId": uuid.uuid4().hex})
        rows = (own.get("deviceList") if "deviceList" in own else own.get("devices")) or []
        grants = shared.get("shareGrantInfoList") or []
        if not isinstance(rows, list) or not isinstance(grants, list):
            raise ValueError("华为设备列表返回格式无法识别")
        devices, seen = [], set()
        for row in rows:
            if isinstance(row, dict) and row.get("deviceId"):
                item = dict(row, is_shared=False)
                devices.append(item)
                seen.add(str(row["deviceId"]))
        for grant in grants:
            if not isinstance(grant, dict) or not grant.get("senderDeviceId") or not grant.get("senderUserId"):
                continue
            did = str(grant["senderDeviceId"])
            key = (did, str(grant["senderUserId"]))
            if did in seen or key in seen:
                continue
            seen.add(key)
            devices.append({"deviceId": did, "deviceType": grant.get("senderDeviceType", 9),
                            "deviceName": grant.get("senderDeviceName") or "", "senderUserId": grant["senderUserId"],
                            "relationType": 2, "is_shared": True})
        return devices

    def payload(self, device, locate=False):
        body = {"traceId": uuid.uuid4().hex, "deviceId": device["deviceId"],
                "deviceType": device.get("deviceType", 9), "perDeviceType": str(device.get("perDeviceType", "0"))}
        if locate:
            body["cptList"] = ""
        else:
            body.update(sequence=0, presetDevice=False)
        if device.get("is_shared"):
            body.update(senderUserId=device["senderUserId"], relationType=2)
        return body

    def query(self, device):
        return self.call("/findDevice/queryLocateResult", self.payload(device), allow_codes=("0", "1"))

    def locate(self, device):
        self.bootstrap()
        self.call("/findDevice/locate", self.payload(device, locate=True))
        return self.query(device)

    def ring(self, device):
        self.bootstrap()
        return self.call("/findDevice/portalBellReq", self.payload(device, locate=True),
                         extra_headers={"x-hw-framework-type": "0", "x-hw-model": os.environ.get("HUAWEI_HW_MODEL", "noh-an00")})


def normalize(device, account_id, status=None):
    status = status or {}
    loc = _object(status.get("locateInfo"))
    coord = _object(loc.get("coordinateInfo"))
    battery_info = _object(loc.get("batteryStatus") or loc.get("batteryInfo") or status.get("batteryStatus") or device.get("batteryInfo"))
    battery = next((v for v in (loc.get("battery"), battery_info.get("percentage"), battery_info.get("level"),
                                battery_info.get("battery"), device.get("battery")) if v is not None), None)
    try:
        battery = int(battery) if battery is not None and 0 <= float(battery) <= 100 else None
    except (ValueError, TypeError):
        battery = None
    longitude, latitude, coordinate = coord.get("longitude"), coord.get("latitude"), str(coord.get("sysType", "0"))
    if longitude is None or latitude is None:
        if loc.get("longitude_WGS") is not None and loc.get("latitude_WGS") is not None:
            longitude, latitude, coordinate = loc["longitude_WGS"], loc["latitude_WGS"], "1"
        else:
            longitude, latitude, coordinate = loc.get("longitude"), loc.get("latitude"), "0"
    location = {"hasLocation": False}
    if longitude is not None and latitude is not None:
        try:
            source = {"0": "gcj02", "1": "wgs84", "2": "bd09"}.get(coordinate, "gcj02")
            lng, lat = share_link.to_gcj02(float(longitude), float(latitude), source)
            timestamp = coord.get("time") or coord.get("currentTime") or loc.get("time") or loc.get("locateTime")
            try:
                timestamp = int(timestamp)
                if 0 < timestamp < 10000000000:
                    timestamp *= 1000
            except (TypeError, ValueError):
                timestamp = None
            location = {"longitude": lng, "latitude": lat, "time": timestamp, "coordinate": "gcj02",
                        "locationDesc": loc.get("address") or loc.get("locationDesc") or coord.get("poi") or "", "hasLocation": True,
                        "offline": True}
        except (TypeError, ValueError):
            pass
    network_info = _object(loc.get("networkInfo") or loc.get("signalInfo") or status.get("networkInfo") or device.get("networkInfo"))
    network = next((str(v) for v in (network_info.get("ssid"), network_info.get("wifiSSID"), network_info.get("name"), network_info.get("networkType"), network_info.get("simOperator"),
                                    loc.get("wifiName"), loc.get("networkType"), loc.get("netType"),
                                    device.get("wifiName"), device.get("networkType"), device.get("netType")) if v is not None and v != ""), "")
    did, sender = str(device.get("deviceId") or ""), str(device.get("senderUserId") or "")
    online = device.get("online")
    charging = str(battery_info.get("isCharging", "")).lower() in ("1", "true", "yes")
    return {"emmcId": "huawei:%s:%s:%s" % (account_id, did, sender), "accountId": account_id, "provider": "huawei",
            "deviceId": did, "deviceType": device.get("deviceType", 9), "perDeviceType": device.get("perDeviceType", "0"),
            "senderUserId": sender, "is_shared": bool(device.get("is_shared")), "kind": "huawei", "ringComponentId": 0,
            "deviceName": device.get("deviceAliasName") or device.get("deviceName") or device.get("name") or "华为设备",
            "model": device.get("modelName") or device.get("model") or "华为设备", "online": 1 if online is True or online == 1 else (0 if online is False else -1),
            "battery": battery, "charging": charging, "network": network,
            "networkType": str(network_info["type"]) if network_info.get("type") is not None else "",
            "networkSignal": str(network_info["signal"]) if network_info.get("signal") is not None else "",
            "location": location}


def devices(raw, account_id, proxy_url=None):
    client = HuaweiCloud(raw, proxy_url)
    devices = client.list_devices()
    def one(device):
        try:
            return normalize(device, account_id, client.query(device))
        except ValueError:
            return normalize(device, account_id)
    with ThreadPoolExecutor(max_workers=4) as pool:
        return list(pool.map(one, devices))
