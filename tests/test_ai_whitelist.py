"""AI 对话指令白名单：命令类消息不能被当成闲聊吃掉。

加载插件实现：优先 `.plugin-src` / `template_instance`，可用 PSEUDO_PLUGIN 覆盖；
使用临时账号数据目录隔离，不依赖本机实例目录。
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
PLUGIN = os.environ.get("PSEUDO_PLUGIN") or next(
    (p for p in (os.path.join(ROOT, ".plugin-src", "pseudo_persona.py"),
                 os.path.join(ROOT, "template_instance", "plugins", "pseudo_persona.py"))
     if os.path.isfile(p)), os.path.join(ROOT, ".plugin-src", "pseudo_persona.py"))


@unittest.skipUnless(os.path.isfile(PLUGIN), "需要 .plugin-src 或 template_instance 插件副本")
class AiCommandWhitelistTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from utils.account import Account, use_account
        cls._tmp = tempfile.TemporaryDirectory(prefix="pseudo-wl-test-")
        os.makedirs(os.path.join(cls._tmp.name, "data"), exist_ok=True)
        with open(os.path.join(cls._tmp.name, "config.json"), "w", encoding="utf-8") as f:
            json.dump({"BOT_QQ": "9990002", "BOT_NAME": "测试AI"}, f)
        # 供 _cmd_wh_words 读取的最小词库配置（真实实例已有这些默认命令）
        with open(os.path.join(cls._tmp.name, "data", "wordlib_config.json"), "w", encoding="utf-8") as f:
            json.dump({"commands": {"sign1": "签到", "sign2": "依星签到", "encode": "转码"}}, f,
                      ensure_ascii=False)
        acct = Account("9990002", cls._tmp.name, "测试AI")
        cls.acct = acct
        with use_account(acct):
            spec = importlib.util.spec_from_file_location("pseudo_persona_wl_test", PLUGIN)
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

    def test_known_commands_are_whitelisted(self):
        for t in ("签到", "依星签到", "#状态", "jm 123456", "转码 abc",
                  "娶群友", "闹离婚", "开启视频解析", "绑定QQ 123", "模型列表"):
            self.assertTrue(self.pp._is_command_whitelisted(t), t)

    def test_chat_is_not_whitelisted(self):
        for t in ("你好呀", "签到啦", "今天天气不错", "娶你个头"):
            self.assertFalse(self.pp._is_command_whitelisted(t), t)


if __name__ == "__main__":
    unittest.main()
