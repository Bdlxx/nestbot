"""掉线监控：已停用实例跳过、双接入实例监控官方状态。"""

import importlib.util
import json
import os
import sys
import tempfile
import time
import unittest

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


if __name__ == "__main__":
    unittest.main()
