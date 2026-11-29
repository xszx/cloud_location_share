# -*- coding: utf-8 -*-
"""定位分享抽象层（把「某台设备 / 某位家人现在在哪」暴露给精简共享页）

两个使用方
----------
* 主页面「分享位置」按钮：PC 出二维码，手机直接跳高德 App
* 精简共享页 ``/share.html``：家人只读定位（选成员 → 看位置 → 刷新 → 跳高德）

为什么要有这一层
----------------
vivo 的家人位置来自 ``/share/web/*``（密文通道），而以后接小米 / OPPO 时
坐标来源、坐标系、成员列表都不一样。上层页面只依赖 ``LocationSource`` 的
三个约定：

    list_targets()                 -> 可分享的目标（人 / 设备）列表
    fetch_location(target_id)      -> 该目标当前坐标（原始坐标系）
    coordinate                     -> 原始坐标属于 bd09 / gcj02 / wgs84

基类负责把它们规整成统一结构（含 GCJ02 坐标和高德跳转链接），所以
新接一个品牌只要实现两个方法：

    from share_link import LocationSource, register

    class XiaomiSource(LocationSource):
        key, label, provider = "xiaomi", "小米云", "xiaomi"
        coordinate = "gcj02"

        def list_targets(self):
            return [{"id": "...", "name": "..."}]

        def fetch_location(self, target_id):
            return {"longitude": ..., "latitude": ..., "time": ms,
                    "locationDesc": "...", "online": True}

    register(XiaomiSource())

注册后 ``/api/share/sources`` 会自动带上它，精简共享页也就能直接选到。
"""
from __future__ import annotations

import io
import math
import time
from typing import Any, Dict, List, Optional
from urllib.parse import urlencode

from vivo_find import ApiError

# --------------------------------------------------------------------------- #
# 坐标系
# --------------------------------------------------------------------------- #
_X_PI = math.pi * 3000.0 / 180.0
_A = 6378245.0
_EE = 0.00669342162296594323


def bd09_to_gcj02(lng: float, lat: float) -> tuple:
    """百度坐标 → 火星坐标（与前端 ``bd09ToGcj02`` 同一公式）"""
    x, y = lng - 0.0065, lat - 0.006
    z = math.sqrt(x * x + y * y) - 0.00002 * math.sin(y * _X_PI)
    t = math.atan2(y, x) - 0.000003 * math.cos(x * _X_PI)
    return z * math.cos(t), z * math.sin(t)


def _out_of_china(lng: float, lat: float) -> bool:
    return not (72.004 <= lng <= 137.8347 and 0.8293 <= lat <= 55.8271)


def _transform_lat(lng: float, lat: float) -> float:
    ret = -100.0 + 2.0 * lng + 3.0 * lat + 0.2 * lat * lat
    ret += 0.1 * lng * lat + 0.2 * math.sqrt(abs(lng))
    ret += (20.0 * math.sin(6.0 * lng * math.pi) + 20.0 * math.sin(2.0 * lng * math.pi)) * 2.0 / 3.0
    ret += (20.0 * math.sin(lat * math.pi) + 40.0 * math.sin(lat / 3.0 * math.pi)) * 2.0 / 3.0
    ret += (160.0 * math.sin(lat / 12.0 * math.pi) + 320 * math.sin(lat * math.pi / 30.0)) * 2.0 / 3.0
    return ret


def _transform_lng(lng: float, lat: float) -> float:
    ret = 300.0 + lng + 2.0 * lat + 0.1 * lng * lng
    ret += 0.1 * lng * lat + 0.1 * math.sqrt(abs(lng))
    ret += (20.0 * math.sin(6.0 * lng * math.pi) + 20.0 * math.sin(2.0 * lng * math.pi)) * 2.0 / 3.0
    ret += (20.0 * math.sin(lng * math.pi) + 40.0 * math.sin(lng / 3.0 * math.pi)) * 2.0 / 3.0
    ret += (150.0 * math.sin(lng / 12.0 * math.pi) + 300.0 * math.sin(lng / 30.0 * math.pi)) * 2.0 / 3.0
    return ret


def wgs84_to_gcj02(lng: float, lat: float) -> tuple:
    """WGS84（GPS 原始）→ 火星坐标，给以后接 GPS 类来源用"""
    if _out_of_china(lng, lat):
        return lng, lat
    dlat = _transform_lat(lng - 105.0, lat - 35.0)
    dlng = _transform_lng(lng - 105.0, lat - 35.0)
    radlat = lat / 180.0 * math.pi
    magic = math.sin(radlat)
    magic = 1 - _EE * magic * magic
    sqrtmagic = math.sqrt(magic)
    dlat = (dlat * 180.0) / ((_A * (1 - _EE)) / (magic * sqrtmagic) * math.pi)
    dlng = (dlng * 180.0) / (_A / sqrtmagic * math.cos(radlat) * math.pi)
    return lng + dlng, lat + dlat


