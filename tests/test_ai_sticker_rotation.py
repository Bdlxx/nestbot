"""表情轮转持久化 + 随机起点 + 近期去重回归。"""

import importlib.util
import json
import os
import sys
import tempfile
import time
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

PLUGIN = os.environ.get("PSEUDO_PLUGIN") or os.path.join(ROOT, ".plugin-src", "pseudo_persona.py")


@unittest.skipUnless(os.path.isfile(PLUGIN), "需要 .plugin-src 插件副本")
class AiStickerRotationTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from utils.account import Account, use_account
        cls._tmp = tempfile.TemporaryDirectory(prefix="pseudo-sticker-test-")
        os.makedirs(os.path.join(cls._tmp.name, "data", "stickers", "笑"), exist_ok=True)
        cls.files = []
        for i in range(5):
            p = os.path.join(cls._tmp.name, "data", "stickers", "笑", f"{i}.jpg")
            with open(p, "wb") as f:
                f.write(b"jpg" + str(i).encode())
            cls.files.append(p)
        with open(os.path.join(cls._tmp.name, "data", "stickers", "stickers.json"),
                  "w", encoding="utf-8") as f:
            json.dump({"tags": {"笑": [f"笑/{i}.jpg" for i in range(5)]}}, f)
        with open(os.path.join(cls._tmp.name, "config.json"), "w", encoding="utf-8") as f:
            json.dump({"BOT_QQ": "9990004", "BOT_NAME": "测试AI"}, f)
        cls.acct = Account("9990004", cls._tmp.name, "测试AI")
        with use_account(cls.acct):
            spec = importlib.util.spec_from_file_location("pseudo_persona_sticker_test", PLUGIN)
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
        cls.pp = mod

    @classmethod
    def tearDownClass(cls):
        try:
            cls.pp._on_unload()
        except Exception:
            pass
        cls._tmp.cleanup()

    def setUp(self):
        from utils.account import use_account
        self._ctx = use_account(self.acct)
        self._ctx.__enter__()
        self.pp._STATE.CONFIG["sticker_cooldown_sec"] = 0
        self.pp._STATE.CONFIG["sticker_recent_window_sec"] = 1800
        self.pp._STATE._sticker_state.clear()
        self.pp._STATE._sticker_rot_loaded[0] = False
        for p in self.files:
            with open(p, "wb") as f:
                f.write(b"jpg")
        if os.path.isfile(self.pp._STICKER_ROT_FILE):
            os.unlink(self.pp._STICKER_ROT_FILE)

    def tearDown(self):
        self._ctx.__exit__(None, None, None)

    def test_schema_and_default(self):
        item = self.pp.__config_schema__["sticker_recent_window_sec"]
        self.assertEqual(item["group"], "表情包")
        self.assertEqual(item["default"], 1800)
        self.assertEqual(self.pp._STATE.CONFIG["sticker_recent_window_sec"], 1800)
        self.assertEqual(self.pp.__plugin_version__, "1.7.7")

    def test_random_start_and_persistence(self):
        with mock.patch.object(self.pp.random, "randrange", return_value=3) as fake:
            pick = self.pp._sticker_pick("笑", "g1")
        self.assertEqual(pick, self.files[3])
        fake.assert_called_once_with(5)
        self.assertTrue(os.path.isfile(self.pp._STICKER_ROT_FILE))
        with open(self.pp._STICKER_ROT_FILE, encoding="utf-8") as f:
            data = json.load(f)
        self.assertEqual(data["sessions"]["g1"]["rot"]["笑"], 4)

    def test_persisted_rotation_survives_restart(self):
        with mock.patch.object(self.pp.random, "randrange", return_value=1):
            self.assertEqual(self.pp._sticker_pick("笑", "g1"), self.files[1])
        self.pp._STATE._sticker_state.clear()
        self.pp._STATE._sticker_rot_loaded[0] = False  # 模拟进程重启
        with mock.patch.object(self.pp.random, "randrange") as fake:
            pick = self.pp._sticker_pick("笑", "g1")
        self.assertEqual(pick, self.files[2])
        fake.assert_not_called()               # 已有持久化计数：不再走随机起点

    def test_persisted_continuation_exact_index(self):
        with mock.patch.object(self.pp.random, "randrange", return_value=2):
            self.assertEqual(self.pp._sticker_pick("笑", "g1"), self.files[2])
        self.pp._STATE._sticker_state.clear()
        self.pp._STATE._sticker_rot_loaded[0] = False
        self.assertEqual(self.pp._sticker_pick("笑", "g1"), self.files[3])
        with open(self.pp._STICKER_ROT_FILE, encoding="utf-8") as f:
            data = json.load(f)
        self.assertEqual(data["sessions"]["g1"]["rot"]["笑"], 4)

    def test_recent_dedup_skips_used_file(self):
        now = time.time()
        self.pp._STATE._sticker_state["g1"] = {
            "last": 0.0, "rot": {"笑": 1},
            "recent": [[self.files[1], now]],
        }
        pick = self.pp._sticker_pick("笑", "g1")
        self.assertEqual(pick, self.files[2])
        self.assertEqual(self.pp._STATE._sticker_state["g1"]["rot"]["笑"], 3)

    def test_recent_window_all_used_falls_back(self):
        now = time.time()
        self.pp._STATE._sticker_state["g1"] = {
            "last": 0.0, "rot": {"笑": 2},
            "recent": [[p, now] for p in self.files],
        }
        self.assertEqual(self.pp._sticker_pick("笑", "g1"), self.files[2])

    def test_cooldown_does_not_advance_rotation(self):
        self.pp._STATE.CONFIG["sticker_cooldown_sec"] = 300
        self.pp._STATE._sticker_state["g1"] = {"last": time.time(), "rot": {"笑": 2}, "recent": []}
        self.assertIsNone(self.pp._sticker_pick("笑", "g1"))
        self.assertEqual(self.pp._STATE._sticker_state["g1"]["rot"]["笑"], 2)

    def test_new_session_uses_random_start(self):
        with mock.patch.object(self.pp.random, "randrange", return_value=4):
            self.assertEqual(self.pp._sticker_pick("笑", "g2"), self.files[4])
        with open(self.pp._STICKER_ROT_FILE, encoding="utf-8") as f:
            data = json.load(f)
        self.assertEqual(data["sessions"]["g2"]["rot"]["笑"], 0)


if __name__ == "__main__":
    unittest.main()
