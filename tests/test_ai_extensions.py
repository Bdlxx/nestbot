"""AI 对话扩展接缝：ToolRegistry、Gemini 原生联网、统一模型调用口与记忆回退。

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

    def tearDown(self):
        self._ctx.__exit__(None, None, None)

    def test_version_bumped(self):
        self.assertEqual(self.pp.__plugin_version__, "1.2.0")

    def test_web_search_help_mentions_gemini_grounding(self):
        help_text = self.pp.__config_schema__["web_search_enabled"]["help"]
        self.assertIn("google_search", help_text)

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

    def test_gemini_search_reply_grounding(self):
        seen = {}

        def fake_post(url, headers=None, json=None, timeout=None):
            seen["url"] = url
            seen["json"] = json
            return FakeResp(200, {
                "candidates": [{
                    "content": {"parts": [{"text": "今天 30 度"}]},
                    "groundingMetadata": {"groundingChunks": [
                        {"web": {"uri": "https://weather.example"}}]},
                }]
            })

        orig = self.pp.requests.post
        self.pp.requests.post = fake_post
        try:
            text, err = self.pp._gemini_search_reply(
                {"protocol": "gemini", "model": "gemini-2.5-flash",
                 "url": "https://generativelanguage.googleapis.com/v1beta"},
                "k", [{"role": "user", "content": "天气?"}], "G")
        finally:
            self.pp.requests.post = orig
        self.assertEqual(text, "今天 30 度")
        self.assertIsNone(err)
        self.assertEqual(seen["json"].get("tools"), [{"google_search": {}}])
        self.assertIn(":generateContent", seen["url"])

    def test_gemini_search_reply_400_degrades_to_plain(self):
        calls = []
        orig_post = self.pp.requests.post
        orig_plain = self.pp._plain_reply

        def fake_post(url, headers=None, json=None, timeout=None):
            calls.append(json)
            return FakeResp(400, {"error": {"status": "INVALID_ARGUMENT"}})

        def fake_plain(mc, key, msgs, attempt, proto, **kw):
            self.assertEqual(proto, "gemini")
            return "普通回答", None

        self.pp.requests.post = fake_post
        self.pp._plain_reply = fake_plain
        try:
            text, err = self.pp._gemini_search_reply(
                {"protocol": "gemini", "model": "gemini-2.5-flash"}, "k",
                [{"role": "user", "content": "天气?"}], "G")
        finally:
            self.pp.requests.post = orig_post
            self.pp._plain_reply = orig_plain
        self.assertEqual(text, "普通回答")
        self.assertIsNone(err)
        self.assertEqual(calls[0].get("tools"), [{"google_search": {}}])
        self.assertEqual(len(calls), 1)  # 降级没有再发第二次原生请求

    def test_search_reply_gemini_uses_grounding(self):
        seen = {}
        orig = self.pp.requests.post

        def fake_post(url, headers=None, json=None, timeout=None):
            seen["json"] = json
            return FakeResp(200, {"candidates": [
                {"content": {"parts": [{"text": "联网答案"}]}}]})

        self.pp.requests.post = fake_post
        try:
            text, err = self.pp._search_reply(
                {"protocol": "gemini", "model": "gemini-2.5-flash"}, "k",
                [{"role": "user", "content": "新闻?"}], "G")
        finally:
            self.pp.requests.post = orig
        self.assertEqual(text, "联网答案")
        self.assertIsNone(err)
        self.assertEqual(seen["json"].get("tools"), [{"google_search": {}}])

    def test_call_model_fallback_without_health_side_effects(self):
        orig_targets = self.pp._targets
        orig_plain = self.pp._plain_reply
        orig_cooldown = dict(self.pp._MODEL_COOLDOWN)
        orig_active = self.pp._active_model
        attempts = []

        def fake_plain(mc, key, msgs, attempt, proto, **kw):
            attempts.append((attempt, kw))
            if attempt == "甲":
                return None, "甲 失效"
            return "乙的答案", None

        self.pp._targets = lambda need_vision=False: [
            ("甲", {"id": "a", "key": "k1", "protocol": "openai"}),
            ("乙", {"id": "b", "key": "k2", "protocol": "openai"}),
        ]
        self.pp._plain_reply = fake_plain
        try:
            text, err = self.pp._call_model(
                [{"role": "user", "content": "hi"}],
                temperature=0.1, max_tokens=300, timeout=7,
                record_health=False, max_targets=2)
        finally:
            self.pp._targets = orig_targets
            self.pp._plain_reply = orig_plain
            self.pp._MODEL_COOLDOWN = orig_cooldown
            self.pp._active_model = orig_active
        self.assertEqual(text, "乙的答案")
        self.assertIsNone(err)
        self.assertEqual([a[0] for a in attempts], ["甲", "乙"])
        self.assertEqual(attempts[0][1], {"temperature": 0.1, "max_tokens": 300, "timeout": 7})

    def test_call_model_tools_schema_list(self):
        orig_targets = self.pp._targets
        orig_post = self.pp._post_model
        counts = []

        def fake_post(mc, key, msgs, attempt, proto, extra=None, **kw):
            counts.append(extra)
            if len(counts) == 1:
                return FakeResp(200, {"choices": [{"message": _msg("", tool_calls=[
                    {"id": "t", "function": {"name": "web_search",
                                             "arguments": '{"queries":["x"]}'}}])}]})
            return FakeResp(200, {"choices": [{"message": _msg("完成")}]})

        self.pp._targets = lambda need_vision=False: [
            ("甲", {"id": "a", "key": "k1", "protocol": "openai"})]
        self.pp._post_model = fake_post
        orig_searx = self.pp._searxng_search
        self.pp._searxng_search = lambda q: "RESULT"
        try:
            text, err = self.pp._call_model(
                [{"role": "user", "content": "新闻"}], tools=True)
        finally:
            self.pp._targets = orig_targets
            self.pp._post_model = orig_post
            self.pp._searxng_search = orig_searx
        self.assertEqual(text, "完成")
        self.assertIsNone(err)
        self.assertEqual(counts[0].get("tools"), [self.pp._WEB_SEARCH_TOOL])

    def test_memory_llm_call_uses_fallback_and_short_params(self):
        orig_call = self.pp._call_model
        seen = {}

        def fake_call(messages, **kw):
            seen["messages"] = messages
            seen["kw"] = kw
            return "{\"facts\":[]}", None

        self.pp._call_model = fake_call
        try:
            out = self.pp._memory_llm_call("SYS", "USER")
        finally:
            self.pp._call_model = orig_call
        self.assertEqual(out, "{\"facts\":[]}")
        self.assertEqual(seen["messages"][0], {"role": "system", "content": "SYS"})
        self.assertEqual(seen["kw"]["temperature"], 0.1)
        self.assertEqual(seen["kw"]["max_tokens"], 300)
        self.assertEqual(seen["kw"]["record_health"], False)
        self.assertEqual(seen["kw"]["max_targets"], 3)
        self.assertEqual(seen["kw"]["timeout"], float(self.pp.CONFIG.get("memory_llm_timeout", 20) or 20))


if __name__ == "__main__":
    unittest.main()
