import json
import gc
import os
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))
import home_cache
import huawei_login
import tenant_store
import xiaomi_share


class HomeCacheTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.db_patch = patch.object(tenant_store, "DB_PATH", os.path.join(self.temp.name, "test.sqlite3"))
        self.db_patch.start()
        tenant_store.initialize()
        with tenant_store._db() as db:
            db.execute("INSERT INTO users(id,username,password_hash,created_at) VALUES('u','u','x',0)")
            db.execute("INSERT INTO users(id,username,password_hash,created_at) VALUES('v','v','x',0)")
            for ident, owner in (("a", "u"), ("b", "u"), ("c", "v")):
                db.execute("INSERT INTO provider_accounts(id,user_id,provider,display_name,cookie_text,created_at) VALUES(?,?,?,?,?,0)",
                           (ident, owner, "xiaomi", ident, "userId=1; serviceToken=x"))
        self.account = tenant_store.get_account("u", "a")

    def tearDown(self):
        self.db_patch.stop()
        gc.collect()
        self.temp.cleanup()

    @patch.object(home_cache.threading, "Thread")
    def test_mutex_is_scoped_by_user_account_kind_and_target(self, thread):
        first = home_cache.schedule("u", self.account, "devices", passive=True)
        self.assertEqual(first, home_cache.schedule("u", self.account, "devices"))
        self.assertNotEqual(first, home_cache.schedule("u", self.account, "family"))
        self.assertNotEqual(first, home_cache.schedule("u", tenant_store.get_account("u", "b"), "devices"))
        a = home_cache.schedule("u", self.account, "member-location", "person-1")
        self.assertEqual(a, home_cache.schedule("u", self.account, "member-location", "person-1"))
        self.assertNotEqual(a, home_cache.schedule("u", self.account, "member-location", "person-2"))
        with self.assertRaises(ValueError):
            home_cache.schedule("v", self.account, "devices")

    @patch.object(home_cache.threading, "Thread")
    def test_cache_stays_visible_when_refresh_fails_and_stale_is_throttled(self, thread):
        first = home_cache.schedule("u", self.account, "devices")
        key = ("u", "a", "xiaomi", "devices", "")
        home_cache._finish(key, first, {"items": [{"emmcId": "old"}]}, "")
        next_job = home_cache.schedule("u", self.account, "devices", passive=True)
        home_cache._finish(key, next_job, None, "failed")
        with patch.object(tenant_store, "list_accounts", return_value=[self.account]):
            rows = home_cache.cached("u", "devices")
            self.assertEqual(rows["items"], [{"emmcId": "old"}])
            self.assertEqual(rows["jobs"], [])
            with home_cache._db() as db:
                db.execute("UPDATE home_cache SET requested_at=? WHERE account_id='a'", (time.time()-home_cache.STALE_SECONDS-1,))
            self.assertEqual(len(home_cache.cached("u", "devices")["jobs"]), 1)

    @patch.object(home_cache.threading, "Thread")
    def test_expired_worker_cannot_overwrite_new_lease(self, thread):
        key = ("u", "a", "xiaomi", "devices", "")
        old = home_cache.schedule("u", self.account, "devices")
        with tenant_store._db() as db:
            db.execute("UPDATE home_jobs SET started_at=0 WHERE job_id=?", (old,))
        new = home_cache.schedule("u", self.account, "devices")
        self.assertNotEqual(old, new)
        self.assertIsNone(home_cache._finish(key, old, {"items": [{"emmcId": "stale"}]}, ""))
        home_cache._finish(key, new, {"items": [{"emmcId": "fresh"}]}, "")
        with patch.object(tenant_store, "list_accounts", return_value=[self.account]):
            self.assertEqual(home_cache.cached("u", "devices", False)["items"][0]["emmcId"], "fresh")

    @patch.object(home_cache.threading, "Thread")
    def test_passive_timeout_retries_once_within_budget(self, thread):
        job = home_cache.schedule("u", self.account, "devices", passive=True)
        key = ("u", "a", "xiaomi", "devices", "")
        with patch.object(home_cache.subprocess, "run", side_effect=subprocess.TimeoutExpired("worker", 5)) as run:
            home_cache._run(key, job, True)
        self.assertEqual(run.call_count, 2)
        self.assertTrue(all(call.kwargs["timeout"] <= 10 for call in run.call_args_list))
        self.assertEqual(home_cache.job_status("u", [job])[0]["state"], "error")

    @patch.object(home_cache.threading, "Thread")
    def test_passive_retry_updates_cache_after_initial_failure(self, thread):
        job = home_cache.schedule("u", self.account, "devices", passive=True)
        key = ("u", "a", "xiaomi", "devices", "")
        fail = Mock(returncode=0, stdout=json.dumps({"ok": False, "message": "temporary"}))
        success = Mock(returncode=0, stdout=json.dumps({"ok": True, "data": {"items": [{"emmcId": "new"}]}}))
        with patch.object(home_cache.subprocess, "run", side_effect=[fail, success]) as run:
            home_cache._run(key, job, True)
        self.assertEqual(run.call_count, 2)
        self.assertEqual(home_cache.job_status("u", [job])[0]["state"], "success")
        with patch.object(tenant_store, "list_accounts", return_value=[self.account]):
            self.assertEqual(home_cache.cached("u", "devices", False)["items"][0]["emmcId"], "new")

    @patch.object(home_cache.threading, "Thread")
    def test_location_update_affects_only_matching_account_target(self, thread):
        key = ("u", "a", "xiaomi", "family", "")
        job = home_cache.schedule("u", self.account, "family")
        home_cache._finish(key, job, {"items": [{"openid": "first", "name": "A"}, {"openid": "second", "name": "B"}]}, "")
        job = home_cache.schedule("u", self.account, "member-location", "second")
        home_cache._finish(("u", "a", "xiaomi", "member-location", "second"), job,
                           {"item": {"location": {"longitude": 1, "latitude": 2}}}, "")
        with patch.object(tenant_store, "list_accounts", return_value=[self.account]):
            rows = home_cache.cached("u", "family", False)["items"]
        self.assertNotIn("location", rows[0])
        self.assertEqual(rows[1]["location"]["longitude"], 1)

    def test_xiaomi_battery_and_ring_capability(self):
        raw = {"fid": "f", "userId": "1", "componentList": [
            {"componentId": 0, "supportCmds": [6], "batteryInfo": {"level": 0, "charging": True}}]}
        device = xiaomi_share.normalize_device(raw, "a")
        self.assertEqual(device["battery"], 0)
        self.assertTrue(device["charging"])
        self.assertEqual(device["ringComponentId"], 0)
        response = Mock(status_code=200, ok=True)
        response.json.return_value = {"code": 0, "data": {}}
        with patch.object(xiaomi_share.requests, "post", return_value=response) as post:
            xiaomi_share.ring("userId=1; serviceToken=token", "1", "f", 0)
        self.assertEqual(post.call_args.kwargs["data"]["commandType"], 6)
        self.assertEqual(post.call_args.kwargs["data"]["targetComponentId"], 0)

    @patch.object(home_cache.threading, "Thread")
    def test_existing_cache_is_visible_without_credentials(self, thread):
        key = ("u", "a", "xiaomi", "devices", "")
        job = home_cache.schedule("u", self.account, "devices")
        home_cache._finish(key, job, {"items": [{"emmcId": "saved"}]}, "")
        with home_cache._db() as db:
            db.execute("UPDATE provider_accounts SET cookie_text='' WHERE id='a'")
            db.execute("UPDATE home_cache SET requested_at=0 WHERE account_id='a'")
        account = tenant_store.get_account("u", "a")
        with patch.object(tenant_store, "list_accounts", return_value=[account]):
            result = home_cache.cached("u", "devices")
        self.assertEqual(result["items"][0]["emmcId"], "saved")
        self.assertEqual(result["jobs"], [])

    @patch.object(home_cache.threading, "Thread")
    def test_huawei_ring_reuses_running_job_and_enforces_cooldown(self, thread):
        with home_cache._db() as db:
            db.execute("INSERT INTO provider_accounts(id,user_id,provider,display_name,cookie_text,created_at) VALUES('h','u','huawei','h','x',0)")
        account = tenant_store.get_account("u", "h")
        job = home_cache.schedule("u", account, "ring", "device")
        self.assertEqual(job, home_cache.schedule("u", account, "ring", "device"))
        home_cache._finish(("u", "h", "huawei", "ring", "device"), job, {}, "")
        with self.assertRaisesRegex(ValueError, "频繁"):
            home_cache.schedule("u", account, "ring", "device")

    def test_huawei_qr_rebinding_checks_owner_and_identity(self):
        with home_cache._db() as db:
            db.execute("INSERT INTO provider_accounts(id,user_id,provider,display_name,cookie_text,created_at) VALUES('h','u','huawei','h',?,0)",
                       (json.dumps({"cookies": [], "userId": "original"}),))
        job = {"owner": "u", "accountId": "h", "displayName": "", "loginHint": ""}
        with self.assertRaisesRegex(ValueError, "不一致"):
            huawei_login._save(job, "new-cookie", "different")
        self.assertEqual(huawei_login._save(job, "new-cookie", "original"), "h")
        job["owner"] = "v"
        with self.assertRaises(ValueError):
            huawei_login._save(job, "other-cookie", "original")

    @patch.object(home_cache.threading, "Thread")
    def test_remarks_are_scoped_persistent_and_clear_to_original(self, thread):
        other = tenant_store.get_account("u", "b")
        for account, name in ((self.account, "云端设备"), (other, "另一账户设备")):
            job = home_cache.schedule("u", account, "devices")
            home_cache._finish(("u", account["id"], "xiaomi", "devices", ""), job,
                               {"items": [{"emmcId": "same-id", "deviceName": name, "accountId": account["id"]}]}, "")
        home_cache.set_remark("u", "a", "devices", "same-id", "  我的备注  ")
        with patch.object(tenant_store, "list_accounts", return_value=[self.account, other]):
            rows = home_cache.cached("u", "devices", False)["items"]
        self.assertEqual(rows[0]["remarkName"], "我的备注")
        self.assertEqual(rows[0]["deviceName"], "云端设备")
        self.assertNotIn("remarkName", rows[1])
        job = home_cache.schedule("u", self.account, "devices")
        home_cache._finish(("u", "a", "xiaomi", "devices", ""), job,
                           {"items": [{"emmcId": "same-id", "deviceName": "新的云端名称", "accountId": "a"}]}, "")
        with patch.object(tenant_store, "list_accounts", return_value=[self.account]):
            row = home_cache.cached("u", "devices", False)["items"][0]
            self.assertEqual((row["remarkName"], row["deviceName"]), ("我的备注", "新的云端名称"))
            home_cache.set_remark("u", "a", "devices", "same-id", "")
            row = home_cache.cached("u", "devices", False)["items"][0]
            self.assertNotIn("remarkName", row)
            self.assertEqual(row["deviceName"], "新的云端名称")
        with self.assertRaises(ValueError):
            home_cache.set_remark("v", "a", "devices", "same-id", "不能越权")
        with self.assertRaises(ValueError):
            home_cache.set_remark("u", "a", "family", "same-id", "目标不存在")


if __name__ == "__main__":
    unittest.main()