def to_gcj02(lng: float, lat: float, coordinate: str = "bd09") -> tuple:
    coordinate = (coordinate or "bd09").lower()
    if coordinate in ("gcj02", "gcj", "amap", "gaode"):
        return lng, lat
    if coordinate in ("wgs84", "gps", "wgs"):
        return wgs84_to_gcj02(lng, lat)
    return bd09_to_gcj02(lng, lat)


# --------------------------------------------------------------------------- #
# 高德链接
# --------------------------------------------------------------------------- #
AMAP_SRC = "vivo-find-local"


def amap_url(lng: float, lat: float, name: str = "", desc: str = "") -> str:
    """高德 URI API：手机打开会直接拉起 App，PC 打开是网页版地图。

    ``coordinate=gaode`` 声明传入的是 GCJ02；``callnative=1`` 让手机
    优先调起 App（没装 App 时高德会自己引导下载）。
    """
    params = {
        "position": "%.6f,%.6f" % (lng, lat),
        "name": name or "位置",
        "src": AMAP_SRC,
        "coordinate": "gaode",
        "callnative": "1",
    }
    if desc:
        params["desc"] = desc
    return "https://uri.amap.com/marker?" + urlencode(params)


def render_qr_svg(data: str) -> Optional[bytes]:
    """二维码 SVG；没装 qrcode 时返回 None（调用方降级成纯链接）"""
    try:
        import qrcode
        import qrcode.image.svg
    except Exception:  # noqa: BLE001
        return None
    img = qrcode.make(data, image_factory=qrcode.image.svg.SvgPathImage, box_size=10, border=2)
    buf = io.BytesIO()
    img.save(buf)
    return buf.getvalue()


def is_mobile_ua(ua: str) -> bool:
    ua = (ua or "").lower()
    return any(
        k in ua
        for k in ("android", "iphone", "ipod", "ipad", "mobile", "harmonyos", "micromessenger")
    )


def share_page_url(base_url: str, source_key: str, target_id: str, name: str = "") -> str:
    params = {"source": source_key, "id": target_id}
    if name:
        params["name"] = name
    return "%s/share.html?%s" % (
        (base_url or "").rstrip("/"),
        urlencode(params),
    )


def build_share_payload(
    source: "LocationSource",
    target_id: str,
    base_url: str,
    ua: str = "",
) -> Dict[str, Any]:
    """分享时要给前端的全部内容（位置 + 高德链接 + 精简共享页链接）

    返回 ``hasLocation: False`` 而不是抛错：目标存在但暂时没坐标时，
    精简共享页仍要能把原因（对方未共享 / 设备离线）显示出来。
    """
    data = source.location(target_id)
    return {
        "source": source.key,
        "amapUrl": data.get("amapUrl") or "",
        "shareUrl": share_page_url(
            base_url, source.key, target_id,
            (data.get("target") or {}).get("name") or "",
        ),
        "isMobile": is_mobile_ua(ua),
        "name": (data.get("target") or {}).get("name") or "",
        "hasLocation": bool(data.get("hasLocation")),
        "location": data,
    }


