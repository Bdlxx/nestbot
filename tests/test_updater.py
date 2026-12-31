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


    # ---------- 单进程多账号（accounts/<QQ>）布局 ----------
    def _multi(self, qq, name):
        d = os.path.join(self.root, "accounts", qq)
        os.makedirs(os.path.join(d, "data"), exist_ok=True)
        with open(os.path.join(d, "config.json"), "w", encoding="utf-8") as f:
            json.dump({"BOT_NAME": name}, f, ensure_ascii=False)
        return d

    def test_runtime_lists_include_app_and_main_multi(self):
        self.assertIn("app", self.u.RUNTIME_DIRS)
        self.assertIn("main_multi.py", self.u.RUNTIME_FILES)

    def test_multi_accounts_find_instances(self):
        self._multi("111", "依星")
        self._multi("222", "羽笙")
        self.assertTrue(self.u.is_multi_accounts(self.root))
        self.assertFalse(self.u.is_multi_accounts(self.tmp.name))
        names = sorted(os.path.basename(d) for d, _ in self.u.find_instances(self.root))
        self.assertEqual(["111", "222"], names)

    def test_multi_deploy_plugins_shared(self):
        self._multi("111", "依星")
        shared = os.path.join(self.root, "plugins")
        os.makedirs(shared)
        for f in ("wordlib.py", "other.py"):
            with open(os.path.join(shared, f), "w", encoding="utf-8") as fh:
                fh.write("old")
        src = os.path.join(self.tmp.name, "pluginsrc")
        os.makedirs(src)
        with open(os.path.join(src, "wordlib.py"), "w", encoding="utf-8") as fh:
            fh.write("default = \"依星跟我学\"\n")
        with open(os.path.join(src, "other.py"), "w", encoding="utf-8") as fh:
            fh.write("new")
        with open(os.path.join(src, "not_installed.py"), "w", encoding="utf-8") as fh:
            fh.write("x")
        changed = self.u.deploy_plugins(src, self.root)
        self.assertIn("plugins/other.py", changed)
        with open(os.path.join(shared, "wordlib.py"), encoding="utf-8") as fh:
            self.assertEqual("default = \"依星跟我学\"\n", fh.read())   # 不做模板替换
        with open(os.path.join(shared, "other.py"), encoding="utf-8") as fh:
            self.assertEqual("new", fh.read())
        self.assertFalse(os.path.exists(os.path.join(shared, "not_installed.py")))

    def test_multi_restart_services_uses_mybot_all(self):
        self._multi("111", "依星")
        calls = []

        def fake_run(cmd, **kw):
            calls.append(cmd)

            class R:
                returncode = 0
                stderr = ""
                stdout = ""
            return R()

        from unittest import mock
        sysdir = os.path.join(self.tmp.name, "etc-systemd")
        with mock.patch.object(self.u.shutil, "which", return_value="/bin/systemctl"), \
             mock.patch.object(self.u, "SYSTEMD_DIR", sysdir), \
             mock.patch.object(self.u.subprocess, "run", side_effect=fake_run):
            ok = self.u.restart_services(self.root)
        self.assertIn("mybot-all", ok)
        self.assertNotIn("mybot-api", ok, "多账号：面板已并入主程序（--with-api），不再独立重启")
        self.assertFalse(any("mybot-bot-" in str(c) for c in calls))
        # 2026-12-27：多账号升级要自动停旧服务 + 补 --with-api drop-in（不能只停重启）
        joined = " ".join(" ".join(c) for c in calls)
        self.assertIn("disable --now mybot-api", joined)
        self.assertIn("disable --now online-watch", joined)
        self.assertIn("daemon-reload", joined)
        dp = os.path.join(sysdir, "mybot-all.service.d", "with-api.conf")
        self.assertTrue(os.path.isfile(dp), "多账号升级要写 mybot-all --with-api drop-in")
        with open(dp, encoding="utf-8") as f:
            txt = f.read()
        self.assertIn("--with-api", txt)
        self.assertIn("main_multi.py", txt)


    def test_multi_deploy_plugins_syncs_readme_docs(self):
        self._multi("111", "依星")
        shared = os.path.join(self.root, "plugins")
        os.makedirs(shared)
        with open(os.path.join(shared, "wordlib.py"), "w", encoding="utf-8") as f:
            f.write("old")
        src = os.path.join(self.tmp.name, "pluginsrc")
        os.makedirs(os.path.join(src, "docs", "plugins"))
        with open(os.path.join(src, "wordlib.py"), "w", encoding="utf-8") as f:
            f.write("new")
        with open(os.path.join(src, "docs", "plugins", "wordlib.md"), "w", encoding="utf-8") as f:
            f.write("# 词库 README")
        with open(os.path.join(src, "README.md"), "w", encoding="utf-8") as f:
            f.write("# 文档首页")
        with open(os.path.join(src, "docs", "plugins", "readme_only.md"), "w", encoding="utf-8") as f:
            f.write("x")
        changed = self.u.deploy_plugins(src, self.root)
        self.assertIn("plugins/docs/plugins/wordlib.md", changed)
        self.assertIn("plugins/README.md", changed)
        self.assertTrue(os.path.isfile(os.path.join(shared, "docs", "plugins", "wordlib.md")))
        self.assertTrue(os.path.isfile(os.path.join(shared, "README.md")))
        self.assertTrue(os.path.isfile(os.path.join(shared, "docs", "plugins", "readme_only.md")))
        # 非 README 的 md 仍不同步
        with open(os.path.join(src, "notes.md"), "w", encoding="utf-8") as f:
            f.write("n")
        self.assertNotIn("plugins/notes.md", self.u.deploy_plugins(src, self.root))

    def test_multi_deploy_plugins_core_subpackage_follows_owner(self):
        """A-1：<plugin>_core/ 子包随所属插件部署（所属插件已装才新建），未安装的插件仍不自动装。"""
        self._multi("111", "依星")
        shared = os.path.join(self.root, "plugins")
        os.makedirs(shared)
        with open(os.path.join(shared, "pseudo_persona.py"), "w", encoding="utf-8") as f:
            f.write("old")
        src = os.path.join(self.tmp.name, "pluginsrc")
        os.makedirs(os.path.join(src, "pseudo_persona_core"))
        os.makedirs(os.path.join(src, "uninstalled_core"))
        with open(os.path.join(src, "pseudo_persona.py"), "w", encoding="utf-8") as f:
            f.write("new")
        with open(os.path.join(src, "pseudo_persona_core", "state.py"), "w", encoding="utf-8") as f:
            f.write("STATE")
        with open(os.path.join(src, "uninstalled_core", "x.py"), "w", encoding="utf-8") as f:
            f.write("X")
        changed = self.u.deploy_plugins(src, self.root)
        self.assertIn("plugins/pseudo_persona_core/state.py", changed)
        self.assertTrue(os.path.isfile(os.path.join(shared, "pseudo_persona_core", "state.py")))
        self.assertFalse(os.path.exists(os.path.join(shared, "uninstalled_core")))


if __name__ == "__main__":
    unittest.main()
