"""AI 对话指令白名单：命令类消息不能被当成闲聊吃掉。

加载实例副本（740979632）里的插件实现；实例不存在时跳过。
"""

import importlib
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
INST = os.path.join(ROOT, "740979632")
PLUGIN = os.path.join(INST, "plugins", "pseudo_persona.py")


@unittest.skipUnless(os.path.isfile(PLUGIN), "需要 740979632 实例副本")
class AiCommandWhitelistTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        sys.path.insert(0, INST)
        cls.pp = importlib.import_module("plugins.pseudo_persona")

    def test_known_commands_are_whitelisted(self):
        for t in ("签到", "依星签到", "#状态", "jm 123456", "转码 abc",
                  "娶群友", "闹离婚", "开启视频解析", "绑定QQ 123", "模型列表"):
            self.assertTrue(self.pp._is_command_whitelisted(t), t)

    def test_chat_is_not_whitelisted(self):
        for t in ("你好呀", "签到啦", "今天天气不错", "娶你个头"):
            self.assertFalse(self.pp._is_command_whitelisted(t), t)


if __name__ == "__main__":
    unittest.main()
