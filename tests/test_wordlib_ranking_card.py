# -*- coding: utf-8 -*-
"""wordlib 签到排行 → ui_card ranking 图片卡（接入示例）。"""
import os
import sys
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

# wordlib 导入期会往 ~/napcat/... 建目录；和 test_wordlib_hot_reload 共用隔离 HOME
_FAKE_HOME = os.path.join(ROOT, ".tools", "wordlib-test-home")
os.makedirs(_FAKE_HOME, exist_ok=True)
os.environ["HOME"] = _FAKE_HOME
os.environ["USERPROFILE"] = _FAKE_HOME

import plugins.wordlib as wl  # noqa: E402


class RankingCardTest(unittest.TestCase):
    def test_do_rank_sends_ranking_purpose(self):
        ev = {"user_id": 111, "group_id": 0,
              "message": [{"type": "text", "data": {"text": "签到排行"}}]}
        with mock.patch.object(wl, "load_sign_data",
                               return_value={"111": {"total": 9}, "222": {"total": 4}}), \
             mock.patch.object(wl, "load_user_data", return_value={}), \
             mock.patch.object(wl, "command_text", return_value="签到排行"), \
             mock.patch("utils.ui_card.send_card", return_value=True) as sc:
            self.assertTrue(wl._do_rank(ev))
        self.assertEqual(sc.call_count, 1)
        args = sc.call_args.args
        self.assertEqual(args[0], ev)
        self.assertEqual(args[1], "ranking")
        data = args[2]
        self.assertEqual(len(data["entries"]), 2)
        self.assertEqual(data["entries"][0]["rank"], 1)
        self.assertEqual(data["entries"][0]["value"], 9)
        self.assertTrue(data["entries"][0]["highlight"])
        self.assertFalse(data["entries"][1]["highlight"])
        self.assertTrue(sc.call_args.kwargs["fallback_text"])

    def test_card_failure_falls_back_text(self):
        ev = {"user_id": 111, "group_id": 0,
              "message": [{"type": "text", "data": {"text": "签到排行"}}]}
        with mock.patch.object(wl, "load_sign_data", return_value={"111": {"total": 9}}), \
             mock.patch.object(wl, "load_user_data", return_value={}), \
             mock.patch.object(wl, "command_text", return_value="签到排行"), \
             mock.patch("utils.ui_card.send_card", side_effect=RuntimeError("boom")), \
             mock.patch.object(wl, "send_message") as sm:
            self.assertTrue(wl._do_rank(ev))
        sm.assert_called_once()


if __name__ == "__main__":
    unittest.main()
