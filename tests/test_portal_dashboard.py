"""门户 dashboard（账号总览）测试：页面渲染 + _portal_accounts 数据聚合。"""
import json
import os
import re
import sys
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WEB = os.path.join(ROOT, "web")
if WEB not in sys.path:
    sys.path.insert(0, WEB)


class PortalPageTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import ui_pages
        cls.ui = ui_pages

    def test_portal_page_registered_and_renders_accounts(self):
        self.assertIn("portal", self.ui.PAGES)
        ctx = {"portal_accounts": [
            {"num": "740979632", "qq": "740979632", "name": "依星", "mode": "dual",
             "mode_label": "合并版", "running": True, "state": "running",
             "transport": "dual", "plugins": ["a", "b"], "uptime": 100, "error": ""},
            {"num": "2551736206", "qq": "2551736206", "name": "羽笙", "mode": "napcat",
             "mode_label": "普通 QQ 版", "running": False, "state": "stopped",
             "transport": "napcat", "plugins": [], "uptime": 0, "error": ""},
        ]}
        r = self.ui.render_page("portal", ctx)
        html = r["html"]
        self.assertIn("依星", html)
        self.assertIn("羽笙", html)
        self.assertIn("账号总览", html)
        self.assertIn('data-portal-act="stop"', html)     # 运行中的账号可停
        self.assertIn('data-portal-act="restart"', html)
        self.assertIn('data-portal-act="start"', html)    # 停止的账号可启
        self.assertIn('data-portal-qq="740979632"', html)
        self.assertIn("进入该账号", html)
        # 2026-12-25 用户要求：账号总览只留状态+启停；管理（添加/编辑/停用/删除）搬到设置→账号
        self.assertNotIn("data-acct-new", html)
        self.assertNotIn("data-acct-edit", html)
        self.assertNotIn("data-acct-del", html)
        self.assertNotIn("data-acct-disable", html)

    def test_portal_empty(self):
        html = self.ui.render_page("portal", {"portal_accounts": [], "bot_num": "740979632"})["html"]
        self.assertIn("还没有可见的账号", html)
        self.assertIn("page=settings", html)
        self.assertNotIn("data-acct-new", html)
        self.assertNotIn("acctFormSlot", html)

    def test_portal_cards_have_deep_links_and_restart_all(self):
        ctx = {"portal_accounts": [
            {"num": "740979632", "qq": "740979632", "name": "依星", "running": True,
             "mode": "dual", "mode_label": "合并版", "plugins": ["wordlib", "pseudo"], "uptime": 100},
            {"num": "2551736206", "qq": "2551736206", "name": "羽笙", "running": False,
             "plugins": [], "uptime": 0},
        ]}
        html = self.ui.render_page("portal", ctx)["html"]
        for num in ("740979632", "2551736206"):
            self.assertIn(f'href="/panel/?bot={num}"', html)        # 进入该账号
            for page in ("groups", "logs", "config"):              # page 深链直达
                self.assertIn(f'href="/panel/?bot={num}&page={page}"', html)
        self.assertIn('data-portal-restart-all', html)
        self.assertIn("全部重启", html)
        self.assertIn('data-portal-qq="740979632"', html)
        self.assertIn('data-portal-name="依星"', html)
        self.assertIn('title="插件：wordlib、pseudo"', html)      # 插件明细 title

    def test_panel_page_deeplink_whitelist_matches_backend_pages(self):
        """前端 page 深链白名单必须与后端 PAGES 一致，非法值回落仪表盘。"""
        path = os.path.join(WEB, "panel", "index.html")
        with open(path, encoding="utf-8") as f:
            src = f.read()
        m = re.search(r"var DEEP_LINK_PAGES = \[([^\]]*)\]", src)
        self.assertIsNotNone(m, "index.html 缺少 DEEP_LINK_PAGES 白名单")
        got = re.findall(r"'([^']+)'", m.group(1))
        self.assertEqual(sorted(self.ui.PAGES.keys()), sorted(got))
        self.assertIn("new URLSearchParams(location.search).get('page')", src)
        self.assertIn("startPage: function", src)
        self.assertIn("DEEP_LINK_PAGES.indexOf(wanted) >= 0 ? wanted : 'dashboard'", src)
        # 全部重启的点击委托（同一段 IIFE 里）与串行 POST
        self.assertIn("data-portal-restart-all", src)
        self.assertIn("async function restartAll", src)
        self.assertIn("encodeURIComponent(a.qq) + '/restart', {}", src)
        self.assertIn("window.confirm", src)


class PortalAccountsDataTest(unittest.TestCase):
    def test_portal_accounts_uses_control_state(self):
        import tempfile
        import web.api as api
        tmp = tempfile.TemporaryDirectory(prefix="portal-acct-")
        try:
            d = os.path.join(tmp.name, "111")
            os.makedirs(d)
            with open(os.path.join(d, "config.json"), "w", encoding="utf-8") as f:
                json.dump({"BOT_NAME": "甲", "BOT_QQ": "111"}, f)
            bots = {"111": {"num": "111", "name": "甲", "qq": "111", "dir": d,
                            "screen": "x", "platform": "onebot_v11"}}
            with mock.patch.object(api, "BOTS", bots), \
                 mock.patch.object(api, "_session_allows_bot", return_value=True), \
                 mock.patch.object(api, "_multi_state", return_value=(
                     {"111": {"state": "running", "transport": "napcat",
                              "plugins": ["wordlib"], "broken": {}, "error": "",
                              "started_at": 0}}, "999")), \
                 mock.patch.object(api, "time") as tm:
                tm.time.return_value = 100.0
                got = api._portal_accounts()
            self.assertEqual(1, len(got))
            a = got[0]
            self.assertEqual("111", a["qq"])
            self.assertTrue(a["running"])
            self.assertEqual("running", a["state"])
            self.assertEqual(["wordlib"], a["plugins"])
        finally:
            tmp.cleanup()


if __name__ == "__main__":
    unittest.main()
