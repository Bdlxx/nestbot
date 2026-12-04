"""P1 本地消息库离线测试（SQLite 临时目录，不联网、不碰线上 data）。

覆盖：迁移幂等 / 入站落库（事件、消息、observation、会话、身份）/ 事件幂等 /
消息形态 / 出站镜像（成功/失败）/ 重启后仍在 / STORE.enabled 回退开关。

跑法：python3 -m unittest tests.test_store -v
"""

import json
import os
import sqlite3
from contextlib import closing
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from core.store import MessageStore  # noqa: E402

MIGRATIONS = os.path.join(ROOT, "db", "migrations")


def _group_message(text="你好", *, gid=315471269, uid=2840771765, mid=42, segs=None):
    return {
        "time": 1700000000,
        "self_id": 740979632,
        "post_type": "message",
        "message_type": "group",
        "group_id": gid,
        "user_id": uid,
        "message_id": mid,
        "message": segs if segs is not None else [{"type": "text", "data": {"text": text}}],
        "raw_message": text,
        "sender": {"user_id": uid, "nickname": "tester", "card": "测试甲"},
    }


class _Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = self.tmp.name
        os.makedirs(os.path.join(self.dir, "data"), exist_ok=True)
        self.store = self._make()

    def _make(self, **kw):
        return MessageStore(
            self.dir,
            db_path=os.path.join(self.dir, "data", "msgstore.db"),
            migrations_dir=MIGRATIONS,
            log=lambda _m: None,
            **kw,
        )

    def tearDown(self):
        try:
            self.store.close()
        finally:
            self.tmp.cleanup()

    def _counts(self):
        with closing(sqlite3.connect(os.path.join(self.dir, "data", "msgstore.db"))) as conn:
            return {
                t: conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
                for t in ("events", "messages", "message_observations", "sends",
                          "sessions", "identities")
            }


class InboundTest(_Base):
    def test_group_message_is_stored(self):
        self.assertTrue(self.store.start())
        self.store.record_inbound("napcat", _group_message("你好 世界"))
        self.assertTrue(self.store.flush())

        counts = self._counts()
        self.assertEqual(counts["events"], 1)
        self.assertEqual(counts["messages"], 1)
        self.assertEqual(counts["message_observations"], 1)
        self.assertEqual(counts["sessions"], 1)
        self.assertEqual(counts["identities"], 1)

        msg = self.store.recent(1)[0]
        self.assertEqual(msg["sid"], "qq:315471269")
        self.assertEqual(msg["uid"], "qq:2840771765")
        self.assertEqual(msg["modality"], "text")
        self.assertEqual(msg["text_norm"], "你好 世界")
        self.assertEqual(msg["primary_transport"], "napcat")

    def test_duplicate_event_is_idempotent(self):
        self.assertTrue(self.store.start())
        ev = _group_message()
        self.store.record_inbound("napcat", ev)
        self.store.record_inbound("napcat", ev)
        self.assertTrue(self.store.flush())
        counts = self._counts()
        self.assertEqual(counts["events"], 1)
        self.assertEqual(counts["messages"], 1)
        self.assertEqual(counts["message_observations"], 1)

    def test_image_modality_and_reply(self):
        segs = [
            {"type": "reply", "data": {"id": "9001"}},
            {"type": "image", "data": {"file": "abc.image", "url": "https://x/abc"}},
        ]
        self.assertTrue(self.store.start())
        self.store.record_inbound("napcat", _group_message(mid=43, segs=segs))
        self.assertTrue(self.store.flush())
        msg = self.store.recent(1)[0]
        self.assertEqual(msg["modality"], "image")
        self.assertEqual(msg["reply_to"], "9001")

    def test_private_message(self):
        self.assertTrue(self.store.start())
        ev = _group_message(uid=2840771765, mid=44)
        ev.update({"message_type": "private"})
        ev.pop("group_id")
        self.store.record_inbound("napcat", ev)
        self.assertTrue(self.store.flush())
        msg = self.store.recent(1)[0]
        self.assertEqual(msg["sid"], "qq:2840771765")

    def test_notice_goes_to_events_only(self):
        self.assertTrue(self.store.start())
        ev = {
            "time": 1700000001,
            "post_type": "notice",
            "notice_type": "group_recall",
            "group_id": 315471269,
            "user_id": 2840771765,
        }
        self.store.record_inbound("napcat", ev)
        self.assertTrue(self.store.flush())
        counts = self._counts()
        self.assertEqual(counts["events"], 1)
        self.assertEqual(counts["messages"], 0)
        self.assertEqual(counts["sessions"], 1)

    def test_meta_event_is_skipped(self):
        self.assertTrue(self.store.start())
        self.store.record_inbound("napcat", {"time": 1, "post_type": "meta_event",
                                             "meta_event_type": "heartbeat"})
        self.assertTrue(self.store.flush())
        self.assertEqual(self._counts()["events"], 0)

    def test_message_sent_is_stored_as_outbound_chat(self):
        self.assertTrue(self.store.start())
        ev = _group_message("回复内容", mid=46)
        ev["post_type"] = "message_sent"      # NapCat 回推的自己发出的消息
        self.store.record_inbound("napcat", ev)
        self.assertTrue(self.store.flush())
        self.assertEqual(self._counts()["messages"], 1)
        with closing(sqlite3.connect(os.path.join(self.dir, "data", "msgstore.db"))) as conn:
            self.assertEqual(conn.execute("SELECT direction, kind FROM events").fetchone(),
                             ("out", "chat"))
        self.assertEqual(self.store.recent(1)[0]["text_norm"], "回复内容")

    def test_official_openid_ids(self):
        self.assertTrue(self.store.start())
        ev = _group_message(uid=2840771765, mid=45)
        ev["group_id"] = "ABCDEF0123456789"
        ev["user_id"] = "0123456789ABCDEF"
        ev["sender"] = {"nickname": "official-user"}
        self.store.record_inbound("official", ev)
        self.assertTrue(self.store.flush())
        msg = self.store.recent(1)[0]
        self.assertEqual(msg["sid"], "openid:ABCDEF0123456789")
        self.assertEqual(msg["uid"], "openid:0123456789ABCDEF")


