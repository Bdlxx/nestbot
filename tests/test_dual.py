"""双接入组装器的离线测试：sender 构造 / 官方 markdown 段路由。

不启动真实 WS/网关；只验证 `DualHost._send_napcat / _send_official` 拼的 OneBot 动作。
"""

import json
import os
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import utils.api  # noqa: E402
from transports.dual import DualHost  # noqa: E402

CFG = {
    "BOT_QQ": 740979632,
    "WS_URL": "ws://127.0.0.1:9/?access_token=x",
    "QQ_AUTOBIND_SELF_QQ": "4016403846",
    "PRIMARY_GROUPS": ["315471269"],
    "PRIMARY": {"lease_ttl": 120},
    "DELIVERY": {"gap_sec": 0, "allow_degrade": True},
}


class FakeShim:
    def __init__(self):
        self.requests = []
        self.bot_id = "bot-1"

    def send(self, raw):
        self.requests.append(json.loads(raw))
        return True


class DualSenderTest(unittest.TestCase):
    def setUp(self):
        utils.api._SENT_ROUTES.clear()
        utils.api.set_delete_handler(None)
        self.tmp = tempfile.TemporaryDirectory()
        os.makedirs(os.path.join(self.tmp.name, "data"), exist_ok=True)
        self.host = DualHost(self.tmp.name, lambda _e: None, store=None,
                             get_config=lambda k, d=None: CFG.get(k, d),
                             log=lambda _m: None)
        self.napcat_calls = []
        self.host.napcat.request = lambda action, params, echo=None: (
            self.napcat_calls.append((action, params, echo)) or True)

    def tearDown(self):
        self.tmp.cleanup()

    def _event(self, mt="group"):
        return {"post_type": "message", "message_type": mt, "group_id": 315471269,
                "user_id": 2840771765, "message_id": 1}

    def test_napcat_text_action(self):
        ok = self.host._send_napcat(self._event(), [{"type": "text", "data": {"text": "hi"}}])
        self.assertTrue(ok)
        action, params, echo = self.napcat_calls[0]
        self.assertEqual(action, "send_group_msg")
        self.assertEqual(params["group_id"], 315471269)
        self.assertTrue(echo)

    def test_napcat_forward_action(self):
        seg = {"type": "forward", "data": {"messages": [{"type": "node", "data": {}}]}}
        self.host._send_napcat(self._event(), [seg])
        action, params, _ = self.napcat_calls[0]
        self.assertEqual(action, "send_group_forward_msg")
        self.assertEqual(params["messages"], seg["data"]["messages"])

    def test_napcat_on_ok_via_echo(self):
        got = []
        self.host._send_napcat(self._event(), [{"type": "text", "data": {"text": "hi"}}],
                               on_ok=got.append)
        echo = self.napcat_calls[0][2]
        utils.api.handle_ws_echo({"echo": echo, "status": "ok", "retcode": 0,
                                  "data": {"message_id": 7}})
        self.assertEqual(got[0]["data"]["message_id"], 7)

    def test_napcat_send_records_route_and_recall(self):
        self.host.napcat.request = lambda action, params, echo=None: (
            self.napcat_calls.append((action, params, echo)) or True)
        utils.api.set_delete_handler(self.host.delete_message)
        self.host._send_napcat(self._event(), [{"type": "text", "data": {"text": "x"}}])
        echo = self.napcat_calls[0][2]
        utils.api.handle_ws_echo({"echo": echo, "status": "ok", "retcode": 0,
                                  "data": {"message_id": 901}})
        self.assertTrue(utils.api.ws_delete_msg(901))
        self.assertEqual(self.napcat_calls[-1][0], "delete_msg")
        self.assertEqual(self.napcat_calls[-1][1]["message_id"], "901")

    def test_official_send_records_route_and_recall(self):
        shim = FakeShim()
        self.host.official.runtime.shim = shim
        utils.api.set_delete_handler(self.host.delete_message)
        self.host._send_official(self._event(), [{"type": "text", "data": {"text": "x"}}])
        echo = shim.requests[0]["echo"]
        utils.api.handle_ws_echo({"echo": echo, "status": "ok", "retcode": 0,
                                  "data": {"message_id": "mid-9"}})
        self.assertTrue(utils.api.ws_delete_msg("mid-9"))
        self.assertEqual(shim.requests[-1]["action"], "delete_msg")
        self.assertEqual(shim.requests[-1]["params"]["message_id"], "mid-9")

    def test_unknown_message_falls_back_to_global_ws(self):
        sent = []

        class WS:
            def send(self, raw):
                sent.append(json.loads(raw))

        old = utils.ws.ws if hasattr(utils, "ws") else None
        import utils.ws as _uws
        prev = _uws.ws
        _uws.ws = WS()
        try:
            # 没有路由记录 → 旧行为：delete_msg 走全局 ws
            import utils.api as _api
            _api.ws_delete_msg(12345)
            self.assertEqual(sent[0]["action"], "delete_msg")
        finally:
            _uws.ws = prev

    def test_official_markdown_segment(self):
        shim = FakeShim()
        self.host.official.runtime.shim = shim
        ok = self.host._send_official(self._event(), [
            {"type": "markdown", "data": {"content": "# hi", "keyboard": {"content": {"rows": []}}}}])
        self.assertTrue(ok)
        req = shim.requests[0]
        self.assertEqual(req["action"], "send_group_msg")
        self.assertEqual(req["params"]["message"][0]["type"], "markdown")

    def test_official_on_ok_via_echo(self):
        shim = FakeShim()
        self.host.official.runtime.shim = shim
        got = []
        self.host._send_official(self._event(), [{"type": "text", "data": {"text": "hi"}}],
                                 on_ok=got.append)
        echo = shim.requests[0]["echo"]
        utils.api.handle_ws_echo({"echo": echo, "status": "ok", "retcode": 0,
                                  "data": {"message_id": 8}})
        self.assertEqual(got[0]["data"]["message_id"], 8)


class DispatcherPolicyTest(unittest.TestCase):
    def _dispatcher(self, groups=()):
        from core.dispatch import Dispatcher
        return Dispatcher([lambda _e: True], store=None, self_ids={"740979632"},
                          official_groups=groups, log=lambda _m: None)

    def _ev(self, mid, text="hi"):
        return {"time": 1800000000, "post_type": "message", "message_type": "group",
                "group_id": 315471269, "user_id": 2840771765, "message_id": mid,
                "message": [{"type": "text", "data": {"text": text}}],
                "raw_message": text, "sender": {"nickname": "t"}}

    def test_configured_group_official_primary_even_if_napcat_first(self):
        d = self._dispatcher(groups=("315471269",))
        r1 = d.submit("napcat", self._ev(1))
        r2 = d.submit("official", self._ev(2))
        self.assertFalse(r1["dispatched"])
        self.assertTrue(r2["dispatched"])

    def test_official_only_group_official_primary(self):
        d = self._dispatcher()
        r = d.submit("official", self._ev(1))
        self.assertTrue(r["dispatched"])

    def test_dual_group_without_config_stays_napcat_primary(self):
        d = self._dispatcher()
        r1 = d.submit("napcat", self._ev(1))
        r2 = d.submit("official", self._ev(2))
        self.assertTrue(r1["dispatched"])
        self.assertFalse(r2["dispatched"])


if __name__ == "__main__":
    unittest.main()
