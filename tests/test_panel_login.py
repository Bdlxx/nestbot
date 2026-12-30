"""面板登录：限流要按真实客户端 IP（nginx 后面 remote_addr 恒为 127.0.0.1）。"""

import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WEB = os.path.join(ROOT, "web")


@unittest.skipUnless(os.path.isfile(os.path.join(WEB, "api.py")), "需要 web/api.py")
class PanelClientIpTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        sys.path.insert(0, WEB)
        import api
        cls.api = api

    def test_xff_uses_rightmost_untrusted_hop(self):
        with self.api.app.test_request_context(
                "/api/portal-login", method="POST",
                environ_base={"REMOTE_ADDR": "127.0.0.1"},
                headers={"X-Forwarded-For": "203.0.113.9, 10.0.0.1"}):
            # 只有直连对端（127.0.0.1）可信时才解析 XFF；从右往左取第一个不信任地址
            self.assertEqual(self.api._client_ip(), "10.0.0.1")

    def test_spoofed_left_xff_is_ignored(self):
        with self.api.app.test_request_context(
                "/api/portal-login", method="POST",
                environ_base={"REMOTE_ADDR": "127.0.0.1"},
                headers={"X-Forwarded-For": "127.0.0.1, 203.0.113.9"}):
            self.assertEqual(self.api._client_ip(), "203.0.113.9")

    def test_untrusted_peer_ignores_forward_headers(self):
        with self.api.app.test_request_context(
                "/api/portal-login", method="POST",
                environ_base={"REMOTE_ADDR": "198.51.100.8"},
                headers={"X-Forwarded-For": "127.0.0.1",
                         "X-Real-IP": "127.0.0.1"}):
            self.assertEqual(self.api._client_ip(), "198.51.100.8")

    def test_x_real_ip_fallback(self):
        with self.api.app.test_request_context(
                "/api/portal-login", method="POST",
                headers={"X-Real-IP": "198.51.100.7"},
                environ_base={"REMOTE_ADDR": "127.0.0.1"}):
            self.assertEqual(self.api._client_ip(), "198.51.100.7")

    def test_remote_addr_last(self):
        with self.api.app.test_request_context(
                "/api/portal-login", method="POST",
                environ_base={"REMOTE_ADDR": "198.51.100.8"}):
            self.assertEqual(self.api._client_ip(), "198.51.100.8")


if __name__ == "__main__":
    unittest.main()
