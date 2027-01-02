"""面板安全 2026-12-25：本地免密 / 记住设备 30 天 / 登录日志 / 访问日志 / 默认密码提示。

跑法：python -m unittest tests.test_panel_security_login -v
"""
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


class PanelSecurityLoginTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="panelsec-")
        self.root = self.tmp.name
        os.makedirs(os.path.join(self.root, "data"), exist_ok=True)
        self._old = (api.INSTANCES_ROOT, api.BOTS, api.load_auth_config,
                     api._save_auth_config, api.PASSWORDS)
        api.INSTANCES_ROOT = self.root
        api.BOTS = {"740979632": {
            "name": "依星", "qq": "740979632",
            "dir": os.path.join(self.root, "accounts", "740979632"),
            "screen": "bot_740979632", "master": "111",
            "platform": "onebot_v11"}}
        self.cfg = {}
        api.load_auth_config = lambda: json.loads(json.dumps(self.cfg))
        def _save(d):
            self.cfg.clear()
            self.cfg.update(json.loads(json.dumps(d)))
            return True
        api._save_auth_config = _save
        api.PASSWORDS = {"h": "依星"}
        self.client = api.app.test_client()
        self.h = {"X-Requested-With": "XMLHttpRequest"}

    def tearDown(self):
        (api.INSTANCES_ROOT, api.BOTS, api.load_auth_config,
         api._save_auth_config, api.PASSWORDS) = self._old
        self.tmp.cleanup()

    def test_local_bypass_auto_login_and_remote_requires_password(self):
        self.cfg["local_bypass"] = True
        with mock.patch.object(api, "_notify_login") as nt:
            d = self.client.get("/api/check-auth").get_json()
            self.assertTrue(d["authenticated"])
            nt.assert_not_called()          # 本地免密不算“登录通知”
        self.assertEqual(api._panel_log_tail("login")[0]["method"], "local")
        # 2026-12-30：本地免密只看 remote_addr，伪造 XFF 从公网来也进不去
        c2 = api.app.test_client()
        d2 = c2.get("/api/check-auth", environ_base={"REMOTE_ADDR": "203.0.113.9"},
                    headers={"X-Forwarded-For": "127.0.0.1",
                             "X-Real-IP": "127.0.0.1"}).get_json()
        self.assertFalse(d2["authenticated"])
        # 本机 nginx（可信反代）转发的真实客户端 IP 仍可用于限流 / 日志
        with api.app.test_request_context(
                "/", environ_base={"REMOTE_ADDR": "127.0.0.1"},
                headers={"X-Forwarded-For": "127.0.0.1, 8.8.8.8"}):
            self.assertEqual(api._client_ip(), "8.8.8.8")

    def test_local_bypass_can_be_disabled(self):
        self.cfg["local_bypass"] = False
        d = self.client.get("/api/check-auth").get_json()
        self.assertFalse(d["authenticated"])

    def test_remember_device_cookie_and_revoke(self):
        self.cfg["local_bypass"] = False
        with mock.patch.object(api, "_verify_password", return_value=(True, "依星")), \
                mock.patch.object(api, "_notify_login") as nt:
            r = self.client.post("/api/portal-login",
                                 json={"password": "x", "remember": True})
            self.assertTrue(r.get_json()["success"])
            self.assertIn("panel_remember=", r.headers.get("Set-Cookie", ""))
            nt.assert_called_once()
            self.assertEqual(nt.call_args[0][1], "密码登录")
        devs = api._devices_list()
        self.assertEqual(len(devs), 1)
        # 新 client 只带 cookie → check-auth 自动登录（记住设备）
        tok = self.client.get_cookie("panel_remember").value
        c2 = api.app.test_client()
        c2.set_cookie("panel_remember", tok)
        with mock.patch.object(api, "_notify_login") as nt2:
            d = c2.get("/api/check-auth").get_json()
            self.assertTrue(d["authenticated"])
            nt2.assert_called_once()
            self.assertEqual(nt2.call_args[0][1], "记住设备")
        # 撤销后 cookie 不再能登录
        r = self.client.post("/api/panel-devices/" + devs[0]["id"] + "/revoke", headers=self.h)
        self.assertTrue(r.get_json()["ok"])
        self.assertEqual(api._devices_list(), [])
        c3 = api.app.test_client()
        c3.set_cookie("panel_remember", tok)
        self.assertFalse(c3.get("/api/check-auth").get_json()["authenticated"])

    def test_login_and_access_logs_are_recorded(self):
        with mock.patch.object(api, "_verify_password", return_value=(False, None)):
            self.client.post("/api/portal-login", json={"password": "bad"})
        logins = api._panel_log_tail("login")
        self.assertTrue(logins)
        self.assertFalse(logins[0]["ok"])
        self.assertEqual(logins[0]["method"], "password")
        self.assertTrue(logins[0].get("ip"))
        self.assertTrue(logins[0].get("fp"))
        self.assertTrue(logins[0].get("ts"))
        acc = api._panel_log_tail("access")
        self.assertTrue(any(x["path"] == "/api/portal-login" for x in acc))
        self.assertTrue(any(x.get("status") for x in acc))

    def test_password_is_default_flag_and_keep_default(self):
        self.cfg["password_is_default"] = True
        with self.client.session_transaction() as s:
            s["authenticated"] = True
            s["allowed"] = "*"
            s["role"] = "master"
            s["bot_name"] = "依星"
        d = self.client.get("/api/panel-security").get_json()
        self.assertTrue(d["password_is_default"])
        self.assertFalse(d["local_bypass"])
        r = self.client.post("/api/panel-security", json={"keep_default": True}, headers=self.h)
        self.assertTrue(r.get_json()["ok"])
        self.assertFalse(self.cfg.get("password_is_default"))
        # 改密码也会清掉默认标记
        self.cfg["password_is_default"] = True
        r = self.client.post("/api/panel-password", json={"password": "newpassword1"}, headers=self.h)
        self.assertTrue(r.get_json()["ok"])
        self.assertFalse(self.cfg.get("password_is_default"))

    def test_local_bypass_toggle_via_api(self):
        with self.client.session_transaction() as s:
            s["authenticated"] = True
            s["allowed"] = "*"
            s["role"] = "master"
        r = self.client.post("/api/panel-security", json={"local_bypass": False}, headers=self.h)
        d = r.get_json()
        self.assertTrue(d["ok"])
        self.assertFalse(d["local_bypass"])
        self.assertFalse(self.cfg.get("local_bypass"))

    def test_password_change_with_local_session_keeps_password_name(self):
        """本地免密 session 的 bot_name 是「本地」；改密码不能把密码条目的 name 改坏。"""
        self.cfg["passwords"] = {"h": "依星"}
        with self.client.session_transaction() as s:
            s["authenticated"] = True
            s["allowed"] = "*"
            s["role"] = "master"
            s["bot_name"] = "本地"
        r = self.client.post("/api/panel-password",
                             json={"password": "newpassword1", "old_password": "h"}, headers=self.h)
        self.assertTrue(r.get_json()["ok"])
        self.assertEqual(list(self.cfg["passwords"].values()), ["依星"])


if __name__ == "__main__":
    unittest.main()
