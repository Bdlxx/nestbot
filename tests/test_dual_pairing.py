# -*- coding: utf-8 -*-
"""双源消息配对：官方未绑定事件被 gate 拦下时，也要能进本地 openid↔QQ 配对。"""
import os
import shutil
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

import utils.log as _ulog
from utils.account import Account, current_account_optional, use_account

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from core.dispatch import Dispatcher  # noqa: E402
from platforms.qq_official import QQOfficialRuntime  # noqa: E402

NOW = 1_800_000_000


def _event(text, *, uid, mid=1, ts=NOW):
    return {"time": ts, "self_id": 740979632, "post_type": "message",
            "message_type": "group", "group_id": 901287155, "user_id": uid,
            "message_id": mid, "message": [{"type": "text", "data": {"text": text}}],
            "raw_message": text,
            "sender": {"user_id": uid, "nickname": "tester", "card": "测试甲"}}


class ObserveIdentityTest(unittest.TestCase):
    def test_both_orders_pair_only_via_dispatcher_traffic(self):
        for official_first in (True, False):
            seen = []
            handled = []
            d = Dispatcher([lambda e: handled.append(e) or True],
                           store=None, log=lambda _m: None,
                           on_identity=lambda off, nc, sid: seen.append((off, nc, sid)))
            off = _event("同一句话", uid="OPENID_ABC")
            nap = _event("同一句话", uid=2840771765, mid=2)
            if official_first:
                self.assertFalse(d.observe_identity("official", off))
                d.submit("napcat", nap)
                self.assertEqual(len(handled), 1)       # 只处理 NapCat 这条
            else:
                d.submit("napcat", nap)
                self.assertTrue(d.observe_identity("official", off))
                self.assertEqual(len(handled), 1)       # observe 不把官方事件投给插件
            self.assertEqual(seen, [("openid:OPENID_ABC", "qq:2840771765", "qq:901287155")])

    def test_observe_does_not_count_as_dispatch(self):
        d = Dispatcher([lambda e: True], store=None, log=lambda _m: None,
                       on_identity=lambda *a: None)
        d.observe_identity("official", _event("同一句话", uid="OPENID_ABC"))
        self.assertEqual(d.stats()["events"], 0)
        self.assertEqual(d.stats()["dispatched"], 0)


class OfficialGatePairingTest(unittest.TestCase):
    """走真实的 _dispatch → _apply_binding → observer → gate → on_event 路径。"""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="dual-pair-fix-")
        self.r = QQOfficialRuntime(self.tmp)
        self.r._remember_group = lambda *a, **k: None     # 测试不打本地 NapCat HTTP
        self._orig_log_event = _ulog.log_msg_event        # 也不让接收入库日志查群名
        _ulog.log_msg_event = lambda *a, **k: None
        self.got = []
        self.r.on_event = self.got.append
        self.handled = []
        self.seen = []
        self.r.bindings.bind_group("GOPEN", "901287155", "测试群")
        self.d = Dispatcher([lambda e: self.handled.append(e) or True],
                            store=None, log=lambda _m: None,
                            on_identity=self._bind)
        self.r.identity_observer = lambda ev: self.d.observe_identity("official", ev)

    def tearDown(self):
        _ulog.log_msg_event = self._orig_log_event
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _bind(self, off, nc, sid):
        self.seen.append((off, nc, sid))
        self.r.bind_identity(off.split(":", 1)[-1], nc.split(":", 1)[-1], sid=sid)

    def test_unbound_official_message_pairs_then_original_is_released(self):
        # 先到的是普通机器人侧：同一群、同一文本、同一秒。
        self.d.submit("napcat", _event("同一句话", uid=2840771765))
        payload = {"id": "MID1", "content": "同一句话", "timestamp": NOW,
                   "group_openid": "GOPEN",
                   "author": {"member_openid": "UOPEN", "username": "小明",
                              "member_nickname": "小明"}}
        self.r._dispatch("GROUP_AT_MESSAGE_CREATE", payload, "PID1")

        self.assertEqual(self.seen, [("openid:UOPEN", "qq:2840771765", "qq:901287155")])
        self.assertEqual((self.r.bindings.get_user("UOPEN") or {}).get("qq"), "2840771765")
        # 配对成功后 gate 不再发提醒，原始官方消息被放行且事件已是 QQ 身份。
        self.assertEqual(self.r._bind_codes, {})
        self.assertEqual(len(self.got), 1)
        self.assertEqual(self.got[0]["user_id"], "2840771765")
        self.assertEqual(self.got[0]["_qq_official"]["user_openid"], "UOPEN")
        self.assertEqual(len(self.handled), 1)            # 官方放行后按 dedupe_key 合回同一条

    def test_after_unbind_auto_pairing_stays_off(self):
        self.r.bindings.bind_user("UOPEN", "2840771765")
        self.assertTrue(self.r.bindings.unbind_user("UOPEN"))   # /解绑QQ
        self.d.submit("napcat", _event("同一句话", uid=2840771765))
        payload = {"id": "MID2", "content": "同一句话", "timestamp": NOW,
                   "group_openid": "GOPEN",
                   "author": {"member_openid": "UOPEN", "username": "小明",
                              "member_nickname": "小明"}}
        with mock.patch.object(self.r, "_reply_binding") as rb:
            self.r._dispatch("GROUP_AT_MESSAGE_CREATE", payload, "PID2")
        self.assertEqual(self.seen, [], "解绑后不应该再做自动配对")
        self.assertIsNone(self.r.bindings.get_user("UOPEN"))
        self.assertEqual(self.got, [])
        self.assertTrue(rb.called)
        self.assertFalse(rb.call_args.kwargs.get("need_user"))
        self.assertIn("自动绑定已暂停", rb.call_args.args[1])


