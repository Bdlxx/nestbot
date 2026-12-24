"""脚本/migrate_multi_accounts.py 的测试（纯本地临时目录）。"""
import importlib.util
import json
import os
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _load():
    p = os.path.join(ROOT, "脚本", "migrate_multi_accounts.py")
    spec = importlib.util.spec_from_file_location("nestbot_migrate_under_test", p)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class MigrateTest(unittest.TestCase):
    def setUp(self):
        self.m = _load()
        import tempfile
        self.tmp = tempfile.TemporaryDirectory(prefix="migrate-test-")
        self.root = os.path.join(self.tmp.name, "root")
        os.makedirs(self.root)
        os.makedirs(os.path.join(self.root, "plugins"))
        with open(os.path.join(self.root, "plugins", "wordlib.py"), "w", encoding="utf-8") as f:
            f.write("old-wordlib")
        self.mk("111", "依星", {"wordlib.py": "new-wordlib", "haruka.py": "haruka"}, venv=True, napcat=True)
        self.mk("222", "羽笙", {"wordlib.py": "new-wordlib", "other.py": "other"})

    def tearDown(self):
        self.tmp.cleanup()

    def mk(self, qq, name, plugins, venv=False, napcat=False):
        d = os.path.join(self.root, qq)
        os.makedirs(os.path.join(d, "data"))
        os.makedirs(os.path.join(d, "plugins"))
        with open(os.path.join(d, "config.json"), "w", encoding="utf-8") as f:
            json.dump({"BOT_NAME": name, "BOT_QQ": qq,
                       "NAPCAT_CACHE_HOST": f"/root/botnest/{qq}/napcat/cache/images"}, f, ensure_ascii=False)
        with open(os.path.join(d, "data", "wordlib_config.json"), "w", encoding="utf-8") as f:
            json.dump({"commands": {}}, f)
        for fn, content in plugins.items():
            with open(os.path.join(d, "plugins", fn), "w", encoding="utf-8") as f:
                f.write(content)
        with open(os.path.join(d, "plugins", "wordlib.py.bak-20260101"), "w", encoding="utf-8") as f:
            f.write("bak")
        with open(os.path.join(d, "main.py"), "w", encoding="utf-8") as f:
            f.write("main")
        os.makedirs(os.path.join(d, "core"))
        with open(os.path.join(d, "core", "x.py"), "w", encoding="utf-8") as f:
            f.write("x")
        if venv:
            os.makedirs(os.path.join(d, "venv", "bin"))
            with open(os.path.join(d, "venv", "bin", "python"), "w", encoding="utf-8") as f:
                f.write("py")
        if napcat:
            os.makedirs(os.path.join(d, "napcat", "cache", "images"))
            with open(os.path.join(d, "napcat", "cache", "images", "x"), "w", encoding="utf-8") as f:
                f.write("x")
        return d

    def test_plan_and_apply(self):
        plan = self.m.build_plan(self.root)
        self.assertEqual([], plan["errors"])
        self.assertEqual(["111", "222"], [a["qq"] for a in plan["accounts"]])
        self.assertEqual(["haruka", "wordlib"], plan["accounts"][0]["plugins"])
        self.assertEqual(["other", "wordlib"], plan["accounts"][1]["plugins"])
        # 预存的 root/plugins/wordlib.py 与实例内容不同 → 冲突，不覆盖
        self.assertIn("wordlib.py", plan["plugins_conflict"])
        copied = [rel for _, _, rel in plan["plugins_copy"]]
        self.assertIn("haruka.py", copied)
        self.assertIn("other.py", copied)
        self.assertNotIn("wordlib.py", copied)

        r = self.m.apply_plan(plan)
        self.assertEqual(["111", "222"], r["accounts"])
        a1 = os.path.join(self.root, "accounts", "111")
        self.assertTrue(os.path.isfile(os.path.join(a1, "config.json")))
        cfg = json.load(open(os.path.join(a1, "config.json"), encoding="utf-8"))
        self.assertEqual(["haruka", "wordlib"], cfg["PLUGINS"])
        self.assertEqual(f"/root/botnest/111/napcat/cache/images", cfg["NAPCAT_CACHE_HOST"])
        self.assertTrue(os.path.isfile(os.path.join(a1, "data", "wordlib_config.json")))
        self.assertTrue(os.path.isdir(os.path.join(a1, "venv")))
        # napcat 留在旧目录；旧 config/main 已不在旧目录
        self.assertTrue(os.path.isdir(os.path.join(self.root, "111", "napcat")))
        self.assertFalse(os.path.exists(os.path.join(self.root, "111", "config.json")))
        self.assertFalse(os.path.exists(os.path.join(self.root, "111", "main.py")))
        # 共享 plugins 获得 union
        self.assertTrue(os.path.isfile(os.path.join(self.root, "plugins", "haruka.py")))
        self.assertTrue(os.path.isfile(os.path.join(self.root, "plugins", "other.py")))
        with open(os.path.join(self.root, "plugins", "wordlib.py"), encoding="utf-8") as f:
            self.assertEqual("old-wordlib", f.read())

    def test_cleanup_removes_old_code_copies(self):
        plan = self.m.build_plan(self.root)
        self.m.apply_plan(plan, cleanup=True)
        self.assertFalse(os.path.isdir(os.path.join(self.root, "111", "core")))
        self.assertFalse(os.path.isdir(os.path.join(self.root, "111", "plugins")))
        self.assertTrue(os.path.isdir(os.path.join(self.root, "111", "napcat")))
        self.assertFalse(os.path.isdir(os.path.join(self.root, "222", "core")))

    def test_no_old_instances(self):
        empty = os.path.join(self.tmp.name, "empty")
        os.makedirs(empty)
        plan = self.m.build_plan(empty)
        self.assertTrue(plan["errors"])
        self.assertEqual(1, self.m.main(["--root", empty]))


if __name__ == "__main__":
    unittest.main()
