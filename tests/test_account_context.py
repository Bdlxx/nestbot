"""P0 账号上下文测试：单进程多账号的基础隔离（config / paths / api state / 线程继承）。"""
import json
import os
import tempfile
import threading
import unittest

from utils.account import (Account, current_account, current_account_optional,
                           install_thread_context, load_accounts, use_account)
import utils.config as ucfg
import utils.api as uapi
import utils.paths as upaths


class AccountContextTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="acct-ctx-")
        self.root = self.tmp.name
        self.mk("111", {"BOT_NAME": "甲", "WS_URL": "ws://a"})
        self.mk("222", {"BOT_NAME": "乙", "WS_URL": "ws://b"})
        self.accounts = load_accounts(self.root)
        self.a = next(a for a in self.accounts if a.qq == "111")
        self.b = next(a for a in self.accounts if a.qq == "222")

    def tearDown(self):
        self.tmp.cleanup()

    def mk(self, qq, cfg):
        d = os.path.join(self.root, "accounts", qq)
        os.makedirs(os.path.join(d, "data"), exist_ok=True)
        with open(os.path.join(d, "config.json"), "w", encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False)

    def test_config_follows_account(self):
        with use_account(self.a):
            self.assertEqual("甲", ucfg.get_config("BOT_NAME"))
            self.assertEqual("111", ucfg.get_bot_qq() if isinstance(ucfg.get_bot_qq(), str)
                             else str(ucfg.get_bot_qq()))
            self.assertEqual("甲", ucfg.get_bot_name())
        with use_account(self.b):
            self.assertEqual("乙", ucfg.get_config("BOT_NAME"))
            self.assertEqual("222", str(ucfg.get_bot_qq()))
            self.assertEqual("乙", ucfg.get_bot_name())

    def test_paths_follow_account(self):
        with use_account(self.a):
            self.assertEqual(self.a.root, upaths.instance_dir())
            self.assertEqual(os.path.join(self.a.root, "data"), upaths.data_dir())
            # 2026-12-27：accounts/<QQ> → home 应是上面的 root（旧实现只 dirname 一次 → accounts/）
            self.assertEqual(self.root, upaths.home_dir())
        with use_account(self.b):
            self.assertEqual(self.b.root, upaths.instance_dir())
            self.assertEqual(self.root, upaths.home_dir())

    def test_current_account_raises_without_context(self):
        self.assertIsNone(current_account_optional())
        with self.assertRaises(Exception):
            current_account()

    def test_api_state_isolated(self):
        uapi.reset_api_states()
        with use_account(self.a):
            uapi.set_send_router(object())
            self.assertTrue(uapi.has_send_router())
        with use_account(self.b):
            self.assertFalse(uapi.has_send_router())
            uapi.set_send_router(object())
            self.assertTrue(uapi.has_send_router())
        with use_account(self.a):
            self.assertTrue(uapi.has_send_router())

    def test_thread_inherits_account_context(self):
        install_thread_context()
        got = {}
        with use_account(self.a):
            def worker():
                got["name"] = ucfg.get_config("BOT_NAME")
            t = threading.Thread(target=worker)
            t.start()
            t.join(5)
        self.assertEqual("甲", got.get("name"))

    def test_log_plugin_is_context_var(self):
        import utils.log as ulog
        with use_account(self.a):
            ulog.set_current_plugin("wordlib")
            self.assertEqual("wordlib", ulog.get_current_plugin())
        ulog.set_current_plugin(None)      # main 的 finally 会 clear；ContextVar 不会随 use_account 自动回滚
        self.assertIsNone(ulog.get_current_plugin())


if __name__ == "__main__":
    unittest.main()
