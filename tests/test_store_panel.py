"""P4 面板消息库：只读概览 + 页面渲染（临时 SQLite，不碰线上 data）。"""

import os
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
WEB = os.path.join(ROOT, "web")
if WEB not in sys.path:
    sys.path.insert(0, WEB)

from core.store import MessageStore, read_overview  # noqa: E402
from web.ui_pages import _store  # noqa: E402

MIGRATIONS = os.path.join(ROOT, "db", "migrations")


def _event(text="<script>alert(1)</script> 你好", mid=1):
    return {"time": 1800000000, "post_type": "message", "message_type": "group",
            "group_id": 315471269, "user_id": 2840771765, "message_id": mid,
            "message": [{"type": "text", "data": {"text": text}}],
            "raw_message": text, "sender": {"nickname": "t"}}


class StorePanelTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = self.tmp.name
        os.makedirs(os.path.join(self.dir, "data"))
        self.db = os.path.join(self.dir, "data", "msgstore.db")
        self.store = MessageStore(self.dir, db_path=self.db, migrations_dir=MIGRATIONS,
                                  log=lambda _m: None)
        self.assertTrue(self.store.start())
        self.store.record_inbound("napcat", _event())
        out = self.store.record_outbound("napcat", "send_group_msg",
                                         {"group_id": 315471269,
                                          "message": [{"type": "text", "data": {"text": "回复"}}]})
        self.store.finish_outbound(out, True)
        self.assertTrue(self.store.flush())
        self.store.close()

    def tearDown(self):
        self.tmp.cleanup()

    def test_overview_counts_and_lists(self):
        ov = read_overview(self.db)
        self.assertTrue(ov["enabled"])
        self.assertEqual(ov["counts"]["messages"], 1)
        self.assertEqual(ov["counts"]["sends"], 1)
        self.assertEqual(ov["messages"][0]["sid"], "qq:315471269")
        self.assertEqual(ov["sends"][0]["status"], "sent")
        self.assertEqual(ov["schema"], [1])

    def test_page_renders_and_escapes(self):
        """2026-11-30 改版：概览卡 + 可筛选/可翻页的「消息 / 投递记录」两张表。"""
        ov = read_overview(self.db)
        html = _store({"store": ov})
        self.assertIn("投递记录", html)
        self.assertIn("加载更多", html)          # 游标分页按钮
        self.assertIn('id="stMsgSid"', html)     # 会话筛选
        self.assertIn('id="stMsgQ"', html)       # 关键词搜索
        self.assertIn("315471269", html)
        self.assertNotIn("<script>alert(1)</script>", html)
        self.assertIn("&lt;script&gt;", html)

    def test_page_without_db(self):
        ov = read_overview(os.path.join(self.dir, "data", "none.db"))
        html = _store({"store": ov})
        self.assertIn("消息库未启用", html)


if __name__ == "__main__":
    unittest.main()
