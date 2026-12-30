"""主仓插件副本必须与插件仓 .plugin-src 一致（防漂移）。

- `plugins/wordlib.py` / `plugins/haruka.py`：主仓库测试 import 的副本。
- `template_instance/plugins/`：本地开发种子（dev/setup.sh 复制）。
两边历史上都漂过（wordlib 落后很多），这里锁住 hash 一致。
"""
import os
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(ROOT, ".plugin-src")
TPL = os.path.join(ROOT, "template_instance", "plugins")


def _files(base):
    out = {}
    for root, dirs, fs in os.walk(base):
        dirs[:] = [d for d in dirs if d not in (".git", "__pycache__", ".github", "tests")]
        for f in fs:
            if f.endswith(".pyc") or f == ".gitignore":
                continue
            p = os.path.join(root, f)
            rel = os.path.relpath(p, base).replace("\\", "/")
            if rel.startswith("data/"):
                continue
            with open(p, "rb") as fh:
                out[rel] = fh.read()
    return out


class PluginCopySyncTest(unittest.TestCase):
    def test_template_instance_plugins_match_plugin_src(self):
        src = _files(SRC)
        tpl = _files(TPL)
        self.assertTrue(src)
        self.assertEqual(set(), set(src) - set(tpl), "template_instance/plugins 缺文件")
        self.assertEqual(set(), set(tpl) - set(src), "template_instance/plugins 多文件")
        for rel in sorted(src):
            self.assertEqual(src[rel], tpl[rel], f"template_instance/plugins/{rel} 与 .plugin-src 不一致")

    def test_main_plugins_wordlib_haruka_match(self):
        for name in ("wordlib.py", "haruka.py"):
            with open(os.path.join(SRC, name), "rb") as fh:
                a = fh.read()
            with open(os.path.join(ROOT, "plugins", name), "rb") as fh:
                b = fh.read()
            self.assertEqual(a, b, f"plugins/{name} 与 .plugin-src 不一致")


if __name__ == "__main__":
    unittest.main()
