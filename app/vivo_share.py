# -*- coding: utf-8 -*-
"""家庭位置共享客户端（``/share/web/*`` + MaodunCipher）

逆向依据
--------
* ``work/web/find_app.js`` 的 ``acd9`` 模块（api/share）：全部 ``/share/web/*`` 路径
* ``work/web/find_app.js`` 的 axios 请求拦截器 ``f``：
      ``v = /share\\/web.+/``，命中后把请求改写成「密文通道」
          Content-Type: application/json
          body        = {"jvq_param": MaodunCipher.encrypt(JSON.stringify(params))}
          响应        = {"jvq_response": <密文>}
          transformResponse 里 MaodunCipher.decrypt(...) 再取 ``.data``
* ``work/web/fp/chunk-448a4b29.js`` 的 ``Kt``（导出成 ``window.MaodunCipher``）

密文格式（``Kt.encrypt``，已由 ``work/maodun_probe.py`` 用真实服务端验证）
------------------------------------------------------------------------
    blob   = [2B prefix][8B crc8][header][AES-128-CBC/PKCS7(plaintext)]
    prefix = len(crc8 + header) + 2                    （大端 uint16）
    crc8   = 4B 0x00000000 + 4B crc32(header)          （大端）
    header = protocalType(2B)=0x0020 | magic(2B)=203 | keyVersion(2B)=1
             | encType(1B) | tokenLen(1B)=17 | token(17B)="com.vivo.webcloud"
             | aesIv(16B ASCII) | rsaKeyLen(2B)=256 | RSA_PKCS1_v1_5(aesKey)
    AES key / iv 每次请求随机生成（``Kt.randomGenerate(16)``，字符表 0-9A-Z），
    服务端用 header 里的 RSA 密文解出 key，所以随机 key 合法。
    base64 用 ``+/`` → ``-_`` 且去掉 ``=``。

响应解密用的是**同一个** aesKey/aesIv（官方 ``Kt.decrypt`` 读模块级
``kt.aesKey``），所以本模块用一次性的 ``MaodunCipher`` 实例持有这一对 key。

注意
----
``/usrprd/v5/family/*``（usrsys.vivo.com.cn）是账号域的「家庭群组」接口，
负责家庭云空间 / 成员管理 / 孩子账号，**不含位置**，也不走这层加密。
两者不是一回事，见 ``docs/接口对照.md`` 第 15 章。
"""
from __future__ import annotations

import base64
import binascii
import json
import random
import time
from typing import Any, Dict, List, Optional

from Cryptodome.Cipher import AES, PKCS1_v1_5
from Cryptodome.PublicKey import RSA
from Cryptodome.Util.Padding import pad, unpad

from vivo_find import BASE, ORIGIN, SESSION, ApiError, Session

# /share/web/* 与 /findphone/* 同域
SHARE_BASE = BASE

# Kt.randomGenerate 的字符表（36 个），key / iv 都从中取
KEY_CHARS = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"

# chunk-448a4b29.js 里 Dt 解 base64 后第 10+tokenLen 字节起的 PEM
PUBLIC_PEM = """-----BEGIN PUBLIC KEY-----
MIIBIjANBgkqhkiG9w0BAQEFAAOCAQ8AMIIBCgKCAQEAhA1BAfh2f9nUpQRKqSMha2LvXlVU2Ap5WS9roL1Xzz+aW7QgV6KGiD/lHpJeIjTDqt2P0QwNLwN9sNo220oIVzQJ2TV1WDvEc7EG0NZZh8WlMPpKzI3C9La2bEHnuX/Gf1NwB0MxUEua7Lb+//TfzSvp1YulTd5xRgXr5rj6WT0zs7T2t4Z91SJqVI0xNjL+9M5e81OUUTcYkbMkiwOdqtCQRrKCP6+jhpOQj46NG5k27yRblGUO63HTQNKudWZGjG1p7DoI/KFE/9LamdzOmNwM6XBLaoxEtyEDYEA/OGffbvgskLBIx9oCLLe5h5YKGEgEwa4Sq0IvjdOdd23o/wIDAQAB
-----END PUBLIC KEY-----"""

