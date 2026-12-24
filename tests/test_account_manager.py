"""AccountManager / 控制口 / accountctl 的测试（假 transport，不联网）。"""
import json
import os
import socket
import tempfile
import unittest
from unittest import mock

from app.account_manager import AccountControlServer, AccountManager


class FakeHost:
    made = []

    def __init__(self, url, on_event=None, *, store=None, **kw):
        self.url = url
        self.on_event = on_event
        self.store = store
        self.started = False
        self.stopped = False
        FakeHost.made.append(self)

    def start(self):
        self.started = True

    def stop(self):
        self.stopped = True


class AccountManagerTest(unittest.TestCase):
    def setUp(self):
        FakeHost.made = []
        self.tmp = tempfile.TemporaryDirectory(prefix="acctmgr-")
        self.root = self.tmp.name
        self.plugins = os.path.join(self.root, "plugins")
        os.makedirs(self.plugins)
        with open(os.path.join(self.plugins, "counter.py"), "w", encoding="utf-8") as f:
            f.write("import utils.config as _c\nNAME = _c.get_config('BOT_NAME')\nn = 0\n"
                    "def handle(ev):\n    global n\n    n += 1\n    return n\n")
        self.mk("111", {"BOT_NAME": "甲", "PLUGINS": ["counter"]})
        self.mk("222", {"BOT_NAME": "乙", "PLUGINS": ["counter"]})
        self.mgr = AccountManager(self.root)
        self.mgr.load()

    def tearDown(self):
        try:
            self.mgr.stop_all()
        except Exception:
            pass
        self.tmp.cleanup()

    def mk(self, qq, cfg):
        d = os.path.join(self.root, "accounts", qq)
        os.makedirs(os.path.join(d, "data"), exist_ok=True)
        with open(os.path.join(d, "config.json"), "w", encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False)

    def test_load_discovers_accounts(self):
        self.assertEqual([rt.account.qq for rt in self.mgr.runtimes.values()], ["111", "222"])
        self.assertEqual("甲", self.mgr.get("111").account.name)

    def test_start_stop_restart_with_fake_transport(self):
        with mock.patch("transports.napcat.NapcatTransport", FakeHost):
            r = self.mgr.start("111")
            self.assertTrue(r["ok"], r)
            rt = self.mgr.get("111")
            self.assertEqual("running", rt.state)
            self.assertIn("counter", rt.plugin_names)
            h = FakeHost.made[-1]
            self.assertTrue(h.started)
            # dispatch 带账号上下文：插件模块读到的 NAME 是该账号的
            rt.dispatch({"post_type": "message", "message_type": "private",
                         "user_id": 1, "message": []})
            self.assertEqual(1, rt.plugins["counter"].n)      # dispatch 走了插件链（账号上下文）
            self.assertEqual("甲", rt.plugins["counter"].NAME)
            # 账号 222 不受影响（未启动）
            self.assertEqual("stopped", self.mgr.get("222").state)

            r = self.mgr.stop("111")
            self.assertTrue(r["ok"])
            self.assertEqual("stopped", rt.state)
            self.assertTrue(h.stopped)

            r = self.mgr.restart("111")
            self.assertTrue(r["ok"], r)
            self.assertEqual("running", rt.state)
            self.assertEqual(0, rt.plugins["counter"].n)      # 重新加载 → 状态重置

    def test_control_socket_roundtrip(self):
        with mock.patch("transports.napcat.NapcatTransport", FakeHost):
            sock_path = os.path.join(self.root, "ctl.sock")
            srv = AccountControlServer(self.mgr, sock_path)
            srv.start()
            try:
                def call(req):
                    if hasattr(socket, "AF_UNIX"):
                        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                        addr = sock_path
                    else:
                        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                        with open(sock_path + ".port", encoding="utf-8") as pf:
                            addr = ("127.0.0.1", int(pf.read().strip()))
                    s.settimeout(5)
                    s.connect(addr)
                    s.sendall((json.dumps(req) + "\n").encode())
                    data = s.recv(65536)
                    s.close()
                    return json.loads(data.decode())
                r = call({"cmd": "list"})
                self.assertTrue(r["ok"])
                self.assertEqual(2, len(r["accounts"]))
                r = call({"cmd": "start", "qq": "111"})
                self.assertTrue(r["ok"], r)
                self.assertEqual("running", self.mgr.get("111").state)
                r = call({"cmd": "stop", "qq": "111"})
                self.assertTrue(r["ok"])
                self.assertFalse(call({"cmd": "nope"})["ok"])
            finally:
                srv.stop()


if __name__ == "__main__":
    unittest.main()
