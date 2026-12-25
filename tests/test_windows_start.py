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

    def test_no_console_wizard_anymore(self):
        """2026-12-25：首次账号走网页面板，控制台向导已删除。"""
        self.assertFalse(hasattr(self.ws, "ensure_account"))

    def test_local_login_token_is_local_one_time(self):
        import contextlib
        import io as _io
        from utils import panel_token
        with tempfile.TemporaryDirectory(prefix="ws-token-") as td:
            old = os.environ.get("ASTERCORE_HOME")
            os.environ["ASTERCORE_HOME"] = td
            try:
                with contextlib.redirect_stdout(_io.StringIO()):
                    tok = self.ws.issue_local_login_token(td, ["123456"])
                self.assertTrue(tok)
                rec = panel_token.consume(tok)
                self.assertTrue(rec and rec.get("local"))
                self.assertEqual(rec.get("bot_qq"), "123456")
                self.assertEqual(rec.get("role"), "master")
                self.assertEqual(rec.get("allowed"), "*")
                self.assertIsNone(panel_token.consume(tok))   # 一次性：用过即废
                # 0 账号也能签发（登录后进账号总览空态）
                with contextlib.redirect_stdout(_io.StringIO()):
                    tok2 = self.ws.issue_local_login_token(td, [])
                rec2 = panel_token.consume(tok2)
                self.assertTrue(rec2 and rec2.get("local"))
                self.assertEqual(rec2.get("bot_qq"), "")
            finally:
                if old is None:
                    os.environ.pop("ASTERCORE_HOME", None)
                else:
                    os.environ["ASTERCORE_HOME"] = old

    def test_account_ids_empty(self):
        with tempfile.TemporaryDirectory(prefix="ws-acct2-") as td:
            self.assertEqual(self.ws.account_ids(td), [])


if __name__ == "__main__":
    unittest.main()
