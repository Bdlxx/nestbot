"""伪人模式缺陷修复回归：双接入被回复、上下文记录、触发优先级、降频、状态重置与人设冲突。"""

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
class AiPseudoModeTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from utils.account import Account, use_account
        cls._tmp = tempfile.TemporaryDirectory(prefix="pseudo-mode-test-")
        os.makedirs(os.path.join(cls._tmp.name, "data"), exist_ok=True)
        with open(os.path.join(cls._tmp.name, "config.json"), "w", encoding="utf-8") as f:
            json.dump({"BOT_QQ": "9990003", "BOT_NAME": "测试AI"}, f)
        cls.acct = Account("9990003", cls._tmp.name, "测试AI")
        with use_account(cls.acct):
            spec = importlib.util.spec_from_file_location("pseudo_persona_mode_test", PLUGIN)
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
        self.pp._STATE.CONFIG["chat_mode"] = "pseudo"
        self.pp._STATE.CONFIG["record_group_unrelated"] = False
        self.pp._STATE.CONFIG["MASTER_QQ"] = []
        self.pp._STATE._acc.clear()
        self.pp._STATE._acc_ts.clear()
        self.pp._STATE._acc_refund.clear()
        self.pp._STATE._last_reply.clear()
        self.pp._STATE._weights.clear()
        self.pp._STATE._recent_triggers.clear()

    def tearDown(self):
        self._ctx.__exit__(None, None, None)

    @staticmethod
    def _ev(text="你好", uid="123456", at=None, reply_id=None, group="977972314",
            self_id="9990003"):
        msg = []
        if reply_id:
            msg.append({"type": "reply", "data": {"id": reply_id}})
        if at:
            msg.append({"type": "at", "data": {"qq": at}})
        if text:
            msg.append({"type": "text", "data": {"text": text}})
        return {"post_type": "message", "message_type": "group", "group_id": group,
                "user_id": uid, "self_id": self_id,
                "sender": {"user_id": uid, "nickname": "群友"}, "message": msg}

    def test_reply_is_from_bot_accepts_official_qq(self):
        seen = {}
        orig = self.pp._events_mod._reply_is_from_bot
        orig_cfg = self.pp._events_mod.get_config
        self.pp._events_mod.get_config = lambda k, d=None: (
            "9990003" if k == "BOT_QQ" else
            "4016403846" if k == "QQ_AUTOBIND_SELF_QQ" else d)
        try:
            ev = self._ev("在吗", reply_id="111")
            with mock.patch.object(self.pp._events_mod, "_reply_is_from_bot") as fake:
                fake.return_value = True
                self.assertTrue(self.pp._is_reply_to_me(ev))
                own = fake.call_args[0][1]
                self.assertIn("9990003", own)
                self.assertIn("4016403846", own)
            # 后台核验函数也按自家集合比较（同步执行 target 验证结果）
            with mock.patch.object(self.pp._events_mod, "http_get", return_value={
                    "status": "ok", "data": {"sender": {"user_id": "4016403846"}}}):
                self.pp._STATE._reply_owner_cache.clear()
                self.pp._STATE._reply_owner_pending.clear()
                with mock.patch.object(self.pp.threading, "Thread",
                                       side_effect=lambda target, **kw:
                                       type("T", (), {"start": lambda self: target()})()):
                    self.assertFalse(self.pp._reply_is_from_bot("222", {"9990003", "4016403846"}))
                    self.assertTrue(self.pp._STATE._reply_owner_cache["222"])
        finally:
            self.pp._events_mod.get_config = orig_cfg
            self.pp._events_mod._reply_is_from_bot = orig

    def test_reply_to_other_is_not_recorded(self):
        orig_pt, orig_hist, orig_bump = self.pp._pt_enabled, self.pp.add_to_history, self.pp._bump_acc
        orig_enq = self.pp._enqueue_session_item
        recorded = []
        self.pp._pt_enabled = lambda *a, **kw: True
        self.pp.add_to_history = lambda *a, **kw: recorded.append(a)
        self.pp._bump_acc = lambda e: False
        self.pp._enqueue_session_item = lambda *a: self.fail("不应触发 AI")
        try:
            # 有 reply 段但精确判定不是回复机器人（宽松 is_reply_to_me 仍返回 True）
            ev = self._ev("嗯嗯", reply_id="999")
            self.assertTrue(self.pp.is_reply_to_me(ev))
            with mock.patch.object(self.pp, "_is_reply_to_me", return_value=False):
                self.assertFalse(self.pp.handle(ev))
            self.assertEqual(recorded, [])
        finally:
            self.pp._pt_enabled, self.pp.add_to_history, self.pp._bump_acc = orig_pt, orig_hist, orig_bump
            self.pp._enqueue_session_item = orig_enq

    def test_followup_precedes_random_and_keeps_accumulator(self):
        orig_pt, orig_enq = self.pp._pt_enabled, self.pp._enqueue_session_item
        captured = []
        self.pp._pt_enabled = lambda *a, **kw: True
        self.pp._enqueue_session_item = lambda key, item: captured.append(item)
        self.pp._mark_replied(self._ev(), "123456")
        key = self.pp.get_session_key(self._ev())
        self.pp._STATE._acc[key] = 0.8
        self.pp._STATE._acc_ts[key] = time.time()
        try:
            handled = self.pp.handle(self._ev("接着说"))
        finally:
            self.pp._pt_enabled, self.pp._enqueue_session_item = orig_pt, orig_enq
        self.assertTrue(handled)
        self.assertEqual(captured[0][6], "followup")
        self.assertEqual(self.pp._STATE._acc[key], 0.8)  # 续接触发不消耗随机累积

    def test_reply_gap_is_per_user(self):
        ev_a = self._ev("A", uid="111")
        ev_b = self._ev("B", uid="222")
        now = time.time()
        self.pp._mark_replied(ev_a, "111")
        self.assertIsNotNone(self.pp._last_reply_of(ev_a, "111"))
        self.assertIsNone(self.pp._last_reply_of(ev_b, "222"))
        self.assertIsNotNone(self.pp._last_reply_of(ev_b))  # 会话级最近一次仍有
        self.assertLess(abs(self.pp._last_reply_of(ev_b) - now), 2)

    def test_multi_recent_replied_users(self):
        ev = self._ev()
        for uid in ("111", "222", "333", "444"):
            self.pp._mark_replied(ev, uid)
        key = self.pp.get_session_key(ev)
        self.assertEqual([u for u, _ in self.pp._STATE._last_reply[key]], ["444", "333", "222"])
        for uid in ("444", "333", "222"):
            self.assertTrue(self.pp._is_followup(self._ev(uid=uid)))
        self.assertFalse(self.pp._is_followup(self._ev(uid="111")))

    def test_clear_history_resets_pseudo_runtime(self):
        ev = self._ev()
        key = self.pp.get_session_key(ev)
        self.pp._STATE._acc[key] = 0.7
        self.pp._STATE._acc_ts[key] = time.time()
        self.pp._STATE._acc_refund[key] = 0.5
        self.pp._mark_replied(ev, "123456")
        self.pp._STATE._weights[key] = {"123456": [0.3, time.time()]}
        self.pp._STATE._recent_triggers[key] = {"123456": [time.time()]}
        self.pp.clear_history(event=ev)
        self.assertNotIn(key, self.pp._STATE._acc)
        self.assertNotIn(key, self.pp._STATE._acc_refund)
        self.assertNotIn(key, self.pp._STATE._last_reply)
        self.assertNotIn(key, self.pp._STATE._weights)
        self.assertNotIn(key, self.pp._STATE._recent_triggers)

    def test_acc_ttl_refund_and_prune(self):
        ev = self._ev()
        key = self.pp.get_session_key(ev)
        self.pp._STATE.CONFIG["random_reply_acc_max"] = 1.0
        self.pp._STATE.CONFIG["random_reply_acc_threshold"] = 1.0
        self.pp._STATE._acc[key] = 0.9
        self.pp._STATE._acc_ts[key] = time.time() - 4000
        self.assertFalse(self.pp._bump_acc(ev))   # 超时归零后累加一次，不到阈值
        self.assertLess(self.pp._STATE._acc[key], 1.0)
        self.pp._STATE._acc_refund[key] = 0.7
        self.pp._refund_acc(ev)
        self.assertEqual(self.pp._STATE._acc[key], 0.7)
        self.pp._STATE._acc_ts[key] = time.time() - 5000
        self.pp._prune_runtime_state(force=True)
        self.assertNotIn(key, self.pp._STATE._acc)
        self.assertNotIn(key, self.pp._STATE._acc_refund)

    def test_random_throttle_skip_refunds_accumulator(self):
        orig_pt, orig_note, orig_gap = self.pp._pt_enabled, self.pp._note_trigger, self.pp._reply_gap_required
        orig_hist = self.pp.add_to_history
        self.pp._pt_enabled = lambda *a, **kw: True
        self.pp._note_trigger = lambda e, u: (0.2, 9)
        self.pp._reply_gap_required = lambda w: 100.0
        self.pp.add_to_history = lambda *a, **kw: None
        self.pp._STATE.CONFIG["random_reply_acc_max"] = 1.0
        self.pp._STATE.CONFIG["random_reply_acc_threshold"] = 0.05
        key = self.pp.get_session_key(self._ev())
        self.pp._STATE._acc[key] = 0.02
        self.pp._STATE._acc_ts[key] = time.time()
        self.pp._mark_replied(self._ev(), "123456")
        try:
            self.assertFalse(self.pp.handle(self._ev("随便聊点")))
        finally:
            self.pp._pt_enabled, self.pp._note_trigger = orig_pt, orig_note
            self.pp._reply_gap_required, self.pp.add_to_history = orig_gap, orig_hist
        self.assertGreater(self.pp._STATE._acc.get(key, 0.0), 0.0)  # 退还了累积值，不必从 0 重攒

    def test_master_still_throttled_with_higher_floor(self):
        ev = self._ev(uid="2840771765")
        self.pp._STATE.CONFIG["free_n"] = 0
        self.pp._STATE.CONFIG["step"] = 0.3
        w = 1.0
        with mock.patch.object(self.pp._events_mod, "is_master", return_value=True):
            for _ in range(5):
                w, n = self.pp._note_trigger(ev, "2840771765")
            self.assertLess(w, 1.0)
            self.assertGreaterEqual(w, 0.5)
            self.assertEqual(self.pp._weight_for(ev, "2840771765")[0], w)

    def test_prompt_no_persona_conflict_and_no_duplicate_split_rule(self):
        pseudo = self.pp.build_system_prompt(user_id="123456", mode="pseudo")
        self.assertNotIn("温柔可爱", pseudo)
        self.assertNotIn("语气词（呀呢嘛啦）", pseudo)
        self.assertNotIn("网上看到的", pseudo)
        self.assertNotIn("[消息分段规则]", pseudo)  # 补充指令已含 |#|#| 规则
        self.assertIn("<send_specification>", pseudo)
        normal = self.pp.build_system_prompt(user_id="123456", mode="normal")
        self.assertNotIn("[消息分段规则]", normal)  # 普通模式补充指令也自带分段规则
        self.assertIn("|#|#|", normal)

    def test_stale_group_pseudo_mode_not_effective_and_disable_cleans(self):
        ev = self._ev()
        gid = str(ev["group_id"])
        self.pp._STATE.CONFIG["chat_mode"] = "normal"
        self.pp._STATE.CONFIG["group_chat_modes"] = {gid: "pseudo"}
        with mock.patch.object(self.pp._commands_mod, "_pt_enabled", return_value=False):
            self.assertEqual(self.pp._chat_mode_for(ev), "normal")
        with mock.patch.object(self.pp._commands_mod, "_pt_enabled", return_value=True):
            self.assertEqual(self.pp._chat_mode_for(ev), "pseudo")
        orig_pt, orig_send = self.pp._commands_mod._pt_set, self.pp._commands_mod.send_message
        self.pp._commands_mod._pt_set = lambda *a: None
        self.pp._commands_mod.send_message = lambda *a, **kw: None
        try:
            with mock.patch.object(self.pp._events_mod, "is_group_admin", return_value=True), \
                 mock.patch.object(self.pp._commands_mod, "_pt_enabled", return_value=True):
                self.pp._cmd_disable(ev, "关闭AI对话", "关闭AI对话")
        finally:
            self.pp._commands_mod._pt_set, self.pp._commands_mod.send_message = orig_pt, orig_send
        self.assertEqual(self.pp._STATE.CONFIG["group_chat_modes"].get(gid), "normal")


if __name__ == "__main__":
    unittest.main()
