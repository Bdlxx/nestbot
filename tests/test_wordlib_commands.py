# -*- coding: utf-8 -*-
"""词库指令回归（2027-01-02 审查）：_do_add / _do_add_fuzzy / _do_delete / _do_query 不再 NameError。

背景：这四个函数是模块级函数，却引用了只存在于 handle_message 局部作用域的 `wordlib`，
线上「跟我学 / 添加模糊词条 / 忘掉 / 回忆」四条指令必然 NameError 崩溃。
另覆盖 DEFAULT_MESSAGES 里把 `\\n` 误写成字面 `n` 的 7 处文案。
"""
import os
import sys
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_TOOLS = os.path.join(ROOT, ".tools")
_FAKE_HOME = os.path.join(_TOOLS, "wordlib-cmd-home")
os.makedirs(_FAKE_HOME, exist_ok=True)
os.environ["HOME"] = _FAKE_HOME
os.environ["USERPROFILE"] = _FAKE_HOME
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import plugins.wordlib as wl  # noqa: E402


class _Base(unittest.TestCase):
    def setUp(self):
        self._orig = (wl._CFG, wl.send_message, wl.save_data, wl.load_data, wl.is_admin,
                      wl.ADD_WORD_COMMAND, wl.DELETE_WORD_COMMAND, wl.QUERY_WORD_COMMAND)
        self.sent = []
        self.saved = []
        self.data = {"wordlib": {}, "admins": ["9001"]}
        wl._CFG = {"settings": {}, "commands": {"add_fuzzy": "加模糊词条"}, "messages": {}}
        wl.send_message = lambda ev, m: self.sent.append(m)
        wl.save_data = lambda d: self.saved.append(d)
        wl.load_data = lambda: self.data
        wl.is_admin = lambda *a, **k: True
        wl.ADD_WORD_COMMAND = "跟我学"
        wl.DELETE_WORD_COMMAND = "忘掉"
        wl.QUERY_WORD_COMMAND = "回忆"
        wl.user_word_add_state.clear()
        wl.user_encode_state.clear()

    def tearDown(self):
        (wl._CFG, wl.send_message, wl.save_data, wl.load_data, wl.is_admin,
         wl.ADD_WORD_COMMAND, wl.DELETE_WORD_COMMAND, wl.QUERY_WORD_COMMAND) = self._orig
        wl.user_word_add_state.clear()
        wl.user_encode_state.clear()

    @staticmethod
    def _ev(text):
        return {"post_type": "message", "message_type": "private", "user_id": 9001,
                "message": [{"type": "text", "data": {"text": text}}], "raw_message": text}


class WordlibAddCommandTest(_Base):
    def test_one_step_add_works(self):
        r = wl._cmd_add(self._ev("跟我学 你好 答 世界"), "跟我学 你好 答 世界", "跟我学")
        self.assertTrue(r)
        self.assertEqual(self.data["wordlib"]["你好"], [{"content": "世界", "mode": "exact"}])
        self.assertEqual(len(self.saved), 1)
        self.assertTrue(any("你好" in str(m) and "精准匹配" in str(m) for m in self.sent))

    def test_one_step_add_fuzzy_works(self):
        r = wl._cmd_add_fuzzy(self._ev("加模糊词条 晚安 答 睡了"), "加模糊词条 晚安 答 睡了", "加模糊词条")
        self.assertTrue(r)
        self.assertEqual(self.data["wordlib"]["晚安"], [{"content": "睡了", "mode": "fuzzy"}])
        self.assertTrue(any("模糊匹配" in str(m) for m in self.sent))

    def test_add_same_keyword_twice(self):
        wl._cmd_add(self._ev("跟我学 你好 答 世界"), "跟我学 你好 答 世界", "跟我学")
        wl._cmd_add(self._ev("跟我学 你好 答 地球"), "跟我学 你好 答 地球", "跟我学")
        self.assertEqual(len(self.data["wordlib"]["你好"]), 2)


class WordlibDeleteQueryCommandTest(_Base):
    def setUp(self):
        super().setUp()
        self.data["wordlib"] = {
            "你好": [{"content": "世界", "mode": "exact"}],
            "再见": [{"content": "拜拜", "mode": "fuzzy"}, {"content": "回见", "mode": "exact"}],
        }

    def test_delete_by_index(self):
        first = sorted(self.data["wordlib"].keys())[0]
        r = wl._cmd_delete(self._ev("忘掉 1"), "忘掉 1", "忘掉")
        self.assertTrue(r)
        self.assertNotIn(first, self.data["wordlib"])
        self.assertEqual(len(self.saved), 1)

    def test_delete_by_keyword(self):
        r = wl._cmd_delete(self._ev("忘掉 你好"), "忘掉 你好", "忘掉")
        self.assertTrue(r)
        self.assertNotIn("你好", self.data["wordlib"])
        self.assertTrue(any("已删除关键词" in str(m) for m in self.sent))

    def test_delete_reply_by_keyword_and_index(self):
        r = wl._cmd_delete(self._ev("忘掉 再见 2"), "忘掉 再见 2", "忘掉")
        self.assertTrue(r)
        self.assertEqual(len(self.data["wordlib"]["再见"]), 1)

    def test_delete_missing_keyword(self):
        r = wl._cmd_delete(self._ev("忘掉 没有这个"), "忘掉 没有这个", "忘掉")
        self.assertTrue(r)
        self.assertEqual(len(self.saved), 0)

    def test_query_list_and_detail(self):
        r = wl._cmd_query(self._ev("回忆"), "回忆", "回忆")
        self.assertTrue(r)
        out = "\n".join(str(m) for m in self.sent)
        self.assertIn("当前词库关键词列表", out)
        self.assertIn("\n", out)
        self.sent.clear()
        r = wl._cmd_query(self._ev("回忆 再见"), "回忆 再见", "回忆")
        self.assertTrue(r)
        out = "\n".join(str(m) for m in self.sent)
        self.assertIn("关键词「再见」共有 2 条回复", out)
        self.assertIn("1. 模糊: 拜拜", out)
        self.assertIn("2. 精准: 回见", out)


class WordlibDefaultMessagesTest(unittest.TestCase):
    def test_newlines_are_real_newlines(self):
        """DEFAULT_MESSAGES 里 7 处换行曾被写成字面 n（输出粘连）。"""
        self.assertTrue(wl.DEFAULT_MESSAGES["rank_title"].endswith("：\n"))
        self.assertTrue(wl.DEFAULT_MESSAGES["rank_item"].endswith("次\n"))
        self.assertIn("\n1. 精准匹配\n2. 模糊匹配\n", wl.DEFAULT_MESSAGES["add_step3"])
        self.assertTrue(wl.DEFAULT_MESSAGES["query_list_title"].endswith("：\n"))
        self.assertTrue(wl.DEFAULT_MESSAGES["query_list_item"].endswith("条回复)\n"))
        self.assertTrue(wl.DEFAULT_MESSAGES["query_detail_title"].endswith("：\n"))
        self.assertTrue(wl.DEFAULT_MESSAGES["query_detail_item"].endswith("]\n"))
        for k in ("rank_title", "rank_item", "add_step3", "query_list_title",
                  "query_list_item", "query_detail_title", "query_detail_item"):
            self.assertNotIn("：n", wl.DEFAULT_MESSAGES[k])
            self.assertNotIn("n1.", wl.DEFAULT_MESSAGES[k])


if __name__ == "__main__":
    unittest.main()
