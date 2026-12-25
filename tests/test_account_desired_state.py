"""账号「用户主动停止」的期望状态：进程重启后不自动拉起（2026-12-25）。

背景：updater 重启 mybot-all（start_all）把用户特意停掉的凛紫也拉起来了。
现在 stop(qq) 写 data/account_state.json {"stopped":[...]}；start_all 跳过；start 清除。
"""
import json
import os
import tempfile
import unittest
from unittest import mock

from app.account_manager import AccountManager


class FakeHost:
    made = []

    def __init__(self, url, on_event=None, *, store=None, **kw):
        FakeHost.made.append(self)

    def start(self):
        pass

    def stop(self):
        pass


class DesiredStateTest(unittest.TestCase):
    def setUp(self):
        FakeHost.made = []
        self.tmp = tempfile.TemporaryDirectory(prefix="acctdesired-")
        self.root = self.tmp.name
        os.makedirs(os.path.join(self.root, "plugins"), exist_ok=True)
        for qq, name in (("111", "甲"), ("222", "乙")):
            d = os.path.join(self.root, "accounts", qq)
            os.makedirs(os.path.join(d, "data"), exist_ok=True)
            with open(os.path.join(d, "config.json"), "w", encoding="utf-8") as f:
                json.dump({"BOT_NAME": name, "PLUGINS": []}, f, ensure_ascii=False)
        self.mgr = AccountManager(self.root)
        self.mgr.load()

    def tearDown(self):
        try:
            self.mgr.stop_all()
        except Exception:
            pass
        self.tmp.cleanup()

    def _new_manager(self):
        m = AccountManager(self.root)
        m.load()
        return m

    def test_stopped_account_stays_stopped_after_process_restart(self):
        with mock.patch("transports.napcat.NapcatTransport", FakeHost):
            self.mgr.start("111")
            self.mgr.start("222")
            self.mgr.stop("222")
            self.assertTrue(self.mgr.desired_stopped("222"))
            self.assertEqual("stopped", self.mgr.get("222").state)

            m2 = self._new_manager()
            with mock.patch("transports.napcat.NapcatTransport", FakeHost):
                res = m2.start_all()
            self.assertEqual("running", m2.get("111").state)
            self.assertEqual("stopped", m2.get("222").state)
            self.assertTrue(any(r.get("skipped") for r in res))
            m2.stop_all()

    def test_start_clears_desired_stopped(self):
        with mock.patch("transports.napcat.NapcatTransport", FakeHost):
            self.mgr.start("111")
            self.mgr.stop("111")
            self.mgr.start("111")           # 用户重新启动 → 清掉标记
            self.assertFalse(self.mgr.desired_stopped("111"))

            m2 = self._new_manager()
            with mock.patch("transports.napcat.NapcatTransport", FakeHost):
                m2.start_all()
            self.assertEqual("running", m2.get("111").state)
            m2.stop_all()

    def test_stop_all_shutdown_does_not_mark_stopped(self):
        """进程退出时的 stop_all 只是关服，不能记成「用户主动停止」。"""
        with mock.patch("transports.napcat.NapcatTransport", FakeHost):
            self.mgr.start("111")
            self.mgr.stop_all()
            self.assertFalse(self.mgr.desired_stopped("111"))

            m2 = self._new_manager()
            with mock.patch("transports.napcat.NapcatTransport", FakeHost):
                m2.start_all()
            self.assertEqual("running", m2.get("111").state)
            m2.stop_all()

    def test_stop_on_already_stopped_records_desired(self):
        """账号本来就是 stopped（例如旧版本留下的）→ 显式 stop 也要记下来。"""
        with mock.patch("transports.napcat.NapcatTransport", FakeHost):
            self.mgr.stop("222")             # 没 start 过 → already
            self.assertTrue(self.mgr.desired_stopped("222"))
            m2 = self._new_manager()
            with mock.patch("transports.napcat.NapcatTransport", FakeHost):
                m2.start_all()
            self.assertEqual("stopped", m2.get("222").state)
            m2.stop_all()


if __name__ == "__main__":
    unittest.main()