TOKEN = b"com.vivo.webcloud"
MAGIC = 203
PROTOCOL_TYPE = 0x0020
KEY_VERSION = 1
# encType 必须是 0x41（AES-128-CBC）。
# 依据：chunk-448a4b29.js 里 Dt（服务端公钥头）第 4 字节 = 0x41；
# 实测用 0x11 时服务端回 {"retcode":10000,"message":"unsupported decrypt type: 17"}，
# 用 0x00 时服务端不报错但也不解密（全部参数都算空），只有 0x41 才真正解出参数。
ENC_TYPE = 0x41

_RSA_CACHE: List[Any] = []


def random_key(n: int = 16) -> str:
    return "".join(random.choice(KEY_CHARS) for _ in range(n))


def _rsa() -> Any:
    if not _RSA_CACHE:
        _RSA_CACHE.append(RSA.import_key(PUBLIC_PEM))
    return _RSA_CACHE[0]


def _b64url(raw: bytes) -> str:
    return (
        base64.b64encode(raw)
        .decode()
        .replace("+", "-")
        .replace("/", "_")
        .replace("=", "")
    )


_B64_CHARS = set(
    "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/"
)


def _unb64url(text: str) -> bytes:
    """官方 decrypt 先做 ``-``→``+`` / ``_``→``/``，再剔掉非法字符"""
    text = (text or "").replace("-", "+").replace("_", "/")
    text = "".join(ch for ch in text if ch in _B64_CHARS)
    return base64.b64decode(text + "=" * (-len(text) % 4))


# --------------------------------------------------------------------------- #
# MaodunCipher
# --------------------------------------------------------------------------- #
class MaodunCipher:
    """``Kt.encrypt`` / ``Kt.decrypt`` 的 Python 版（一次请求一对 key）"""

    def __init__(self) -> None:
        self.key = random_key(16)
        self.iv = random_key(16)

    # ---- 请求 ----
    def encrypt(self, payload: Any) -> str:
        plain = (
            payload
            if isinstance(payload, str)
            else json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        )
        rsa_key = PKCS1_v1_5.new(_rsa()).encrypt(self.key.encode())
        header = b"".join(
            [
                PROTOCOL_TYPE.to_bytes(2, "big"),
                MAGIC.to_bytes(2, "big"),
                KEY_VERSION.to_bytes(2, "big"),
                bytes([ENC_TYPE]),
                bytes([len(TOKEN)]),
                TOKEN,
                self.iv.encode(),
                len(rsa_key).to_bytes(2, "big"),
                rsa_key,
            ]
        )
        crc = binascii.crc32(header) & 0xFFFFFFFF
        block = b"\x00\x00\x00\x00" + crc.to_bytes(4, "big") + header
        body = AES.new(self.key.encode(), AES.MODE_CBC, self.iv.encode()).encrypt(
            pad(plain.encode("utf-8"), 16)
        )
        return _b64url((len(block) + 2).to_bytes(2, "big") + block + body)

    # ---- 响应 ----
    def decrypt(self, text: str) -> Any:
        """返回解析后的 JSON；官方 decrypt 返回 ``{code, data}``，这里直接给数据"""
        raw = _unb64url(text)
        if len(raw) < 34:
            raise ApiError("SHARE_MAGIC", "密文长度不足")
        if int.from_bytes(raw[12:14], "big") != MAGIC:
            raise ApiError("SHARE_MAGIC", "magic number 不是 %d" % MAGIC)
        token_len = raw[17]
        off = token_len + 34
        key_len = int.from_bytes(raw[off:off + 2], "big")
        body = raw[off + 2 + key_len:]
        plain = unpad(
            AES.new(self.key.encode(), AES.MODE_CBC, self.iv.encode()).decrypt(body),
            16,
        )
        text = plain.decode("utf-8")
        try:
            return json.loads(text)
        except Exception:  # noqa: BLE001
            return text


