# -*- coding: utf-8 -*-
"""「触发锚点邻域框选」回归：默认全量记录、邻域框选/块状渲染、回复目标声明、预算与参与者名单。"""
import importlib.util
import json
import os
import sys
import tempfile
import time
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

PLUGIN = os.environ.get("PSEUDO_PLUGIN") or os.path.join(ROOT, ".plugin-src", "pseudo_persona.py")


@unittest.skipUnless(os.path.isfile(PLUGIN), "需要 .plugin-src 插件副本")
class AiAnchorContextTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from utils.account import Account, use_account
        cls._tmp = tempfile.TemporaryDirectory(prefix="pseudo-anchor-test-")
        os.makedirs(os.path.join(cls._tmp.name, "data"), exist_ok=True)
        with open(os.path.join(cls._tmp.name, "config.json"), "w", encoding="utf-8") as f:
            json.dump({"BOT_QQ": "9990007", "BOT_NAME": "测试AI"}, f)
        cls.acct = Account("9990007", cls._tmp.name, "测试AI")
        with use_account(cls.acct):
            spec = importlib.util.spec_from_file_location("pseudo_persona_anchor_test", PLUGIN)
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
        cls.pp = mod

    @classmethod
    def tearDownClass(cls):
        try:
            cls.pp._on_unload()
        except Exception:
            pass
        cls._tmp.cleanup()

    def setUp(self):
        from utils.account import use_account
        self._ctx = use_account(self.acct)
        self._ctx.__enter__()
        self.pp._STATE.message_history.clear()
        self.pp._STATE._nickname_cache = None
        self.pp._STATE._nickname_mtime = 0
        # 每个测试都从推荐默认值出发，避免跨用例污染
        C = self.pp._STATE.CONFIG
        C["anchor_before"] = 16
        C["anchor_span_sec"] = 180
        C["anchor_expand_on_bot_reply"] = True
        C["anchor_after"] = 0
        C["topic_gap_sec"] = 300
        C["context_char_budget"] = 12000
        C["record_group_unrelated"] = True

    def tearDown(self):
        self._ctx.__exit__(None, None, None)

    @staticmethod
    def _ev(text="你好", uid="123456", gid="977972314", mid=None, at=None, reply_id=None, t=None):
        msg = []
        if reply_id:
            msg.append({"type": "reply", "data": {"id": reply_id}})
        if at:
            msg.append({"type": "at", "data": {"qq": at}})
        if text:
            msg.append({"type": "text", "data": {"text": text}})
        ev = {"post_type": "message", "message_type": "group", "group_id": gid,
              "user_id": uid, "self_id": "9990007",
              "sender": {"user_id": uid, "nickname": "群友"}, "message": msg}
        if mid is not None:
            ev["message_id"] = mid
        if t is not None:
            ev["time"] = t
        return ev

    @staticmethod
    def _rec(role="user", content="", uid="123456", mid="", ts=None, sender="群友", reply_to="", triggered=False):
        rec = {"role": role, "content": content, "user_id": uid, "sender_name": sender,
               "triggered": triggered, "has_image": False}
        if mid:
            rec["msg_id"] = mid
        if ts is not None:
            rec["timestamp"] = int(ts)
        if reply_to:
            rec["reply_to"] = reply_to
        return rec

    def _set_history(self, ev, records):
        self.pp._STATE.message_history[self.pp.get_session_key(ev)] = list(records)

    # 1. 两种模式默认全量记录附近消息，且不改变触发/入队次数
    def test_records_unrelated_by_default(self):
        self.assertTrue(self.pp._STATE.CONFIG["record_group_unrelated"] is True)
        enqueued = []
        noted = []
        orig_pt = self.pp._pt_enabled
        orig_enq = self.pp._enqueue_session_item
        orig_note = self.pp._note_trigger
        orig_bump = self.pp._bump_acc
        self.pp._pt_enabled = lambda *a, **kw: True
        self.pp._enqueue_session_item = lambda key, item: enqueued.append(item)
        self.pp._note_trigger = lambda e, u: noted.append(u)
        self.pp._bump_acc = lambda e: False
        try:
            for mode in ("normal", "pseudo"):
                self.pp._STATE.CONFIG["chat_mode"] = mode
                self.pp._STATE.message_history.clear()
                ev = self._ev("大家好啊")
                self.assertFalse(self.pp.handle(ev))
                key = self.pp.get_session_key(ev)
                recs = self.pp._STATE.message_history.get(key, [])
                self.assertEqual(len(recs), 1, mode)
                self.assertFalse(recs[0]["triggered"], mode)
                self.assertEqual(recs[0]["role"], "user")
        finally:
            self.pp._pt_enabled = orig_pt
            self.pp._enqueue_session_item = orig_enq
            self.pp._note_trigger = orig_note
            self.pp._bump_acc = orig_bump
        self.assertEqual(enqueued, [])
        self.assertEqual(noted, [])

    # 2. 时间跨度边界：不把半小时前消息框进来
    def test_anchor_before_respects_span(self):
        now = int(time.time())
        ev = self._ev(mid="anchor")
        self.pp._STATE.CONFIG["anchor_before"] = 16
        self.pp._STATE.CONFIG["anchor_span_sec"] = 60
        self._set_history(ev, [
            self._rec(content="半小时前的旧话题", uid="111", mid="old", ts=now - 1800),
            self._rec(content="刚刚1", uid="222", mid="r1", ts=now - 5),
            self._rec(content="刚刚2", uid="333", mid="r2", ts=now - 2),
            self._rec(content="刚刚3", uid="444", mid="r3", ts=now),
        ])
        ctx = self.pp.get_context_for_ai(ev)
        block = [m for m in ctx if (m.get("content") or "").startswith(("群友", "u"))]
        texts = [m["content"] for m in ctx]
        self.assertFalse(any("半小时前的旧话题" in t and not t.startswith("[更早的消息记录") for t in texts))
        # 旧话题只进摘要
        self.assertTrue(any(t.startswith("[更早的消息记录") and "半小时前的旧话题" in t for t in texts))

    # 3. 话题间隔硬断点：插「—— 话题切换 ——」并停止
    def test_anchor_stops_at_topic_gap(self):
        now = int(time.time())
        ev = self._ev(mid="anchor")
        self.pp._STATE.CONFIG["anchor_before"] = 16
        self.pp._STATE.CONFIG["anchor_span_sec"] = 900
        self.pp._STATE.CONFIG["topic_gap_sec"] = 300
        self._set_history(ev, [
            self._rec(content="旧话题", uid="111", mid="a", ts=now - 400),
            self._rec(content="新话题1", uid="222", mid="b", ts=now - 5),
            self._rec(content="新话题2", uid="333", mid="c", ts=now - 2),
        ])
        ctx = self.pp.get_context_for_ai(ev)
        contents = [m["content"] for m in ctx]
        self.assertIn("—— 话题切换 ——", contents)
        # 旧话题不进邻域框（只在摘要里）
        self.assertTrue(any("旧话题" in c and c.startswith("[更早的消息记录") for c in contents))
        self.assertTrue(any("新话题2" in c for c in contents))

    # 4. 渲染含时间/昵称/QQ/回复引用
    def test_anchor_renders_time_nick_reply(self):
        now = int(time.time())
        ev = self._ev(mid="anchor")
        self.pp._STATE.CONFIG["anchor_before"] = 16
        self._set_history(ev, [
            self._rec(content="你好", uid="123456", mid="m1", ts=now - 300, sender="群友A"),
            self._rec(content="你好啊", uid="234567", mid="m2", ts=now - 120, sender="李四", reply_to="m1"),
        ])
        with mock.patch.object(self.pp._memory_mod, "load_nicknames", return_value={"123456": "阿张"}):
            ctx = self.pp.get_context_for_ai(ev)
        contents = [m["content"] for m in ctx]
        first = next(c for c in contents if "你好啊" in c)
        self.assertTrue(first.startswith("李四(234567): "), first)
        self.assertIn("[回复 阿张「你好」]", first)
        self.assertIn("分钟前", first)
        # 阿张(更早、超时间跨度)进入摘要，带自定义昵称
        self.assertTrue(any("阿张(123456): 你好" in c for c in contents))

    # 5. assistant 不加机器人名前缀
    def test_assistant_no_prefix(self):
        now = int(time.time())
        ev = self._ev(mid="anchor")
        self.pp._STATE.CONFIG["anchor_before"] = 16
        self._set_history(ev, [
            self._rec(content="在吗", uid="123456", mid="u1", ts=now - 60),
            self._rec(role="assistant", content="在的", uid="123456", mid="a1", ts=now - 30),
        ])
        ctx = self.pp.get_context_for_ai(ev)
        self.assertTrue(any(m.get("role") == "assistant" and m["content"] == "在的" for m in ctx))

    # 6. C 段只纳入已到达的后续消息，不等待不伪造
    def test_anchor_after_only_existing(self):
        now = int(time.time())
        # 触发条已在历史里（message_id 对齐场景）
        ev = self._ev(mid="t")
        self.pp._STATE.CONFIG["anchor_after"] = 1
        self._set_history(ev, [
            self._rec(content="更早", uid="111", mid="old", ts=now - 300),
            self._rec(content="触发条", uid="123456", mid="t", ts=now - 10),
            self._rec(content="排队期间到达", uid="222", mid="after1", ts=now - 5),
        ])
        ctx = self.pp.get_context_for_ai(ev)
        contents = [m["content"] for m in ctx]
        self.assertTrue(any(c.startswith("（随后到达的背景") and "排队期间到达" in c for c in contents))
        # 关闭后不再纳入
        self.pp._STATE.CONFIG["anchor_after"] = 0
        ctx2 = self.pp.get_context_for_ai(ev)
        self.assertFalse(any("排队期间到达" in m["content"] for m in ctx2))

    # 7. 预算：先裁摘要、再裁远端邻域，最近 2 条必留
    def test_budget_keeps_nearest(self):
        ev = self._ev(mid="anchor")
        self.pp._STATE.CONFIG["anchor_before"] = 40
        self.pp._STATE.CONFIG["context_char_budget"] = 600
        self._set_history(ev, [
            self._rec(content="老" + "啊" * 200, uid="111", mid="x0"),
            self._rec(content="中" + "啊" * 200, uid="222", mid="x1"),
            self._rec(content="近1", uid="333", mid="x2"),
            self._rec(content="近2", uid="444", mid="x3"),
        ])
        ctx = self.pp.get_context_for_ai(ev)
        total = sum(len(m["content"]) for m in ctx)
        self.assertLessEqual(total, 600 + 80)
        self.assertTrue(any("近1" in m["content"] for m in ctx))
        self.assertTrue(any("近2" in m["content"] for m in ctx))

    # 8. 旧历史缺 reply_to / timestamp 兜底不报错
    def test_old_history_without_reply_to(self):
        ev = self._ev(mid="anchor")
        self._set_history(ev, [
            {"role": "user", "content": "老记录", "user_id": "123456"},
            {"role": "assistant", "content": "老回复"},
        ])
        ctx = self.pp.get_context_for_ai(ev)
        self.assertIsInstance(ctx, list)
        self.assertTrue(any("老记录" in m["content"] for m in ctx))

    # 9. 邻域消息只进上下文，不产生额外触发/入队
    def test_single_reply_target(self):
        enqueued = []
        noted = []
        bumped = []
        orig_pt = self.pp._pt_enabled
        orig_enq = self.pp._enqueue_session_item
        orig_note = self.pp._note_trigger
        orig_bump = self.pp._bump_acc
        self.pp._pt_enabled = lambda *a, **kw: True
        self.pp._enqueue_session_item = lambda key, item: enqueued.append(item)

        def _note(ev, u):
            noted.append(u)
            return (1.0, 0)

        self.pp._note_trigger = _note
        self.pp._bump_acc = lambda e: (bumped.append(1) or False)
        try:
            self.pp._STATE.CONFIG["chat_mode"] = "pseudo"
            # 三条非触发消息：只记录，不触发
            for txt in ("聊A", "聊B", "聊C"):
                self.pp.handle(self._ev(txt, uid="2840771765"))
            self.assertEqual(enqueued, [])
            # 一条 @ 触发：只入队这一条
            self.pp.handle(self._ev("在吗", uid="2840771765", at="9990007", mid="trig"))
            self.assertEqual(len(enqueued), 1)
        finally:
            self.pp._pt_enabled = orig_pt
            self.pp._enqueue_session_item = orig_enq
            self.pp._note_trigger = orig_note
            self.pp._bump_acc = orig_bump

    # 10. 机器人参与时按 1.6 倍加宽
    def test_expand_when_bot_participated(self):
        now = int(time.time())
        ev = self._ev(mid="anchor")
        self.pp._STATE.CONFIG["anchor_before"] = 4
        self.pp._STATE.CONFIG["anchor_span_sec"] = 900
        self.pp._STATE.CONFIG["anchor_expand_on_bot_reply"] = True
        self._set_history(ev, [
            self._rec(content="a", uid="1", mid="m1", ts=now - 50),
            self._rec(content="b", uid="2", mid="m2", ts=now - 40),
            self._rec(content="c", uid="3", mid="m3", ts=now - 30),
            self._rec(role="assistant", content="我在", uid="3", mid="m4", ts=now - 20),
            self._rec(content="d", uid="4", mid="m5", ts=now - 10),
            self._rec(content="e", uid="5", mid="m6", ts=now),
        ])
        ctx = self.pp.get_context_for_ai(ev)
        block = [m["content"] for m in ctx if not m["content"].startswith(("[更早", "——", "←"))]
        self.assertEqual(len(block), 6)  # 4 → round(4*1.6)=6
        self.assertTrue(any(c.startswith("群友(1): ") or "a" in c for c in block))

    # 11. 纯群友闲聊 / 关闭加宽：严格按基础值
    def test_no_expand_when_pure_chat(self):
        now = int(time.time())
        ev = self._ev(mid="anchor")
        self.pp._STATE.CONFIG["anchor_before"] = 4
        self.pp._STATE.CONFIG["anchor_span_sec"] = 900
        self.pp._STATE.CONFIG["anchor_expand_on_bot_reply"] = True
        self._set_history(ev, [
            self._rec(content=f"m{i}", uid=str(i), mid=f"m{i}", ts=now - (50 - i))
            for i in range(1, 7)
        ])
        ctx = self.pp.get_context_for_ai(ev)
        block = [m["content"] for m in ctx if not m["content"].startswith(("[更早", "——", "←"))]
        self.assertEqual(len(block), 4)  # 无 assistant，不扩展

    # 12. 回复目标声明进 system prompt
    def test_reply_target_declaration(self):
        out = self.pp.build_system_prompt(user_id="123456", context=[], trigger="at", mode="normal")
        self.assertIn("[输入结构与回复目标]", out)
        self.assertIn("最后一条消息才是本次你要回应的唯一目标", out)

    # 13. 带相对时间渲染后仍匹配参与者名单正则
    def test_participants_regex_still_matches(self):
        now = int(time.time())
        ev = self._ev(mid="anchor")
        self.pp._STATE.CONFIG["anchor_before"] = 16
        self._set_history(ev, [
            self._rec(content="第一条", uid="123456", mid="m1", ts=now - 60, sender="阿张"),
            self._rec(content="第二条", uid="234567", mid="m2", ts=now - 30, sender="李四"),
        ])
        with mock.patch.object(self.pp._memory_mod, "load_nicknames", return_value={}):
            ctx = self.pp.get_context_for_ai(ev)
        re_pat = self.pp._prompts._PARTICIPANT_RE
        got = {}
        for m in ctx:
            mm = re_pat.match((m.get("content") or "").strip())
            if mm:
                got[mm.group(2)] = mm.group(1).strip()
        self.assertEqual(got, {"123456": "阿张", "234567": "李四"})


if __name__ == "__main__":
    unittest.main()
