"""Web 面板入口去重（2026-12-25 整改 A1-A4）。

- 左下角齿轮的 appMenu 只留 settings 一项（不再有 switch-bot / open-napcat / logout）
- 点齿轮直接 navigate('settings')（appMenuClick；只有一项且非 run 时直跳）
- 顶栏的「🚪 退出」logoutBtn 保留（退出登录的唯一入口）
"""
import os
import re
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PANEL = os.path.join(ROOT, "web", "panel")


class WebMenuCleanupTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with open(os.path.join(PANEL, "index.html"), encoding="utf-8") as f:
            cls.idx = f.read()
        with open(os.path.join(PANEL, "panel.js"), encoding="utf-8") as f:
            cls.js = f.read()

    def _appmenu_block(self):
        m = re.search(r"PANEL\.appMenu = \[(.*?)\n\];", self.idx, re.S)
        self.assertIsNotNone(m, "index.html 缺少 PANEL.appMenu 定义")
        return m.group(1)

    def test_appmenu_only_settings(self):
        block = self._appmenu_block()
        ids = re.findall(r"id:\s*'([^']+)'", block)
        self.assertEqual(["settings"], ids)

    def test_duplicate_menu_items_removed(self):
        block = self._appmenu_block()
        for bad in ("switch-bot", "open-napcat", "logout", "退出登录"):
            self.assertNotIn(bad, block)
        # 不再有「退出登录」的菜单项（顶栏「🚪 退出」在 panel.js 的 SHELL_HTML 里）
        self.assertNotIn("label: '退出登录'", self.idx)
        self.assertIn("logoutBtn", self.js)

    def test_appmenu_click_goes_direct(self):
        self.assertIn("function appMenuClick()", self.js)
        self.assertIn(r'onclick=\"PANEL.appMenuClick()\"', self.js)
        self.assertIn("P.appMenuClick = appMenuClick;", self.js)
        # 单项目直跳：只有一项且不是 run() 动作 → navigate(那一项)
        m = re.search(r"function appMenuClick\(\)\s*\{(.*?)\n\}", self.js, re.S)
        self.assertIsNotNone(m)
        body = m.group(1)
        self.assertIn("items.length === 1 && !items[0].run", body)
        self.assertIn("navigate(items[0].id)", body)

    def test_appmenu_machinery_still_exists(self):
        # 共享外壳：toggleAppMenu / menuGo 等仍保留给别的端用
        for name in ("toggleAppMenu", "renderAppMenu", "menuGo", "syncAppMenuBtn"):
            self.assertIn(name, self.js)


if __name__ == "__main__":
    unittest.main()