class OutboundTest(_Base):
    class _Ws:
        def __init__(self, result=True):
            self.sent = []
            self.result = result
            self.online = True

        def send(self, raw):
            self.sent.append(raw)
            return self.result

    def test_send_group_msg_is_mirrored(self):
        self.assertTrue(self.store.start())
        ws = self._Ws(True)
        proxy = self.store.wrap_ws(ws, "napcat")
        proxy.send(json.dumps({"action": "send_group_msg",
                               "params": {"group_id": 315471269,
                                          "message": [{"type": "text", "data": {"text": "hi"}}]},
                               "echo": "e1"}))
        self.assertTrue(self.store.flush())
        self.assertEqual(ws.sent, [json.dumps({"action": "send_group_msg",
                    "params": {"group_id": 315471269,
                               "message": [{"type": "text", "data": {"text": "hi"}}]},
                    "echo": "e1"})])
        with closing(sqlite3.connect(os.path.join(self.dir, "data", "msgstore.db"))) as conn:
            row = conn.execute("SELECT transport, target, status, echo FROM sends").fetchone()
        self.assertEqual(row, ("napcat", "315471269", "sent", "e1"))

    def test_failed_send_marks_failed(self):
        self.assertTrue(self.store.start())
        ws = self._Ws(False)
        proxy = self.store.wrap_ws(ws, "napcat")
        proxy.send(json.dumps({"action": "send_private_msg",
                               "params": {"user_id": 2840771765, "message": "hi"},
                               "echo": "e2"}))
        self.assertTrue(self.store.flush())
        with closing(sqlite3.connect(os.path.join(self.dir, "data", "msgstore.db"))) as conn:
            self.assertEqual(conn.execute("SELECT status FROM sends").fetchone()[0], "failed")

    def test_non_send_action_is_not_recorded(self):
        self.assertTrue(self.store.start())
        proxy = self.store.wrap_ws(self._Ws(True), "napcat")
        proxy.send(json.dumps({"action": "delete_msg", "params": {"message_id": 1}}))
        self.assertTrue(self.store.flush())
        self.assertEqual(self._counts()["sends"], 0)

    def test_proxy_forwards_attributes(self):
        proxy = self.store.wrap_ws(self._Ws(True), "napcat")
        self.assertTrue(proxy.online)


class LifecycleTest(_Base):
    def test_migrations_are_idempotent_and_persist(self):
        self.assertTrue(self.store.start())
        self.store.record_inbound("napcat", _group_message())
        self.assertTrue(self.store.flush())
        self.store.close()

        self.store = self._make()
        self.assertTrue(self.store.start())
        self.assertEqual(self.store.stats()["schema_version"], [1])
        self.assertEqual(self.store.stats()["messages"], 1)

    def test_disabled_by_config(self):
        with open(os.path.join(self.dir, "config.json"), "w", encoding="utf-8") as f:
            json.dump({"STORE": {"enabled": False}}, f)
        self.assertIsNone(MessageStore.from_instance(self.dir))
        self.assertFalse(os.path.exists(os.path.join(self.dir, "data", "msgstore.db")))

    def test_default_enabled_without_store_section(self):
        with open(os.path.join(self.dir, "config.json"), "w", encoding="utf-8") as f:
            json.dump({"BOT_NAME": "test"}, f)
        store = MessageStore.from_instance(self.dir)
        self.assertIsNotNone(store)
        self.assertTrue(store.enabled)
        store.close()

    def test_custom_path_is_relative_to_instance(self):
        store = MessageStore.from_config(self.dir, {"path": "data/custom.db"})
        self.assertEqual(store.db_path, os.path.join(self.dir, "data", "custom.db"))
        store.close()


if __name__ == "__main__":
    unittest.main()
