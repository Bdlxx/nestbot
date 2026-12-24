"""B3：/panel/config/ 旧版配置页已废弃 → Flask 302 + 静态跳转桩 → /panel/?page=config。"""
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

    def test_legacy_page_is_a_redirect_stub(self):
        # nginx 是静态服务 web/（/panel/config/ 不走 Flask），所以旧页换成极小的跳转桩
        p = os.path.join(WEB, "panel", "config", "index.html")
        self.assertTrue(os.path.exists(p), "跳转桩 web/panel/config/index.html 不存在")
        with open(p, encoding="utf-8") as f:
            txt = f.read()
        self.assertLess(len(txt), 2000, "旧版 988 行页面还在（应只剩跳转桩）")
        self.assertIn("page=config", txt)
        self.assertNotIn("apiFetch", txt)


if __name__ == "__main__":
    unittest.main()
