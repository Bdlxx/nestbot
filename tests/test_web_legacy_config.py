"""B3：/panel/config/ 旧版配置页已废弃 → 302 到 /panel/?page=config，旧文件删除。"""
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WEB = os.path.join(ROOT, "web")
if WEB not in sys.path:
    sys.path.insert(0, WEB)

import web.api as api  # noqa: E402


class LegacyConfigPageTest(unittest.TestCase):
    def test_legacy_route_redirects(self):
        c = api.app.test_client()
        r = c.get("/panel/config/")
        self.assertEqual(302, r.status_code)
        self.assertIn("/panel/?page=config", r.headers.get("Location", ""))

    def test_legacy_file_removed(self):
        old = os.path.join(WEB, "panel", "config", "index.html")
        self.assertFalse(os.path.exists(old), "web/panel/config/index.html 旧页还在")


if __name__ == "__main__":
    unittest.main()
