import json
import os
import sys
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))
import huawei_cloud
import huawei_login


def response(payload, status=200):
    result = Mock(status_code=status, ok=status == 200, headers={})
    result.json.return_value = payload
    return result


class HuaweiCloudTests(unittest.TestCase):
    def test_cookie_and_storage_state(self):
        values, csrf, uid = huawei_cloud.cookie_values('Cookie: USER_ID=123; CSRFToken=a=b')
        self.assertEqual(values["CSRFToken"], "a=b")
        storage = json.dumps({"cookies": [{"name": "a", "value": "b", "domain": ".cloud.huawei.com"},
                                          {"name": "secret", "value": "x", "domain": "other.example"}],
                              "csrf": "csrf", "userId": "123"}, indent=2)
        values, csrf, uid = huawei_cloud.cookie_values(storage)
        self.assertEqual(values, {"a": "b"})
        self.assertEqual((csrf, uid), ("csrf", "123"))

    def test_self_and_shared_device_payloads(self):
        client = huawei_cloud.HuaweiCloud("USER_ID=123; CSRFToken=csrf")
        own = {"code": 0, "deviceList": [{"deviceId": "mine", "deviceType": 9}]}
        shared = {"code": 0, "shareGrantInfoList": [
            {"senderDeviceId": "shared", "senderUserId": "owner", "senderDeviceType": 9, "senderDeviceName": "Phone"},
            {"senderDeviceId": "mine", "senderUserId": "owner"}]}
        with patch.object(huawei_cloud.requests, "request", side_effect=[response(own), response(shared)]) as request:
            rows = client.list_devices()
        self.assertEqual(len(rows), 2)
        self.assertTrue(rows[1]["is_shared"])
        self.assertEqual(client.payload(rows[1])["senderUserId"], "owner")
        self.assertEqual(client.payload(rows[1])["relationType"], 2)
        self.assertNotIn("senderUserId", client.payload(rows[0]))
        self.assertEqual(request.call_args_list[0].kwargs["headers"]["CSRFToken"], "csrf")

    def test_battery_network_location_and_zero(self):
        device = {"deviceId": "d", "deviceType": 9, "is_shared": True, "senderUserId": "owner"}
        data = {"locateInfo": json.dumps({"batteryStatus": json.dumps({"percentage": "0", "isCharging": "true"}),
                                          "networkInfo": json.dumps({"name": "WIFI", "type": "wifi", "signal": "3"}),
                                          "coordinateInfo": json.dumps({"longitude": 116.4, "latitude": 39.9, "sysType": "0", "time": 1700000000})})}
        result = huawei_cloud.normalize(device, "a", data)
        self.assertEqual(result["battery"], 0)
        self.assertEqual(result["network"], "WIFI")
        self.assertEqual(result["networkSignal"], "3")
        self.assertTrue(result["charging"])
        self.assertEqual(result["location"]["coordinate"], "gcj02")
        self.assertEqual(result["location"]["time"], 1700000000000)
        self.assertEqual(result["senderUserId"], "owner")

    def test_shared_ring_headers_and_payload(self):
        client = huawei_cloud.HuaweiCloud("USER_ID=123; CSRFToken=csrf")
        device = {"deviceId": "d", "deviceType": 9, "is_shared": True, "senderUserId": "owner"}
        with patch.object(huawei_cloud.requests, "request", return_value=response({"code": 0})) as request:
            client.ring(device)
        kwargs = request.call_args.kwargs
        self.assertEqual(kwargs["json"]["relationType"], 2)
        self.assertEqual(kwargs["json"]["senderUserId"], "owner")
        self.assertEqual(kwargs["headers"]["x-hw-framework-type"], "0")

    def test_http_failure_and_invalid_json_fail_closed(self):
        client = huawei_cloud.HuaweiCloud("USER_ID=123; CSRFToken=csrf")
        with patch.object(huawei_cloud.requests, "request", return_value=response({}, 401)):
            with self.assertRaisesRegex(ValueError, "登录已失效"):
                client.list_devices()

    def test_qr_job_owner_and_cancel(self):
        job = {"owner": "u", "state": "pending", "expires": __import__('time').time()+60, "qr": "image"}
        with patch.dict(huawei_login._jobs, {"test-job": job}, clear=True):
            self.assertIsNone(huawei_login.status("other", "test-job"))
            self.assertEqual(huawei_login.status("u", "test-job", cancel=True)["state"], "cancelled")
            self.assertNotIn("qr", huawei_login.status("u", "test-job"))


if __name__ == "__main__":
    unittest.main()