# --------------------------------------------------------------------------- #
# 来源抽象
# --------------------------------------------------------------------------- #
class LocationSource:
    """一个「位置来源」= 一组可分享目标 + 每目标的当前坐标"""

    key: str = ""
    label: str = ""
    provider: str = ""
    #: 原始坐标所属坐标系，基类据此换算成 GCJ02 给高德用
    coordinate: str = "bd09"

    # ---- 子类实现 ----
    def list_targets(self) -> List[Dict[str, Any]]:
        raise NotImplementedError

    def fetch_location(self, target_id: str) -> Dict[str, Any]:
        raise NotImplementedError

    # ---- 对上层 ----
    def describe(self) -> Dict[str, Any]:
        return {
            "key": self.key,
            "label": self.label or self.key,
            "provider": self.provider or self.key,
            "coordinate": self.coordinate,
        }

    def targets(self) -> List[Dict[str, Any]]:
        out: List[Dict[str, Any]] = []
        for item in self.list_targets() or []:
            if not isinstance(item, dict):
                continue
            tid = str(item.get("id") or item.get("openid") or "").strip()
            if not tid:
                continue
            loc = item.get("location") if isinstance(item.get("location"), dict) else {}
            out.append(
                {
                    "id": tid,
                    "name": item.get("name") or item.get("nickname") or "未命名",
                    "subtitle": item.get("subtitle") or "",
                    "avatar": item.get("avatar") or "",
                    "online": bool(item.get("online")),
                    "onlineText": item.get("onlineText") or ("在线" if item.get("online") else "离线"),
                    "hasLocation": bool(loc.get("hasLocation")),
                    "time": loc.get("time"),
                }
            )
        return out

    def location(self, target_id: str) -> Dict[str, Any]:
        raw = self.fetch_location(target_id) or {}
        if not isinstance(raw, dict):
            raise ApiError("SHARE_TARGET", "来源返回的位置格式不对")
        lng, lat = raw.get("longitude"), raw.get("latitude")
        try:
            lng = float(lng)
            lat = float(lat)
        except (TypeError, ValueError):
            lng = lat = None
        ok = lng is not None and lat is not None and lng != 0 and lat != 0
        gcj: Dict[str, Any] = {}
        url = ""
        if ok:
            glng, glat = to_gcj02(lng, lat, self.coordinate)
            gcj = {
                "longitude": round(glng, 6),
                "latitude": round(glat, 6),
                "coordinate": "gcj02",
            }
            url = amap_url(glng, glat, raw.get("name") or "", raw.get("locationDesc") or "")
        return {
            "source": self.key,
            "target": {
                "id": target_id,
                "name": raw.get("name") or "",
                "avatar": raw.get("avatar") or "",
            },
            "hasLocation": ok,
            "longitude": lng,
            "latitude": lat,
            "coordinate": self.coordinate,
            "gcj": gcj,
            "time": raw.get("time"),
            "locationDesc": raw.get("locationDesc") or "",
            "online": raw.get("online"),
            "onlineText": raw.get("onlineText") or ("在线" if raw.get("online") else "离线"),
            "reason": raw.get("reason") or "",
            "amapUrl": url,
            "refreshTime": int(time.time() * 1000),
        }


# --------------------------------------------------------------------------- #
# vivo 家人共享
# --------------------------------------------------------------------------- #
_SHARED_BY_TEXT = {
    "1": "我共享给对方",
    "2": "对方共享给我",
    "9": "对方已把我移出",
}


def _reason(member: Dict[str, Any]) -> str:
    """没有位置时给出和官方一致的原因文案"""
    shared_by = str(member.get("sharedBy"))
    if shared_by == "1":
        return "对方未与您共享位置"
    if shared_by == "9":
        return "对方已将您移出共享成员列表"
    if shared_by == "2":
        return "对方的设备未联网或已关机"
    return "暂无位置"


class VivoFamilySource(LocationSource):
    """vivo 家人位置共享（``/share/web/*``，MaodunCipher 密文通道）"""

    key = "vivo-family"
    label = "vivo 家人共享"
    provider = "vivo"
    coordinate = "bd09"

    def list_targets(self) -> List[Dict[str, Any]]:
        import vivo_share
        from vivo_share import SHARE

        raw = SHARE.contacts()
        code = raw.get("code")
        if code not in (0, None):
            raise ApiError(code, raw.get("msg") or "成员列表获取失败")
        members = vivo_share.normalize_members(raw.get("data") or {})
        out: List[Dict[str, Any]] = []
        for m in members:
            loc = m.get("location") or {}
            out.append(
                {
                    "id": m.get("openid"),
                    "name": m.get("nickname"),
                    "subtitle": _SHARED_BY_TEXT.get(str(m.get("sharedBy")), ""),
                    "avatar": m.get("avatar") or "",
                    "online": m.get("onlineText") == "在线",
                    "onlineText": m.get("onlineText") or "离线",
                    "location": loc,
                }
            )
        return out

    def fetch_location(self, target_id: str) -> Dict[str, Any]:
        import vivo_share
        from vivo_share import SHARE

        raw = SHARE.contact(target_id)
        code = raw.get("code")
        if code not in (0, None):
            raise ApiError(code, raw.get("msg") or "成员位置获取失败")
        payload = raw.get("data") or {}
        if not isinstance(payload, dict) or not ("shareInfo" in payload or "lastLocation" in payload):
            payload = payload.get("contact") or payload
        member = vivo_share.normalize_member(payload if isinstance(payload, dict) else {})
        member.setdefault("openid", target_id)
        loc = member.get("location") or {}
        reason = "" if loc.get("hasLocation") else _reason(member)
        return {
            "name": member.get("nickname") or "",
            "avatar": member.get("avatar") or "",
            "longitude": loc.get("longitude"),
            "latitude": loc.get("latitude"),
            "time": loc.get("time"),
            "locationDesc": loc.get("locationDesc") or "",
            "online": member.get("onlineText") == "在线",
            "onlineText": member.get("onlineText") or "离线",
            "reason": reason,
        }


