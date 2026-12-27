"""掉线监控：已停用实例跳过、双接入实例监控官方状态。"""

import importlib.util
import json
import os
import sys
import tempfile
import time
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
spec = importlib.util.spec_from_file_location(
    "online_watch", os.path.join(ROOT, "脚本", "online_watch.py"))
ow = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ow)


class WatchdogTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = self.tmp.name
        self.old_base = ow.BASE_DIR
        ow.BASE_DIR = self.base
        ow.log = lambda *_a, **_k: None
        self._mk("740979632", {"BOT_NAME": "依星", "TRANSPORTS": ["napcat", "official"]})
        self._mk("2551736206", {"BOT_NAME": "羽笙"})
        self._mk("qqbot", {"BOT_NAME": "依星（官方）", "PLATFORM": "qq_official",
                           "RETIRED": True})

    def tearDown(self):
        ow.BASE_DIR = self.old_base
        self.tmp.cleanup()

    def _mk(self, name, cfg):
        d = os.path.join(self.base, name)
        os.makedirs(os.path.join(d, "data"), exist_ok=True)
        with open(os.path.join(d, "config.json"), "w", encoding="utf-8") as f:
            json.dump(cfg, f)

    def test_discover_skips_retired_and_flags_official(self):
        cfg = dict(ow.DEFAULT_CONFIG)
        cfg["extra_instances"] = ["qqbot"]
        found = {x["qq"]: x for x in ow.discover_instances(cfg)}
        self.assertNotIn("qqbot", found)
        self.assertTrue(found["740979632"]["official"])
        self.assertFalse(found["2551736206"]["official"])

    def test_check_official_fresh_online(self):
        inst = {"dir": os.path.join(self.base, "740979632"), "official": True}
        path = os.path.join(inst["dir"], "data", "qqbot_status.json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump({"online": True, "bot_name": "依星", "updated_at": int(time.time())}, f)
        online, detail = ow.check_official(inst, {"interval": 60})
        self.assertTrue(online)
        self.assertIn("依星", detail)

    def test_check_official_stale_is_offline(self):
        inst = {"dir": os.path.join(self.base, "740979632"), "official": True}
        path = os.path.join(inst["dir"], "data", "qqbot_status.json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump({"online": True, "updated_at": int(time.time()) - 3600}, f)
        online, detail = ow.check_official(inst, {"interval": 60})
        self.assertFalse(online)
        self.assertIn("未更新", detail)

    def test_non_official_instance_not_checked(self):
        inst = {"dir": os.path.join(self.base, "2551736206"), "official": False}
        self.assertEqual(ow.check_official(inst, {"interval": 60}), (None, ""))


class AccountsLayoutWatchTest(unittest.TestCase):
    """2026-12-27：online_watch 要看得见 accounts/<QQ>/ 新多账号布局，否则掉线不通知。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = self.tmp.name
        self.old_base = ow.BASE_DIR
        ow.BASE_DIR = self.base
        self._old_log = ow.log
        ow.log = lambda *_a, **_k: None

    def tearDown(self):
        ow.BASE_DIR = self.old_base
        ow.log = self._old_log
        self.tmp.cleanup()

    def _mk_account(self, qq, cfg):
        d = os.path.join(self.base, "accounts", qq)
        os.makedirs(os.path.join(d, "data"), exist_ok=True)
        with open(os.path.join(d, "config.json"), "w", encoding="utf-8") as f:
            json.dump(cfg, f)

    def test_discover_accounts_layout(self):
        self._mk_account("111111", {"BOT_NAME": "新号", "TRANSPORTS": ["napcat"],
                                    "MASTER_QQ": ["1"], "ACCESS_TOKEN": "tok"})
        cfg = dict(ow.DEFAULT_CONFIG)
        found = {x["qq"]: x for x in ow.discover_instances(cfg)}
        self.assertIn("111111", found)
        x = found["111111"]
        self.assertTrue(x.get("multi"))
        self.assertEqual(x["name"], "新号")
        self.assertEqual(x["dir"], os.path.join(self.base, "accounts", "111111"))
        self.assertFalse(x["official"])
        self.assertEqual(x["token"], "tok")
        self.assertEqual(x["masters"], ["1"])

    def test_accounts_layout_skips_disabled_and_user_stopped(self):
        self._mk_account("222222", {"BOT_NAME": "禁用", "DISABLED": True})
        self._mk_account("333333", {"BOT_NAME": "关闭"})
        os.makedirs(os.path.join(self.base, "data"), exist_ok=True)
        with open(os.path.join(self.base, "data", "account_state.json"), "w", encoding="utf-8") as f:
            json.dump({"stopped": ["333333"]}, f)
        found = {x["qq"]: x for x in ow.discover_instances(dict(ow.DEFAULT_CONFIG))}
        self.assertNotIn("222222", found)
        self.assertNotIn("333333", found)

    def test_framework_multi_checks_mybot_all(self):
        with mock.patch.object(ow, "_systemd_state", return_value="active") as ms:
            online, detail = ow.check_framework({"qq": "111111", "multi": True})
        self.assertTrue(online)
        self.assertIn("mybot-all", detail)
        ms.assert_called_once_with("111111", unit="mybot-all.service")
        with mock.patch.object(ow, "_systemd_state", return_value="failed"):
            online, detail = ow.check_framework({"qq": "111111", "multi": True})
        self.assertFalse(online)
        self.assertIn("mybot-all", detail)

    def test_run_forever_calls_run_once_and_stops(self):
        import threading
        ev = threading.Event()
        calls = []

        def fake_once(cfg, dry_run=False):
            calls.append(1)
            ev.set()
            return 0

        with mock.patch.object(ow, "load_config", return_value={"interval": 0}), \
                mock.patch.object(ow, "run_once", side_effect=fake_once):
            ow.run_forever(stop_event=ev)
        self.assertEqual(len(calls), 1)

    def test_main_multi_starts_embedded_watch(self):
        with open(os.path.join(ROOT, "main_multi.py"), encoding="utf-8") as f:
            src = f.read()
        self.assertIn("start_online_watch(manager, stop_ev)", src)
        self.assertIn("ow.run_forever", src)
        self.assertIn("--with-api", src)
        self.assertIn("web/api.py", src)
        self.assertIn("_spawn_api", src)


if __name__ == "__main__":
    unittest.main()
