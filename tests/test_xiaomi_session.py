import os
import sys
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))
import xiaomi_session
import xiaomi_share


class XiaomiSessionTests(unittest.TestCase):
    def setUp(self):
        self.account = {"id": "a", "user_id": "owner", "provider": "xiaomi", "cookie_text": "old"}

    def test_expired_cookie_retries_with_verified_session(self):
        def operation(cookie):
            if cookie == "old":
                raise xiaomi_share.SessionExpired("expired")
            return cookie
        with patch.object(xiaomi_session.tenant_store, "account_by_id", return_value=self.account), \
             patch.object(xiaomi_session, "_browser_cookie", return_value="new"), \
             patch.object(xiaomi_session.tenant_store, "replace_account_cookie_if_unchanged", return_value=True) as save:
            self.assertEqual(xiaomi_session.call(self.account, operation), "new")
            save.assert_called_once_with("a", "old", "new")

    def test_concurrent_cookie_update_is_not_overwritten(self):
        def operation(cookie):
            if cookie == "old":
                raise xiaomi_share.SessionExpired("expired")
            return cookie
        changed = dict(self.account, cookie_text="user-update")
        with patch.object(xiaomi_session.tenant_store, "account_by_id", side_effect=[self.account, changed]), \
             patch.object(xiaomi_session, "_browser_cookie", return_value="browser"), \
             patch.object(xiaomi_session.tenant_store, "replace_account_cookie_if_unchanged", return_value=False):
            self.assertEqual(xiaomi_session.call(self.account, operation), "user-update")

    def test_unrelated_errors_do_not_trigger_renewal(self):
        with patch.object(xiaomi_session, "_browser_cookie") as browser:
            with self.assertRaisesRegex(ValueError, "403"):
                xiaomi_session.call(self.account, lambda cookie: (_ for _ in ()).throw(ValueError("403")))
            browser.assert_not_called()

    def test_qr_session_renews_and_saves_both_cookies(self):
        account = dict(self.account, cookie_text="userId=123; serviceToken=old")
        def operation(cookie):
            if "old" in cookie:
                raise xiaomi_share.SessionExpired("expired")
            return "verified"
        with patch.object(xiaomi_session.tenant_store, "account_by_id", return_value=account), \
             patch.object(xiaomi_session.tenant_store, "xiaomi_auth_cookies", return_value="old-jar"), \
             patch.object(xiaomi_session.xiaomi_auth, "renew", return_value=("userId=123; serviceToken=new", "new-jar")), \
             patch.object(xiaomi_session.tenant_store, "save_xiaomi_auth", return_value=True) as save, \
             patch.object(xiaomi_session, "_browser_cookie") as browser:
            self.assertEqual(xiaomi_session.call(account, operation), "verified")
            save.assert_called_once_with("owner", "a", account["cookie_text"], "old-jar", "userId=123; serviceToken=new", "new-jar")
            browser.assert_not_called()

    def test_unverified_renewal_is_not_saved(self):
        account = dict(self.account, cookie_text="userId=123; serviceToken=old")
        with patch.object(xiaomi_session.tenant_store, "account_by_id", return_value=account), \
             patch.object(xiaomi_session.tenant_store, "xiaomi_auth_cookies", return_value="old-jar"), \
             patch.object(xiaomi_session.xiaomi_auth, "renew", return_value=("bad", "new-jar")), \
             patch.object(xiaomi_session.tenant_store, "save_xiaomi_auth") as save:
            with self.assertRaises(xiaomi_share.SessionExpired):
                xiaomi_session.call(account, lambda cookie: (_ for _ in ()).throw(xiaomi_share.SessionExpired("expired")))
            save.assert_not_called()

    def test_unbound_account_cannot_use_legacy_profile(self):
        account = dict(self.account, cookie_text="userId=123")
        with patch.object(xiaomi_session.os.path, "isdir", return_value=False), \
             patch.object(xiaomi_session.tenant_store, "account_session_path", return_value="account/session.json"), \
             patch.object(xiaomi_session.tenant_store, "xiaomi_profile_binding", return_value=""):
            with self.assertRaisesRegex(xiaomi_share.SessionExpired, "未绑定"):
                xiaomi_session._browser_cookie(account, None)

    def test_profile_user_must_match_account(self):
        account = dict(self.account, cookie_text="userId=123")
        context = Mock()
        context.cookies.return_value = [{"name": "userId", "value": "other"}]
        playwright = Mock()
        playwright.chromium.launch_persistent_context.return_value = context
        manager = Mock()
        manager.__enter__ = Mock(return_value=playwright)
        manager.__exit__ = Mock(return_value=False)
        with patch.object(xiaomi_session.os.path, "isdir", return_value=True), \
             patch.object(xiaomi_session.tenant_store, "account_session_path", return_value="account/session.json"), \
             patch("playwright.sync_api.sync_playwright", return_value=manager):
            with self.assertRaisesRegex(xiaomi_share.SessionExpired, "不匹配"):
                xiaomi_session._browser_cookie(account, None)
        context.close.assert_called_once()

    def test_403_does_not_trigger_session_expired(self):
        response = Mock(status_code=403, ok=False)
        with patch.object(xiaomi_share.requests, "get", return_value=response):
            with self.assertRaises(ValueError) as caught:
                xiaomi_share._get("userId=123", "/test")
        self.assertNotIsInstance(caught.exception, xiaomi_share.SessionExpired)


if __name__ == "__main__":
    unittest.main()
