"""P2 核心离线测试：canonical / 主源租约 / 双源去重 / 分发器。

不联网、不碰线上 data；用真实 SQLite（临时目录）验证"一条消息 + 两条 observation、
插件只跑一次"。

跑法：python3 -m unittest tests.test_p2_core -v
"""

import os
import sqlite3
from contextlib import closing
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from core.canonical import canonicalize, dedupe_key_for, is_at_me  # noqa: E402
from core.dedupe import Deduper, PrimaryLease  # noqa: E402
from core.dispatch import Dispatcher  # noqa: E402
from core.store import MessageStore  # noqa: E402

MIGRATIONS = os.path.join(ROOT, "db", "migrations")
NOW = 1_800_000_000


def _event(text="你好", *, mid=42, gid=315471269, uid=2840771765, ts=NOW, segs=None,
           post_type="message"):
    return {
        "time": ts,
        "self_id": 740979632,
        "post_type": post_type,
        "message_type": "group",
        "group_id": gid,
        "user_id": uid,
        "message_id": mid,
        "message": segs if segs is not None else [{"type": "text", "data": {"text": text}}],
        "raw_message": text,
        "sender": {"user_id": uid, "nickname": "tester", "card": "测试甲"},
    }


class Clock:
    def __init__(self, t=NOW):
        self.t = float(t)

    def __call__(self):
        return self.t


class CanonicalTest(unittest.TestCase):
    def test_group_text(self):
        ce = canonicalize("napcat", _event("hello world"))
        self.assertEqual(ce["sid"], "qq:315471269")
        self.assertEqual(ce["uid"], "qq:2840771765")
        self.assertEqual(ce["kind"], "chat")
        self.assertEqual(ce["modality"], "text")
        self.assertEqual(ce["text_norm"], "hello world")
        self.assertTrue(ce["dedupe_key"])
        self.assertEqual(ce["direction"], "in")

    def test_dedupe_key_is_content_based_and_per_user(self):
        # key 不再掺时间片；"是不是同一条"由 Deduper 按到达时间 + 窗口判
        a = canonicalize("napcat", _event("same", mid=1, ts=NOW))
        b = canonicalize("official", _event("same", mid=2, ts=NOW + 1))
        c = canonicalize("napcat", _event("same", mid=3, uid=999, ts=NOW))
        d = canonicalize("napcat", _event("same", mid=4, ts=NOW + 3))
        self.assertEqual(a["dedupe_key"], b["dedupe_key"])
        self.assertEqual(a["dedupe_key"], d["dedupe_key"])
        self.assertNotEqual(a["dedupe_key"], c["dedupe_key"])
        self.assertEqual(a["dedupe_window"], 3.0)

    def test_media_dedupe_uses_modality_window(self):
        segs = [{"type": "image", "data": {"file": "abc.image"}}]
        a = canonicalize("napcat", _event(mid=1, ts=NOW, segs=segs))
        b = canonicalize("official", _event(mid=2, ts=NOW + 1, segs=segs))
        self.assertEqual(a["modality"], "image")
        self.assertEqual(a["dedupe_key"], b["dedupe_key"])

    def test_is_at_me(self):
        segs = [{"type": "at", "data": {"qq": "740979632"}},
                {"type": "text", "data": {"text": " hi"}}]
        self.assertTrue(is_at_me(segs, {"740979632"}))
        self.assertFalse(is_at_me(segs, {"2551736206"}))
        ce = canonicalize("napcat", _event(segs=segs, text=""), self_ids={"740979632"})
        self.assertTrue(ce["is_at_me"])

    def test_message_sent_is_outbound(self):
        ce = canonicalize("napcat", _event(post_type="message_sent"))
        self.assertEqual(ce["direction"], "out")
        self.assertEqual(ce["kind"], "chat")

    def test_dedupe_key_none_for_non_chat(self):
        ce = canonicalize("napcat", {"time": NOW, "post_type": "notice",
                                     "notice_type": "group_recall", "group_id": 1,
                                     "user_id": 2})
        self.assertIsNone(ce["dedupe_key"])
        self.assertNotEqual(ce["kind"], "chat")