class VerifiedRebindTest(unittest.TestCase):
    """QQ 官方换了同一个 QQ 的 openid 时，验证过的自动绑定应接管旧记录。"""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="dual-rebind-")
        self.r = QQOfficialRuntime(self.tmp)
        self.r.bindings.bind_group("GOPEN", "901287155", "测试群")
        self.r.bindings.bind_user("OLDOPENID", "2840771765", "旧")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_true_at_verified_bind_replaces_old_openid(self):
        self.r._cfg["QQ_AUTOBIND_SELF_QQ"] = "4016403846"
        self.r._bind_codes[("GOPEN", "UOPEN")] = ("ABCD23", time.time() + 300)
        self.r.observe_napcat_event({
            "post_type": "message", "message_type": "group",
            "user_id": "4016403846", "group_id": "901287155",
            "message": [{"type": "markdown", "data": {"content": "..." }},
                        {"type": "at", "data": {"qq": "2840771765"}},
                        {"type": "text", "data": {"text": "\n绑定码：ABCD23"}}],
        })
        self.assertEqual((self.r.bindings.get_user("UOPEN") or {}).get("qq"), "2840771765")
        self.assertIsNone(self.r.bindings.get_user("OLDOPENID"))

    def test_dual_pairing_verified_bind_replaces_old_openid(self):
        self.assertTrue(self.r.bind_identity("UOPEN", "2840771765"))
        self.assertEqual((self.r.bindings.get_user("UOPEN") or {}).get("qq"), "2840771765")
        self.assertIsNone(self.r.bindings.get_user("OLDOPENID"))


class RecallTimerContextTest(unittest.TestCase):
    """Timer 线程必须继承账号上下文，否则 sent_routes 找不到 → 撤回失败。"""

    def test_recall_timer_runs_in_account_context(self):
        acct = Account("740979632", tempfile.mkdtemp(prefix="recall-ctx-"))
        got = []
        ev = threading.Event()

        def fake_safe_recall(mid):
            got.append((str(mid), current_account_optional()))
            ev.set()

        with mock.patch.object(QQOfficialRuntime, "_safe_recall", fake_safe_recall):
            with use_account(acct):
                QQOfficialRuntime._recall_on_ok(0)({"message_id": "M1"})
            self.assertTrue(ev.wait(2.5), "延迟撤回根本没跑")
        self.assertEqual(got[0][0], "M1")
        self.assertIs(got[0][1], acct)


if __name__ == "__main__":
    unittest.main()
