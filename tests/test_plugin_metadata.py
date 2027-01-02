"""插件模式与能力元数据棘轮（N-6）：避免 7 插件全填「三版本 + 空能力」。"""

import ast
import os
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(ROOT, ".plugin-src")
PLUGINS = ("wordlib", "marry", "jm_downloader", "video_parser", "haruka",
           "pseudo_persona", "music_parser")
VALID_MODES = {"napcat", "dual", "official"}


@unittest.skipUnless(os.path.isdir(SRC), "需要 .plugin-src 插件库")
class PluginMetadataTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from utils.api import _CAPABILITY_KEYS
        cls.valid_caps = set(_CAPABILITY_KEYS)
        cls.meta = {}
        for name in PLUGINS:
            with open(os.path.join(SRC, name + ".py"), encoding="utf-8") as f:
                tree = ast.parse(f.read())
            d = {}
            for node in tree.body:
                if isinstance(node, ast.Assign):
                    for t in node.targets:
                        if isinstance(t, ast.Name) and t.id in (
                                "__supported_modes__", "__required_capabilities__", "__plugin_version__"):
                            try:
                                d[t.id] = ast.literal_eval(node.value)
                            except Exception:
                                pass
            cls.meta[name] = d

    def test_all_plugins_declare_modes_and_capabilities(self):
        for name, d in self.meta.items():
            self.assertIn("__supported_modes__", d, name)
            self.assertIn("__required_capabilities__", d, name)
            self.assertTrue(set(d["__supported_modes__"]) <= VALID_MODES, name)
            self.assertTrue(set(d["__required_capabilities__"]) <= self.valid_caps, name)
            self.assertTrue(d["__supported_modes__"], name)

    def test_not_boilerplate_all_three_all_empty(self):
        self.assertTrue(any(d["__required_capabilities__"] for d in self.meta.values()),
                        "至少应有插件声明真实所需能力")
        self.assertNotIn("official", self.meta["wordlib"]["__supported_modes__"],
                         "wordlib 在官方单通道缺 like/member_list 且未降级")

    def test_versions_bumped(self):
        for name, d in self.meta.items():
            self.assertTrue(str(d.get("__plugin_version__", "")).startswith(
                ("1.0.1", "1.0.2", "1.1.0", "1.6.1", "1.7.0", "1.7.1", "1.7.2", "1.7.3", "1.7.4", "1.7.5", "1.7.6", "1.7.7", "1.7.8", "1.7.9")),
                            f"{name} 版本未随元数据修复 bump")


if __name__ == "__main__":
    unittest.main()
