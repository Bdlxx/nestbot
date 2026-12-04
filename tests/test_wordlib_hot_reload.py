"""词库触发词热更新（2026-12-04，对应审查 S2-9）。

回归背景：`wordlib.handle()` 用的是**导入期**算好的模块常量（`ADD_WORD_COMMAND` 等），
而 `reload_config()` 只 `_load_cfg()`。于是面板改「跟我学」「签到」这类触发词后：
面板回"配置已保存并生效"，实际必须重启才生效 —— 与铁律 5 和用户的预期都不符。

现在 `reload_config()` 会重算常量 + 重建指令表（`CommandRegistry.clear()`）。

跑法：python -m unittest tests.test_wordlib_hot_reload -v
"""

import json
import os
import sys
import unittest
import uuid

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_TOOLS = os.path.join(ROOT, ".tools")

# wordlib 导入期会往 ~/napcat/... 建目录：指到工作区内，别碰真实家目录
_FAKE_HOME = os.path.join(_TOOLS, "wordlib-test-home")
os.makedirs(_FAKE_HOME, exist_ok=True)
os.environ["HOME"] = _FAKE_HOME
os.environ["USERPROFILE"] = _FAKE_HOME

if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import plugins.wordlib as wl       # noqa: E402


class _CfgFile:
    """把 wordlib 的配置文件指到 .tools 下的临时文件（不污染 data/）。"""

    def __init__(self):
        self.path = os.path.join(_TOOLS, "wl-%s.json" % uuid.uuid4().hex[:8])
        self._orig = wl._CFG_FILE

    def __enter__(self):
        wl._CFG_FILE = self.path
        return self

    def write(self, cfg):
        with open(self.path, "w", encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False)
        wl._CFG_OK = True

    def __exit__(self, *exc):
        wl._CFG_FILE = self._orig
        try:
            os.remove(self.path)
        except OSError:
            pass
        return False


class HotReloadTest(unittest.TestCase):
    def test_trigger_change_takes_effect_without_restart(self):
        with _CfgFile() as f:
            f.write({"commands": {"add": "新词条命令"}, "settings": {}})
            wl.reload_config()
            self.assertEqual("新词条命令", wl.ADD_WORD_COMMAND)
            hit, kw = wl.registry.match("新词条命令 关键词 答 回复")
            self.assertIsNotNone(hit, "注册表没跟着换触发词")
            self.assertEqual("新词条命令", kw)
            self.assertIsNone(wl.registry.match("羽笙跟我学 关键词 答 回复")[0],
                              "旧触发词不该还能命中")

    def test_repeated_reload_does_not_duplicate(self):
        with _CfgFile() as f:
            f.write({"commands": {}, "settings": {}})
            wl.reload_config()
            n1 = len(wl.registry.all())
            wl.reload_config()
            wl.reload_config()
            self.assertEqual(n1, len(wl.registry.all()), "clear() 没生效，指令表在膨胀")
            self.assertEqual(11, n1)

    def test_settings_thresholds_reload(self):
        with _CfgFile() as f:
            f.write({"commands": {}, "settings": {"nickname_need_favor": 99,
                                                  "rank_top_n": 3,
                                                  "praise_count": 7}})
            wl.reload_config()
            self.assertEqual(99, wl.NICKNAME_NEED_FAVOR)
            self.assertEqual(3, wl.RANK_TOP_N)
            self.assertEqual(7, wl.PRAISE_COUNT)

    def test_command_labels_synced(self):
        with _CfgFile() as f:
            f.write({"commands": {"add": "记一下"}, "settings": {}})
            wl.reload_config()
            self.assertIn("记一下", wl._CFG.get("command_labels", {}))

    def test_broken_config_does_not_break_reload(self):
        """配置是半截 JSON 时：不写盘（_CFG_OK=False），也不许把注册表清空。"""
        with _CfgFile() as f:
            f.write({"commands": {}, "settings": {}})
            wl.reload_config()
            before = len(wl.registry.all())
            with open(f.path, "w", encoding="utf-8") as fh:
                fh.write("{broken")
            wl.reload_config()          # 内部会记日志并继续
            self.assertEqual(before, len(wl.registry.all()))


class RegistryClearTest(unittest.TestCase):
    def test_clear_empties_registry(self):
        from utils.command_registry import CommandRegistry

        reg = CommandRegistry("t")
        reg.register("a", ["x"], "d", lambda *a: True)
        self.assertEqual(1, len(reg.all()))
        reg.clear()
        self.assertEqual([], reg.all())
        self.assertIsNone(reg.match("x")[0])


class BeijingDayKeyTest(unittest.TestCase):
    """签到/赞我用的"今天"必须是北京时间的今天（2026-12-04）。"""

    def test_today_key_matches_timeutil(self):
        from utils import timeutil

        self.assertEqual(timeutil.today_key(), wl.get_today_key())

    def test_beijing_now_is_tz_aware(self):
        from datetime import timedelta

        self.assertEqual(timedelta(hours=8), wl.beijing_now().utcoffset())


if __name__ == "__main__":
    unittest.main()
