"""按账号隔离的插件加载器测试（临时目录 fake 账号 + fake 插件）。"""
import json
import os
import tempfile
import unittest

from utils.account import load_accounts, use_account
from utils.plugin_loader import handlers_of, load_account_plugins, pkg_name


class PluginLoaderIsolationTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="plugload-")
        self.root = self.tmp.name
        self.plugins = os.path.join(self.root, "plugins")
        os.makedirs(self.plugins)
        with open(os.path.join(self.plugins, "counter.py"), "w", encoding="utf-8") as f:
            f.write("import utils.config as _c\n"
                    "NAME = _c.get_config('BOT_NAME')\n"
                    "n = 0\n"
                    "def handle(ev):\n"
                    "    global n\n"
                    "    n += 1\n"
                    "    return (n, NAME)\n")
        with open(os.path.join(self.plugins, "second.py"), "w", encoding="utf-8") as f:
            f.write("def handle(ev):\n    return 'second'\n")
        self.mk("111", {"BOT_NAME": "甲", "PLUGINS": ["counter"]})
        self.mk("222", {"BOT_NAME": "乙", "PLUGINS": ["counter", "second"]})
        self.accounts = load_accounts(self.root)

    def tearDown(self):
        self.tmp.cleanup()

    def mk(self, qq, cfg):
        d = os.path.join(self.root, "accounts", qq)
        os.makedirs(os.path.join(d, "data"), exist_ok=True)
        with open(os.path.join(d, "config.json"), "w", encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False)

    def acct(self, qq):
        return next(a for a in self.accounts if a.qq == qq)

    def test_module_state_isolated_per_account(self):
        a, b = self.acct("111"), self.acct("222")
        ma, _ = load_account_plugins(a, self.plugins)
        mb, _ = load_account_plugins(b, self.plugins)
        self.assertIsNot(ma["counter"], mb["counter"])
        self.assertEqual("甲", ma["counter"].NAME)
        self.assertEqual("乙", mb["counter"].NAME)
        self.assertEqual((1, "甲"), ma["counter"].handle({}))
        self.assertEqual((1, "乙"), mb["counter"].handle({}))
        self.assertEqual((2, "甲"), ma["counter"].handle({}))

    def test_plugins_whitelist_per_account(self):
        a, b = self.acct("111"), self.acct("222")
        ma, _ = load_account_plugins(a, self.plugins)
        mb, _ = load_account_plugins(b, self.plugins)
        self.assertIn("counter", ma)
        self.assertNotIn("second", ma)          # 甲的 PLUGINS 没列 second
        self.assertIn("second", mb)
        self.assertEqual(1, len(handlers_of(ma)))   # 只加载了 counter 一个带 handle 的插件

    def test_package_name_unique_and_unload(self):
        a = self.acct("111")
        ma, _ = load_account_plugins(a, self.plugins)
        self.assertTrue(pkg_name(a).startswith("nestbot_acct_111"))
        self.assertEqual(1, len(handlers_of(ma)))
        self.assertIn(pkg_name(a), __import__("sys").modules)


if __name__ == "__main__":
    unittest.main()
