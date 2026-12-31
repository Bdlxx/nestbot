# -*- coding: utf-8 -*-
"""A-1 阶段 1 golden 快照：build_system_prompt 拆到 pseudo_persona_core/prompts.py 后输出逐字节不变。"""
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
GOLDEN = os.path.join(ROOT, "tests", "fixtures", "pseudo_prompt_golden.json")


@unittest.skipUnless(os.path.isfile(PLUGIN) and os.path.isfile(GOLDEN), "需要 .plugin-src 与 golden 夹具")
class PromptGoldenTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from utils.account import Account, use_account
        cls._tmp = tempfile.TemporaryDirectory(prefix="pseudo-prompt-golden-")
        os.makedirs(os.path.join(cls._tmp.name, "data"), exist_ok=True)
        with open(os.path.join(cls._tmp.name, "config.json"), "w", encoding="utf-8") as f:
            json.dump({"BOT_QQ": "9990006", "BOT_NAME": "测试AI"}, f)
        cls.acct = Account("9990006", cls._tmp.name, "测试AI")
        with use_account(cls.acct):
            spec = importlib.util.spec_from_file_location("pseudo_persona_golden_test", PLUGIN)
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
        cls.pp = mod
        with open(GOLDEN, encoding="utf-8") as f:
            cls.golden = json.load(f)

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
        C = self.pp._STATE.CONFIG
        C["user_persona"] = ""
        C["default_persona"] = ""
        C["chat_mode"] = "normal"

    def tearDown(self):
        self._ctx.__exit__(None, None, None)

    def _context(self):
        return [
            {"role": "user", "content": "群友A(123456): 今天天气不错"},
            {"role": "assistant", "content": "是啊"},
            {"role": "user", "content": "群友B(234567): 出去走走"},
        ]

    def test_pseudo_and_normal_golden(self):
        cap = self.pp.build_system_prompt
        ctx = self._context()
        self.assertEqual(cap(user_id="123456", context=ctx, trigger="at",
                             mentions=[("123456", "群友A")], mode="pseudo"),
                         self.golden["pseudo_at"])
        self.assertEqual(cap(user_id="123456", context=ctx, trigger="wake", mode="normal"),
                         self.golden["normal_wake"])
        self.assertEqual(cap(user_id="123456", context=ctx, trigger="random",
                             prev_name="α", mode="pseudo"),
                         self.golden["pseudo_random"])
        self.assertEqual(cap(user_id="123456", context=ctx, trigger="followup",
                             prev_name="β", mentions=[("123456", "群友A")], mode="pseudo"),
                         self.golden["pseudo_followup"])

    def test_custom_persona_golden(self):
        C = self.pp._STATE.CONFIG
        C["user_persona"] = "你是一只猫娘。"
        C["default_persona"] = "你是{bot_name}。\n性格：安静。"
        out = self.pp.build_system_prompt(user_id="123456", context=self._context(), trigger="at", mode="pseudo")
        self.assertEqual(out, self.golden["pseudo_custom_persona"])

    def test_prompts_module_bound_to_top_level(self):
        """prompts.py 通过 bind 注入的 host 命名空间能取到顶层 helper（不靠全局 import 顶层）。"""
        from utils.account import use_account
        pkg = "pseudo_persona_core.prompts"
        mod = sys.modules.get(pkg)
        if mod is None:
            # 生产/包加载时是 <account_pkg>.pseudo_persona_core.prompts；这里验证顶层别名同源
            self.assertIs(self.pp.build_system_prompt.__module__, self.pp._prompts.__name__)
        else:
            self.assertIs(mod.build_system_prompt, self.pp.build_system_prompt)
        self.assertIs(self.pp._prompts.build_system_prompt, self.pp.build_system_prompt)


if __name__ == "__main__":
    unittest.main()
