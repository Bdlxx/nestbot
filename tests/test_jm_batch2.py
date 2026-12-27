"""2026-12-27 第2批：jm_downloader commands.update + 并发上限 + 发送超时。"""
import ast
import copy
import importlib.util
import os
import sys
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)


def _load_jm():
    p = os.path.join(ROOT, ".plugin-src", "jm_downloader.py")
    spec = importlib.util.spec_from_file_location("jm_batch2_test", p)
    m = importlib.util.module_from_spec(spec)
    sys.modules["jm_batch2_test"] = m
    spec.loader.exec_module(m)
    return m


JM = _load_jm()


def _schema():
    with open(os.path.join(ROOT, ".plugin-src", "jm_downloader.py"), encoding="utf-8") as f:
        tree = ast.parse(f.read())
    for n in ast.walk(tree):
        if isinstance(n, ast.Assign) and any(getattr(t, "id", None) == "__config_schema__" for t in n.targets):
            return ast.literal_eval(n.value)
    raise KeyError("__config_schema__")


class JmSchemaTest(unittest.TestCase):
    def test_update_command_declared_and_default(self):
        by_path = {v.get("path"): v for v in _schema().values() if isinstance(v, dict)}
        self.assertIn("commands.update", by_path)
        self.assertEqual("jm更新", by_path["commands.update"]["default"])
        self.assertEqual("jm更新", JM.DEFAULT_CONFIG["commands"]["update"])

    def test_new_settings_declared_and_default(self):
        by_path = {v.get("path"): v for v in _schema().values() if isinstance(v, dict)}
        want = {"settings.max_tasks_per_session": 1, "settings.max_tasks_global": 0,
                "settings.http_timeout_seconds": 30, "settings.recall_http_timeout_seconds": 15,
                "settings.pdf_send_timeout_seconds": 60}
        for p, d in want.items():
            self.assertIn(p, by_path)
            self.assertEqual(d, by_path[p].get("default"), p)
            self.assertEqual(d, JM.DEFAULT_CONFIG["settings"][p.split(".", 1)[1]])


class JmTaskCapTest(unittest.TestCase):
    def setUp(self):
        self._orig_cfg = JM._CONFIG
        self._orig_tasks = JM._active_tasks
        self._orig_send = JM.send_message
        JM._active_tasks = {}
        self.cfg = copy.deepcopy(JM.DEFAULT_CONFIG)
        self.cfg["settings"].update({"max_tasks_per_session": 1, "max_tasks_global": 0})
        JM._CONFIG = self.cfg
        self.sent = []
        JM.send_message = lambda ev, m: self.sent.append(m)

    def tearDown(self):
        JM._CONFIG = self._orig_cfg
        JM._active_tasks = self._orig_tasks
        JM.send_message = self._orig_send

    def _ev(self, gid="g1"):
        return {"message_type": "group", "group_id": gid, "user_id": "u1"}

    def _start(self, gid, ids):
        class FakeThread:
            def __init__(self, target=None, args=(), **kw):
                pass
            def start(self):
                pass
        with mock.patch.object(JM.threading, "Thread", FakeThread), \
                mock.patch.object(JM._debouncer, "hit_user_link", return_value=False), \
                mock.patch.object(JM._debouncer, "hit_resource", return_value=False):
            JM._start_task(self._ev(gid), ids)

    def test_same_session_second_task_blocked_by_default(self):
        self._start("g1", ["101"])
        self._start("g1", ["102"])
        self.assertEqual(1, len(JM._active_tasks["g1"]))
        self.assertIn("进行中", "".join(str(x) for x in self.sent))
        self._start("g2", ["103"])
        self.assertIn("g2", JM._active_tasks)

    def test_session_cap_can_be_raised(self):
        JM._CONFIG["settings"]["max_tasks_per_session"] = 2
        self._start("g1", ["101"])
        self._start("g1", ["102"])
        self.assertEqual(2, len(JM._active_tasks["g1"]))

    def test_global_cap_blocks_other_session(self):
        JM._CONFIG["settings"]["max_tasks_per_session"] = 5
        JM._CONFIG["settings"]["max_tasks_global"] = 1
        self._start("g1", ["101"])
        self._start("g2", ["102"])
        self.assertNotIn("g2", JM._active_tasks)
        self.assertEqual(1, sum(len(v) for v in JM._active_tasks.values()))


if __name__ == "__main__":
    unittest.main()
