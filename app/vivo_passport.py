# -*- coding: utf-8 -*-
"""
vivo passport 登录（HTTP 版）

逆向依据（work/web/pp_app.js + work/web/ch_3579.js + work/web/ch_9695.js）：

* 所有登录接口走 `isSafe` 通道：
      key = 随机 16 位 hex
      encData = AES-128-CBC( PKCS7( a(params) ), key, IV="16-Bytes--String" ).hex()
      encKey  = RSA_PKCS1v1_5( key )  base64
      encVer  = "1_1_2"
  其中 a(params) 是把 dict 展开成 "k1=v1&k2=v2"（值做 URL 编码，不含数组）。
* 响应若以 "enc:" 开头，用同一个 key 做 AES 解密。
* 账号密码登录：POST /v3s2/web/login/login，密码先用 **另一把** RSA 公钥直接加密明文。
* 短信登录：POST /v5/smsLogin/p1（发码）、/v5/smsLogin/p2（校验码）。
* 风险拦截：返回 10110 表示触发顶象滑块；带 ticket 重试即可。
* 登录成功后响应里有 extendInfo.multiDomain = [{reqPath, ticket}, ...]，
  前端对每个 reqPath 单独 POST {ticket} 写入各域 Cookie，
  然后跳 /v3/web/login/authorize?... 完成 OAuth 回调，最终把 CSRF/登录 Cookie 落到
  find.vivo.com.cn 需要的域上。

本模块只负责「HTTP 能走通的部分」；10110 时返回 need_slider=True，
由前端页面用顶象 SDK 拿票（见 static/index.html 的 auth 面板）后再调重试。
"""
from __future__ import annotations

import base64
import json
import random
import string
import time
from typing import Any, Dict, List, Optional, Tuple

import requests
from Cryptodome.Cipher import AES, PKCS1_v1_5
from Cryptodome.PublicKey import RSA
from Cryptodome.Util.Padding import pad, unpad

# --------------------------------------------------------------------------- #
# 常量（全部来自官方前端打包产物）
# --------------------------------------------------------------------------- #
PASSPORT = "https://passport.vivo.com.cn"
CLIENT_ID = "218"
REDIRECT_URI = "https://find.vivo.com.cn/findphone/bound"
AUTHORIZE_URL = (
    PASSPORT + "/v3/web/login/authorize?client_id=" + CLIENT_ID + "&redirect_uri=" + REDIRECT_URI
)
LOGOUT_URL = (
    PASSPORT + "/v3/web/login/logout?client_id=" + CLIENT_ID + "&redirect_uri=https://find.vivo.com.cn"
)

# 保护 AES key 的公钥（jsEncrypt / ge()）
PUB_ENCKEY = (
    "MIIBIjANBgkqhkiG9w0BAQEFAAOCAQ8AMIIBCgKCAQEAgF21fulwAZs3l6ru8M2fLPDO9Y4+0zOF0Dblz7nO"
    "mrGYGDIpcPwegNYLvpQrcFq2YjfCzVF+n1xd+k8hiYxdwggp9oiB9UCN4MLr+qOZXtWKxBJDQAOn3w+tu0SwGw"
    "KsONI+CDGtF5l5yfjAunTYwLduc3aqZjPmo2UXbGdGqrGbxPS5lY3/kZykce+i+txO7vYfJevHYyg5eaOGfpjN"
    "8/666L60mv+Xpqd272c3VcbjbYW5ZJCljhZnHR+cPeAyn6P5encb0afQhoyz0LnARiRP51C9Nv4avG/RbGgD2o4"
    "asbaEXJ6zPgDxRE4e34EkhGM46XcmmJeQSA54LSJ43QIDAQAB"
)
# 保护密码的公钥（pwdjsEncrypt / be()）
PUB_PWD = (
    "MIIBIjANBgkqhkiG9w0BAQEFAAOCAQ8AMIIBCgKCAQEAvx8hiadNVZjfvJXGW++C0kDC+FJvrPpFp5ROsh7np"
    "VMdu8FyhaygNwBsaw4+6Kdbh8aJq6J1f8Ye0lwbwP9paPYUxXb3x+1tcLcMGrJ0DvJCDOVvBsjF9uFUbdjnuUX"
    "5FXfnc1jnPdBt7pq6BKdciJ8qgN5LIQnUKFP242maNDIoz6tVdnawY0LfekzMqH8xbXOz0LyX12nUnq9lqi6QHlE"
    "iS61gYeSU+lttQIFD2tDZajSWnY6Nb7T6VRKaJQKU4WiJ7frrjsGtj/eCwXO5jClRQJleED3KJ189Ii/rd4PkL"
    "OzrpryUGLBHBlDStNnYoeWIKL+8+2v+XzD5SXkZLwIDAQAB"
)
AES_IV = b"16-Bytes--String"

UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/157.0.0.0 Safari/537.36"
)

BASE_HEADERS = {
    "Content-Type": "application/x-www-form-urlencoded;charset=UTF-8",
    "X-Requested-With": "XMLHttpRequest",
    "User-Agent": UA,
    "Origin": PASSPORT,
    "Referer": PASSPORT + "/",
}

