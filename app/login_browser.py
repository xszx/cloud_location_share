# -*- coding: utf-8 -*-
"""
浏览器登录助手

passport 登录必须通过顶象滑块 + 风险决策，纯 HTTP 无法完成，
因此这里用 Playwright 驱动本机 Chrome，有头模式打开官方授权页，
用户手动完成登录（密码 / 短信 / 扫码均可），脚本检测到会话 Cookie 后自动导出。

导出的 Cookie 会写入 data/session.json，并被 vivo_find.Session 加载。
"""
from __future__ import annotations

import json
import threading
import time
import traceback
from typing import Any, Dict, List, Optional

_STATE_TEMPLATE: Dict[str, Any] = {
    "running": False,
    "step": "idle",       # idle | launching | waiting | saving | done | error
    "message": "",
    "started_at": 0.0,
    "finished_at": 0.0,
    "cookies": [],
}
_LOCK = threading.Lock()
_STATES: Dict[str, Dict[str, Any]] = {"default": dict(_STATE_TEMPLATE)}
_THREADS: Dict[str, threading.Thread] = {}

WANTED = (
    "vivo_yun_csrftoken",
    "vivo_account_cookie_iqoo_vivotoken",
    "vivo_account_cookie_iqoo_openid",
)

AUTHORIZE_URL = (
    "https://passport.vivo.com.cn/v3/web/login/authorize"
    "?client_id=218&redirect_uri=https://find.vivo.com.cn/findphone/bound"
)


def state(state_key: str = "default") -> Dict[str, Any]:
    with _LOCK:
        return json.loads(json.dumps(_STATES.get(state_key, _STATE_TEMPLATE)))


def _set(state_key: str = "default", **kw) -> None:
    with _LOCK:
        _STATES.setdefault(state_key, dict(_STATE_TEMPLATE)).update(kw)


def _collect(ctx) -> List[Dict[str, Any]]:
    out = []
    for c in ctx.cookies():
        dom = c.get("domain") or ""
        if "vivo.com.cn" not in dom:
            continue
        out.append(
            {
                "name": c["name"],
                "value": c["value"],
                "domain": dom,
                "path": c.get("path") or "/",
                "secure": bool(c.get("secure", True)),
                "httpOnly": bool(c.get("httpOnly", False)),
            }
        )
    return out


def _has_login(cookies: List[Dict[str, Any]]) -> bool:
    names = {c["name"] for c in cookies}
    return "vivo_yun_csrftoken" in names or "vivo_account_cookie_iqoo_vivotoken" in names


def _worker(state_key: str, headless: bool, timeout_sec: int, profile_dir: str, session_file: str) -> None:
    try:
        from playwright.sync_api import sync_playwright

        import vivo_find

        _set(state_key, step="launching", message="正在启动浏览器…", started_at=time.time())
        with sync_playwright() as p:
            # 用持久化 profile，避免每次都被识别为全新设备
            ctx = p.chromium.launch_persistent_context(
                user_data_dir=profile_dir,
                channel="chrome",
                headless=headless,
                locale="zh-CN",
                viewport={"width": 1180, "height": 820},
                args=["--disable-blink-features=AutomationControlled"],
            )
            page = ctx.pages[0] if ctx.pages else ctx.new_page()
            _set(state_key, step="waiting", message="请在浏览器窗口里完成登录（含滑块/扫码）")
            try:
                page.goto(AUTHORIZE_URL, wait_until="domcontentloaded", timeout=60000)
            except Exception:
                pass

            deadline = time.time() + timeout_sec
            last: List[Dict[str, Any]] = []
            while time.time() < deadline:
                try:
                    last = _collect(ctx)
                except Exception:
                    last = []
                if _has_login(last):
                    # 再多等一会儿，保证 218 客户端的 csrftoken 也写进来了
                    time.sleep(1.5)
                    try:
                        last = _collect(ctx)
                    except Exception:
                        pass
                    if _has_login(last):
                        break
                time.sleep(1.0)

            _set(state_key, step="saving", message="正在保存会话…")
            if not _has_login(last):
                _set(
                    state_key,
                    step="error",
                    message="超时未检测到登录 Cookie。请重试，或在浏览器里完成登录后再点一次。",
                    finished_at=time.time(),
                )
                try:
                    ctx.close()
                except Exception:
                    pass
                return

            vivo_find.Session(session_file=session_file, load=False).save(last, source="playwright")
            names = [c["name"] for c in last]
            _set(
                state_key,
                step="done",
                message="登录成功，会话已保存（%d 条 Cookie）" % len(last),
                cookies=names,
                finished_at=time.time(),
            )
            try:
                ctx.close()
            except Exception:
                pass
    except Exception as exc:  # noqa: BLE001
        _set(
            state_key,
            step="error",
            message="浏览器登录失败：%s" % exc,
            finished_at=time.time(),
        )
        traceback.print_exc()
    finally:
        time.sleep(0.2)
        _set(state_key, running=False)


def start(headless: bool = False, timeout_sec: int = 300, profile_dir: str = "",
          session_file: str = "", state_key: str = "default") -> Dict[str, Any]:
    with _LOCK:
        current = _STATES.setdefault(state_key, dict(_STATE_TEMPLATE))
        if current["running"]:
            return json.loads(json.dumps(current))
        current.update(
            {
                "running": True,
                "step": "launching",
                "message": "正在启动浏览器…",
                "cookies": [],
                "started_at": time.time(),
                "finished_at": 0.0,
            }
        )
    profile_dir = profile_dir or __import__("os").path.join(
        __import__("os").path.dirname(__import__("os").path.abspath(__file__)),
        "data",
        "chrome-profile",
    )
    session_file = session_file or __import__("os").path.join(
        __import__("os").path.dirname(__import__("os").path.abspath(__file__)),
        "data", "session.json",
    )
    thread = threading.Thread(
        target=_worker, args=(state_key, headless, timeout_sec, profile_dir, session_file), daemon=True
    )
    with _LOCK:
        _THREADS[state_key] = thread
    thread.start()
    return state(state_key)


if __name__ == "__main__":
    start(headless=False)
    while True:
        s = state()
        print(s["step"], "|", s["message"])
        if not s["running"]:
            break
        time.sleep(2)
