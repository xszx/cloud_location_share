import gc
import json
import os
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))
import app as service
import tenant_store


class ShareTargetsTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.db_patch = patch.object(tenant_store, "DB_PATH", os.path.join(self.temp.name, "test.sqlite3"))
        self.db_patch.start()
        tenant_store.initialize()
        with tenant_store._db() as db:
            db.execute("INSERT INTO users(id,username,password_hash,created_at) VALUES('u','user','x',0)")
            db.execute("INSERT INTO users(id,username,password_hash,created_at) VALUES('v','other','x',0)")
            for account, owner, provider in (("vivo", "u", "vivo"), ("xiaomi", "u", "xiaomi"),
                                             ("huawei", "u", "huawei"), ("other", "v", "xiaomi")):
                db.execute("INSERT INTO provider_accounts(id,user_id,provider,display_name,created_at) VALUES(?,?,?,?,0)",
                           (account, owner, provider, account))
                for kind, field in (("devices", "emmcId"), ("family", "openid")):
                    item = {field: account + "-" + kind, "location": {"longitude": 113.1, "latitude": 23.1,
                            "coordinate": "gcj02", "locationDesc": "位置"}}
                    db.execute("INSERT INTO home_cache(user_id,account_id,provider,kind,data_json) VALUES(?,?,?,?,?)",
                               (owner, account, provider, kind, json.dumps({"items": [item]})))
        self.client = service.app.test_client()
        with self.client.session_transaction() as session:
            session["site_user_id"] = "u"
            session["active_account_id"] = "vivo"

    def tearDown(self):
        self.db_patch.stop()
        gc.collect()
        self.temp.cleanup()

    @patch.object(service.home_cache, "job_status", return_value=[])
    @patch.object(service.home_cache, "schedule", return_value="job")
    def test_share_devices_and_members_uses_own_account_cache(self, _schedule, _status):
        for account, kind in (("vivo", "device"), ("xiaomi", "device"), ("xiaomi", "family"),
                              ("huawei", "device")):
            target_id = account + "-" + ("family" if kind == "family" else "devices")
            item = {"accountId": account, "source": account + "-" + kind, "id": target_id, "name": "测试"}
            with self.subTest(account=account, kind=kind):
                created = self.client.post("/api/share-links", json={"items": [item]}).get_json()
                self.assertTrue(created["ok"], created)
                response = self.client.get("/api/public/share/" + created["data"]["uuid"]).get_json()
                targets = response["data"]["targets"]
                self.assertEqual(len(targets), 1)
                self.assertEqual(targets[0]["id"], target_id)
                self.assertEqual(targets[0]["location"]["gcj"]["longitude"], 113.1)

    def test_share_rejects_another_users_account(self):
        item = {"accountId": "other", "source": "xiaomi-family", "id": "other-family"}
        response = self.client.post("/api/share-links", json={"items": [item]}).get_json()
        self.assertFalse(response["ok"])
        self.assertIn("不属于当前登录用户", response["msg"])

    @patch.object(service.home_cache, "job_status", return_value=[])
    @patch.object(service.home_cache, "schedule", return_value="job")
    def test_xiaomi_device_id_with_tilde(self, _schedule, _status):
        account_id = "90bce93c-c155-46fa-a34a-f131dea34500"
        target_id = "xiaomi:" + account_id + ":user:pad~device-id"
        with tenant_store._db() as db:
            db.execute("INSERT INTO provider_accounts(id,user_id,provider,display_name,created_at) VALUES(?, 'u', 'xiaomi', 'pad', 0)", (account_id,))
            db.execute("INSERT INTO home_cache(user_id,account_id,provider,kind,data_json) VALUES('u',?,'xiaomi','devices',?)",
                       (account_id, json.dumps({"items": [{"emmcId": target_id, "location": {"longitude": 113.1, "latitude": 23.1}}]})))
        item = {"accountId": account_id, "provider": "xiaomi", "source": "xiaomi-device",
                "id": target_id, "name": "Xiaomi Pad 6 Pro"}
        created = self.client.post("/api/share-links", json={"label": item["name"], "items": [item]}).get_json()
        self.assertTrue(created["ok"], created)
        response = self.client.get("/api/public/share/" + created["data"]["uuid"]).get_json()
        self.assertEqual(response["data"]["targets"][0]["id"], target_id)


if __name__ == "__main__":
    unittest.main()
