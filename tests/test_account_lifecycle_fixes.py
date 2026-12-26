"""2026-12-26 审查修复回归：多账号生命周期 / 纯官方发送 / 调试发送。

覆盖：
- 纯官方单通道 install_global=True → 账号级 utils.ws / utils.api 发送后端装上并在 stop 时清掉
- stop 时在 use_account(rt.account) 上下文里清理（之前清的是默认上下文 → 旧路由残留）
- --accounts 白名单在 rescan 后仍生效
- 启动失败回滚：关 store / 清插件 / 状态 error
- 调试发送：切群聊↔私聊清旧目标（源码断言）；auto 官方失败 → 回退 NapCat
"""
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WEB = os.path.join(ROOT, "web")
if WEB not in sys.path:
    sys.path.insert(0, WEB)

import web.api as api  # noqa: E402
from app.account_manager import AccountManager  # noqa: E402
from utils.account import use_account  # noqa: E402
import utils.api as uapi  # noqa: E402
import utils.ws as uws  # noqa: E402


class _FakeNapcat:
    def __init__(self, url, on_event=None, *, store=None, **kw):
        pass

    def start(self):
        pass

    def stop(self):
        pass


class _InstallingOfficial:
    """模拟 OfficialTransport：install_global=True 时装账号级 ws 发送 + http 后端。"""
    made = []

    def __init__(self, root, on_event=None, *, store=None, load_plugins=True,
                 install_global=True, runtime_factory=None, **kw):
        self.install_global = install_global
        _InstallingOfficial.made.append(self)

    def start(self):
        if self.install_global:
            uws.set_ws(object())
            uapi.set_http_backend(lambda *a, **k: None)

    def stop(self):
        pass


class _Base(unittest.TestCase):
    def setUp(self):
        _InstallingOfficial.made = []
        self.tmp = tempfile.TemporaryDirectory(prefix="acct-life-")
        self.root = self.tmp.name
        os.makedirs(os.path.join(self.root, "plugins"), exist_ok=True)
        os.makedirs(os.path.join(self.root, "data"), exist_ok=True)
        self.mgr = AccountManager(self.root)

    def tearDown(self):
        try:
            self.mgr.stop_all()
        except Exception:
            pass
        self.tmp.cleanup()

    def _mk(self, qq, **cfg):
        d = os.path.join(self.root, "accounts", qq)
        os.makedirs(os.path.join(d, "data"), exist_ok=True)
        base = {"BOT_NAME": qq, "BOT_QQ": qq, "MASTER_QQ": ["1"], "PLUGINS": []}
        base.update(cfg)
        with open(os.path.join(d, "config.json"), "w", encoding="utf-8") as f:
            json.dump(base, f, ensure_ascii=False)


class OfficialOnlySendTest(_Base):
    def test_install_global_installs_account_send_backend_and_stop_clears(self):
        self._mk("444", TRANSPORTS=["official"], PLATFORM="qq_official",
                 QQ_APP_ID="app1", QQ_APP_SECRET="sec1")
        self.mgr.load()
        rt = self.mgr.get("444")
        with mock.patch("transports.official.OfficialTransport", _InstallingOfficial):
            r = self.mgr.start("444")
        self.assertTrue(r["ok"], r)
        self.assertTrue(_InstallingOfficial.made[-1].install_global)
        with use_account(rt.account):
            self.assertIsNotNone(uws.get_ws(), "纯官方要装账号级 ws 发送后端（统一发送接口）")
            self.assertIsNotNone(uapi._st().http_backend)
        self.mgr.stop("444")
        with use_account(rt.account):
            self.assertIsNone(uws.get_ws())
            self.assertIsNone(uapi._st().http_backend)


class StopContextCleanupTest(_Base):
    def test_stop_clears_only_this_accounts_router(self):
        self._mk("111")
        self._mk("222")
        self.mgr.load()
        rt1 = self.mgr.get("111")
        rt2 = self.mgr.get("222")
        rt1.state = "running"
        rt2.state = "running"
        with use_account(rt1.account):
            uapi.set_send_router(object())
            uapi.set_http_backend(object())
            uapi.set_prefer_handler(object())
            uws.set_ws(object())
        with use_account(rt2.account):
            uapi.set_send_router(object())
            uws.set_ws(object())

        self.mgr.stop("111")

        with use_account(rt1.account):
            self.assertIsNone(uapi._st().send_router, "stop 要在该账号上下文里清路由")
            self.assertIsNone(uapi._st().http_backend)
            self.assertIsNone(uapi._st().prefer_handler)
            self.assertIsNone(uws.get_ws())
        with use_account(rt2.account):
            self.assertIsNotNone(uapi._st().send_router, "不能误清别的账号")
            self.assertIsNotNone(uws.get_ws())


