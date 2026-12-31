"""AI 对话自建联网搜索：SearchService + SearXNG function 工具循环 + 400 预取降级。

加载插件实现：优先 `.plugin-src` / `template_instance`，可用 PSEUDO_PLUGIN 覆盖；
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


def _plugin_candidates():
    out = []
    if os.environ.get("PSEUDO_PLUGIN"):
        out.append(os.environ["PSEUDO_PLUGIN"])
    out += [os.path.join(ROOT, ".plugin-src", "pseudo_persona.py"),
            os.path.join(ROOT, "template_instance", "plugins", "pseudo_persona.py")]
    return out


PLUGIN = next((p for p in _plugin_candidates() if os.path.isfile(p)), _plugin_candidates()[0])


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


@unittest.skipUnless(os.path.isfile(PLUGIN), "需要 .plugin-src 或 template_instance 插件副本")
class AiWebSearchTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from utils.account import Account, use_account
        cls._tmp = tempfile.TemporaryDirectory(prefix="pseudo-web-test-")
        os.makedirs(os.path.join(cls._tmp.name, "data"), exist_ok=True)
        with open(os.path.join(cls._tmp.name, "config.json"), "w", encoding="utf-8") as f:
            json.dump({"BOT_QQ": "9990001", "BOT_NAME": "测试AI"}, f)
        acct = Account("9990001", cls._tmp.name, "测试AI")
        cls.acct = acct
        with use_account(acct):
            spec = importlib.util.spec_from_file_location("pseudo_persona_web_test", PLUGIN)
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
        self._acct_ctx = use_account(self.acct)
        self._acct_ctx.__enter__()

    def tearDown(self):
        self._acct_ctx.__exit__(None, None, None)

    def test_tool_schema(self):
        t = self.pp._WEB_SEARCH_TOOL
        self.assertEqual(t["type"], "function")
        self.assertEqual(t["function"]["name"], "web_search")
        self.assertIn("queries", t["function"]["parameters"]["required"])

    def test_no_vendor_server_search(self):
        self.assertFalse(hasattr(self.pp, "_DEEPSEEK_SERVER_TOOLS"))
        self.assertFalse(hasattr(self.pp, "_is_deepseek_official"))
        self.assertFalse(hasattr(self.pp, "_gemini_search_reply"))

    def test_searxng_search_formats_and_dedups(self):
        def fake_get(url, params=None, timeout=None):
            return FakeResp(200, {"results": [
                {"title": "T1", "url": "https://a", "content": "c1"},
                {"title": "T2", "url": "https://a", "content": "dup"},  # 重复 URL
                {"title": "T3", "url": "https://b", "content": "c3"},
            ]})

        orig = self.pp.requests.get
        self.pp._STATE._SEARCH_CACHE.clear()
        self.pp.requests.get = fake_get
        try:
            out = self.pp._search._searxng_search(["x"])
        finally:
            self.pp.requests.get = orig
        self.assertIn("T1", out)
        self.assertIn("https://a", out)
        self.assertIn("T3", out)
        self.assertNotIn("dup", out)  # 重复 URL 被去重

    def test_searxng_search_empty(self):
        self.pp._STATE._SEARCH_CACHE.clear()
        self.assertIn("搜索失败", self.pp._search._searxng_search([]))

    def test_search_reply_tool_loop_ok(self):
        orig = self.pp._models_mod._post_model
        seen = {}

        def fake_post(mc, key, msgs, attempt, proto, extra=None, **kw):
            seen["extra"] = extra
            return FakeResp(200, {"choices": [{"message": _msg("自建答案")}]})

        self.pp._models_mod._post_model = fake_post
        try:
            text, err = self.pp._search_reply(
                {"provider": "deepseek", "protocol": "openai"}, "k",
                [{"role": "user", "content": "x"}], "m")
        finally:
            self.pp._models_mod._post_model = orig
        self.assertEqual(text, "自建答案")
        self.assertIsNone(err)
        # 即使 provider=deepseek 也不发送任何厂商服务端搜索工具
        self.assertEqual(seen["extra"], {"tools": [self.pp._WEB_SEARCH_TOOL]})

    def test_search_reply_400_degrades_to_prefetch(self):
        # 工具循环 400 → 降级为预取自建搜索并注入上下文
        calls = []
        orig_post = self.pp._models_mod._post_model
        orig_get = self.pp.requests.get
        self.pp._STATE._SEARCH_CACHE.clear()

        def fake_post(mc, key, msgs, attempt, proto, extra=None, **kw):
            calls.append((extra, [dict(m) for m in msgs]))
            if extra and extra.get("tools"):
                return FakeResp(400, {"error": {"message": "unsupported"}})
            return FakeResp(200, {"choices": [{"message": _msg("预取答案")}]})

        def fake_get(url, params=None, timeout=None):
            return FakeResp(200, {"results": [
                {"title": "最新消息", "url": "https://news.example", "content": "内容"}]})

        self.pp._models_mod._post_model = fake_post
        self.pp.requests.get = fake_get
        try:
            text, err = self.pp._search_reply(
                {"provider": "", "protocol": "openai"}, "k",
                [{"role": "user", "content": "今天有什么新闻？"}], "m")
        finally:
            self.pp._models_mod._post_model = orig_post
            self.pp.requests.get = orig_get
        self.assertEqual(text, "预取答案")
        self.assertIsNone(err)
        self.assertEqual(len(calls), 2)
        self.assertIn("最新消息", calls[1][1][-1]["content"])

    def test_search_reply_tool_loop_with_execution(self):
        orig_post = self.pp._models_mod._post_model
        orig_searx = self.pp._search._searxng_search
        executed = []

        def fake_post(mc, key, msgs, attempt, proto, extra=None, **kw):
            if extra and extra.get("tools") == [self.pp._WEB_SEARCH_TOOL]:
                if not any(m.get("role") == "tool" for m in msgs):
                    return FakeResp(200, {"choices": [{"message": _msg("", tool_calls=[
                        {"id": "t1", "type": "function",
                         "function": {"name": "web_search", "arguments": '{"queries":["q"]}'}}])}]})
                return FakeResp(200, {"choices": [{"message": _msg("最终")}]})
            return FakeResp(200, {"choices": [{"message": _msg("plain")}]})

        self.pp._models_mod._post_model = fake_post
        self.pp._search._searxng_search = lambda q: executed.append(q) or "R"
        try:
            text, err = self.pp._search_reply(
                {"provider": "", "protocol": "openai"}, "k",
                [{"role": "user", "content": "x"}], "m")
        finally:
            self.pp._models_mod._post_model = orig_post
            self.pp._search._searxng_search = orig_searx
        self.assertEqual(text, "最终")
        self.assertIsNone(err)
        self.assertEqual(executed, [["q"]])


if __name__ == "__main__":
    unittest.main()
