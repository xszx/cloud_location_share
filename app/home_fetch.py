"""Isolated upstream fetch, terminated by the parent after the task deadline."""
import json
import sys

import tenant_store
import xiaomi_session
import xiaomi_share
import huawei_cloud


def _cached_target(user_id, account, kind, target):
    key = "devices" if kind in ("device-location", "ring") else "family"
    with tenant_store._db() as db:
        row = db.execute("SELECT data_json FROM home_cache WHERE user_id=? AND account_id=? AND provider=? AND kind=?",
                         (user_id, account["id"], account["provider"], key)).fetchone()
    field = "emmcId" if key == "devices" else "openid"
    for item in json.loads(row[0] if row else "{}").get("items", []):
        if str(item.get(field) or "") == target:
            return item
    raise ValueError("缓存中找不到目标，请先刷新列表")


def fetch(spec):
    user_id, account_id = spec["userId"], spec["accountId"]
    kind, target = spec["kind"], spec["targetId"]
    account = tenant_store.get_account(user_id, account_id)
    if not account or account["provider"] != spec["provider"]:
        raise ValueError("账户不存在")
    initial_saved_at = account.get("session_saved_at")
    _, proxy = tenant_store.next_proxy()
    if account["provider"] == "huawei":
        if kind == "devices":
            rows = huawei_cloud.devices(account.get("cookie_text", ""), account_id, proxy)
            with tenant_store._db() as db:
                old = db.execute("SELECT data_json FROM home_cache WHERE user_id=? AND account_id=? AND provider='huawei' AND kind='devices'",
                                 (user_id, account_id)).fetchone()
            previous = {x.get("emmcId"): x for x in json.loads(old[0] if old else "{}").get("items", [])}
            for row in rows:
                saved = previous.get(row["emmcId"], {})
                if not row["location"].get("hasLocation"):
                    row["location"] = saved.get("location") or row["location"]
                if row.get("battery") is None and saved.get("battery") is not None:
                    row["charging"] = saved.get("charging", False)
                for field in ("battery", "network", "networkType", "networkSignal"):
                    if row.get(field) in (None, "") and saved.get(field) not in (None, ""):
                        row[field] = saved[field]
            data = {"items": rows}
        elif kind == "family":
            data = {"items": []}
        elif kind in ("device-location", "ring"):
            item = _cached_target(user_id, account, kind, target)
            client = huawei_cloud.HuaweiCloud(account.get("cookie_text", ""), proxy)
            if kind == "ring":
                client.ring(item)
                data = {}
            else:
                status = client.locate(item)
                current = huawei_cloud.normalize(item, account_id, status)
                updates = {}
                if current["location"].get("hasLocation"):
                    updates["location"] = current["location"]
                if current.get("battery") is not None:
                    updates["charging"] = current["charging"]
                for field in ("battery", "network", "networkType", "networkSignal"):
                    if current.get(field) not in (None, ""):
                        updates[field] = current[field]
                data = {"item": updates}
        else:
            raise ValueError("华为账号不支持此任务")
    elif account["provider"] == "xiaomi":
        if kind == "devices":
            rows = xiaomi_session.call(account, lambda cookie: xiaomi_share.devices_raw(cookie, proxy), proxy)
            data = {"items": [xiaomi_share.normalize_device(x, account_id) for x in rows if x.get("fid")]}
        elif kind == "family":
            rows = xiaomi_session.call(account, lambda cookie: xiaomi_share.family_raw(cookie, proxy), proxy)
            data = {"items": [xiaomi_share.normalize_member(x, account_id) for x in rows
                              if isinstance(x.get("userInfo"), dict) and x["userInfo"].get("userId") is not None]}
        else:
            item = _cached_target(user_id, account, kind, target)
            if kind == "member-location":
                row = xiaomi_session.call(account, lambda cookie: xiaomi_share.member_status(
                    cookie, item["targetUserId"], proxy, refresh=True), proxy)
                normalized = xiaomi_share.normalize_member(row, account_id)
                if not (row.get("userInfo") or {}).get("nickname"):
                    normalized["nickname"] = item.get("nickname") or "家人"
                if not normalized["targetUserId"]:
                    normalized["targetUserId"] = item["targetUserId"]
                    normalized["openid"] = item["openid"]
                if not normalized["location"].get("hasLocation") and row.get("isLocating"):
                    normalized["location"] = item.get("location") or {"hasLocation": False}
                data = {"item": normalized}
            elif kind == "device-location":
                row = xiaomi_session.call(account, lambda cookie: xiaomi_share.device_status(
                    cookie, item["targetUserId"], item["fid"], proxy, refresh=True), proxy)
                normalized = xiaomi_share.normalize_device(dict(row, fid=item["fid"], userId=item["targetUserId"]), account_id)
                updates = {"location": normalized["location"]}
                if not normalized["location"].get("hasLocation"):
                    updates["location"] = item.get("location") or {"hasLocation": False}
                if normalized.get("battery") is not None:
                    updates.update(battery=normalized["battery"], charging=normalized["charging"], batteryTime=normalized["batteryTime"])
                data = {"item": updates}
            elif kind == "ring":
                component = item.get("ringComponentId")
                if component is None:
                    raise ValueError("该设备不支持响铃")
                xiaomi_session.call(account, lambda cookie: xiaomi_share.ring(
                    cookie, item["targetUserId"], item["fid"], component, proxy), proxy)
                data = {}
            else:
                raise ValueError("不支持的任务")
    else:
        import app
        client = app.app.test_client()
        with client.session_transaction() as session:
            session["site_user_id"] = user_id
            session["active_account_id"] = account_id
        if kind == "devices":
            result = client.get("/api/devices?full=1").get_json()
            if not result or not result.get("ok") or result.get("code") not in (None, 0, 302):
                raise ValueError((result or {}).get("msg") or "vivo 设备列表获取失败")
            payload = result.get("data") or {}
            rows = list(payload.get("myDevices") or []) + list(payload.get("iotDevices") or [])
            for group in payload.get("memberDeviceListResults") or []:
                for row in group.get("devices") or []:
                    rows.append(dict(row, memberOpenid=group.get("memberOpenid") or group.get("openid") or "", _family=True))
            data = {"items": [dict(row, provider="vivo", accountId=account_id) for row in rows if isinstance(row, dict)]}
        elif kind == "family":
            result = client.get("/api/family/members").get_json()
            if not result or not result.get("ok"):
                raise ValueError((result or {}).get("msg") or "vivo 家庭成员获取失败")
            data = {"items": [dict(row, provider="vivo", accountId=account_id)
                              for row in (result.get("data") or {}).get("members", [])]}
        elif kind == "member-location":
            item = _cached_target(user_id, account, kind, target)
            result = client.get("/api/family/member", query_string={"openid": item["openid"]}).get_json()
            if not result or not result.get("ok"):
                raise ValueError((result or {}).get("msg") or "vivo 成员位置刷新失败")
            data = {"item": (result.get("data") or {}).get("member") or {}}
        elif kind == "device-location":
            item = _cached_target(user_id, account, kind, target)
            result = client.post("/api/locate", json={"emmcId": item["emmcId"], "imei": item.get("imei", ""), "maxPolls": 5}).get_json()
            payload = (result or {}).get("data") or {}
            if not result or not result.get("ok") or not payload.get("position"):
                raise ValueError((payload.get("error") or {}).get("msg") or "设备位置尚未返回")
            data = {"item": {"location": payload["position"]}}
        else:
            raise ValueError("该任务不支持此平台")
    updated = tenant_store.get_account(user_id, account_id)
    renewed = bool(updated and account["provider"] == "xiaomi" and updated.get("session_saved_at") != initial_saved_at)
    return {"ok": True, "data": data, "renewed": renewed}


if __name__ == "__main__":
    try:
        print(json.dumps(fetch(json.load(sys.stdin)), ensure_ascii=False))
    except Exception as exc:
        print(json.dumps({"ok": False, "message": str(exc)[:200]}, ensure_ascii=False))