# 前端每个请求都会塞的公共参数
COMMON = {
    "countryCode": "CN",
    "deviceType": "pc",
    "locale": "zh_CN",
    "authcookie": "1",
    "e": "3",
    "msminv": "26060500",
}


# --------------------------------------------------------------------------- #
# 加解密
# --------------------------------------------------------------------------- #
def _rsa(pub_b64: str, raw: bytes) -> str:
    key = RSA.import_key(base64.b64decode(pub_b64))
    return base64.b64encode(PKCS1_v1_5.new(key).encrypt(raw)).decode()


def encrypt_password(plain: str) -> str:
    """对应前端 pwdjsEncrypt(pwd)"""
    return _rsa(PUB_PWD, plain.encode("utf-8"))


def serialize(params: Dict[str, Any]) -> str:
    """对应前端 A(e)：key=value 用 & 连接，值做 encodeURIComponent"""
    parts: List[str] = []
    for k, v in params.items():
        if v is None:
            v = ""
        if isinstance(v, bool):
            v = "1" if v else "0"
        parts.append("%s=%s" % (k, requests.utils.quote(str(v), safe="")))
    return "&".join(parts)


def pack(params: Dict[str, Any]) -> Tuple[Dict[str, str], str]:
    """加密封包，返回 (form, key)"""
    key = "".join(random.choice("0123456789abcdef") for _ in range(16))
    ct = AES.new(key.encode(), AES.MODE_CBC, AES_IV).encrypt(
        pad(serialize(params).encode("utf-8"), 16)
    )
    form = {
        "encData": ct.hex(),
        "encKey": _rsa(PUB_ENCKEY, key.encode()),
        "encVer": "1_1_2",
    }
    return form, key


def unpack(text: str, key: str) -> str:
    """响应 enc: 前缀解密"""
    if not text.startswith("enc:"):
        return text
    try:
        raw = bytes.fromhex(text[4:])
        return unpad(AES.new(key.encode(), AES.MODE_CBC, AES_IV).decrypt(raw), 16).decode("utf-8")
    except Exception:
        return text


def _nonce(n: int = 8) -> str:
    return "".join(random.choices(string.ascii_lowercase + string.digits, k=n))


def _with_common(params: Dict[str, Any]) -> Dict[str, Any]:
    d = dict(COMMON)
    d.update(params)
    d["timeStamp"] = int(time.time() * 1000)
    d["nounce"] = _nonce()
    return d


