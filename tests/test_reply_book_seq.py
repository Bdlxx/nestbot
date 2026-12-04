"""被动回复 msg_seq 的重启续号（2026-12-04，对应审查 S1-1）。

回归背景：官方按 `(msg_id, msg_seq)` 去重。`ReplyBook.begin()` 原来把 seq 重置为 0，
`next()` 从 1 开始；重启后 55 分钟内恢复的上下文会**复用已经发过的 seq**，
官方判重复 → 整条回复被静默丢弃（与"重启不丢被动回复"的目标正相反）。

现在：`begin(seq=...)` 可带回已用过的序号；运行时装进 qqbot_groups.json（15 秒兜底落盘）。
老文件没有 `seq` 字段时按 `max_seq` 处理（宁可改走主动消息，也不复用序号）。

跑法：python -m unittest tests.test_reply_book_seq -v
"""

import unittest

from platforms.qq_official import ReplyBook


class ReplyBookSeqTest(unittest.TestCase):
    def test_fresh_context_starts_at_one(self):
        b = ReplyBook(max_seq=5)
        b.begin(("group", "111"), msg_id="m1")
        self.assertEqual(1, b.next(("group", "111"))["msg_seq"])
        self.assertEqual(2, b.next(("group", "111"))["msg_seq"])

    def test_exhausted_after_max(self):
        b = ReplyBook(max_seq=2)
        b.begin(("group", "111"), msg_id="m1")
        self.assertFalse(b.next(("group", "111")).get("exhausted"))
        self.assertFalse(b.next(("group", "111")).get("exhausted"))
        self.assertTrue(b.next(("group", "111")).get("exhausted"))

    def test_restore_continues_sequence(self):
        """核心回归：重启后恢复上下文，seq 必须接着用，而不是从 1 重来。"""
        b = ReplyBook(max_seq=5)
        b.begin(("group", "111"), msg_id="m1", seq=3)
        self.assertEqual(4, b.next(("group", "111"))["msg_seq"])
        self.assertEqual(5, b.next(("group", "111"))["msg_seq"])
        self.assertTrue(b.next(("group", "111")).get("exhausted"))

    def test_legacy_context_without_seq_is_exhausted(self):
        """老文件（没有 seq 字段）恢复时给 max_seq → 直接走主动消息，不复用序号。"""
        b = ReplyBook(max_seq=5)
        b.begin(("group", "111"), msg_id="m1", seq=b.max_seq)
        self.assertTrue(b.next(("group", "111")).get("exhausted"))

    def test_snapshot_and_dirty(self):
        b = ReplyBook(max_seq=5)
        b.begin(("group", "111"), msg_id="m1")
        self.assertFalse(b.take_dirty(), "begin 不该置 dirty")
        b.next(("group", "111"))
        self.assertTrue(b.take_dirty())
        self.assertFalse(b.take_dirty(), "取走后要清零，避免每 15 秒都写盘")
        self.assertEqual({("group", "111"): 1}, b.snapshot())

    def test_no_context_returns_empty(self):
        b = ReplyBook()
        self.assertEqual({}, b.next(("group", "404")))


if __name__ == "__main__":
    unittest.main()
