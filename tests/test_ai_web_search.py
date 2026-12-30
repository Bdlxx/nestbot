"""AI 对话联网搜索：官方服务端工具回落 + 本地 SearXNG function 工具循环。

加载插件实现：优先 `.plugin-src` / `template_instance`，可用 PSEUDO_PLUGIN 覆盖；
使用临时账号数据目录隔离，不依赖本机实例目录。
不发起真实网络请求：monkeypatch _post_model 与 requests.get。
"""

import importlib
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

    def test_is_deepseek_official(self):
        self.assertTrue(self.pp._is_deepseek_official({"provider": "deepseek"}))
        self.assertFalse(self.pp._is_deepseek_official({"provider": ""}))
        self.assertFalse(self.pp._is_deepseek_official({"provider": "glm"}))

    def test_searxng_search_formats_and_dedups(self):
        def fake_get(url, params=None, timeout=None):
            return FakeResp(200, {"results": [
                {"title": "T1", "url": "https://a", "content": "c1"},
                {"title": "T2", "url": "https://a", "content": "dup"},  # 重复 URL
                {"title": "T3", "url": "https://b", "content": "c3"},
            ]})

        orig = self.pp.requests.get
        self.pp.requests.get = fake_get
        try:
            out = self.pp._searxng_search(["x"])
        finally:
            self.pp.requests.get = orig
        self.assertIn("T1", out)
        self.assertIn("https://a", out)
        self.assertIn("T3", out)
        self.assertNotIn("dup", out)  # 重复 URL 被去重

    def test_searxng_search_empty(self):
        self.assertIn("搜索失败", self.pp._searxng_search([]))

    def test_search_reply_official_ok(self):
        orig = self.pp._post_model
        self.pp._post_model = lambda mc, key, msgs, attempt, proto, extra=None: FakeResp(
            200, {"choices": [{"message": _msg("官方答案")}]})
        try:
            text, err = self.pp._search_reply(
                {"provider": "deepseek", "protocol": "openai"}, "k",
                [{"role": "user", "content": "x"}], "m")
        finally:
            self.pp._post_model = orig
        self.assertEqual(text, "官方答案")
        self.assertIsNone(err)

    def test_search_reply_official_400_falls_back_to_local_loop(self):
        # 官方 tools 返回 400 → 回落本地；本地第 1 轮 tool_calls → 执行搜索；第 2 轮最终文本
        calls = []

        def fake_post(mc, key, msgs, attempt, proto, extra=None):
            calls.append(extra)
            if extra and extra.get("tools") == self.pp._DEEPSEEK_SERVER_TOOLS:
                return FakeResp(400, {"error": {"message": "unsupported"}})
            if extra and extra.get("tools") == [self.pp._WEB_SEARCH_TOOL]:
                if len(calls) == 2:
                    return FakeResp(200, {"choices": [{"message": _msg("", tool_calls=[
                        {"id": "1", "type": "function",
                         "function": {"name": "web_search", "arguments": '{"queries":["q1"]}'}}])}]})
                return FakeResp(200, {"choices": [{"message": _msg("本地答案")}]})
            return FakeResp(200, {"choices": [{"message": _msg("plain")}]})

        orig_post = self.pp._post_model
        orig_searx = self.pp._searxng_search
        executed = []
        self.pp._post_model = fake_post
        self.pp._searxng_search = lambda q: executed.append(q) or "SEARCH_RESULT"
        try:
            text, err = self.pp._search_reply(
                {"provider": "deepseek", "protocol": "openai"}, "k",
                [{"role": "user", "content": "x"}], "m")
        finally:
            self.pp._post_model = orig_post
            self.pp._searxng_search = orig_searx
        self.assertEqual(text, "本地答案")
        self.assertIsNone(err)
        self.assertEqual(executed, [["q1"]])  # 确实执行了本地搜索

    def test_search_reply_non_deepseek_loop(self):
        def fake_post(mc, key, msgs, attempt, proto, extra=None):
            if extra and extra.get("tools") == [self.pp._WEB_SEARCH_TOOL]:
                if not any(m.get("role") == "tool" for m in msgs):
                    return FakeResp(200, {"choices": [{"message": _msg("", tool_calls=[
                        {"id": "t1", "type": "function",
                         "function": {"name": "web_search", "arguments": '{"queries":["q"]}'}}])}]})
                return FakeResp(200, {"choices": [{"message": _msg("最终")}]})
            return FakeResp(200, {"choices": [{"message": _msg("plain")}]})

        orig_post = self.pp._post_model
        orig_searx = self.pp._searxng_search
        self.pp._post_model = fake_post
        self.pp._searxng_search = lambda q: "R"
        try:
            text, err = self.pp._search_reply(
                {"provider": "", "protocol": "openai"}, "k",
                [{"role": "user", "content": "x"}], "m")
        finally:
            self.pp._post_model = orig_post
            self.pp._searxng_search = orig_searx
        self.assertEqual(text, "最终")
        self.assertIsNone(err)


if __name__ == "__main__":
    unittest.main()