# --------------------------------------------------------------------------- #
# 客户端
# --------------------------------------------------------------------------- #
class PassportClient:
    def __init__(self) -> None:
        self.s = requests.Session()
        self.s.headers.update(BASE_HEADERS)

    # ---------------- 底层 ----------------
    def _post(self, path: str, params: Dict[str, Any]) -> Dict[str, Any]:
        form, key = pack(_with_common(params))
        r = self.s.post(PASSPORT + path, data=form, headers=BASE_HEADERS, timeout=30)
        text = unpack(r.text, key)
        try:
            data = json.loads(text)
        except Exception:
            data = {"code": -1, "msg": text[:300]}
        data["_http"] = r.status_code
        return data

    @staticmethod
    def _need_slider(data: Dict[str, Any]) -> bool:
        return data.get("code") == 10110

    # ---------------- 账号密码 ----------------
    def login_password(
        self,
        account: str,
        password: str,
        area_code: str = "86",
        ticket: str = "",
        random_num: str = "",
        const_id: str = "",
    ) -> Dict[str, Any]:
        params = {
            "account": account,
            "areaCode": area_code if account.isdigit() else "",
            "pwd": encrypt_password(password),
            "handleCoolingOffType": 0,
            "remember": 0,
            "ticket": ticket,
            "client_id": CLIENT_ID,
            "redirect_uri": REDIRECT_URI,
            "bizCode": "BC0064",
            # 带上滑块 SDK 版本，否则服务端一律要求滑块
            "sliderVersionType": 2,
            "clientType": 2,
        }
        if ticket:
            params["constID"] = const_id
        if random_num:
            params["randomNum"] = random_num
        data = self._post("/v3s2/web/login/login", params)
        if self._need_slider(data):
            data["need_slider"] = True
        return data

    # ---------------- 短信 ----------------
    def sms_send(
        self, phone: str, area_code: str = "86", ticket: str = "", random_num: str = "",
        const_id: str = "",
    ) -> Dict[str, Any]:
        params = {
            "phone": phone,
            "areaCode": area_code,
            "ticket": ticket,
            "randomNum": random_num,
            "client_id": CLIENT_ID,
            "smDeviceId": "",
            "sliderVersionType": 2,
            "clientType": 2,
        }
        if ticket:
            params["constID"] = const_id
        data = self._post("/v5/smsLogin/p1", params)
        if self._need_slider(data):
            data["need_slider"] = True
        return data

    def sms_login(
        self,
        phone: str,
        code: str,
        area_code: str = "86",
        ticket: str = "",
        random_num: str = "",
        const_id: str = "",
    ) -> Dict[str, Any]:
        params = {
            "phone": phone,
            "areaCode": area_code,
            "code": code,
            "handleCoolingOffType": 0,
            "remember": 0,
            "client_id": CLIENT_ID,
            "redirect_uri": REDIRECT_URI,
            "alreadySendCode": 1,
            "bizCode": "BC0063",
            "supportReplay": 1,
            "smDeviceId": "",
            "ticket": ticket,
            "randomNum": random_num,
            "sliderVersionType": 2,
            "clientType": 2,
        }
        if ticket:
            params["constID"] = const_id
        data = self._post("/v5/smsLogin/p2", params)
        if self._need_slider(data):
            data["need_slider"] = True
        return data

    # ---------------- 登录后收尾 ----------------
    def finish(self, result: Dict[str, Any]) -> Dict[str, Any]:
        """
        登录返回 0 后：
          1. 对 extendInfo.multiDomain 里每个 reqPath 单独 POST {ticket}
          2. GET /v3/web/login/authorize?... 让 passport 302 回 find.vivo.com.cn
          3. GET redirect_uri，落地 vivo_yun_csrftoken 等 Cookie
        返回 {'ok':bool, 'step':..., 'cookies':[...], 'detail':...}
        """
        domain_list = ((result.get("extendInfo") or {}).get("multiDomain")) or []
        set_ok, set_fail = 0, []
        for item in domain_list:
            req_path = item.get("reqPath") or ""
            ticket = item.get("ticket") or ""
            if not req_path:
                continue
            try:
                r = self.s.post(
                    req_path if req_path.startswith("http") else PASSPORT + req_path,
                    data={"ticket": ticket},
                    headers={
                        "Content-Type": "application/x-www-form-urlencoded;charset=UTF-8",
                        "User-Agent": UA,
                    },
                    timeout=30,
                    allow_redirects=True,
                )
                set_ok += 1 if r.status_code < 400 else 0
            except Exception as exc:  # noqa: BLE001
                set_fail.append({"reqPath": req_path, "err": str(exc)})

        # 走 OAuth 回调
        try:
            self.s.get(AUTHORIZE_URL, timeout=30, allow_redirects=True)
        except Exception:  # noqa: BLE001
            pass
        try:
            self.s.get(REDIRECT_URI, timeout=30, allow_redirects=True)
        except Exception:  # noqa: BLE001
            pass

        # 云服务侧可能把 csrftoken 写在接口响应里，逐个探一遍
        for probe in ("/cookie/buried", "/suite/config", "/queryaccount"):
            try:
                self.s.get(
                    "https://webcloud.vivo.com.cn" + probe,
                    headers={"x-yun-find": "1", "Referer": REDIRECT_URI, "User-Agent": UA},
                    timeout=20,
                )
            except Exception:  # noqa: BLE001
                pass

        cookies = self.dump()
        names = {c["name"] for c in cookies}
        return {
            "ok": "vivo_yun_csrftoken" in names
            or "vivo_account_cookie_iqoo_vivotoken" in names,
            "multiDomain": len(domain_list),
            "setOk": set_ok,
            "setFail": set_fail,
            "cookies": cookies,
            "names": sorted(names),
        }

    def dump(self) -> List[Dict[str, Any]]:
        out = []
        for c in self.s.cookies:
            if "vivo.com.cn" not in (c.domain or ""):
                continue
            out.append(
                {
                    "name": c.name,
                    "value": c.value or "",
                    "domain": c.domain or ".vivo.com.cn",
                    "path": c.path or "/",
                    "secure": True,
                    "httpOnly": False,
                }
            )
        return out

    # ---------------- 登出 ----------------
    def logout(self) -> Dict[str, Any]:
        try:
            r = self.s.get(LOGOUT_URL, timeout=30, allow_redirects=True)
            return {"status": r.status_code, "url": r.url}
        except Exception as exc:  # noqa: BLE001
            return {"error": str(exc)}


# --------------------------------------------------------------------------- #
# 顶象滑块（二次验证 / 登录风控共用的 SDK 参数）
# --------------------------------------------------------------------------- #
CAPTCHA_SDK_URL = "https://captcha.vivo.com.cn/dx-captcha/sdk/dingxiang-sdk.js"
CAPTCHA_APP_ID = "ce70c898d40b32b3221b282eb5e70083"
CAPTCHA_API = "https://captcha.vivo.com.cn"


def captcha_params(scene: str = "smsLogin") -> Dict[str, Any]:
    """前端 new VivoCaptcha(sdkParams, {...}) 里的 sdkParams 形状"""
    return {
        "jsSdkUrl": CAPTCHA_API + "/dx-captcha/index.js",
        "ua_js": CAPTCHA_API + "/dx-captcha/libs/greenseer.js",
        "isSaaS": False,
        "appId": CAPTCHA_APP_ID,
        "bakJsSdkUrl": CAPTCHA_API + "/dx-captcha/index.js",
        "noLogo": False,
        "apiServer": CAPTCHA_API,
        "constIDServer": CAPTCHA_API + "/udid/c1",
        "constID_js": CAPTCHA_API + "/dx-captcha/libs/const-id.js",
        "scene": scene,
    }
