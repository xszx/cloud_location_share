import os
import sys
import unittest
from unittest.mock import patch

import requests

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))
import xiaomi_auth
import xiaomi_share


class XiaomiAuthTests(unittest.TestCase):
    def session(self):
        session = requests.Session()
        session.cookies.set("userId", "123", domain="i.mi.com", path="/")
        session.cookies.set("serviceToken", "old", domain="i.mi.com", path="/")
        session.cookies.set("passToken", "long", domain=".xiaomi.com", path="/", secure=True)
        return session

    def test_cookie_domains_survive_roundtrip(self):
        session = xiaomi_auth.deserialize(xiaomi_auth.serialize(self.session()))
        self.assertIn("serviceToken=old", xiaomi_auth.cookie_header(session))
        self.assertNotIn("passToken", xiaomi_auth.cookie_header(session))
        prepared = session.prepare_request(requests.Request("GET", "https://account.xiaomi.com/pass/serviceLogin"))
        self.assertIn("passToken=long", prepared.headers.get("Cookie", ""))

    def test_renew_requires_new_token_and_matching_user(self):
        raw = xiaomi_auth.serialize(self.session())
        with patch.object(xiaomi_auth, "_entry"):
            with self.assertRaises(xiaomi_share.SessionExpired):
                xiaomi_auth.renew(raw, "123")
        def entry(session):
            session.cookies.set("serviceToken", "new", domain="i.mi.com", path="/")
        with patch.object(xiaomi_auth, "_entry", side_effect=entry):
            header, updated = xiaomi_auth.renew(raw, "123")
            self.assertIn("serviceToken=new", header)
            self.assertIn("passToken", updated)
            with self.assertRaises(xiaomi_share.SessionExpired):
                xiaomi_auth.renew(raw, "different")

    def test_only_expected_https_hosts_are_allowed(self):
        for url in ("http://account.xiaomi.com/", "https://xiaomi.com.evil.example/", "https://user@account.xiaomi.com/"):
            with self.assertRaises(ValueError):
                xiaomi_auth._safe_url(url)
        self.assertEqual(xiaomi_auth._safe_url("https://account.xiaomi.com/pass/serviceLogin"),
                         "https://account.xiaomi.com/pass/serviceLogin")

    def test_profile_requires_matching_identity(self):
        response = requests.Response()
        response.status_code = 200
        response._content = (b'{"code":0,"data":{"userId":123,"nickName":"name",'
                             b'"icon":"https://example.com/avatar","safePhone":"123***",'
                             b'"safeEmail":"a***@example.com"}}')
        with patch.object(xiaomi_auth, "_get", return_value=response):
            profile = xiaomi_auth.fetch_profile(self.session(), "123")
            self.assertEqual(profile["nickname"], "name")
            self.assertEqual(profile["phone"], "123***")
            with self.assertRaises(ValueError):
                xiaomi_auth.fetch_profile(self.session(), "456")


if __name__ == "__main__":
    unittest.main()