class LeaseTest(unittest.TestCase):
    def test_default_official_primary(self):
        lease = PrimaryLease(order=("official", "napcat"))
        self.assertEqual(lease.primary_for("qq:1"), "official")

    def test_official_offline_falls_back_to_napcat(self):
        lease = PrimaryLease(order=("official", "napcat"))
        lease.set_health("official", online=False)
        self.assertEqual(lease.primary_for("qq:1"), "napcat")
        lease.set_health("official", online=True)
        # 租约未过期：仍是 napcat
        self.assertEqual(lease.primary_for("qq:1"), "napcat")

    def test_official_unauthorized_falls_back(self):
        lease = PrimaryLease(order=("official", "napcat"))
        lease.set_health("official", online=True, authorized=False)
        self.assertEqual(lease.primary_for("qq:1"), "napcat")

    def test_lease_expires(self):
        clock = Clock()
        lease = PrimaryLease(order=("official", "napcat"), ttl=120, now=clock)
        lease.set_health("official", online=False)
        self.assertEqual(lease.primary_for("qq:1"), "napcat")
        lease.set_health("official", online=True)
        clock.t += 121
        self.assertEqual(lease.primary_for("qq:1"), "official")


class DeduperTest(unittest.TestCase):
    def test_shadow_then_primary_same_cid(self):
        d = Deduper(now=Clock())
        cid1, disp1 = d.resolve("k", role="shadow")
        cid2, disp2 = d.resolve("k", role="primary")
        self.assertEqual(cid1, cid2)
        self.assertFalse(disp1)
        self.assertTrue(disp2)

    def test_primary_twice_is_deduped(self):
        d = Deduper(now=Clock())
        _, first = d.resolve("k", role="primary")
        _, second = d.resolve("k", role="primary")
        self.assertTrue(first)
        self.assertFalse(second)
        self.assertEqual(d.stats()["duplicates"], 1)

    def test_window_is_sliding_not_bucketed(self):
        # 回归：两端分别在 :29 / :30 到达（跨 3 秒时间片边界）仍应合并，
        # 且只有主源分发一次。旧实现 key 里带 floor(ts/3)，会拆成两条。
        clock = Clock()
        clock.t = 1000
        d = Deduper(now=clock)
        cid1, disp1 = d.resolve("same", role="shadow", window=3)
        clock.t = 1001
        cid2, disp2 = d.resolve("same", role="primary", window=3)
        self.assertEqual(cid1, cid2)
        self.assertFalse(disp1)
        self.assertTrue(disp2)
        clock.t = 1001  # 迟到的重复主源副本
        _, disp3 = d.resolve("same", role="primary", window=3)
        self.assertFalse(disp3)

    def test_window_expires_and_allows_new_cid(self):
        clock = Clock()
        clock.t = 1000
        d = Deduper(now=clock)
        cid1, _ = d.resolve("same", role="primary", window=3)
        clock.t = 1004
        cid2, disp2 = d.resolve("same", role="primary", window=3)
        self.assertNotEqual(cid1, cid2)
        self.assertTrue(disp2)

    def test_keyless_always_new(self):
        d = Deduper(now=Clock())
        c1, a = d.resolve(None, role="primary")
        c2, b = d.resolve(None, role="primary")
        self.assertNotEqual(c1, c2)
        self.assertTrue(a and b)


class DispatcherTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = self.tmp.name
        os.makedirs(os.path.join(self.dir, "data"))
        self.store = MessageStore(self.dir,
                                  db_path=os.path.join(self.dir, "data", "m.db"),
                                  migrations_dir=MIGRATIONS, log=lambda _m: None)
        self.assertTrue(self.store.start())
        self.clock = Clock()
        self.calls = []

        def handler(event):
            self.calls.append(event)
            return True

        self.dispatcher = Dispatcher([handler], order=("official", "napcat"),
                                     store=self.store, self_ids={"740979632"},
                                     now=self.clock, log=lambda _m: None)

    def tearDown(self):
        self.store.close()
        self.tmp.cleanup()

    def _obs(self):
        with closing(sqlite3.connect(os.path.join(self.dir, "data", "m.db"))) as c:
            return c.execute("SELECT transport, role FROM message_observations "
                             "ORDER BY observed_at, transport").fetchall()

    def _count(self, table):
        with closing(sqlite3.connect(os.path.join(self.dir, "data", "m.db"))) as c:
            return c.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]

    def test_dual_source_replies_once(self):
        official = _event(mid=101, ts=NOW)
        napcat = _event(mid=202, ts=NOW)
        r1 = self.dispatcher.submit("official", official)
        r2 = self.dispatcher.submit("napcat", napcat)
        self.store.flush()

        self.assertTrue(r1["dispatched"])
        self.assertFalse(r2["dispatched"])
        self.assertEqual(r1["cid"], r2["cid"])
        self.assertEqual(len(self.calls), 1)          # 插件只跑一次
        self.assertEqual(self._count("messages"), 1)
        self.assertEqual(self._count("events"), 2)
        self.assertEqual(self._obs(), [("napcat", "shadow"), ("official", "primary")])
        self.assertEqual(self.dispatcher.stats()["shadow"], 1)

    def test_dual_source_binds_identity_locally(self):
        seen = []
        d = Dispatcher([lambda e: True], order=("official", "napcat"),
                       store=self.store, self_ids={"740979632"},
                       now=self.clock, log=lambda _m: None,
                       on_identity=lambda o, q, sid: seen.append((o, q, sid)))
        d.submit("official", _event(mid=901, ts=NOW, uid="OPENID_ABC"))
        d.submit("napcat", _event(mid=902, ts=NOW, uid=2840771765))
        self.assertEqual(seen, [("openid:OPENID_ABC", "qq:2840771765", "qq:315471269")])

    def test_unauthorized_official_group_uses_napcat(self):
        off = _event(mid=701, ts=NOW)
        off["_qq_official"] = {"event": "GROUP_AT_MESSAGE_CREATE", "full_message": False}
        r1 = self.dispatcher.submit("official", off)
        r2 = self.dispatcher.submit("napcat", _event(mid=702, ts=NOW))
        self.assertFalse(r1["dispatched"])
        self.assertTrue(r2["dispatched"])
        self.assertEqual(r1["role"], "shadow")

    def test_official_offline_napcat_becomes_primary(self):
        self.dispatcher.set_health("official", online=False)
        r1 = self.dispatcher.submit("official", _event(mid=301, ts=NOW))
        r2 = self.dispatcher.submit("napcat", _event(mid=302, ts=NOW))
        self.store.flush()
        self.assertFalse(r1["dispatched"])
        self.assertTrue(r2["dispatched"])
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self._count("messages"), 1)

    def test_different_messages_are_not_merged(self):
        self.dispatcher.submit("official", _event("a", mid=401, ts=NOW))
        self.dispatcher.submit("official", _event("b", mid=402, ts=NOW))
        self.store.flush()
        self.assertEqual(len(self.calls), 2)
        self.assertEqual(self._count("messages"), 2)

    def test_late_duplicate_from_new_primary_is_suppressed(self):
        # 官方主源处理过一次；切到 NapCat 后同一条消息的迟到副本不再触发
        self.dispatcher.submit("official", _event("late", mid=501, ts=NOW))
        self.dispatcher.set_health("official", online=False)
        self.dispatcher.lease.force("qq:315471269", "napcat")
        r = self.dispatcher.submit("napcat", _event("late", mid=502, ts=NOW))
        self.assertFalse(r["dispatched"])
        self.assertTrue(r.get("deduped"))
        self.assertEqual(len(self.calls), 1)


if __name__ == "__main__":
    unittest.main()
