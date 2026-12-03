# -*- coding: utf-8 -*-
"""
vivo 查找设备（find.vivo.com.cn / webcloud.vivo.com.cn）客户端

所有接口依据：官方 Web 前端 find_app.js / pc-FindPhone-* 分包逆向（见 docs/接口对照.md）

约定
----
* 基址      https://webcloud.vivo.com.cn
* 方法      全部 POST
* 编码      application/x-www-form-urlencoded;charset=UTF-8
* 会话      Cookie（登录后由 passport 下发，含 vivo_yun_csrftoken）
* 额外头    x-yun-find: 1
            x-yun-csrftoken: <Cookie 中 vivo_yun_csrftoken 的值>
            Origin/Referer: https://find.vivo.com.cn
* 所有请求带 acceptError=true 时，服务端错误码也走 HTTP 200 + JSON
"""
from __future__ import annotations

import base64
import contextvars
import hashlib
import json
import os
import random
import string
import threading
import time
import uuid
from typing import Any, Dict, Iterable, List, Optional

import requests

BASE = "https://webcloud.vivo.com.cn"
ORIGIN = "https://find.vivo.com.cn"
BOUND_PAGE = ORIGIN + "/findphone/bound"

PASSPORT_AUTHORIZE = (
    "https://passport.vivo.com.cn/v3/web/login/authorize"
    "?client_id=218&redirect_uri=https://find.vivo.com.cn/findphone/bound"
)
PASSPORT_LOGOUT = (
    "https://passport.vivo.com.cn/v3/web/login/logout"
    "?client_id=218&redirect_uri=https://find.vivo.com.cn"
)

DATA_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")
SESSION_FILE = os.path.join(DATA_DIR, "session.json")
os.makedirs(DATA_DIR, exist_ok=True)


# --------------------------------------------------------------------------- #
# 会话（Cookie）持久化
# --------------------------------------------------------------------------- #
_COOKIE_KEYS = (
    "vivo_yun_csrftoken",
    "vivo_account_cookie_iqoo_vivotoken",
    "vivo_account_cookie_iqoo_openid",
)


