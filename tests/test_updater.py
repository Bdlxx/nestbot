"""脚本/updater.py 的单元测试（纯本地临时目录，不下载、不重启）。"""
import importlib.util
import json
import os
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _load():
    p = os.path.join(ROOT, "脚本", "updater.py")
    spec = importlib.util.spec_from_file_location("nestbot_updater_under_test", p)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class UpdaterTest(unittest.TestCase):
    def setUp(self):
        self.u = _load()
        self.tmp = tempfile.TemporaryDirectory(prefix="updater-test-")
        self.root = os.path.join(self.tmp.name, "root")
        os.makedirs(self.root)

    def tearDown(self):
        self.tmp.cleanup()

    def _inst(self, qq, name):
        d = os.path.join(self.root, qq)
        os.makedirs(os.path.join(d, "plugins"), exist_ok=True)
        with open(os.path.join(d, "config.json"), "w", encoding="utf-8") as f:
            json.dump({"BOT_NAME": name}, f, ensure_ascii=False)
        return d

    def test_deploy_plugins_and_wordlib_bot_name(self):
        d1 = self._inst("111", "依星")
        d2 = self._inst("222", "羽笙")
        for d in (d1, d2):
            with open(os.path.join(d, "plugins", "wordlib.py"), "w", encoding="utf-8") as f:
                f.write("old")
            with open(os.path.join(d, "plugins", "other.py"), "w", encoding="utf-8") as f:
                f.write("old")

        src = os.path.join(self.tmp.name, "pluginsrc")
        os.makedirs(src)
        with open(os.path.join(src, "wordlib.py"), "w", encoding="utf-8") as f:
            f.write('default = "依星跟我学"\n')
        with open(os.path.join(src, "other.py"), "w", encoding="utf-8") as f:
            f.write("new")
        with open(os.path.join(src, "not_installed.py"), "w", encoding="utf-8") as f:
            f.write("x")

        changed = self.u.deploy_plugins(src, self.root)
        self.assertTrue(changed)
        with open(os.path.join(d1, "plugins", "wordlib.py"), encoding="utf-8") as f:
            self.assertEqual('default = "依星跟我学"\n', f.read())
        with open(os.path.join(d2, "plugins", "wordlib.py"), encoding="utf-8") as f:
            self.assertEqual('default = "羽笙跟我学"\n', f.read())
        with open(os.path.join(d2, "plugins", "other.py"), encoding="utf-8") as f:
            self.assertEqual("new", f.read())
        self.assertFalse(os.path.exists(os.path.join(d1, "plugins", "not_installed.py")))

    def test_deploy_plugins_dry_run_no_write(self):
        d = self._inst("111", "依星")
        with open(os.path.join(d, "plugins", "other.py"), "w", encoding="utf-8") as f:
            f.write("old")
        src = os.path.join(self.tmp.name, "pluginsrc")
        os.makedirs(src)
        with open(os.path.join(src, "other.py"), "w", encoding="utf-8") as f:
            f.write("new")
        changed = self.u.deploy_plugins(src, self.root, dry=True)
        self.assertEqual(["111/other.py"], changed)
        with open(os.path.join(d, "plugins", "other.py"), encoding="utf-8") as f:
            self.assertEqual("old", f.read())

    def test_sync_runtime_skips_dev_dirs(self):
        src = os.path.join(self.tmp.name, "mainsrc")
        os.makedirs(os.path.join(src, "utils"))
        os.makedirs(os.path.join(src, "tests"))
        os.makedirs(os.path.join(src, "docs"))
        with open(os.path.join(src, "utils", "a.py"), "w", encoding="utf-8") as f:
            f.write("new")
        with open(os.path.join(src, "tests", "t.py"), "w", encoding="utf-8") as f:
            f.write("test")
        with open(os.path.join(src, "main.py"), "w", encoding="utf-8") as f:
            f.write("main")
        os.makedirs(os.path.join(self.root, "utils"))
        with open(os.path.join(self.root, "utils", "a.py"), "w", encoding="utf-8") as f:
            f.write("old")

        changed = self.u.sync_runtime(src, self.root)
        self.assertEqual(["main.py", "utils/a.py"], sorted(changed))
        with open(os.path.join(self.root, "utils", "a.py"), encoding="utf-8") as f:
            self.assertEqual("new", f.read())
        self.assertFalse(os.path.exists(os.path.join(self.root, "tests")))
        self.assertFalse(os.path.exists(os.path.join(self.root, "docs")))

    def test_find_instances_skips_retired(self):
        self._inst("111", "依星")
        d = self._inst("222", "old")
        with open(os.path.join(d, "config.json"), "w", encoding="utf-8") as f:
            json.dump({"BOT_NAME": "old", "RETIRED": True}, f)
        names = [os.path.basename(d) for d, _ in self.u.find_instances(self.root)]
        self.assertEqual(["111"], names)


if __name__ == "__main__":
    unittest.main()
