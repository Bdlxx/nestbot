# -*- coding: utf-8 -*-
"""P1-3：安全外呼（固定解析 IP 建连、禁重定向、响应限长、Content-Type 校验）。"""
import socket
import unittest
from unittest import mock

from utils import safe_http


def _addrs(*ips):
    return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, 443)) for ip in ips]


class SafeHttpTest(unittest.TestCase):
    def test_public_only_and_mixed_blocked(self):
        with mock.patch("socket.getaddrinfo", return_value=_addrs("93.184.216.34")):
            u, ips = safe_http.resolve_public("https://api.example.com/v1")
            self.assertEqual(ips, ["93.184.216.34"])
        with mock.patch("socket.getaddrinfo", return_value=_addrs("93.184.216.34", "127.0.0.1")):
            with self.assertRaises(safe_http.UnsafeURLError):
                safe_http.resolve_public("https://api.example.com/v1")

    def test_private_metadata_loopback_blocked(self):
        for ip in ("127.0.0.1", "10.0.0.1", "192.168.1.5", "169.254.169.254", "::1", "100.64.1.1"):
            with self.subTest(ip=ip):
                with mock.patch("socket.getaddrinfo", return_value=_addrs(ip)):
                    with self.assertRaises(safe_http.UnsafeURLError):
                        safe_http.resolve_public("http://internal.example.com")

    def test_dns_resolved_once_and_pinned_ip_used(self):
        calls = []

        class Resp:
            status = 302
            def getheaders(self): return [("Location", "http://127.0.0.1/")]
            def read(self, n): return b"x" * 30

        class FakeConn:
            def connect(self): calls.append("connect")
            def request(self, method, path, body=None, headers=None): calls.append((method, path))
            def getresponse(self): return Resp()
            def close(self): pass

        opened = []
        def fake_open(u, ip, timeout):
            opened.append(ip)
            return FakeConn()

        with mock.patch("socket.getaddrinfo", return_value=_addrs("93.184.216.34")) as gai, \
                mock.patch.object(safe_http, "_open_connection", side_effect=fake_open):
            r = safe_http.request("POST", "https://api.example.com/v1/chat", body=b"{}", max_bytes=10)
        self.assertEqual(gai.call_count, 1)         # 解析一次；重定向不会被跟随
        self.assertEqual(opened, ["93.184.216.34"])
        self.assertEqual(r.status_code, 302)
        self.assertEqual(r.body, b"x" * 10)
        self.assertTrue(r.truncated)

    def test_fetch_bytes_content_type_whitelist(self):
        with mock.patch.object(safe_http, "get_bytes", return_value=(b"abc", "text/html; charset=utf-8")):
            with self.assertRaises(ValueError):
                safe_http.fetch_bytes("https://x.example.com/a", allowed_types=["image/*"])
            body, ct = safe_http.fetch_bytes("https://x.example.com/a", allowed_types=["text/*"])
            self.assertEqual(body, b"abc")


if __name__ == "__main__":
    unittest.main()
