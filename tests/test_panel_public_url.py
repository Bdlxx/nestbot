# -*- coding: utf-8 -*-
"""P0-2：面板免密登录链接不再回落到作者域名；未显式配置时不签发。"""
import os
import unittest

from utils import panel_token

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class PanelPublicUrlTest(unittest.TestCase):
    def test_missing_is_empty(self):
        self.assertEqual(panel_token.panel_public_url(lambda k, d=None: d), "")

    def test_configured_url_is_trimmed(self):
        cfg = lambda k, d=None: "https://panel.example.com/" if k == "PANEL_PUBLIC_URL" else d
        self.assertEqual(panel_token.panel_public_url(cfg), "https://panel.example.com")

    def test_bare_domain_gets_https(self):
        cfg = lambda k, d=None: "panel.example.com" if k == "PANEL_PUBLIC_URL" else d
        self.assertEqual(panel_token.panel_public_url(cfg), "https://panel.example.com")

    def test_no_hardcoded_author_domain_in_entrypoints(self):
        for name in ("main.py", "main_legacy.py", os.path.join("app", "event_pipeline.py")):
            src = open(os.path.join(ROOT, name), encoding="utf-8").read()
            self.assertNotIn("bot.bdlxx.com", src, name)


if __name__ == "__main__":
    unittest.main()