class Session:
    """保存一份 Cookie 快照，并在请求时构造 requests.Session"""

    def __init__(self, session_file: str = SESSION_FILE, load: bool = True,
                 proxy_url: str = "") -> None:
        self._lock = threading.Lock()
        self.session_file = session_file
        self.proxy_url = proxy_url
        self.cookies: List[Dict[str, Any]] = []
        self.saved_at: float = 0.0
        self.source: str = ""
        if load:
            self.load()

    # ---------------- 读写 ----------------
    def load(self) -> bool:
        if not os.path.exists(self.session_file):
            return False
        try:
            with open(self.session_file, "r", encoding="utf-8") as fh:
                raw = json.load(fh)
        except Exception:
            return False
        self.cookies = raw.get("cookies") or []
        self.saved_at = raw.get("saved_at") or 0.0
        self.source = raw.get("source") or ""
        return bool(self.cookies)

    def save(self, cookies: Iterable[Dict[str, Any]], source: str = "") -> None:
        items: List[Dict[str, Any]] = []
        for c in cookies:
            if not c.get("name"):
                continue
            items.append(
                {
                    "name": c["name"],
                    "value": c.get("value", ""),
                    "domain": c.get("domain") or ".vivo.com.cn",
                    "path": c.get("path") or "/",
                    "secure": bool(c.get("secure", True)),
                    "httpOnly": bool(c.get("httpOnly", False)),
                }
            )
        with self._lock:
            self.cookies = items
            self.saved_at = time.time()
            self.source = source
            os.makedirs(os.path.dirname(self.session_file), exist_ok=True)
            with open(self.session_file, "w", encoding="utf-8") as fh:
                json.dump(
                    {"cookies": items, "saved_at": self.saved_at, "source": source},
                    fh,
                    ensure_ascii=False,
                    indent=1,
                )

    def importer(self, raw_text: str, persist: bool = True) -> int:
        """支持三种粘贴格式：
        1) 'a=1; b=2'            (浏览器 document.cookie / devtools 复制)
        2) JSON 数组 [{name,value,domain,...}]
        3) JSON 对象 {'name':'value'}
        """
        text = (raw_text or "").strip()
        if not text:
            return 0
        # 兼容从 DevTools 直接复制 "Cookie: a=1; b=2" 这种带前缀的形式
        if text.lower().startswith("cookie:"):
            text = text[7:].strip()
        cookies: List[Dict[str, Any]] = []
        if text.startswith("["):
            for c in json.loads(text):
                cookies.append(dict(c))
        elif text.startswith("{"):
            obj = json.loads(text)
            for k, v in obj.items():
                cookies.append({"name": k, "value": v, "domain": ".vivo.com.cn"})
        else:
            for part in text.replace("\n", ";").split(";"):
                if "=" not in part:
                    continue
                k, v = part.split("=", 1)
                cookies.append(
                    {"name": k.strip(), "value": v.strip(), "domain": ".vivo.com.cn"}
                )
        if persist:
            self.save(cookies, source="manual")
        else:
            self.cookies = cookies
            self.saved_at = time.time()
            self.source = "manual"
        return len(cookies)

    # ---------------- 状态 ----------------
    @property
    def csrftoken(self) -> str:
        for c in self.cookies:
            if c["name"] == "vivo_yun_csrftoken":
                return c["value"]
        return ""

    @property
    def openid(self) -> str:
        for c in self.cookies:
            if c["name"] == "vivo_account_cookie_iqoo_openid":
                return c["value"]
        return ""

    def has_login_cookie(self) -> bool:
        names = {c["name"] for c in self.cookies}
        return "vivo_account_cookie_iqoo_vivotoken" in names or "vivo_yun_csrftoken" in names

    def snapshot(self) -> Dict[str, Any]:
        return {
            "saved_at": self.saved_at,
            "source": self.source,
            "count": len(self.cookies),
            "has_login_cookie": self.has_login_cookie(),
            "has_csrftoken": bool(self.csrftoken),
            "openid": self.openid[:10] + "..." if self.openid else "",
            "names": [c["name"] for c in self.cookies],
        }

    # ---------------- 请求 ----------------
    def requests_session(self) -> requests.Session:
        s = requests.Session()
        s.headers.update(
            {
                "User-Agent": (
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                    "(KHTML, like Gecko) Chrome/157.0.0.0 Safari/537.36"
                ),
                "Origin": ORIGIN,
                "Referer": BOUND_PAGE,
                "Accept": "application/json, text/plain, */*",
            }
        )
        for c in self.cookies:
            s.cookies.set(
                c["name"],
                c["value"],
                domain=c.get("domain") or ".vivo.com.cn",
                path=c.get("path") or "/",
            )
        if self.proxy_url:
            s.proxies.update({"http": self.proxy_url, "https": self.proxy_url})
        return s


_DEFAULT_SESSION = Session()
_ACTIVE_SESSION = contextvars.ContextVar("vivo_active_session", default=None)


class SessionRouter:
    """Routes legacy global session references to the current request's account."""

    def _target(self):
        return _ACTIVE_SESSION.get() or _DEFAULT_SESSION

    def __getattr__(self, name):
        return getattr(self._target(), name)


SESSION = SessionRouter()


def use_session_for_request(session: Session):
    return _ACTIVE_SESSION.set(session)


def reset_request_session(token) -> None:
    _ACTIVE_SESSION.reset(token)


# --------------------------------------------------------------------------- #
# API 客户端
# --------------------------------------------------------------------------- #
class ApiError(RuntimeError):
    def __init__(self, code: Any, msg: str, payload: Optional[Dict] = None):
        super().__init__(f"[{code}] {msg}")
        self.code = code
        self.msg = msg
        self.payload = payload or {}


def _form(params: Dict[str, Any]) -> Dict[str, str]:
    """等价于前端 transformRequest：encodeURIComponent(key)=encodeURIComponent(value)&..."""
    out = {}
    for k, v in params.items():
        if v is None:
            v = ""
        if isinstance(v, bool):
            v = "true" if v else "false"
        out[str(k)] = str(v)
    return out