# --------------------------------------------------------------------------- #
# 客户端
# --------------------------------------------------------------------------- #
class ShareClient:
    """``/share/web/*``：家人位置共享（成员列表 / 成员详情 / 孩子在用设备 / 位置提醒）"""

    def __init__(self, session: Optional[Session] = None):
        self.session = session or SESSION

    def call(self, path: str, params: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        cipher = MaodunCipher()
        headers = {
            "Content-Type": "application/json",
            "x-yun-find": "1",
            "x-yun-csrftoken": self.session.csrftoken,
        }
        s = self.session.requests_session()
        r = s.post(
            SHARE_BASE + path,
            data=json.dumps({"jvq_param": cipher.encrypt(params or {"acceptError": True})}),
            headers=headers,
            timeout=30,
        )
        try:
            data = r.json()
        except Exception:  # noqa: BLE001
            raise ApiError(r.status_code, "响应不是 JSON：" + r.text[:200])

        # 未登录 / 风控：服务端直接回明文 JSON，原样透传
        if not isinstance(data, dict) or "jvq_response" not in data:
            return data if isinstance(data, dict) else {"code": -1, "msg": str(data)[:200]}

        plain = cipher.decrypt(data["jvq_response"])
        if isinstance(plain, str):
            try:
                plain = json.loads(plain)
            except Exception:  # noqa: BLE001
                return {"code": -1, "msg": "响应解密后不是 JSON：" + plain[:200]}
        if not isinstance(plain, dict):
            return {"code": -1, "msg": "响应格式异常"}
        plain.setdefault("code", 0)
        return plain

    # ---------------- 只读 ----------------
    def web_init(self) -> Dict[str, Any]:
        """data.accountRole：1 = 家长 / 主账号，2 = 孩子账号"""
        return self.call("/share/web/init", {"acceptError": True})

    def contacts(self) -> Dict[str, Any]:
        """共享成员列表：data.contactDTOList"""
        return self.call("/share/web/contact/queryAllContacts", {"acceptError": True})

    def contact(self, openid: str) -> Dict[str, Any]:
        """单个成员详情：data.{shareInfo,lastLocation,onlineStatus,supportGeofence}"""
        return self.call(
            "/share/web/contact/querySingleContacts",
            {"acceptError": True, "target": openid},
        )

    def child_devices(self, openid: str) -> Dict[str, Any]:
        """孩子账号下的设备（accountRole == 2 时用来选「代表孩子位置的设备」）"""
        return self.call(
            "/share/web/contact/queryChildDevices",
            {"acceptError": True, "openid": openid},
        )

    def user_status(self) -> Dict[str, Any]:
        return self.call("/share/web/user/queryUserStatus", {"acceptError": True})

    def events(self, openid: str, page_no: int = 1, page_size: int = 50) -> Dict[str, Any]:
        """位置提醒记录：data.{rows,count}（官方保存 90 天）"""
        return self.call(
            "/share/web/geofence/queryEventList",
            {
                "acceptError": True,
                "openid": openid,
                "pageNo": page_no,
                "pageSize": page_size,
            },
        )

    def fences(self, openid: str) -> Dict[str, Any]:
        """已设置的位置提醒（电子围栏）"""
        return self.call(
            "/share/web/geofence/queryList", {"acceptError": True, "target": openid}
        )

    def query_notice(self, openid: str) -> Dict[str, Any]:
        return self.call(
            "/share/web/geofence/queryNoticeList", {"acceptError": True, "target": openid}
        )

    def unshared_family_members(self) -> Dict[str, Any]:
        """家庭群组里还没开启位置共享的成员

        官方 acd9 定义了它，但下载到的分包里没有调用点（同 queryOwner 的情况），
        所以只保留后端能力，前端不出入口。
        """
        return self.call(
            "/share/web/contact/queryUnsharedFamilyMember", {"acceptError": True}
        )

    # ---------------- 写 ----------------
    def switch_child_device(self, openid: str, emmc_id: str) -> Dict[str, Any]:
        return self.call(
            "/share/web/contact/switchChildDevice",
            {"acceptError": True, "openid": openid, "emmcId": emmc_id},
        )

    def remove_share(self, openid: str) -> Dict[str, Any]:
        """把对方移出共享成员列表，并停止向他共享我的位置"""
        return self.call(
            "/share/web/contact/removeShare", {"acceptError": True, "target": openid}
        )


SHARE = ShareClient()


# --------------------------------------------------------------------------- #
# 结果规整
# --------------------------------------------------------------------------- #
def ctime_to_ms(value: Any) -> Optional[int]:
    """``lastLocation.ctime`` 是字符串时间；device.location.time 是毫秒时间戳。
    两种都吃，前端统一按毫秒处理。"""
    if value is None or value == "":
        return None
    if isinstance(value, (int, float)):
        return int(value)
    text = str(value).strip()
    if text.isdigit():
        return int(text)
    norm = text.replace("/", "-").replace("T", " ")
    if norm.endswith("Z"):
        norm = norm[:-1]
    # 去掉时区尾巴 +0800 / +08:00 / -05:00
    for i in range(len(norm) - 1, 0, -1):
        if norm[i] in "+-":
            tail = norm[i:]
            if len(tail) in (5, 6) and tail[1:].replace(":", "").isdigit():
                norm = norm[:i]
            break
    norm = norm.split(".")[0].strip()
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            return int(time.mktime(time.strptime(norm, fmt)) * 1000)
        except Exception:  # noqa: BLE001
            continue
    return None


def _location(item: Dict[str, Any]) -> Dict[str, Any]:
    loc = item.get("lastLocation") or item.get("location") or {}
    if not isinstance(loc, dict):
        loc = {}
    lng, lat = loc.get("longitude"), loc.get("latitude")
    ok = lng not in (None, "", 0) and lat not in (None, "", 0)
    return {
        "longitude": lng if ok else None,
        "latitude": lat if ok else None,
        "time": ctime_to_ms(loc.get("ctime") or loc.get("time")),
        "locationDesc": loc.get("locationDesc") or "",
        "hasLocation": ok,
    }


SHARED_BY_TEXT = {
    "1": "我共享给对方",
    "2": "对方共享给我",
    "9": "对方已把我移出",
}


def normalize_member(item: Dict[str, Any]) -> Dict[str, Any]:
    """``contactDTOList[]`` 条目 → 前端直接可用的成员对象"""
    info = item.get("shareInfo") or {}
    openid = (
        info.get("openid")
        or item.get("openid")
        or item.get("target")
        or item.get("familyOpenid")
        or ""
    )
    shared_by = info.get("sharedBy")
    loc = _location(item)
    online = item.get("onlineStatus")
    try:
        rel = int(info.get("relationship") or 0)
    except (TypeError, ValueError):
        rel = 0
    return {
        "openid": openid,
        "nickname": info.get("remark") or info.get("nickname") or "家人",
        "remark": info.get("remark") or "",
        "avatar": info.get("avatar") or "",
        "relationship": rel,          # 1 = 家庭成员（官方在名字旁画家庭图标）
        "sharedBy": shared_by,
        "sharedByText": SHARED_BY_TEXT.get(str(shared_by), "未知"),
        "sharedToMe": str(shared_by) == "2",
        "online": online,             # 2 = 在线，其余按离线文案处理
        "onlineText": "在线" if str(online) == "2" else "离线",
        "location": loc,
        "supportGeofence": item.get("supportGeofence"),
        "hasIdentifyDevice": item.get("hasIdentifyDevice"),
        "accountRole": info.get("accountRole"),
        "hasGuard": info.get("hasGuard"),
    }


def normalize_members(data: Dict[str, Any]) -> List[Dict[str, Any]]:
    rows = data.get("contactDTOList") or data.get("contacts") or []
    return [normalize_member(x) for x in rows if isinstance(x, dict)]


def device_of_child(item: Dict[str, Any]) -> Dict[str, Any]:
    """把 ``queryChildDevices`` 的一条记录变成查找设备用的 dev 字典

    字段：``emmcId`` / ``imei`` / ``model`` / ``version`` / ``deviceType`` /
    ``asBindDevice``（是否「代表孩子位置」的那台）
    """
    return {
        "emmcId": item.get("emmcId") or "",
        "imei": item.get("imei") or "",
        "model": item.get("model") or "",
        "version": item.get("version") or "",
        "deviceType": item.get("deviceType") or "",
        "asBindDevice": bool(item.get("asBindDevice")),
        "devicePicture": item.get("devicePicture") or "",
    }


def family_dev(openid: str, child: Dict[str, Any]) -> Dict[str, Any]:
    """构造「家庭共享设备」，喂给 ``VivoFind`` 的 family 分支"""
    return {
        "emmcId": child.get("emmcId", ""),
        "imei": child.get("imei", ""),
        "model": child.get("model", ""),
        "version": child.get("version", ""),
        "memberOpenid": openid,
        "_family": True,
    }
