"""左上角「切换机器人」弹层的账号行要带头像（2026-12-25 用户要求）。"""
import os
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PANEL = os.path.join(ROOT, "web", "panel")


class AccountPopAvatarTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with open(os.path.join(PANEL, "index.html"), encoding="utf-8") as f:
            cls.idx = f.read()
        with open(os.path.join(PANEL, "panel.css"), encoding="utf-8") as f:
            cls.css = f.read()

    def test_account_pop_renders_avatar(self):
        self.assertIn("acct-av", self.idx)
        self.assertIn("q1.qlogo.cn/g?b=qq&nk=", self.idx)
        # 官方机器人没有 QQ 头像 → 🤖 占位
        self.assertIn("acct-av-ph", self.idx)
        self.assertIn("🤖</span>", self.idx)

    def test_avatar_css(self):
        self.assertIn(".acct-row .acct-av{", self.css)
        self.assertIn("object-fit:cover", self.css)
        self.assertIn(".acct-row .acct-av-ph{", self.css)


if __name__ == "__main__":
    unittest.main()
