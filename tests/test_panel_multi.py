"""面板多账号适配测试：accounts/ 发现 + 控制口状态 + reload 走控制口。"""
import json
import os
import tempfile
import unittest
from unittest import mock

import web.api as api


class PanelMultiTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="panelmulti-")
        self.root = self.tmp.name
        for qq, cfg in (
            ("740979632", {"BOT_NAME": "依星", "TRANSPORTS": ["napcat", "official"], "QQ_APP_ID": "app1"}),
            ("2551736206", {"BOT_NAME": "羽笙"}),
        ):
            d = os.path.join(self.root, "accounts", qq)
            os.makedirs(os.path.join(d, "data"), exist_ok=True)
            with open(os.path.join(d, "config.json"), "w", encoding="utf-8") as f:
                json.dump(cfg, f, ensure_ascii=False)

    def tearDown(self):
        self.tmp.cleanup()

    def test_discover_accounts_layout(self):
        with mock.patch.object(api, "INSTANCES_ROOT", self.root), \
             mock.patch.object(api, "INSTANCES_DIR", os.path.join(self.root, "脚本", "registry")), \
             mock.patch.object(api, "LEGACY_INSTANCES_DIR", os.path.join(self.root, "_nolegacy")):
            bots = api.discover_instances()
        self.assertIn("740979632", bots)
        b = bots["740979632"]
        self.assertEqual("依星", b["name"])
        self.assertEqual(os.path.join(self.root, "accounts", "740979632"), b["dir"])
        self.assertEqual("dual", b["mode"])
        self.assertEqual("app1", b["app_id"])
        self.assertIn("2551736206", bots)
        self.assertEqual("napcat", bots["2551736206"]["mode"])

    def test_bot_proc_uses_control_socket(self):
        resp = {"ok": True, "pid": 4321, "accounts": [
            {"qq": "740979632", "state": "running", "started_at": 100.0},
            {"qq": "2551736206", "state": "stopped", "started_at": 0},
        ]}
        with mock.patch.object(api, "_acct_ctl", return_value=resp):
            running, pid, up = api._bot_proc({"qq": "740979632"})
            self.assertTrue(running)
            self.assertEqual("4321", pid)
            self.assertGreaterEqual(up, 0)
            running, pid, up = api._bot_proc({"qq": "2551736206"})
            self.assertFalse(running)
            self.assertEqual("", pid)

    def test_notify_reload_goes_to_control_socket(self):
        calls = []
        def fake(req, timeout=8):
            calls.append(req)
            if req.get("cmd") == "list":
                return {"ok": True, "pid": 1, "accounts": [{"qq": "111", "state": "running"}]}
            return {"ok": True, "reloaded": 2}
        with mock.patch.object(api, "_acct_ctl", side_effect=fake):
            api._notify_bot_reload("111")
        self.assertIn({"cmd": "reload", "qq": "111"}, calls)


    def test_plugins_dir_shared_for_accounts_layout(self):
        """accounts/<QQ>/ 没有 plugins/ → 共享 <root>/plugins；旧布局 → 实例自己的 plugins/。"""
        b = {"dir": os.path.join(self.root, "accounts", "740979632")}
        repo_root = os.path.dirname(os.path.dirname(os.path.abspath(api.__file__)))
        self.assertEqual(os.path.join(repo_root, "plugins"), api._plugins_dir(b))
        legacy = os.path.join(self.root, "old-inst")
        os.makedirs(os.path.join(legacy, "plugins"))
        self.assertEqual(os.path.join(legacy, "plugins"), api._plugins_dir({"dir": legacy}))


    def test_plugins_dir_follows_instances_root_override(self):
        """INSTANCES_ROOT 被 NESTBOT_INSTANCES_ROOT 覆盖时，共享 plugins 也要跟过去。"""
        b = {"dir": os.path.join(self.root, "accounts", "740979632")}
        with mock.patch.object(api, "INSTANCES_ROOT", self.root):
            os.makedirs(os.path.join(self.root, "plugins"), exist_ok=True)
            self.assertEqual(os.path.join(self.root, "plugins"), api._plugins_dir(b))


if __name__ == "__main__":
    unittest.main()