# --------------------------------------------------------------------------- #
# vivo 设备（我的设备 / 家人共享设备）——设备列表里缓存的最后位置
# --------------------------------------------------------------------------- #
class VivoDeviceSource(LocationSource):
    """查找设备列表里的设备位置（``/findphone/v3/devices`` 的 ``location`` 字段）

    这里只用设备列表缓存的最后位置，不会下发定位指令（分享页要的是「现在在哪」，
    不该顺手打扰对方设备）。要实时位置请先在主页面点「立即定位」。
    """

    key = "vivo-device"
    label = "查找设备"
    provider = "vivo"
    coordinate = "bd09"

    def _devices(self) -> List[Dict[str, Any]]:
        import vivo_find

        api = vivo_find.VivoFind()
        obj = api.devices(0)
        code = obj.get("code")
        # 302 = 找不到开启的设备：账号下确实没有设备，按空列表处理（分享页显示「没有可分享的对象」）
        if code == 302:
            return []
        if code not in (0, None):
            raise ApiError(code, obj.get("msg") or "设备列表获取失败")
        data = obj.get("data") or {}
        out: List[Dict[str, Any]] = []
        for dev in data.get("myDevices") or []:
            out.append(dev)
        for dev in data.get("iotDevices") or []:
            out.append(dev)
        for group in data.get("memberDeviceListResults") or []:
            owner = group.get("memberOpenid") or group.get("openid") or ""
            for dev in group.get("devices") or []:
                if not isinstance(dev, dict):
                    continue
                item = dict(dev)
                item["memberOpenid"] = owner
                item["_family"] = True
                out.append(item)
        return [d for d in out if isinstance(d, dict) and d.get("emmcId")]

    def list_targets(self) -> List[Dict[str, Any]]:
        out: List[Dict[str, Any]] = []
        for dev in self._devices():
            loc = dev.get("location") or {}
            online = str(dev.get("online")) in ("1", "True")
            name = dev.get("deviceName") or dev.get("model") or dev.get("emmcId")
            if dev.get("memberOpenid"):
                name = "%s（家人的设备）" % name
            out.append(
                {
                    "id": dev.get("emmcId"),
                    "name": name,
                    "subtitle": dev.get("model") or "",
                    "avatar": "",
                    "online": online,
                    "onlineText": "在线" if online else "离线",
                    "location": {
                        "longitude": loc.get("longitude"),
                        "latitude": loc.get("latitude"),
                        "time": loc.get("time"),
                        "locationDesc": loc.get("locationDesc") or "",
                        "hasLocation": bool(loc.get("longitude")),
                    },
                }
            )
        return out

    def fetch_location(self, target_id: str) -> Dict[str, Any]:
        for dev in self._devices():
            if dev.get("emmcId") != target_id:
                continue
            loc = dev.get("location") or {}
            has = bool(loc.get("longitude"))
            online = str(dev.get("online")) in ("1", "True")
            name = dev.get("deviceName") or dev.get("model") or target_id
            return {
                "name": name,
                "longitude": loc.get("longitude"),
                "latitude": loc.get("latitude"),
                "time": loc.get("time"),
                "locationDesc": loc.get("locationDesc") or "",
                "online": online,
                "onlineText": "在线" if online else "离线",
                "reason": "" if has else (
                    "设备离线且没有缓存位置" if not online else "设备还没有上报位置"
                ),
            }
        raise ApiError(-1, "设备不存在，请刷新设备列表")


# --------------------------------------------------------------------------- #
# 注册表
# --------------------------------------------------------------------------- #
REGISTRY: Dict[str, LocationSource] = {}
DEFAULT_SOURCE = "vivo-family"


def register(source: LocationSource) -> LocationSource:
    REGISTRY[source.key] = source
    return source


def get(key: str = "") -> LocationSource:
    key = (key or "").strip() or DEFAULT_SOURCE
    src = REGISTRY.get(key)
    if src is None:
        raise ApiError("SHARE_SOURCE", "未知的位置来源：" + key)
    return src


def describe_all() -> List[Dict[str, Any]]:
    return [src.describe() for src in REGISTRY.values()]


register(VivoFamilySource())
register(VivoDeviceSource())
