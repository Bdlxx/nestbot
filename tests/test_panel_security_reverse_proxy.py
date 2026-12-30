"""N-1 回归：同机反代场景禁止 local_bypass、X-Real-IP 与 XFF 一样按可信跳解析。

跑法：python -m unittest tests.test_panel_security_reverse_proxy -v
"""
import json
import os
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WEB = os.path.join(ROOT, "web")
if WEB not in sys.path:
    sys.path.insert(0, WEB)

import web.api as api  # noqa: E402


class ReverseProxyBypassTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="panel-rp-")
        self._old = (api.load_auth_config, api._save_auth_config, api.BOTS, api.INSTANCES_ROOT)
        self.cfg = {}
        api.load_auth_config = lambda: json.loads(json.dumps(self.cfg))
        def _save(d):
            self.cfg.clear()
            self.cfg.update(json.loads(json.dumps(d)))
            return True
        api._save_auth_config = _save
        api.BOTS = {}
        api.INSTANCES_ROOT = self.tmp.name
        self.client = api.app.test_client()
        self.h = {"X-Requested-With": "XMLHttpRequest"}

    def tearDown(self):
        (api.load_auth_config, api._save_auth_config,
         api.BOTS, api.INSTANCES_ROOT) = self._old
        self.tmp.cleanup()

    def _master_session(self, client):
        with client.session_transaction() as s:
            s["authenticated"] = True
            s["allowed"] = "*"
            s["role"] = "master"
            s["exp"] = 10 ** 12

    def test_x_real_ip_parsed_like_xff_and_validated(self):
        # 可信代理下 X-Real-IP 单值可用
        with api.app.test_request_context(
                "/", environ_base={"REMOTE_ADDR": "127.0.0.1"},
                headers={"X-Real-IP": "198.51.100.7"}):
            self.assertEqual(api._client_ip(), "198.51.100.7")
        # XFF 优先于 X-Real-IP（防止伪造 X-Real-IP 绕过登录限流）
        with api.app.test_request_context(
                "/", environ_base={"REMOTE_ADDR": "127.0.0.1"},
                headers={"X-Forwarded-For": "203.0.113.9",
                         "X-Real-IP": "127.0.0.1"}):
            self.assertEqual(api._client_ip(), "203.0.113.9")
        # X-Real-IP 也是从右往左剥离可信跳
        with api.app.test_request_context(
                "/", environ_base={"REMOTE_ADDR": "127.0.0.1"},
                headers={"X-Real-IP": "1.2.3.4, 127.0.0.1"}):
            self.assertEqual(api._client_ip(), "1.2.3.4")
        # 非法 IP 文本一律不采信，回落可信代理地址
        for bad in ("not-an-ip", "1.2.3.4:8080", "127.0.0.1.evil.com", ""):
            with api.app.test_request_context(
                    "/", environ_base={"REMOTE_ADDR": "127.0.0.1"},
                    headers={"X-Forwarded-For": "garbage, 127.0.0.1",
                             "X-Real-IP": bad}):
                self.assertEqual(api._client_ip(), "127.0.0.1", bad)
        # 不可信直连对端完全忽略转发头
        with api.app.test_request_context(
                "/", environ_base={"REMOTE_ADDR": "203.0.113.9"},
                headers={"X-Real-IP": "127.0.0.1",
                         "X-Forwarded-For": "127.0.0.1"}):
            self.assertEqual(api._client_ip(), "203.0.113.9")

    def test_local_bypass_blocked_on_proxied_request_but_direct_local_works(self):
        self.cfg["local_bypass"] = True
        # 直连本机（无转发头）仍可正常使用本机免密
        d = self.client.get("/api/check-auth").get_json()
        self.assertTrue(d["authenticated"])
        # 同机 nginx 反代 + 伪造 X-Real-IP: 127.0.0.1 → 不得免密拿到 master 会话
        for headers in (
            {"X-Real-IP": "127.0.0.1"},
            {"X-Forwarded-For": "203.0.113.9", "X-Real-IP": "127.0.0.1"},
            {"X-Forwarded-Proto": "https"},
        ):
            c = api.app.test_client()
            d = c.get("/api/check-auth",
                      environ_base={"REMOTE_ADDR": "127.0.0.1"},
                      headers=headers).get_json()
            self.assertFalse(d["authenticated"], headers)
            with api.app.test_request_context(
                    "/", environ_base={"REMOTE_ADDR": "127.0.0.1"}, headers=headers):
                self.assertFalse(api._local_bypass_on())
                self.assertTrue(api._local_bypass_risk())

    def test_local_bypass_blocked_when_config_has_reverse_proxy_signature(self):
        self.cfg.update({"local_bypass": True, "trusted_proxies": ["127.0.0.1"]})
        self.assertFalse(api._local_bypass_on())
        self.assertTrue(api._local_bypass_risk())
        # 即使没有转发头、remote_addr=127.0.0.1 也不能免密
        c = api.app.test_client()
        self.assertFalse(c.get("/api/check-auth").get_json()["authenticated"])
        # allowed_origins / behind_reverse_proxy 同样视为反代特征
        for key, val in (("allowed_origins", ["https://panel.example.com"]),
                         ("behind_reverse_proxy", True)):
            self.cfg = {"local_bypass": True, key: val}
            self.assertFalse(api._local_bypass_on(), key)

    def test_panel_security_rejects_enabling_local_bypass_under_proxy(self):
        self._master_session(self.client)
        # 反代转发头场景：拒绝开启并返回风险说明
        r = self.client.post("/api/panel-security", json={"local_bypass": True},
                             headers={**self.h, "X-Real-IP": "203.0.113.9"},
                             environ_base={"REMOTE_ADDR": "127.0.0.1"})
        self.assertEqual(r.status_code, 400)
        d = r.get_json()
        self.assertFalse(d["ok"])
        self.assertFalse(d["local_bypass"])
        self.assertIn("反代", d["local_bypass_risk"])
        self.assertFalse(self.cfg.get("local_bypass"))
        # 配置中存在反代特征时，无转发头也拒绝开启
        self.cfg["trusted_proxies"] = ["127.0.0.1"]
        r = self.client.post("/api/panel-security", json={"local_bypass": True}, headers=self.h)
        self.assertEqual(r.status_code, 400)
        self.assertTrue(r.get_json()["local_bypass_risk"])
        # 直连本机、无反代特征时可以正常开启
        self.cfg = {}
        r = self.client.post("/api/panel-security", json={"local_bypass": True}, headers=self.h)
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.get_json()["ok"])
        self.assertTrue(r.get_json()["local_bypass"])
        self.assertEqual(r.get_json()["local_bypass_risk"], "")

    def test_panel_security_exposes_local_bypass_risk_and_trusted_proxies_doc(self):
        self._master_session(self.client)
        d = self.client.get("/api/panel-security").get_json()
        self.assertIn("local_bypass_risk", d)
        self.assertEqual(d["local_bypass_risk"], "")
        self.assertEqual(sorted(d["trusted_proxies"]), ["127.0.0.1", "::1"])
        self.assertIn("trusted_proxies", d["trusted_proxies_doc"])
        self.assertIn("local_bypass=false", d["trusted_proxies_doc"])
        # 反代请求下字段给出风险提示
        d2 = self.client.get("/api/panel-security",
                             environ_base={"REMOTE_ADDR": "127.0.0.1"},
                             headers={"X-Forwarded-For": "203.0.113.9"}).get_json()
        self.assertTrue(d2["local_bypass_risk"])


if __name__ == "__main__":
    unittest.main()
