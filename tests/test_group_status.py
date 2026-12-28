"""#状态 指令：@机器人 / 前导斜杠 都要能命中。"""

import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from utils import group_status as gs


def _ev(segs, raw=""):
    return {"post_type": "message", "message_type": "group", "group_id": 315471269,
            "user_id": 111, "self_id": 740979632, "message": segs, "raw_message": raw}


class StatusCommandTest(unittest.TestCase):
    def setUp(self):
        self.sent = []
        self._send = gs.send_message
        self._png = gs._send_png
        gs.send_message = lambda e, m: self.sent.append(m)
        gs._send_png = lambda e, p: True

    def tearDown(self):
        gs.send_message = self._send
        gs._send_png = self._png

    def test_at_plus_slash(self):
        self.assertTrue(gs.try_handle(_ev([
            {"type": "at", "data": {"qq": "740979632"}},
            {"type": "text", "data": {"text": " /#状态"}}], "@依星 /#状态")))

    def test_slash_only(self):
        self.assertTrue(gs.try_handle(_ev([{"type": "text", "data": {"text": "/#状态"}}])))

    def test_plain(self):
        self.assertTrue(gs.try_handle(_ev([{"type": "text", "data": {"text": "#状态"}}])))

    def test_chat_not_matched(self):
        self.assertFalse(gs.try_handle(_ev([{"type": "text", "data": {"text": "你好"}}])))


class ToggleHintTest(unittest.TestCase):
    def test_default_hint(self):
        self.assertEqual(gs._toggle_hint({}, "词库"), "开启/关闭词库")
        self.assertEqual(gs._toggle_hint({}, "伪人模式", "mode_on", "mode_off"),
                         "开启/关闭伪人模式")

    def test_custom_commands(self):
        self.assertEqual(gs._toggle_hint({"enable": "开词库", "disable": "关词库"}, "词库"),
                         "开词库 / 关词库")
        self.assertEqual(gs._toggle_hint({"enable": "开启签到", "disable": "关闭签到"}, "词库"),
                         "开启/关闭签到")

    def test_empty_or_non_string_commands_are_ignored(self):
        self.assertEqual(gs._toggle_hint({"enable": "", "disable": "关闭词库"}, "词库"), "")
        self.assertEqual(gs._toggle_hint({"enable": 1, "disable": "关闭词库"}, "词库"), "")


if __name__ == "__main__":
    unittest.main()
