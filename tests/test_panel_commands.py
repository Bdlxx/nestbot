"""面板外部命令与出站地址的安全约束（2026-12-04，对应审查 S2-5 / S2-6 / S1-11 / S2-7）。

三件事：
1. `ps` 解析从 shell 管道改成 Python 过滤 —— 测 `_parse_ps_line` 的匹配边界；
2. 面板里**不许再出现 `shell=True`** —— 源码级棘轮，防止以后又拼字符串；
3. `/model-test` 的 SSRF 过滤 —— `_url_is_safe_outbound` 只放行解析到公网地址的 http(s)。

跑法：python -m unittest tests.test_panel_commands -v
"""

import os
import socket
import sys
import unittest

_WEB = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "web")
if _WEB not in sys.path:
    sys.path.insert(0, _WEB)

import api as panel_api                      # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class ParsePsTest(unittest.TestCase):
    def test_match(self):
        line = "  1234        987 python3 main.py --bot-name 依星 --bot-qq 740979632"
        self.assertEqual(("1234", "987"), panel_api._parse_ps_line(line, "740979632"))

    def test_other_qq_does_not_match(self):
        line = "1234 987 python3 main.py --bot-name 依星 --bot-qq 740979632"
        self.assertIsNone(panel_api._parse_ps_line(line, "2551736206"))

    def test_prefix_qq_does_not_match(self):
        """qq=123 不能命中 --bot-qq 1234。"""
        line = "1234 987 python3 main.py --bot-name X --bot-qq 1234"
        self.assertIsNone(panel_api._parse_ps_line(line, "123"))

    def test_equals_form(self):
        line = "1234 987 python3 main.py --bot-name=X --bot-qq=740979632"
        self.assertEqual(("1234", "987"), panel_api._parse_ps_line(line, "740979632"))

    def test_screen_wrapper_ignored(self):
        """screen 会话本身也是 python3 main.py，但它带着 SCREEN，不该算 bot 主进程。"""
        line = "42 100 SCREEN python3 main.py --bot-name X --bot-qq 740979632"
        self.assertIsNone(panel_api._parse_ps_line(line, "740979632"))

    def test_unrelated_process(self):
        self.assertIsNone(panel_api._parse_ps_line("1 5 /usr/sbin/nginx", "740979632"))
        self.assertIsNone(panel_api._parse_ps_line("", "740979632"))
        self.assertIsNone(panel_api._parse_ps_line("garbage", "740979632"))


class NoShellTrueTest(unittest.TestCase):
    def test_panel_has_no_shell_true(self):
        """棘轮：以后谁再写 shell=True 就红。

        面板以 root 跑，参数里带实例名/QQ/容器名（来自注册文件），拼 shell 就是命令注入。
        """
        path = os.path.join(ROOT, "web", "api.py")
        with open(path, encoding="utf-8") as f:
            src = f.read()
        self.assertNotIn("shell=True", src, "web/api.py 里不允许再出现 shell=True")


class OutboundUrlTest(unittest.TestCase):
    def _with_dns(self, ips):
        """把 getaddrinfo 打桩，返回给定 IP 列表（避免测试依赖真实 DNS）。"""
        def fake(host, port, *a, **kw):
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, port)) for ip in ips]
        return fake

    def test_public_allowed(self):
        orig = socket.getaddrinfo
        socket.getaddrinfo = self._with_dns(["93.184.216.34"])
        try:
            ok, why = panel_api._url_is_safe_outbound("https://api.example.com/v1/chat/completions")
        finally:
            socket.getaddrinfo = orig
        self.assertTrue(ok, why)

    def test_loopback_blocked(self):
        orig = socket.getaddrinfo
        socket.getaddrinfo = self._with_dns(["127.0.0.1"])
        try:
            ok, _why = panel_api._url_is_safe_outbound("http://127.0.0.1:8080/api/bots")
        finally:
            socket.getaddrinfo = orig
        self.assertFalse(ok)

    def test_private_blocked(self):
        for ip in ("10.1.2.3", "192.168.1.10", "172.16.0.9"):
            orig = socket.getaddrinfo
            socket.getaddrinfo = self._with_dns([ip])
            try:
                ok, _ = panel_api._url_is_safe_outbound("http://internal.example.com")
            finally:
                socket.getaddrinfo = orig
            self.assertFalse(ok, ip)

    def test_metadata_blocked(self):
        orig = socket.getaddrinfo
        socket.getaddrinfo = self._with_dns(["169.254.169.254"])
        try:
            ok, _ = panel_api._url_is_safe_outbound("http://metadata.google.internal/")
        finally:
            socket.getaddrinfo = orig
        self.assertFalse(ok)

    def test_mixed_records_blocked(self):
        """一条记录是公网、另一条是内网 → 整体拒绝（防止 DNS rebinding 的常见形态）。"""
        orig = socket.getaddrinfo
        socket.getaddrinfo = self._with_dns(["93.184.216.34", "127.0.0.1"])
        try:
            ok, _ = panel_api._url_is_safe_outbound("https://evil.example.com")
        finally:
            socket.getaddrinfo = orig
        self.assertFalse(ok)

    def test_bad_scheme_blocked(self):
        for bad in ("file:///etc/passwd", "ftp://example.com/x", "gopher://x/", ""):
            ok, _ = panel_api._url_is_safe_outbound(bad)
            self.assertFalse(ok, bad)

    def test_dns_failure_blocked(self):
        orig = socket.getaddrinfo

        def boom(*a, **kw):
            raise socket.gaierror("no such host")
        socket.getaddrinfo = boom
        try:
            ok, why = panel_api._url_is_safe_outbound("https://nope.invalid/")
        finally:
            socket.getaddrinfo = orig
        self.assertFalse(ok)
        self.assertIn("解析失败", why)


class ScreenLogRouteTest(unittest.TestCase):
    def test_route_accepts_num(self):
        """路由是 <num>，函数参数必须同名，否则 Flask 调用即 TypeError（旧版恒 500）。"""
        rule = [r for r in panel_api.app.url_map.iter_rules()
                if str(r) == "/api/bot/<num>/screen-log"]
        self.assertTrue(rule, "路由不在了？")
        view = panel_api.app.view_functions[rule[0].endpoint]
        inner = getattr(view, "__wrapped__", view)     # login_required 包了一层
        self.assertIn("num", inner.__code__.co_varnames)


if __name__ == "__main__":
    unittest.main()
