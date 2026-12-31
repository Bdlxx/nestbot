"""2026-12-27 插件配置审计第 1 批回归：
- pseudo_persona：10 个代码已在用的键 schema 漏声明（+ CONFIG 默认值）
- video_parser：download_connect 漏声明
- video_parser_core P0：B站枚举 / proxy / debounce / iwara 缺属性
"""
import ast
import json
import os
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(ROOT, ".plugin-src")
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
if SRC not in sys.path:
    sys.path.insert(0, SRC)


def _literal(filename, name):
    """从插件源码里把 __config_schema__ / CONFIG 字面量安全地 ast.literal_eval 出来。"""
    p = os.path.join(SRC, filename)
    with open(p, encoding="utf-8") as f:
        tree = ast.parse(f.read())
    for n in ast.walk(tree):
        if isinstance(n, ast.Assign) and any(getattr(t, "id", None) == name for t in n.targets):
            return ast.literal_eval(n.value)
    raise KeyError(name)


def _state_literal(attr):
    """A-1 阶段 0 起，pseudo_persona 的可变默认值在 pseudo_persona_core/state.py 的 State.__init__ 里（self.X = {...}）。"""
    p = os.path.join(SRC, "pseudo_persona_core", "state.py")
    with open(p, encoding="utf-8") as f:
        tree = ast.parse(f.read())
    for n in ast.walk(tree):
        if isinstance(n, ast.Assign):
            for t in n.targets:
                if isinstance(t, ast.Attribute) and t.attr == attr:
                    return ast.literal_eval(n.value)
    raise KeyError(attr)


class SchemaDeclaredTest(unittest.TestCase):
    def test_pseudo_persona_missing_keys_now_declared(self):
        schema = _literal("pseudo_persona.py", "__config_schema__")
        by_path = {v.get("path"): v for v in schema.values() if isinstance(v, dict)}
        expected = {
            "memory_llm": True,
            "memory_llm_timeout": 20,
            "sticker_autocollect_max_edge": 512,
            "sticker_autocollect_max_kb": 380,
            "ignore_private_from": [],
            "commands.set_mode": "切换模式",
            "commands.remember": "记住",
            "commands.forget": "忘记",
            "commands.my_memory": "查看我的记忆",
            "commands.my_memory_alt": "我的记忆",
        }
        for path, default in expected.items():
            self.assertIn(path, by_path, f"schema 缺 {path}")
            self.assertEqual(default, by_path[path].get("default"), f"{path} 默认值不一致")

    def test_pseudo_persona_runtime_defaults(self):
        cfg = _state_literal("CONFIG")
        self.assertIs(True, cfg["memory_llm"])
        self.assertEqual(20, cfg["memory_llm_timeout"])
        self.assertEqual(512, cfg["sticker_autocollect_max_edge"])
        self.assertEqual(380, cfg["sticker_autocollect_max_kb"])
        self.assertEqual([], cfg["ignore_private_from"])

    def test_video_download_connect_declared(self):
        schema = _literal("video_parser.py", "__config_schema__")
        by_path = {v.get("path"): v for v in schema.values() if isinstance(v, dict)}
        self.assertIn("download_connect", by_path)
        self.assertEqual(15, by_path["download_connect"].get("default"))


class VideoCoreConfigTest(unittest.TestCase):
    def setUp(self):
        from video_parser_core.config import PluginConfig
        self.tmp = tempfile.TemporaryDirectory()
        self._old_home = os.environ.get("ASTERCORE_HOME")
        os.environ["ASTERCORE_HOME"] = self.tmp.name
        self.cfg = PluginConfig(config_dir=self.tmp.name, data_dir=self.tmp.name)

    def tearDown(self):
        if self._old_home is None:
            os.environ.pop("ASTERCORE_HOME", None)
        else:
            os.environ["ASTERCORE_HOME"] = self._old_home
        self.tmp.cleanup()

    def _load(self, data):
        p = os.path.join(self.tmp.name, "video_parser_config.json")
        with open(p, "w", encoding="utf-8") as f:
            json.dump(data, f)
        self.cfg.load_from_video_config(p)

    def test_proxy_enables_all_parser_use_proxy(self):
        self._load({"proxy": "http://127.0.0.1:7890"})
        self.assertEqual("http://127.0.0.1:7890", self.cfg.proxy)
        names = [n for n, v in vars(self.cfg.parser).items() if hasattr(v, "use_proxy")]
        self.assertGreater(len(names), 10)
        for n in names:
            self.assertTrue(getattr(self.cfg.parser, n).use_proxy, f"{n}.use_proxy 没打开")

    def test_empty_proxy_disables_use_proxy(self):
        self._load({"proxy": "http://127.0.0.1:7890"})
        self._load({"proxy": ""})
        for n, v in vars(self.cfg.parser).items():
            if hasattr(v, "use_proxy"):
                self.assertFalse(v.use_proxy, n)

    def test_download_connect_loaded(self):
        self._load({"download_connect": 7})
        self.assertEqual(7, self.cfg.download_connect)

    def test_iwara_has_nsfw_and_quality(self):
        iw = self.cfg.parser.iwara
        self.assertTrue(hasattr(iw, "nsfw"))
        self.assertTrue(hasattr(iw, "video_quality"))
        self.assertEqual("blur", iw.nsfw)
        self.assertEqual("Source", iw.video_quality)


class BiliEnumTest(unittest.TestCase):
    def test_quality_names(self):
        import video_parser_core.parsers.bilibili as vb
        from bilibili_api.video import VideoQuality
        self.assertEqual(VideoQuality._1080P, vb.bili_quality_enum("P_1080P"))
        self.assertEqual(VideoQuality._1080P, vb.bili_quality_enum("_1080P"))
        self.assertEqual(VideoQuality._360P, vb.bili_quality_enum("P_360P"))
        self.assertEqual(VideoQuality._720P, vb.bili_quality_enum("坏值"))

    def test_codec_names(self):
        import video_parser_core.parsers.bilibili as vb
        from bilibili_api.video import VideoCodecs
        self.assertEqual(VideoCodecs.HEV, vb.bili_codec_enum("HEVC"))
        self.assertEqual(VideoCodecs.HEV, vb.bili_codec_enum("HEV"))
        self.assertEqual(VideoCodecs.AV1, vb.bili_codec_enum("AV1"))
        self.assertEqual(VideoCodecs.AVC, vb.bili_codec_enum("坏值"))

    def test_debounce_synced_after_config_load(self):
        with open(os.path.join(SRC, "video_parser_core", "main.py"), encoding="utf-8") as f:
            src = f.read()
        self.assertIn("self.debouncer.interval = self.cfg.debounce_interval", src)


if __name__ == "__main__":
    unittest.main()
