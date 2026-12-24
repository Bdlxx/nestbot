"""Windows 一键启动器（脚本/windows_start.py）的单元测试。

跑法：python -m unittest tests.test_windows_start -v
"""
import importlib.util
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if os.path.join(ROOT, "web") not in sys.path:
    sys.path.insert(0, os.path.join(ROOT, "web"))


def _load_ws():
    path = os.path.join(ROOT, "脚本", "windows_start.py")
    spec = importlib.util.spec_from_file_location("windows_start_under_test", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class WindowsStartTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.ws = _load_ws()

    def setUp(self):
        self._env = os.environ.pop("NESTBOT_PANEL_CONFIG", None)

    def tearDown(self):
        os.environ.pop("NESTBOT_PANEL_CONFIG", None)
        if self._env is not None:
            os.environ["NESTBOT_PANEL_CONFIG"] = self._env

    def test_build_account_config_appends_token(self):
        cfg = self.ws.build_account_config("123456", "测试", ["1", "2"],
                                            "ws://127.0.0.1:3001/", "http://127.0.0.1:3000", "tok")
        self.assertEqual(cfg["BOT_QQ"], "123456")
        self.assertEqual(cfg["MASTER_QQ"], ["1", "2"])
        self.assertEqual(cfg["WS_URL"], "ws://127.0.0.1:3001/?access_token=tok")
        self.assertEqual(cfg["ACCESS_TOKEN"], "tok")
        self.assertEqual(cfg["NAPCAT_HTTP"], "http://127.0.0.1:3000")
        # 已带 access_token 就不重复加
        cfg2 = self.ws.build_account_config("123456", "测试", [],
                                             "ws://127.0.0.1:3001/?access_token=abc", "", "")
        self.assertEqual(cfg2["WS_URL"], "ws://127.0.0.1:3001/?access_token=abc")
        self.assertEqual(cfg2["NAPCAT_HTTP"], "http://127.0.0.1:3000")

    def test_ensure_panel_auth_generates_secret_and_password(self):
        import passwords as _pw
        with tempfile.TemporaryDirectory(prefix="ws-auth-") as td:
            path, pw = self.ws.ensure_panel_auth(td)
            self.assertTrue(os.path.isfile(path))
            self.assertTrue(path.startswith(td))
            self.assertTrue(pw and len(pw) >= 8)
            with open(path, encoding="utf-8") as fh:
                data = json.load(fh)
            self.assertGreaterEqual(len(data["secret_key"]), 32)
            (h,) = list(data["passwords"].keys())
            self.assertTrue(_pw.is_current(h))
            self.assertTrue(_pw.verify_password(pw, h))
            # 第二次：不再生成新口令、secret 不变
            path2, pw2 = self.ws.ensure_panel_auth(td)
            self.assertIsNone(pw2)
            with open(path2, encoding="utf-8") as fh:
                data2 = json.load(fh)
            self.assertEqual(data2["secret_key"], data["secret_key"])

    def test_ensure_account_wizard(self):
        with tempfile.TemporaryDirectory(prefix="ws-acct-") as td:
            answers = ["123456", "测试", "111,222", "ws://127.0.0.1:3001/",
                       "http://127.0.0.1:3000", "tok"]
            with mock.patch("builtins.input", side_effect=answers):
                got = self.ws.ensure_account(td)
            self.assertEqual(got, ["123456"])
            cfgp = os.path.join(td, "accounts", "123456", "config.json")
            with open(cfgp, encoding="utf-8") as fh:
                cfg = json.load(fh)
            self.assertEqual(cfg["BOT_NAME"], "测试")
            self.assertEqual(cfg["MASTER_QQ"], ["111", "222"])
            self.assertIn("access_token=tok", cfg["WS_URL"])
            self.assertTrue(os.path.isdir(os.path.join(td, "accounts", "123456", "data")))
            # 已有账号 → 直接返回，不问
            with mock.patch("builtins.input", side_effect=AssertionError("不该再问")):
                self.assertEqual(self.ws.ensure_account(td), ["123456"])

    def test_account_ids_empty(self):
        with tempfile.TemporaryDirectory(prefix="ws-acct2-") as td:
            self.assertEqual(self.ws.account_ids(td), [])


if __name__ == "__main__":
    unittest.main()