class VivoFind:
    def __init__(self, session: Optional[Session] = None):
        self.session = session or SESSION

    # ---------------- 底层 ----------------
    def call(self, path: str, params: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        url = BASE + path
        params = dict(params or {})
        headers = {
            "Content-Type": "application/x-www-form-urlencoded;charset=UTF-8",
            "x-yun-find": "1",
            "x-yun-csrftoken": self.session.csrftoken,
        }
        s = self.session.requests_session()
        r = s.post(url, data=_form(params), headers=headers, timeout=30)
        try:
            data = r.json()
        except Exception:
            raise ApiError(r.status_code, "响应不是 JSON：" + r.text[:200])
        return data

    # 未登录统一 21005
    @staticmethod
    def check(data: Dict[str, Any]) -> Dict[str, Any]:
        code = data.get("code")
        if code in (21005, 20005):
            raise ApiError(code, "登录状态失效，请重新登录", data)
        return data

    # ---------------- 设备列表 ----------------
    def devices(self, round_no: int = 0) -> Dict[str, Any]:
        return self.check(
            self.call("/findphone/v3/devices", {"acceptError": True, "round": round_no})
        )

    def devices_all(self, max_rounds: int = 8) -> Dict[str, Any]:
        """按官方轮询逻辑把在线状态补齐后返回最终结果"""
        data = self.devices(0)
        if data.get("code") not in (0, 302):
            return data
        seen = 0
        while seen < max_rounds:
            rnd = (data.get("data") or {}).get("round", -1)
            if rnd in (-1, None):
                break
            interval = (data.get("data") or {}).get("interval") or 1
            time.sleep(min(float(interval), 3.0))
            nxt = self.devices(rnd)
            if nxt.get("code") not in (0, 302):
                return nxt
            data = nxt
            seen += 1
        return data

    # ---------------- 设备分类：手机 / 家庭共享 / IoT ----------------
    @staticmethod
    def kind(dev: Dict[str, Any]) -> str:
        """返回 'phone' | 'family' | 'iot'，与官方前端的 selectType 对应"""
        # 家庭共享设备由 devices 结果的 memberDeviceListResults 注入 memberOpenid
        if dev.get("memberOpenid") or dev.get("_family"):
            return "family"
        if dev.get("iotMac"):
            return "iot"
        try:
            dt = int(dev.get("deviceType") or 0)
        except (TypeError, ValueError):
            dt = 0
        # 官方前端把 3/4/6/7 视为穿戴（IoT）；但只有带 emmcId 的手机才走手机分支
        if dt in (3, 4, 6, 7) and not dev.get("emmcId"):
            return "iot"
        return "phone"

    @staticmethod
    def identity(dev: Dict[str, Any], ear: bool = True) -> Dict[str, Any]:
        """官方前端为三类设备拼的公共参数

        ear=False 时不带 parentMac/earSide：官方只有 operate / polling /
        devicestatus 会把「选中的耳塞」拼进去；轨迹接口
        （pc-FindPhone-Share-Tracks-vue.js:getTracks）只拼
        {emmcId, imei, version, model} + {iotMac, deviceType, version:4}。
        """
        k = VivoFind.kind(dev)
        if k == "iot":
            # 官方 OnlineReminder.handleShareClick：先用 {emmcId, imei, version, model}
            # 再叠加 iotMac/deviceType 并把 version 覆盖成 4
            p = {
                "emmcId": dev.get("emmcId", ""),
                "imei": dev.get("imei", ""),
                "model": dev.get("model", ""),
                "iotMac": dev.get("iotMac", ""),
                "deviceType": dev.get("deviceType", ""),
                "version": 4,
            }
            if not ear:
                return p
            e = dev.get("_ear") or {}
            # 官方：void 0!==s.earSide && (parentMac; isEarSide 时再带 earSide)
            #       void 0===s.earSide && caseStatus 存在时带 caseStatus（整盒定位）
            if e.get("earSide") is not None:
                if e.get("parentMac"):
                    p["parentMac"] = e["parentMac"]
                if dev.get("_earSide"):
                    p["earSide"] = e["earSide"]
            elif dev.get("caseStatus") is not None:
                p["caseStatus"] = dev.get("caseStatus")
            return p
        if k == "family":
            return {
                "emmcId": dev.get("emmcId", ""),
                "imei": dev.get("imei", ""),
                "version": dev.get("version", ""),
                "model": dev.get("model", ""),
                "memberOpenid": dev.get("memberOpenid", ""),
                "memberEmmcid": dev.get("emmcId", ""),
            }
        return {
            "emmcId": dev.get("emmcId", ""),
            "imei": dev.get("imei", ""),
            "version": dev.get("version", ""),
            "model": dev.get("model", ""),
        }

    # 「前缀 → 接口」可用性矩阵。
    # 两份来源交叉验证：
    #   1) work/web/find_app.js 的 findphone 对象（官方前端实际调用点）
    #   2) work/probe_matrix.py 无凭据探测：接口存在 → 200 + {"code":21005}，
    #      不存在 → 200 + 3387 字节 HTML 404 页
    # 以「官方前端是否真的为这类设备调用过」为准，避免发明界面入口。
    SUPPORTED: Dict[str, set] = {
        "phone": {
            "devicestatus", "operate", "polling", "positionTrack", "locationHistory",
            "commands", "pictures", "lostMsg", "extroInfo", "snapPassword", "auth",
            "telvalid", "latestRemindInfo", "closeRemind", "updateRemind",
            "cancelClear", "closeDevice",
        },
        "family": {
            "devicestatus", "operate", "polling", "positionTrack", "locationHistory",
            "commands", "pictures", "lostMsg", "extroInfo", "snapPassword", "auth",
            "telvalid", "latestRemindInfo", "closeRemind", "updateRemind",
            "checkPassword",
        },
        "iot": {
            "devicestatus", "operate", "polling", "latestRemindInfo", "closeRemind",
            "updateRemind", "remove", "queryOwner",
        },
    }

    # 穿戴设备没有 /iot/<x> 版本，但官方会用「基础前缀 + IoT 参数」调用这些接口。
    # 证据：pc-FindPhone-Share-Tracks-vue.js
    #   k = "positionTrack"; [3,4,6,7].includes(deviceType) 时
    #   v = {...v, iotMac, deviceType, version: 4}，函数名不加 family 前缀。
    BASE_WITH_KIND: Dict[str, set] = {
        "iot": {"positionTrack"},
    }

    @classmethod
    def route(cls, kind: str, base: str) -> Optional[str]:
        """返回该 kind 下 base 应使用的路径前缀；None 表示官方无此调用。

        ''      → /findphone/<base>          （手机；穿戴的轨迹也走这里）
        '/family' / '/iot'                  → 对应子前缀
        """
        if base in cls.SUPPORTED.get(kind, set()):
            return "/" + kind if kind != "phone" else ""
        if base in cls.BASE_WITH_KIND.get(kind, set()):
            return ""
        return None

    def _require(self, kind: str, base: str) -> str:
        pref = self.route(kind, base)
        if pref is not None:
            return pref
        label = {"phone": "手机", "family": "家庭共享设备", "iot": "穿戴设备"}.get(kind, kind)
        raise ApiError(
            "UNSUPPORTED",
            f"{label}不支持该操作（官方前端未为它调用 {base}）",
        )

    def _kind_call(
        self, base: str, dev: Dict[str, Any], ear: bool = True, **extra: Any
    ) -> Dict[str, Any]:
        """按设备类型拼接 /findphone[/family|/iot]/<base>

        官方只有部分接口提供 family / iot 版本，拼错前缀会打到服务端 404；
        穿戴的轨迹反而走基础前缀。route() 统一决定前缀，其余情况直接拒绝。
        ear=False 用于轨迹这类官方不拼耳塞参数的接口。
        """
        k = self.kind(dev)
        pref = self._require(k, base)
        p = {"acceptError": True}
        p.update(self.identity(dev, ear=ear))
        p.update(extra)
        return self.check(self.call("/findphone" + pref + "/" + base, p))

    # ---- 通用（三种设备均可） ----
    def devicestatus_any(self, dev: Dict[str, Any], round_no: int = 0) -> Dict[str, Any]:
        """设备状态；返回 data.round != -1 时官方会继续轮询。

        官方三处调用点组合不同，这里按设备类型照抄：
          phone  bound.js:queryLostStatus  {emmcId,imei,version,round,refreshState,source:"homepage"}
          family chunk-2d0bdf19:queryWearableStatus
                 {version,model,imei,round,source:"devicepage",memberEmmcid,memberOpenid}
          iot    同上 + iotMac/deviceType/version=4（耳塞再加 parentMac/earSide）
        其中 source:"homepage" 那条是首页列表刷新用的，phone 保持原样。
        """
        if self.kind(dev) == "phone":
            return self._kind_call(
                "devicestatus", dev, round=round_no, source="homepage", refreshState=True
            )
        return self._kind_call("devicestatus", dev, round=round_no, source="devicepage")

    def operate_any(self, dev: Dict[str, Any], cmd_type: int, **extra) -> Dict[str, Any]:
        extra.setdefault("operateVersion", 1)
        return self._kind_call("operate", dev, cmdType=cmd_type, **extra)

    def operate_check_any(self, dev: Dict[str, Any], cmd_type: int) -> Dict[str, Any]:
        return self._kind_call(
            "operate", dev, cmdType=cmd_type, operateVersion=1, onlyCheckRisk=True
        )

    def polling_any(self, dev: Dict[str, Any], cmd_id: Any, round_no: int = 0) -> Dict[str, Any]:
        return self._kind_call("polling", dev, cmdId=cmd_id, round=round_no)

    def track_any(self, dev: Dict[str, Any]) -> Dict[str, Any]:
        # 官方 getTracks 只拼 {emmcId, imei, version, model}，
        # 穿戴再叠加 {iotMac, deviceType, version:4}，不带耳塞的 parentMac/earSide。
        return self._kind_call("positionTrack", dev, ear=False)

    def history_any(
        self, dev: Dict[str, Any], cursor: int = 0, page_size: int = 100
    ) -> Dict[str, Any]:
        return self._kind_call(
            "locationHistory", dev, cursor=cursor, pageSize=page_size, isNomalLocation=1
        )

    def commands_any(self, dev: Dict[str, Any]) -> Dict[str, Any]:
        return self._kind_call("commands", dev)

    def pictures_any(self, dev: Dict[str, Any]) -> Dict[str, Any]:
        return self._kind_call("pictures", dev)

    def lost_msg_any(self, dev: Dict[str, Any]) -> Dict[str, Any]:
        return self._kind_call("lostMsg", dev)

    def extro_info_any(self, dev: Dict[str, Any]) -> Dict[str, Any]:
        return self._kind_call("extroInfo", dev)

    def snap_password_any(self, dev: Dict[str, Any]) -> Dict[str, Any]:
        return self._kind_call("snapPassword", dev, operateVersion=1)

    def auth_precheck_any(self, dev: Dict[str, Any]) -> Dict[str, Any]:
        return self._kind_call("auth", dev, remoteSmsPermission=1)

    # ---- 撤销清除（清除数据指令的反向操作） ----
    def cancel_clear(self, dev: Dict[str, Any], sequence_no: str = "") -> Dict[str, Any]:
        # 官方 cancelClear 的调用点（pc-FindPhone-Share-Index-vue.js:cancelClear /
        # handleCancelClear）参数多一个 deviceType：
        #   { emmcId, deviceType, imei, model, version, sequenceNo?, acceptError }
        # 它只对手机存在（family/iot 无该 endpoint），所以 deviceType 直接取设备字段。
        self._require(self.kind(dev), "cancelClear")
        p = {
            "emmcId": dev.get("emmcId", ""),
            "deviceType": dev.get("deviceType", ""),
            "imei": dev.get("imei", ""),
            "model": dev.get("model", ""),
            "version": dev.get("version", ""),
            "acceptError": True,
        }
        if sequence_no:
            p["sequenceNo"] = sequence_no
        return self.check(self.call("/findphone/cancelClear", p))

    # ---- 关机（官方只有 /findphone/closeDevice，没有 family / iot 版本） ----
    def close_device(self, dev: Dict[str, Any], sequence_no: str = "") -> Dict[str, Any]:
        self._require(self.kind(dev), "closeDevice")
        p = {
            "emmcId": dev.get("emmcId", ""),
            "imei": dev.get("imei", ""),
            "model": dev.get("model", ""),
            "version": dev.get("version", ""),
            "operateVersion": 1,
            "acceptError": True,
        }
        if sequence_no:
            p["sequenceNo"] = sequence_no
        return self.check(self.call("/findphone/closeDevice", p))

    # ---- IoT 专属 ----
    def remove_iot(self, dev: Dict[str, Any], sequence_no: str = "") -> Dict[str, Any]:
        self._require(self.kind(dev), "remove")
        p = {
            "emmcId": dev.get("emmcId", ""),
            "iotDeviceType": dev.get("iotDeviceType", dev.get("deviceType", "")),
            "iotMac": dev.get("iotMac", ""),
        }
        ear = dev.get("_ear") or {}
        if ear.get("parentMac"):
            p["parentMac"] = ear["parentMac"]
            if dev.get("_earSide"):
                p["earSide"] = ear.get("earSide", "")
        if sequence_no:
            p["sequenceNo"] = sequence_no
        return self.check(self.call("/findphone/iot/remove", dict(p, acceptError=True)))

    def query_owner(self, dev: Dict[str, Any]) -> Dict[str, Any]:
        # 官方 WearableDetail.queryOwnership: queryOwner({ mac: selected.iotMac })
        self._require(self.kind(dev), "queryOwner")
        return self.check(
            self.call(
                "/findphone/iot/queryOwner",
                {"mac": dev.get("iotMac", ""), "acceptError": True},
            )
        )

    # ---- 在线提醒（上线通知） ----
    def remind_info(self, dev: Dict[str, Any]) -> Dict[str, Any]:
        # 三类设备都叫 latestRemindInfo，只是前缀不同
        return self._kind_call("latestRemindInfo", dev)

    def remind_close(self, dev: Dict[str, Any]) -> Dict[str, Any]:
        return self._kind_call("closeRemind", dev)

    def remind_update(self, dev: Dict[str, Any], **extra) -> Dict[str, Any]:
        return self._kind_call("updateRemind", dev, **extra)

    # ---------------- 二次验证 ----------------
    def send_verify_code(self, sequence_no: str, account_type: int) -> Dict[str, Any]:
        return self.check(
            self.call(
                "/findphone/sendVerifyCodeV2",
                {"acceptError": True, "sequenceNo": sequence_no, "accountType": account_type},
            )
        )

    def check_verify_code(
        self, sequence_no: str, code: str, account_type: int, ticket: str = "", const_id: str = "",
        dev: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        p = {
            "acceptError": True,
            "verifyCode": code,
            "sequenceNo": sequence_no,
            "accountType": account_type,
        }
        if ticket:
            p["ticket"] = ticket
            p["constID"] = const_id
        # 官方 Authdialog.checkAuthCode：短信/邮箱通道三种设备都走同一个
        # checkVerifyCodeV2（family 没有验证码版本），ticket/constID 仅在需要滑块时带
        return self.check(self.call("/findphone/checkVerifyCodeV2", p))

    def check_password(
        self, sequence_no: str, password: str, ticket: str = "", const_id: str = "",
        dev: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        md5 = hashlib.md5(password.strip().encode("utf-8")).hexdigest()
        p = {"acceptError": True, "password": md5, "sequenceNo": sequence_no}
        if ticket:
            p["ticket"] = ticket
            p["constID"] = const_id
        # 官方 Authdialog.checkPassword：family 分支保留 password，另加
        # memberOpenid + memberPassword，并改走 familyCheckPassword
        if dev is not None and self.kind(dev) == "family":
            p["memberPassword"] = md5
            p["memberOpenid"] = dev.get("memberOpenid", "")
            return self.check(self.call("/findphone/family/checkPassword", p))
        return self.check(self.call("/findphone/checkPasswordV2", p))

    def captcha_sdk(self, sequence_no: str) -> Dict[str, Any]:
        return self.check(
            self.call(
                "/findphone/captcha/getSdkUrl",
                {"acceptError": True, "sequenceNo": sequence_no},
            )
        )

    def captcha_verify(
        self, sequence_no: str, ticket: str, const_id: str
    ) -> Dict[str, Any]:
        return self.check(
            self.call(
                "/findphone/captcha/verify",
                {
                    "acceptError": True,
                    "sequenceNo": sequence_no,
                    "ticket": ticket,
                    "constID": const_id,
                },
            )
        )

    def check_risk(self, slider_no: str) -> Dict[str, Any]:
        return self.check(
            self.call("/findphone/checkRisk", {"acceptError": True, "sliderNo": slider_no})
        )

    # ---------------- 账号 ----------------
    def query_account(self) -> Dict[str, Any]:
        s = self.session.requests_session()
        # 该接口是 GET 且不加 csrf 头（拦截器对 /queryaccount 例外）
        r = s.get(
            BASE + "/queryaccount",
            headers={"x-yun-find": "1", "Referer": BOUND_PAGE},
            timeout=30,
        )
        try:
            return r.json()
        except Exception:
            return {"code": r.status_code, "msg": r.text[:200]}

    def is_logged_in(self) -> bool:
        try:
            d = self.query_account()
        except Exception:
            return False
        return d.get("code") == 0


def new_uuid() -> str:
    return str(uuid.uuid4())


def rand_nonce(n: int = 8) -> str:
    return "".join(random.choices(string.ascii_lowercase + string.digits, k=n))
