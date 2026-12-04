"""面板「接入模式」：普通QQ版 / 官方QQ版 / 合并版 的判定与设置页渲染。"""

import json
import os
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WEB = os.path.join(ROOT, "web")


@unittest.skipUnless(os.path.isfile(os.path.join(WEB, "api.py")), "需要 web/api.py")
class ModeTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        sys.path.insert(0, WEB)
        import api
        cls.api = api

    def _tmpdir(self, cfg):
        d = tempfile.mkdtemp()
        with open(os.path.join(d, "config.json"), "w", encoding="utf-8") as f:
            json.dump(cfg, f)
        return d

    def test_explicit_mode_wins(self):
        self.assertEqual(self.api._mode({"mode": "dual"}), "dual")
        self.assertEqual(self.api._mode({"mode": "official"}), "official")

    def test_platform_official(self):
        self.assertEqual(self.api._mode({"platform": "qq_official", "dir": "/nope"}), "official")

    def test_transports_dual(self):
        d = self._tmpdir({"TRANSPORTS": ["napcat", "official"]})
        self.assertEqual(self.api._mode({"dir": d}), "dual")

    def test_default_napcat(self):
        d = self._tmpdir({"TRANSPORTS": ["napcat"]})
        self.assertEqual(self.api._mode({"dir": d}), "napcat")
        self.assertEqual(self.api._mode({"dir": "/nope"}), "napcat")


@unittest.skipUnless(os.path.isfile(os.path.join(WEB, "ui_pages.py")), "需要 web/ui_pages.py")
class SettingsRenderTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        sys.path.insert(0, WEB)
        import ui_pages
        cls.ui = ui_pages

    def _render(self, mode, official=False):
        meta = {"mode": mode, "mode_label": {"napcat": "普通 QQ 版", "official": "官方 QQ 版",
                                            "dual": "合并版"}[mode],
                "transports": ["napcat", "official"] if mode == "dual" else [mode],
                "bot_name": "依星", "bot_qq": "740979632",
                "official": {"app_id": "1906496946", "has_secret": True,
                             "active_groups": ["315471269"], "primary_groups": ["315471269"]},
                "groups": [{"group_id": "315471269", "name": "测试群", "openid": "ABC"}]}
        ctx = {"master_qq": ["2840771765"], "admins": [], "settings_meta": meta,
               "official": official, "debug_groups": [], "debug_users": []}
        return self.ui._settings(ctx)

    def test_dual_has_mode_card_and_channel(self):
        html = self._render("dual")
        self.assertIn("接入方式", html)
        self.assertIn("合并版", html)
        self.assertIn("setOfficialSecret", html)
        self.assertIn("dbgChannel", html)
        self.assertIn("315471269", html)

    def test_napcat_hides_official_fields(self):
        html = self._render("napcat")
        self.assertIn("接入方式", html)
        self.assertNotIn("setOfficialSecret", html)
        self.assertNotIn("dbgChannel", html)


if __name__ == "__main__":
    unittest.main()
