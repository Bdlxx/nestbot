# -*- coding: utf-8 -*-
"""A-1 阶段 0：pseudo_persona 可变状态收敛到 pseudo_persona_core.state._STATE 后，每账号仍互相隔离。

utils/plugin_loader 按账号以独立虚拟包加载同一份 pseudo_persona.py →
`from .pseudo_persona_core.state import _STATE` 解析到该账号自己的子模块 → 各账号一个 State 实例。
"""
import json
import os
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

PLUGINS_DIR = os.path.join(ROOT, ".plugin-src")
if not os.path.isfile(os.path.join(PLUGINS_DIR, "pseudo_persona.py")):
    PLUGINS_DIR = os.path.join(ROOT, "template_instance", "plugins")


class PseudoStateIsolationTest(unittest.TestCase):
    def setUp(self):
        from utils.account import Account
        self._tmp = tempfile.TemporaryDirectory(prefix="pseudo-iso-test-")
        self.accts = []
        for qq in ("9990101", "9990102"):
            d = os.path.join(self._tmp.name, qq)
            os.makedirs(os.path.join(d, "data"), exist_ok=True)
            with open(os.path.join(d, "config.json"), "w", encoding="utf-8") as f:
                json.dump({"BOT_QQ": qq, "BOT_NAME": "测试" + qq}, f)
            self.accts.append(Account(qq, d, "测试" + qq))

    def tearDown(self):
        from utils.account import use_account
        from utils.plugin_loader import unload_account_plugins
        for a in self.accts:
            with use_account(a):
                unload_account_plugins(a)
        self._tmp.cleanup()

    def _load(self):
        from utils.account import use_account
        from utils.plugin_loader import load_account_plugins
        mods = {}
        for a in self.accts:
            with use_account(a):
                m, broken = load_account_plugins(a, PLUGINS_DIR, names=["pseudo_persona"])
            self.assertEqual(broken, {}, broken)
            mods[a.qq] = m["pseudo_persona"]
        return mods

    def test_each_account_gets_its_own_state_object(self):
        mods = self._load()
        m1, m2 = (mods[a.qq] for a in self.accts)
        self.assertIsNot(m1, m2)
        self.assertIsNot(m1._STATE, m2._STATE)
        # 写账号 1 的状态，账号 2 不受影响
        m1._STATE.message_history["group_1"] = [{"role": "user", "content": "a1-only"}]
        m1._STATE._acc["group_1"] = 0.75
        m1._STATE.CONFIG["max_history"] = 321
        m1._STATE._active_model = "m9"
        self.assertEqual(m2._STATE.message_history, {})
        self.assertEqual(m2._STATE._acc, {})
        self.assertNotEqual(m2._STATE.CONFIG.get("max_history"), 321)
        self.assertIsNone(m2._STATE._active_model)
        # 账号 2 写自己的状态也不影响账号 1
        m2._STATE.message_history["group_2"] = [{"role": "user", "content": "a2-only"}]
        self.assertNotIn("group_2", m1._STATE.message_history)

    def test_state_module_is_per_account_package(self):
        from utils.account import use_account
        from utils.plugin_loader import load_account_plugins, pkg_name
        mods = {}
        for a in self.accts:
            with use_account(a):
                m, broken = load_account_plugins(a, PLUGINS_DIR, names=["pseudo_persona"])
            self.assertEqual(broken, {}, broken)
            mods[a.qq] = m["pseudo_persona"]
        st_mods = []
        for a in self.accts:
            pkg = pkg_name(a)
            name = pkg + ".pseudo_persona_core.state"
            self.assertIn(name, sys.modules)
            self.assertIn(pkg + ".pseudo_persona_core", sys.modules)
            self.assertIs(mods[a.qq]._STATE, sys.modules[name]._STATE)
            st_mods.append(sys.modules[name])
        self.assertIsNot(st_mods[0], st_mods[1])

    def test_state_defaults_survive_reload(self):
        """重载后拿到全新 State（不继承旧进程内的脏数据）。"""
        from utils.account import use_account
        from utils.plugin_loader import load_account_plugins, unload_account_plugins
        a = self.accts[0]
        with use_account(a):
            m, _ = load_account_plugins(a, PLUGINS_DIR, names=["pseudo_persona"])
            old = m["pseudo_persona"]
            old._STATE.CONFIG["max_history"] = 77
            old._STATE._acc["k"] = 0.9
            unload_account_plugins(a)
            m2, _ = load_account_plugins(a, PLUGINS_DIR, names=["pseudo_persona"])
        new = m2["pseudo_persona"]
        self.assertIsNot(old._STATE, new._STATE)
        self.assertNotEqual(new._STATE.CONFIG.get("max_history"), 77)
        self.assertEqual(new._STATE._acc, {})


if __name__ == "__main__":
    unittest.main()
