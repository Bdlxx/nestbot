"""2026-12-27 第2批：wordlib add_state_timeout + 4 条开关回执模板化。"""
import ast
import json
import os
import sys
import time
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_TOOLS = os.path.join(ROOT, ".tools")
_FAKE_HOME = os.path.join(_TOOLS, "wordlib-test-home")
os.makedirs(_FAKE_HOME, exist_ok=True)
os.environ["HOME"] = _FAKE_HOME
os.environ["USERPROFILE"] = _FAKE_HOME
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import plugins.wordlib as wl  # noqa: E402


def _schemas():
    p = os.path.join(ROOT, ".plugin-src", "wordlib.py")
    with open(p, encoding="utf-8") as f:
        tree = ast.parse(f.read())
    for n in ast.walk(tree):
        if isinstance(n, ast.Assign) and any(getattr(t, "id", None) == "__config_schema__" for t in n.targets):
            return ast.literal_eval(n.value)
    raise KeyError("__config_schema__")


class WordlibSchemaTest(unittest.TestCase):
    def test_add_state_timeout_declared(self):
        sch = _schemas()
        by_path = {v.get("path"): v for v in sch.values() if isinstance(v, dict)}
        e = by_path.get("settings.add_state_timeout")
        self.assertIsNotNone(e)
        self.assertEqual(300, e.get("default"))

    def test_toggle_replies_declared_and_defaults(self):
        sch = _schemas()
        by_path = {v.get("path"): v for v in sch.values() if isinstance(v, dict)}
        want = {"messages.enable_group": "词库已在本群开启",
                "messages.enable_global": "词库已开启",
                "messages.disable_group": "词库已在本群关闭",
                "messages.disable_global": "词库已关闭"}
        for path, default in want.items():
            self.assertIn(path, by_path)
            self.assertEqual(default, by_path[path].get("default"))
        for key, default in (("enable_group", "词库已在本群开启"), ("enable_global", "词库已开启"),
                             ("disable_group", "词库已在本群关闭"), ("disable_global", "词库已关闭")):
            self.assertEqual(default, wl.DEFAULT_MESSAGES[key])

    def test_toggle_uses_templates(self):
        calls = []
        with mock.patch.object(wl, "send_message", side_effect=lambda ev, m: calls.append(m)):
            wl._cmd_enable({"message_type": "private"}, "开启词库", "开启词库")
            wl._cmd_disable({"message_type": "private"}, "关闭词库", "关闭词库")
        self.assertEqual(["词库已开启", "词库已关闭"], calls)


class WordlibAddStateTimeoutTest(unittest.TestCase):
    def setUp(self):
        self._orig_cfg = wl._CFG
        self._orig_save = wl.save_data
        self._orig_send = wl.send_message
        wl._CFG = {"settings": {"add_state_timeout": 60}, "commands": {}, "messages": {}}
        self._send = []
        wl.send_message = lambda ev, m: self._send.append(m)
        wl.save_data = lambda *a, **k: None
        wl.user_word_add_state.clear()

    def tearDown(self):
        wl._CFG = self._orig_cfg
        wl.save_data = self._orig_save
        wl.send_message = self._orig_send
        wl.user_word_add_state.clear()

    def _ev(self, uid="9001", text="hello"):
        return {"post_type": "message", "message_type": "private", "user_id": uid,
                "message": [{"type": "text", "data": {"text": text}}], "raw_message": text}

    def test_stale_state_is_dropped_and_message_not_taken_as_keyword(self):
        wl.user_word_add_state["9001"] = {"step": "waiting_keyword", "time": time.time() - 999}
        self.assertIs(wl.handle_message(self._ev(), {"wordlib": {}, "admins": []}), False)
        self.assertNotIn("9001", wl.user_word_add_state)
        self.assertFalse(any("请输入词条" in m for m in self._send if isinstance(m, str)))

    def test_fresh_state_still_waits_for_keyword(self):
        wl.user_word_add_state["9001"] = {"step": "waiting_keyword", "time": time.time()}
        self.assertIs(wl.handle_message(self._ev(), {"wordlib": {}, "admins": []}), True)
        self.assertEqual("waiting_reply", wl.user_word_add_state["9001"]["step"])


if __name__ == "__main__":
    unittest.main()
