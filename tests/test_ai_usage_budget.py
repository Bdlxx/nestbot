"""A-3 上下文/记忆字符预算与 A-5 用量计量/日预算/按触发路由回归。"""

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
class AiUsageBudgetTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from utils.account import Account, use_account
        cls._tmp = tempfile.TemporaryDirectory(prefix="pseudo-usage-test-")
        os.makedirs(os.path.join(cls._tmp.name, "data"), exist_ok=True)
        with open(os.path.join(cls._tmp.name, "config.json"), "w", encoding="utf-8") as f:
            json.dump({"BOT_QQ": "9990005", "BOT_NAME": "测试AI"}, f)
        cls.acct = Account("9990005", cls._tmp.name, "测试AI")
        with use_account(cls.acct):
            spec = importlib.util.spec_from_file_location("pseudo_persona_usage_test", PLUGIN)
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
        self.pp._STATE.CONFIG["ai_usage_log"] = True
        self.pp._STATE.CONFIG["ai_daily_budget"] = 0
        self.pp._STATE.CONFIG["ai_cheap_model"] = ""
        self.pp._STATE.CONFIG["context_char_budget"] = 12000
        self.pp._STATE.CONFIG["memory_char_budget"] = 1500
        self.pp._STATE._usage_today[:] = [-1, 0]
        if os.path.isfile(self.pp._USAGE_FILE):
            os.unlink(self.pp._USAGE_FILE)
        self.pp._STATE.message_history.clear()

    def tearDown(self):
        self._ctx.__exit__(None, None, None)

    @staticmethod
    def _ev(text="你好", uid="123456"):
        return {"post_type": "message", "message_type": "group", "group_id": "977972314",
                "user_id": uid, "self_id": "9990005",
                "sender": {"user_id": uid, "nickname": "群友"},
                "message": [{"type": "text", "data": {"text": text}}]}

    def test_usage_log_rotation_and_today_count(self):
        now = int(time.time())
        old = {"ts": now - 9 * 86400, "model": "m1", "trigger": "at", "status": "ok"}
        with open(self.pp._USAGE_FILE, "w", encoding="utf-8") as f:
            f.write(json.dumps(old) + "\n")
        self.pp._record_usage("m1", "at", 120, 30, "ok", 420)
        self.pp._record_usage("m2", "random", 80, 20, "429", 150, "rate limit")
        self.assertEqual(self.pp._usage_read_today(), 2)
        with open(self.pp._USAGE_FILE, encoding="utf-8") as f:
            lines = [json.loads(x) for x in f]
        self.assertEqual(len(lines), 2)          # 9 天前记录已清理
        self.assertEqual(lines[0]["prompt_chars"], 120)
        self.assertEqual(lines[0]["latency_ms"], 420)
        self.assertEqual(lines[1]["status"], "429")
        self.assertEqual(lines[1]["error"], "rate limit")

    def test_daily_budget_gate(self):
        self.pp._STATE.CONFIG["ai_daily_budget"] = 2
        self.assertFalse(self.pp._usage_budget_exceeded())
        self.pp._record_usage("m1", "at")
        self.pp._record_usage("m1", "at")
        self.assertTrue(self.pp._usage_budget_exceeded())
        self.pp._STATE.CONFIG["ai_daily_budget"] = 0
        self.assertFalse(self.pp._usage_budget_exceeded())

    def test_budget_blocks_non_master_but_allows_master(self):
        self.pp._STATE.CONFIG["ai_daily_budget"] = 1
        self.pp._record_usage("m1", "at")
        orig_pt, orig_enq, orig_master = self.pp._pt_enabled, self.pp._enqueue_session_item, self.pp.is_master
        captured = []
        self.pp._pt_enabled = lambda *a, **kw: True
        self.pp._enqueue_session_item = lambda key, item: captured.append(item)
        try:
            ev = self._ev("测试AI 今天天气怎么样")
            with mock.patch.object(self.pp, "is_master", return_value=False):
                self.assertFalse(self.pp.handle(ev))
            self.assertEqual(captured, [])
            with mock.patch.object(self.pp, "is_master", return_value=True):
                self.assertTrue(self.pp.handle(self._ev("测试AI 今天天气怎么样", uid="2840771765")))
            self.assertEqual(len(captured), 1)
        finally:
            self.pp._pt_enabled, self.pp._enqueue_session_item, self.pp.is_master = orig_pt, orig_enq, orig_master

    def test_cheap_model_routing_only_for_passive_triggers(self):
        m_cheap = {"id": "m1", "name": "便宜模型", "key": "k", "model": "cheap",
                   "url": "https://x.test", "protocol": "openai"}
        m_main = {"id": "m2", "name": "主模型", "key": "k", "model": "main",
                  "url": "https://x.test", "protocol": "openai"}
        self.pp._STATE.CONFIG["ai_cheap_model"] = "m1"
        seen = []

        class Resp:
            status_code = 200
            def json(self):
                return {"choices": [{"message": {"content": "ok"}}]}

        def fake_post(mc, key, msgs, attempt, proto, extra=None, **kw):
            seen.append(mc["id"])
            return Resp()

        with mock.patch.object(self.pp._models_mod, "_targets", return_value=[("主模型", m_main), ("便宜模型", m_cheap)]), \
             mock.patch.object(self.pp._models_mod, "_post_model", side_effect=fake_post):
            self.pp.call_ai("hi", [], [], trigger="random")
            self.pp.call_ai("hi", [], [], trigger="at")
        self.assertEqual(seen, ["m1", "m2"])

    def test_memory_extraction_not_counted_in_usage(self):
        class Resp:
            status_code = 200
            text = ""

            def json(self):
                return {"choices": [{"message": {"content": "ok"}}]}

        tok = self.pp._CURRENT_TRIGGER.set("memory")
        try:
            with mock.patch.object(self.pp._models_mod.requests, "post", return_value=Resp()):
                self.pp._models_mod._post_model(
                    {"id": "m1", "model": "x", "url": "https://x"}, "k",
                    [{"role": "user", "content": "hi"}], "m1", "openai")
        finally:
            self.pp._CURRENT_TRIGGER.reset(tok)
        self.assertFalse(os.path.isfile(self.pp._USAGE_FILE))

    def test_non_memory_call_writes_usage(self):
        """对照：普通对话触发调用真实 _post_model 时会写一条 ai_usage.jsonl。"""
        class Resp:
            status_code = 200
            text = ""

            def json(self):
                return {"choices": [{"message": {"content": "你好"}}]}

        tok = self.pp._CURRENT_TRIGGER.set("at")
        try:
            with mock.patch.object(self.pp._models_mod.requests, "post", return_value=Resp()):
                self.pp._models_mod._post_model(
                    {"id": "m1", "model": "x", "url": "https://x"}, "k",
                    [{"role": "user", "content": "hi"}], "m1", "openai")
        finally:
            self.pp._CURRENT_TRIGGER.reset(tok)
        self.assertTrue(os.path.isfile(self.pp._USAGE_FILE))
        with open(self.pp._USAGE_FILE, encoding="utf-8") as f:
            lines = [json.loads(x) for x in f if x.strip()]
        self.assertEqual(len(lines), 1)
        self.assertEqual(lines[0]["model"], "m1")
        self.assertEqual(lines[0]["trigger"], "at")

    def test_context_char_budget_trims_oldest(self):
        ev = self._ev()
        key = self.pp.get_session_key(ev)
        self.pp._STATE.CONFIG["context_char_budget"] = 400
        self.pp._STATE.message_history[key] = [
            {"role": "user", "content": f"老消息{i}" + "啊" * 100, "user_id": "123456"}
            for i in range(8)
        ] + [{"role": "assistant", "content": "最近回复" * 5}]
        ctx = self.pp.get_context_for_ai(ev)
        total = sum(len(str(m.get("content") or "")) for m in ctx)
        # 邻域框预算：裁到只剩最近 2 条原文 + 边界提示（边界提示不计入大块截断）
        self.assertLessEqual(total, 400 + 60)
        # 最近一条 assistant 消息仍被保留（边界提示「← 接下来这条…」在其之后）
        self.assertTrue(any((m.get("content") or "") == "最近回复" * 5 for m in ctx))
        self.assertTrue(ctx[-1]["content"].startswith("← 接下来这条"))
        self.assertLess(len(ctx), 9)

    def test_memory_char_budget_keeps_boundaries(self):
        self.pp._STATE.CONFIG["memory_char_budget"] = 400
        facts = [{"text": f"用户身份{i}" + "很长的事实" * 12, "kind": "fact", "ts": time.time() - (20 - i)}
                 for i in range(15)]
        with mock.patch.object(self.pp._memory_mod, "get_user_memories", return_value=facts):
            out = self.pp.build_memory_context(["123456"])
        self.assertLessEqual(len(out), 400)
        self.assertTrue(out.startswith("[MEMORY_DATA_BEGIN"))
        self.assertTrue(out.endswith("[MEMORY_DATA_END]"))


if __name__ == "__main__":
    unittest.main()
