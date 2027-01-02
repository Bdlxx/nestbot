# -*- coding: utf-8 -*-
"""AI 插件 S1-1 ~ S1-4 回归：记忆并发、历史去抖/快照、会话队列上限与空闲回收、context_window。"""
import importlib.util
import json
import os
import tempfile
import threading
import time
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PLUGIN = os.environ.get("PSEUDO_PLUGIN") or next(
    (p for p in (os.path.join(ROOT, ".plugin-src", "pseudo_persona.py"),
                 os.path.join(ROOT, "template_instance", "plugins", "pseudo_persona.py"))
     if os.path.isfile(p)), os.path.join(ROOT, ".plugin-src", "pseudo_persona.py"))


class AiPluginStabilityTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from utils.account import Account, use_account
        cls._tmp = tempfile.TemporaryDirectory(prefix="pseudo-conc-test-")
        os.makedirs(os.path.join(cls._tmp.name, "data"), exist_ok=True)
        with open(os.path.join(cls._tmp.name, "config.json"), "w", encoding="utf-8") as f:
            json.dump({"BOT_QQ": "9990003", "BOT_NAME": "测试AI"}, f)
        cls.acct = Account("9990003", cls._tmp.name, "测试AI")
        with use_account(cls.acct):
            spec = importlib.util.spec_from_file_location("pseudo_persona_conc_test", PLUGIN)
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
        cls.pp = mod

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def setUp(self):
        from utils.account import use_account
        self._ctx = use_account(self.acct)
        self._ctx.__enter__()
        self.pp._STATE.message_history.clear()
        if os.path.exists(self.pp.LONG_TERM_MEMORY_FILE):
            os.remove(self.pp.LONG_TERM_MEMORY_FILE)
        self.pp._STATE._memory_cache = None
        self.pp._STATE._memory_mtime = 0

    def tearDown(self):
        try:
            self.pp._save_history_file()
        except Exception:
            pass
        self._ctx.__exit__(None, None, None)

    def _event(self, uid="10001", gid="20001", text="hi", mid=1):
        return {"post_type": "message", "message_type": "group", "group_id": gid,
                "user_id": uid, "message_id": mid, "time": int(time.time()),
                "message": [{"type": "text", "data": {"text": text}}],
                "raw_message": text, "sender": {"user_id": uid, "nickname": "tester"}}

    def test_memory_concurrent_writes_keep_all_users(self):
        errors = []
        def worker(i):
            try:
                for j in range(8):
                    self.pp.remember_fact(f"u{i}", f"用户{i}的偏好是第{j}项内容", scope="global")
            except Exception as e:
                errors.append(repr(e))
        ts = [threading.Thread(target=worker, args=(i,)) for i in range(8)]
        for t in ts: t.start()
        for t in ts: t.join(15)
        self.assertEqual(errors, [])
        with open(self.pp.LONG_TERM_MEMORY_FILE, encoding="utf-8") as f:
            data = json.load(f)
        self.assertEqual(set(data), {f"u{i}" for i in range(8)})
        for i in range(8):
            self.assertEqual(len(data[f"u{i}"]), 8, f"u{i} 丢记忆")
        # 读出来的是副本，外部修改不会污染缓存
        got = self.pp._load_memories()
        got["u0"].clear()
        self.assertEqual(len(self.pp._load_memories()["u0"]), 8)

    def test_history_debounce_and_anchor_window(self):
        self.pp._STATE.CONFIG["max_history"] = 100
        self.pp._STATE.CONFIG["anchor_before"] = 15
        ev = self._event(mid=9999)  # 触发条 message_id 不在历史里 → 锚点=历史末尾
        for i in range(20):
            self.pp.add_to_history(self._event(mid=i, text=f"m{i}"), "user", f"m{i}")
        ctx = self.pp.get_context_for_ai(ev)
        # 邻域框 15 条原文 + 更早摘要 + 边界提示
        summary = [c for c in ctx if (c.get("content") or "").startswith("[更早的消息记录")]
        boundary = [c for c in ctx if (c.get("content") or "").startswith("← 接下来这条")]
        block = [c for c in ctx if (c.get("content") or "").startswith("tester(10001):")]
        self.assertEqual(len(summary), 1)
        self.assertEqual(len(boundary), 1)
        self.assertEqual(len(block), 15, "anchor_before=15 应框 15 条原文")
        self.assertTrue(any((c.get("content") or "").endswith("m19") for c in ctx))
        # 后台去抖写盘：不立即落盘，但短时间内应写入完整快照
        deadline = time.time() + 3
        while time.time() < deadline:
            if os.path.exists(self.pp._HISTORY_FILE):
                try:
                    with open(self.pp._HISTORY_FILE, encoding="utf-8") as f:
                        if "group_20001" in json.load(f):
                            break
                except Exception:
                    pass
            time.sleep(0.05)
        with open(self.pp._HISTORY_FILE, encoding="utf-8") as f:
            disk = json.load(f)
        self.assertEqual(len(disk["group_20001"]), 20)

    def test_worker_idle_timeout_and_queue_bound(self):
        pp = self.pp
        pp._STATE.CONFIG["session_idle_sec"] = 1
        pp._STATE.CONFIG["session_queue_max"] = 2
        rec = pp._ensure_session_worker("idle-test")
        self.assertEqual(rec["q"].maxsize, 2)
        deadline = time.time() + 4
        while time.time() < deadline and "idle-test" in pp._STATE._session_workers:
            time.sleep(0.1)
        self.assertNotIn("idle-test", pp._STATE._session_workers)
        self.assertFalse(rec["t"].is_alive())

    def test_worker_queue_overload_drops_oldest(self):
        pp = self.pp
        pp._STATE.CONFIG["session_idle_sec"] = 30
        pp._STATE.CONFIG["session_queue_max"] = 1
        got = []
        gate = threading.Event()
        orig = pp._process_ai_item
        def fake(*args):
            got.append(args[0])
            gate.wait(5)
        pp._process_ai_item = fake
        try:
            key = "queue-test"
            rec = pp._ensure_session_worker(key)
            q = rec["q"]
            q.put_nowait(("running",))
            # worker 取走 running 阻塞；队列容量 1
            deadline = time.time() + 2
            while time.time() < deadline and len(got) == 0:
                time.sleep(0.01)
            self.assertEqual(got, ["running"])
            self.assertTrue(pp._enqueue_session_item(key, ("old",)))
            self.assertTrue(pp._enqueue_session_item(key, ("new",)))
            gate.set()
            deadline = time.time() + 2
            while time.time() < deadline and len(got) < 2:
                time.sleep(0.02)
            self.assertEqual(got, ["running", "new"])
        finally:
            gate.set()
            pp._process_ai_item = orig
            pp._STATE.CONFIG["session_idle_sec"] = 300

    def test_reload_old_atexit_does_not_overwrite_new_history(self):
        """重载账号后旧模块的 atexit 回调不得把 ai_history.json 覆盖回旧快照。"""
        from utils.account import Account, use_account
        from utils.plugin_loader import load_account_plugins, unload_account_plugins
        import os
        import json

        tmp = tempfile.TemporaryDirectory(prefix="pseudo-reload-test-")
        try:
            plugins_dir = os.path.join(ROOT, "template_instance", "plugins")
            hist = os.path.join(tmp.name, "data", "ai_history.json")
            os.makedirs(os.path.dirname(hist), exist_ok=True)
            with open(os.path.join(tmp.name, "config.json"), "w", encoding="utf-8") as f:
                json.dump({"BOT_QQ": "9990010", "BOT_NAME": "测试AI"}, f)
            acct = Account("9990010", tmp.name, "测试AI")

            with use_account(acct):
                mods, broken = load_account_plugins(acct, plugins_dir, names=["pseudo_persona"])
            self.assertEqual(broken, {}, broken)
            old = mods["pseudo_persona"]
            old_callback = old._atexit_flush_history
            old_cb = old._save_history_file
            # 旧模块写 2 条并落盘
            ev = {"post_type": "message", "message_type": "group", "group_id": "777",
                  "user_id": "1", "message_id": 1, "sender": {"nickname": "u"}}
            old.add_to_history(ev, "user", "old1")
            old.add_to_history(ev, "user", "old2")
            old_cb()
            with open(hist, encoding="utf-8") as f:
                self.assertEqual(len(json.load(f)["group_777"]), 2)

            with use_account(acct):
                unload_account_plugins(acct)
                mods2, broken2 = load_account_plugins(acct, plugins_dir, names=["pseudo_persona"])
            self.assertEqual(broken2, {}, broken2)
            new = mods2["pseudo_persona"]
            self.assertIsNot(new, old)
            # 新模块写 5 条
            for i in range(5):
                new.add_to_history(ev, "user", f"new{i}")
            new._save_history_file()
            with open(hist, encoding="utf-8") as f:
                expected = json.load(f)
            self.assertEqual(len(expected["group_777"]), 7)   # 旧 2 条 + 新 5 条

            # 执行旧回调（模拟旧模块 atexit 还挂在进程上）→ 不应覆盖
            old_callback()
            with open(hist, encoding="utf-8") as f:
                self.assertEqual(json.load(f), expected)
            # 旧模块的 _on_unload 应已停掉旧 writer/atexit 注册
            self.assertFalse(old._STATE._history_writer.is_alive())
            with use_account(acct):
                unload_account_plugins(acct)
        finally:
            tmp.cleanup()

    def test_queue_options_exposed_in_schema_and_defaults(self):
        self.assertEqual(self.pp._STATE.CONFIG["session_queue_max"], 8)
        self.assertEqual(self.pp._STATE.CONFIG["session_idle_sec"], 300)
        schema = self.pp.__config_schema__
        self.assertEqual(schema["session_queue_max"]["path"], "session_queue_max")
        self.assertEqual(schema["session_idle_sec"]["path"], "session_idle_sec")
        self.assertTrue(schema["session_queue_max"].get("advanced"))
        self.assertTrue(schema["session_idle_sec"].get("advanced"))


if __name__ == "__main__":
    unittest.main()
