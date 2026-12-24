"""B4：账号总览的插件数 = config PLUGINS（已配置），已停止的账号不再显示 0。"""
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
import ui_pages  # noqa: E402


class PortalPluginCountTest(unittest.TestCase):
    def test_stopped_account_uses_config_plugins(self):
        tmp = tempfile.TemporaryDirectory(prefix="portalpl-")
        self.addCleanup(tmp.cleanup)
        d = os.path.join(tmp.name, "111")
        os.makedirs(d)
        with open(os.path.join(d, "config.json"), "w", encoding="utf-8") as f:
            json.dump({"BOT_NAME": "甲", "BOT_QQ": "111",
                       "PLUGINS": ["wordlib", "pseudo"]}, f, ensure_ascii=False)
        bots = {"111": {"num": "111", "name": "甲", "qq": "111", "dir": d,
                        "screen": "x", "platform": "onebot_v11"}}
        with mock.patch.object(api, "BOTS", bots), \
             mock.patch.object(api, "_session_allows_bot", return_value=True), \
             mock.patch.object(api, "_multi_state", return_value=(
                 {"111": {"state": "stopped", "plugins": [], "broken": {}, "error": ""}}, "")), \
             mock.patch.object(api, "time") as tm:
            tm.time.return_value = 100.0
            got = api._portal_accounts()
        self.assertEqual(1, len(got))
        self.assertEqual(["wordlib", "pseudo"], got[0]["plugins"])

    def test_portal_text_says_configured_plugins(self):
        ctx = {"portal_accounts": [{
            "num": "111", "qq": "111", "name": "甲", "mode": "napcat",
            "mode_label": "普通 QQ 版", "running": False, "state": "stopped",
            "transport": "napcat", "plugins": ["wordlib", "pseudo"], "uptime": 0, "error": ""}]}
        html = ui_pages.render_page("portal", ctx)["html"]
        self.assertIn("已配置插件 2 个", html)


if __name__ == "__main__":
    unittest.main()
