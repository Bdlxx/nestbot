# -*- coding: utf-8 -*-
"""2027-01-02 审查安全修复回归：账号接口 master-only、detail 脱敏、日志 0600、口令校验常数化。"""
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WEB = os.path.join(ROOT, "web")
if WEB not in sys.path:
    sys.path.insert(0, WEB)

import web.api as api  # noqa: E402


class AccountRoleTest(unittest.TestCase):
    QQ = "123456"

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="acct-role-")
        self.root = self.tmp.name
        adir = os.path.join(self.root, "accounts", self.QQ)
        os.makedirs(os.path.join(adir, "data"), exist_ok=True)
        with open(os.path.join(adir, "config.json"), "w", encoding="utf-8") as f:
            json.dump({"BOT_NAME": "测试", "BOT_QQ": self.QQ, "MASTER_QQ": ["111"],
                       "TRANSPORTS": ["napcat"], "ACCESS_TOKEN": "tok-secret",
                       "QQ_APP_ID": "app1", "QQ_APP_SECRET": "app-secret"},
                      f, ensure_ascii=False)
        self._old = (api.INSTANCES_ROOT, api.BOTS, api._acct_ctl)
        api.INSTANCES_ROOT = self.root
        api.BOTS = {self.QQ: {"name": "测试", "qq": self.QQ, "dir": adir,
                              "screen": "bot_" + self.QQ, "master": "111",
                              "platform": "onebot_v11"}}
        api._acct_ctl = lambda req, timeout=8: {"ok": True, "accounts": [], "pid": ""}
        self.h = {"X-Requested-With": "XMLHttpRequest"}

    def tearDown(self):
        api.INSTANCES_ROOT, api.BOTS, api._acct_ctl = self._old
        self.tmp.cleanup()

    def _client(self, role):
        c = api.app.test_client()
        with c.session_transaction() as s:
            s["authenticated"] = True
            s["allowed"] = "*"
            s["role"] = role
            s["bot_name"] = "测试"
        return c

    def test_admin_cannot_create_or_modify_accounts(self):
        c = self._client("admin")
        r = c.post("/api/accounts", json={"qq": "222222", "name": "x", "master": "111",
                                          "mode": "napcat"}, headers=self.h)
        self.assertEqual(r.status_code, 403)
        for path in ("/edit", "/disable", "/enable", "/delete"):
            r = c.post("/api/accounts/" + self.QQ + path, json={"name": "y"},
                       headers=self.h)
            self.assertEqual(r.status_code, 403, path)
        # 磁盘上的配置一点没变
        with open(os.path.join(self.root, "accounts", self.QQ, "config.json"),
                  encoding="utf-8") as f:
            self.assertEqual(json.load(f)["BOT_NAME"], "测试")

    def test_admin_detail_hides_secrets_master_sees_them(self):
        adm = self._client("admin").get("/api/accounts/" + self.QQ).get_json()
        self.assertTrue(adm["ok"])
        self.assertEqual(adm["token"], "")
        self.assertEqual(adm["app_secret"], "")
        self.assertTrue(adm["has_token"])
        self.assertTrue(adm["has_app_secret"])
        self.assertNotIn("tok-secret", json.dumps(adm, ensure_ascii=False))
        self.assertNotIn("app-secret", json.dumps(adm, ensure_ascii=False))
        mast = self._client("master").get("/api/accounts/" + self.QQ).get_json()
        self.assertEqual(mast["token"], "tok-secret")
        self.assertEqual(mast["app_secret"], "app-secret")

    def test_master_can_disable(self):
        c = self._client("master")
        r = c.post("/api/accounts/" + self.QQ + "/disable", json={}, headers=self.h)
        self.assertTrue(r.get_json()["ok"])


class PanelLogPermissionTest(unittest.TestCase):
    def test_login_and_access_logs_chmod_0600(self):
        with tempfile.TemporaryDirectory(prefix="panel-log-") as root:
            old = api.INSTANCES_ROOT
            api.INSTANCES_ROOT = root
            try:
                with mock.patch.object(api.os, "chmod") as cm:
                    api._panel_log_add("login", {"ts": 1, "method": "password"})
                    api._panel_log_add("access", {"ts": 1, "path": "/x", "status": 200})
                modes = [c.args[1] for c in cm.call_args_list if len(c.args) >= 2]
                self.assertGreaterEqual(modes.count(0o600), 2)
            finally:
                api.INSTANCES_ROOT = old


class PasswordVerifyTimingTest(unittest.TestCase):
    def setUp(self):
        import passwords as pwd
        self.pwd = pwd
        self._old = api.PASSWORDS
        self._old_dummy = api._PW_DUMMY_HASH

    def tearDown(self):
        api.PASSWORDS = self._old
        api._PW_DUMMY_HASH = self._old_dummy

    def test_checks_every_entry_even_when_first_matches(self):
        h1 = self.pwd.hash_password("pw1", iterations=1)
        h2 = self.pwd.hash_password("pw2", iterations=1)
        api.PASSWORDS = {h1: "甲", h2: "乙"}
        api._PW_DUMMY_HASH = h2          # 测试里不真算哑哈希
        calls = []

        def fake_verify(p, stored):
            calls.append(stored)
            return stored == h1 and p == "pw1"

        with mock.patch.object(api._pw, "verify_password", side_effect=fake_verify):
            self.assertEqual(api._verify_password("pw1"), (True, "甲"))
            self.assertEqual(len(calls), 3)      # 2 条口令 + 1 次哑校验（补到 3 次）
            calls.clear()
            self.assertEqual(api._verify_password("wrong"), (False, None))
            self.assertEqual(len(calls), 3)


if __name__ == "__main__":
    unittest.main()
