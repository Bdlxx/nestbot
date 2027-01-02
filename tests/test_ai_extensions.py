"""AI 对话扩展接缝：SearchService、ToolRegistry、预取搜索、统一调用口与记忆回退。

加载插件实现：优先 `.plugin-src`，可用 PSEUDO_PLUGIN 覆盖；
使用临时账号数据目录隔离，不发起真实网络请求。
"""

import importlib.util
import json
import os
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

PLUGIN = os.environ.get("PSEUDO_PLUGIN") or os.path.join(ROOT, ".plugin-src", "pseudo_persona.py")


class FakeResp:
    def __init__(self, status_code=200, payload=None):
        self.status_code = status_code
        self._payload = payload
        self.text = ""

    def json(self):
        return self._payload


def _msg(content="", tool_calls=None):
    m = {"role": "assistant", "content": content}
    if tool_calls is not None:
        m["tool_calls"] = tool_calls
    return m


@unittest.skipUnless(os.path.isfile(PLUGIN), "需要 .plugin-src 插件副本")
class AiExtensionsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from utils.account import Account, use_account
        cls._tmp = tempfile.TemporaryDirectory(prefix="pseudo-ext-test-")
        os.makedirs(os.path.join(cls._tmp.name, "data"), exist_ok=True)
        with open(os.path.join(cls._tmp.name, "config.json"), "w", encoding="utf-8") as f:
            json.dump({"BOT_QQ": "9990002", "BOT_NAME": "测试AI"}, f)
        cls.acct = Account("9990002", cls._tmp.name, "测试AI")
        with use_account(cls.acct):
            spec = importlib.util.spec_from_file_location("pseudo_persona_ext_test", PLUGIN)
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
        self.pp._STATE._SEARCH_CACHE.clear()

    def tearDown(self):
        self._ctx.__exit__(None, None, None)

    def test_version_bumped(self):
        self.assertEqual(self.pp.__plugin_version__, "1.7.9")

    def test_web_search_help_mentions_self_hosted(self):
        item = self.pp.__config_schema__["web_search_enabled"]
        self.assertTrue(item["default"])
        self.assertEqual(item["group"], "普通模式")
        self.assertTrue(self.pp._STATE.CONFIG["web_search_enabled"])
        help_text = self.pp.__config_schema__["web_search_enabled"]["help"]
        self.assertIn("SearXNG", help_text)
        self.assertIn("不使用模型厂商", help_text)
        self.assertIn("web_search_cache_sec", self.pp.__config_schema__)
        self.assertIn("web_search_max_results", self.pp.__config_schema__)

    def test_is_at_me_accepts_official_and_napcat_ids(self):
        orig = self.pp._events_mod.get_config
        self.pp._events_mod.get_config = lambda k, d=None: (
            "9990002" if k == "BOT_QQ" else
            "4016403846" if k == "QQ_AUTOBIND_SELF_QQ" else d)
        try:
            # NapCat 事件里 @ 官方群内 QQ（4016403846）：以前漏判，现在应命中
            nap = {"self_id": "9990002", "message": [
                {"type": "at", "data": {"qq": "4016403846"}},
                {"type": "text", "data": {"text": "今天天气怎么样"}}]}
            self.assertTrue(self.pp.is_at_me(nap))
            # @ NapCat 自己
            nap2 = {"self_id": "9990002", "message": [
                {"type": "at", "data": {"qq": "9990002"}}]}
            self.assertTrue(self.pp.is_at_me(nap2))
            # 官方事件里 @ 官方 bot_id
            off = {"self_id": "6198073197416826962", "message": [
                {"type": "at", "data": {"qq": "6198073197416826962"}}]}
            self.assertTrue(self.pp.is_at_me(off))
            # @ 别人不算
            other = {"self_id": "9990002", "message": [
                {"type": "at", "data": {"qq": "12345678"}}]}
            self.assertFalse(self.pp.is_at_me(other))
        finally:
            self.pp._events_mod.get_config = orig

    def test_handle_triggers_on_official_bot_at(self):
        orig_cfg = self.pp.get_config
        orig_ev_cfg = self.pp._events_mod.get_config
        orig_pt = self.pp._pt_enabled
        orig_enq = self.pp._enqueue_session_item
        captured = []
        fake_cfg = lambda k, d=None: (
            "9990002" if k == "BOT_QQ" else
            "4016403846" if k == "QQ_AUTOBIND_SELF_QQ" else d)
        self.pp.get_config = fake_cfg
        self.pp._events_mod.get_config = fake_cfg
        self.pp._pt_enabled = lambda *a, **kw: True
        self.pp._enqueue_session_item = lambda key, item: captured.append(item)
        try:
            ev = {
                "post_type": "message", "message_type": "group", "group_id": "977972314",
                "user_id": "2840771765", "self_id": "9990002",
                "sender": {"user_id": "2840771765", "nickname": "Α"},
                "message": [{"type": "at", "data": {"qq": "4016403846"}},
                            {"type": "text", "data": {"text": " 今天天气怎么样"}}],
            }
            handled = self.pp.handle(ev)
        finally:
            self.pp.get_config = orig_cfg
            self.pp._events_mod.get_config = orig_ev_cfg
            self.pp._pt_enabled = orig_pt
            self.pp._enqueue_session_item = orig_enq
        self.assertTrue(handled)
        self.assertEqual(len(captured), 1)
        self.assertEqual(captured[0][6], "at")

    def test_search_service_cache_dedup_and_truncation(self):
        gets = []

        def fake_get(url, params=None, timeout=None):
            gets.append(params["q"])
            return FakeResp(200, {"results": [
                {"title": "A", "url": "https://a", "content": "x" * 500},
                {"title": "B", "url": "https://a", "content": "dup"},
                {"title": "C", "url": "https://c", "content": "ok"},
            ]})

        orig = self.pp.requests.get
        self.pp.requests.get = fake_get
        try:
            first = self.pp._SEARCH_SERVICE.search(["q1"])
            second = self.pp._SEARCH_SERVICE.search(["q1"])
        finally:
            self.pp.requests.get = orig
        self.assertEqual(gets, ["q1"])  # 第二次走缓存
        self.assertEqual(len(first), 2)
        self.assertEqual(len(second), 2)
        self.assertEqual(len(first[0]["content"]), self.pp.SearchService.SNIPPET_MAX)
        text = self.pp._SEARCH_SERVICE.format(first)
        self.assertIn("SearXNG", text)
        self.assertIn("https://c", text)

    def test_search_service_no_cache_on_failure(self):
        gets = []

        def fake_get(url, params=None, timeout=None):
            gets.append(params["q"])
            return FakeResp(500, {})

        orig = self.pp.requests.get
        self.pp.requests.get = fake_get
        try:
            self.assertEqual(self.pp._SEARCH_SERVICE.search(["bad"]), [])
            self.assertEqual(self.pp._SEARCH_SERVICE.search(["bad"]), [])
        finally:
            self.pp.requests.get = orig
        self.assertEqual(len(gets), 2)

    def test_search_cue_and_query_guess(self):
        self.assertTrue(self.pp._needs_web_search("今天天气怎么样？"))
        self.assertTrue(self.pp._needs_web_search("最新 deepseek 模型价格"))
        self.assertFalse(self.pp._needs_web_search("嗯嗯好的"))
        self.assertFalse(self.pp._needs_web_search("hi"))
        queries = self.pp._guess_search_queries("@测试AI 今天天气？2026年最新新闻？")
        self.assertEqual(len(queries), 2)
        self.assertNotIn("@测试AI", " ".join(queries))

    def test_prefetch_search_reply_injects_block(self):
        seen = {}
        orig_plain = self.pp._models_mod._plain_reply
        orig_get = self.pp.requests.get

        def fake_plain(mc, key, msgs, attempt, proto, **kw):
            seen["proto"] = proto
            seen["msgs"] = list(msgs)
            return "预取结果回答", None

        def fake_get(url, params=None, timeout=None):
            return FakeResp(200, {"results": [
                {"title": "今日要闻", "url": "https://daily.example", "content": "摘要"}]})

        self.pp._models_mod._plain_reply = fake_plain
        self.pp.requests.get = fake_get
        try:
            text, err = self.pp._search._prefetch_search_reply(
                {"protocol": "gemini", "model": "gemini-2.5-flash"}, "k",
                [{"role": "user", "content": "今天有什么新闻？"}], "G")
        finally:
            self.pp._models_mod._plain_reply = orig_plain
            self.pp.requests.get = orig_get
        self.assertEqual(text, "预取结果回答")
        self.assertIsNone(err)
        self.assertEqual(seen["proto"], "gemini")
        self.assertIn("今日要闻", seen["msgs"][-1]["content"])

    def test_search_reply_gemini_uses_prefetch(self):
        seen = {}
        orig_prefetch = self.pp._search._prefetch_search_reply

        def fake_prefetch(mc, key, msgs, attempt, **kw):
            seen["attempt"] = attempt
            return "预取答案", None

        self.pp._search._prefetch_search_reply = fake_prefetch
        try:
            text, err = self.pp._search_reply(
                {"protocol": "gemini", "model": "gemini-2.5-flash"}, "k",
                [{"role": "user", "content": "天气?"}], "G")
        finally:
            self.pp._search._prefetch_search_reply = orig_prefetch
        self.assertEqual(text, "预取答案")
        self.assertIsNone(err)
        self.assertEqual(seen["attempt"], "G")

    def test_tool_registry(self):
        reg = self.pp.ToolRegistry()
        reg.register("echo", {"type": "function", "function": {"name": "echo"}},
                     lambda args: "ECHO:" + str((args or {}).get("x")))
        self.assertEqual(reg.schemas(), [{"type": "function", "function": {"name": "echo"}}])
        self.assertEqual(reg.call("echo", {"x": 1}), "ECHO:1")
        self.assertIn("未知工具", reg.call("missing", {}))
        reg.register("boom", {"type": "function", "function": {"name": "boom"}},
                     lambda args: 1 / 0)
        self.assertIn("工具失败", reg.call("boom", {}))
        self.assertIn("web_search", {s["function"]["name"] for s in self.pp._TOOLS.schemas()})

    def test_call_model_fallback_without_health_side_effects(self):
        orig_targets = self.pp._models_mod._targets
        orig_plain = self.pp._models_mod._plain_reply
        orig_cooldown = dict(self.pp._STATE._MODEL_COOLDOWN)
        orig_active = self.pp._STATE._active_model
        attempts = []

        def fake_plain(mc, key, msgs, attempt, proto, **kw):
            attempts.append((attempt, kw))
            if attempt == "甲":
                return None, "甲 失效"
            return "乙的答案", None

        self.pp._models_mod._targets = lambda need_vision=False: [
            ("甲", {"id": "a", "key": "k1", "protocol": "openai"}),
            ("乙", {"id": "b", "key": "k2", "protocol": "openai"}),
        ]
        self.pp._models_mod._plain_reply = fake_plain
        try:
            text, err = self.pp._call_model(
                [{"role": "user", "content": "hi"}],
                temperature=0.1, max_tokens=300, timeout=7,
                record_health=False, max_targets=2)
        finally:
            self.pp._models_mod._targets = orig_targets
            self.pp._models_mod._plain_reply = orig_plain
            self.pp._STATE._MODEL_COOLDOWN = orig_cooldown
            self.pp._STATE._active_model = orig_active
        self.assertEqual(text, "乙的答案")
        self.assertIsNone(err)
        self.assertEqual([a[0] for a in attempts], ["甲", "乙"])
        self.assertEqual(attempts[0][1], {"temperature": 0.1, "max_tokens": 300, "timeout": 7})

    def test_call_model_tools_schema_list(self):
        orig_targets = self.pp._models_mod._targets
        orig_post = self.pp._models_mod._post_model
        counts = []

        def fake_post(mc, key, msgs, attempt, proto, extra=None, **kw):
            counts.append(extra)
            if len(counts) == 1:
                return FakeResp(200, {"choices": [{"message": _msg("", tool_calls=[
                    {"id": "t", "function": {"name": "web_search",
                                             "arguments": '{"queries":["x"]}'}}])}]})
            return FakeResp(200, {"choices": [{"message": _msg("完成")}]})

        self.pp._models_mod._targets = lambda need_vision=False: [
            ("甲", {"id": "a", "key": "k1", "protocol": "openai"})]
        self.pp._models_mod._post_model = fake_post
        orig_searx = self.pp._search._searxng_search
        self.pp._search._searxng_search = lambda q: "RESULT"
        try:
            text, err = self.pp._call_model(
                [{"role": "user", "content": "新闻"}], tools=True)
        finally:
            self.pp._models_mod._targets = orig_targets
            self.pp._models_mod._post_model = orig_post
            self.pp._search._searxng_search = orig_searx
        self.assertEqual(text, "完成")
        self.assertIsNone(err)
        self.assertEqual(counts[0].get("tools"), [self.pp._WEB_SEARCH_TOOL])

    def test_memory_llm_call_uses_fallback_and_short_params(self):
        orig_call = self.pp._models_mod._call_model
        seen = {}

        def fake_call(messages, **kw):
            seen["messages"] = messages
            seen["kw"] = kw
            return "{\"facts\":[]}", None

        self.pp._models_mod._call_model = fake_call
        try:
            out = self.pp._memory_llm_call("SYS", "USER")
        finally:
            self.pp._models_mod._call_model = orig_call
        self.assertEqual(out, "{\"facts\":[]}")
        self.assertEqual(seen["messages"][0], {"role": "system", "content": "SYS"})
        self.assertEqual(seen["kw"]["temperature"], 0.1)
        self.assertEqual(seen["kw"]["max_tokens"], 300)
        self.assertEqual(seen["kw"]["record_health"], False)
        self.assertEqual(seen["kw"]["max_targets"], 3)
        self.assertEqual(seen["kw"]["timeout"], float(self.pp._STATE.CONFIG.get("memory_llm_timeout", 20) or 20))


if __name__ == "__main__":
    unittest.main()