class WhitelistRescanTest(_Base):
    def test_accounts_whitelist_survives_rescan(self):
        self._mk("111")
        self._mk("222")
        self.mgr.set_allowed_accounts(["111"])
        self.mgr.load()
        self.assertEqual(list(self.mgr.runtimes), ["111"])
        self._mk("333")
        r = self.mgr.rescan()
        self.assertNotIn("333", r["added"], "--accounts 白名单要过滤 rescan 新发现")
        self.assertNotIn("333", self.mgr.runtimes)
        self.assertNotIn("222", self.mgr.runtimes)


class StartRollbackTest(_Base):
    def test_failed_start_closes_store_and_clears_plugins(self):
        self._mk("111")
        self.mgr.load()
        closed = []

        class FakeStore:
            def start(self):
                return True

            def close(self):
                closed.append(1)

        with mock.patch("core.store.MessageStore.from_instance", return_value=FakeStore()), \
                mock.patch("transports.napcat.NapcatTransport", side_effect=RuntimeError("boom")):
            r = self.mgr.start("111")
        self.assertFalse(r["ok"])
        rt = self.mgr.get("111")
        self.assertEqual(rt.state, "error")
        self.assertIsNone(rt.store)
        self.assertEqual(len(closed), 1, "失败回滚要关掉已打开的 store")
        self.assertEqual(rt.plugin_names, [])
        self.assertEqual(rt.plugin_handlers, [])


class DebugFallbackTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="dbg-fb-")
        self.root = self.tmp.name
        os.makedirs(os.path.join(self.root, "data"), exist_ok=True)
        with open(os.path.join(self.root, "config.json"), "w", encoding="utf-8") as f:
            json.dump({"QQ_APP_ID": "app1"}, f)
        self._old_bots = api.BOTS
        api.BOTS = {"900001": {"name": "双端测试", "qq": "900001", "dir": self.root,
                               "screen": "x", "master": "", "platform": "onebot_v11",
                               "mode": "dual", "napcat_port": 3000}}
        self.client = api.app.test_client()
        with self.client.session_transaction() as s:
            s["authenticated"] = True
            s["allowed"] = "*"
            s["role"] = "master"
        self.h = {"X-Requested-With": "XMLHttpRequest"}

    def tearDown(self):
        api.BOTS = self._old_bots
        self.tmp.cleanup()

    def _post(self, channel="auto"):
        return self.client.post("/api/bot/900001/debug-send", headers=self.h,
                                json={"mode": "group", "target": "123", "text": "hi",
                                      "channel": channel})

    def test_auto_falls_back_to_napcat_when_official_fails(self):
        with mock.patch.object(api, "_debug_send_via_official",
                               return_value={"ok": False, "error": "官方挂了"}) as off, \
                mock.patch.object(api, "_debug_send_via_napcat",
                                  return_value={"ok": True, "message_id": "1"}) as nap:
            d = self._post("auto").get_json()
        self.assertTrue(d["ok"], d)
        self.assertEqual(d.get("channel"), "napcat")
        self.assertEqual(d.get("fallback_from"), "official")
        off.assert_called_once()
        nap.assert_called_once()

    def test_auto_uses_official_when_ok(self):
        with mock.patch.object(api, "_debug_send_via_official",
                               return_value={"ok": True, "message_id": "9"}) as off, \
                mock.patch.object(api, "_debug_send_via_napcat") as nap:
            d = self._post("auto").get_json()
        self.assertTrue(d["ok"])
        self.assertEqual(d.get("channel"), "official")
        nap.assert_not_called()

    def test_explicit_official_no_credentials_is_400(self):
        d2 = os.path.join(self.root, "noapp")
        os.makedirs(d2, exist_ok=True)
        with open(os.path.join(d2, "config.json"), "w", encoding="utf-8") as f:
            json.dump({}, f)
        api.BOTS["900002"] = {"name": "普通", "qq": "900002", "dir": d2,
                              "screen": "y", "master": "", "platform": "onebot_v11",
                              "mode": "napcat", "napcat_port": 3000}
        r = self.client.post("/api/bot/900002/debug-send", headers=self.h,
                             json={"mode": "group", "target": "123", "text": "hi",
                                   "channel": "official"})
        self.assertEqual(r.status_code, 400)


class DebugModeSwitchClearsTargetTest(unittest.TestCase):
    def test_syncmode_clears_target_when_mode_changes(self):
        with open(os.path.join(WEB, "panel", "index.html"), encoding="utf-8") as f:
            idx = f.read()
        i = idx.find("function syncMode()")
        j = idx.find("if (modeEl)", i)
        blk = idx[i:j]
        self.assertIn("_lastMode", blk)
        self.assertIn("targetEl.value = ''", blk)
        self.assertIn("classList.remove('on')", blk)


if __name__ == "__main__":
    unittest.main()
