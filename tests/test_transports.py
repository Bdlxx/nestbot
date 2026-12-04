"""transport 边界（P0）离线测试：不联网、不需要 NapCat / 官方凭据。

覆盖：
- NapCat transport：事件回调、echo 回执不外送、坏 JSON 不打断连接、发送请求、断连清理
- Official transport：与统一接口对齐（生命周期 / online / 能力 / 外部 on_event 钩子）
- Capabilities：未知能力按不支持处理

跑法：python3 -m unittest tests.test_transports -v
"""

import json
import os
import sys
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import utils.api  # noqa: E402
import utils.ws  # noqa: E402
from transports.base import Capabilities, Transport  # noqa: E402
from transports.napcat import NapcatTransport  # noqa: E402
from transports.official import OfficialTransport  # noqa: E402


class FakeStore:
    """记录 transport 交给消息库的东西，代替真实 SQLite。"""

    def __init__(self):
        self.inbound = []
        self.wrapped = []

    def record_inbound(self, transport, event):
        self.inbound.append((transport, event))

    def wrap_ws(self, ws, transport):
        self.wrapped.append((ws, transport))
        return ws


class FakeApp:
    """替代 websocket.WebSocketApp：run_forever 时立刻 on_open，send 记下来。"""

    def __init__(self, url, on_open=None, on_message=None, on_error=None, on_close=None):
        self.url = url
        self.on_open = on_open
        self.on_message = on_message
        self.on_error = on_error
        self.on_close = on_close
        self.sent = []
        self.closed = False

    def run_forever(self, reconnect=5):
        self.on_open(self)

    def send(self, data):
        self.sent.append(data)

    def close(self):
        self.closed = True
        if self.on_close:
            self.on_close(self, 1000, "bye")


def _group_event(text="你好"):
    return {
        "time": 1700000000,
        "self_id": 10001,
        "post_type": "message",
        "message_type": "group",
        "group_id": 315471269,
        "user_id": 2840771765,
        "message_id": 42,
        "raw_message": text,
        "message": [{"type": "text", "data": {"text": text}}],
        "sender": {"user_id": 2840771765, "nickname": "tester"},
    }


class NapcatTransportTest(unittest.TestCase):
    def setUp(self):
        self._orig_ws = utils.ws.ws
        utils.ws.ws = None
        self.events = []
        self.apps = []

        def factory(url, **kwargs):
            app = FakeApp(url, **kwargs)
            self.apps.append(app)
            return app

        self.transport = NapcatTransport(
            "ws://127.0.0.1:1/?access_token=test",
            self.events.append,
            reconnect_sec=0,
            app_factory=factory,
            log=lambda _m: None,
        )

    def tearDown(self):
        self.transport.stop()
        utils.ws.ws = self._orig_ws

    def test_start_installs_global_ws_and_online(self):
        self.transport.start()
        app = self.apps[0]
        self.assertTrue(app.closed is False)
        self.assertTrue(self.transport.online)
        self.assertIs(utils.ws.ws, app)
        self.assertIs(self.transport.ws, app)

    def test_event_is_forwarded_to_handler(self):
        self.transport.start()
        event = _group_event()
        self.apps[0].on_message(self.apps[0], json.dumps(event, ensure_ascii=False))
        self.assertEqual(self.events, [event])

    def test_echo_goes_to_api_callback_not_event_handler(self):
        self.transport.start()
        got = []
        event = _group_event("hi")
        # 发送日志会去查群名（HTTP）；测试里关掉，避免碰真实 NapCat
        with mock.patch("utils.log.log_msg_event"), \
             mock.patch("utils.log.bot_name", return_value="test"):
            utils.api.ws_send(event, "hi", on_ok=got.append, echo="echo-test")
        # ws_send 通过全局 ws 发出（与线上同一条路）
        self.assertTrue(self.apps[0].sent)

        self.apps[0].on_message(
            self.apps[0],
            json.dumps({"echo": "echo-test", "status": "ok", "retcode": 0,
                        "data": {"message_id": 7}}),
        )
        self.assertEqual(got, [{"echo": "echo-test", "status": "ok", "retcode": 0,
                                "data": {"message_id": 7}}])
        self.assertEqual(self.events, [])

    def test_bad_json_does_not_reach_handler(self):
        self.transport.start()
        self.apps[0].on_message(self.apps[0], "{not-json")
        self.assertEqual(self.events, [])

    def test_non_dict_payload_is_ignored(self):
        self.transport.start()
        self.apps[0].on_message(self.apps[0], json.dumps([1, 2, 3]))
        self.assertEqual(self.events, [])

    def test_request_sends_onebot_action(self):
        self.transport.start()
        ok = self.transport.request(
            "send_group_msg", {"group_id": 315471269, "message": "hi"}, echo="e-1")
        self.assertTrue(ok)
        payload = json.loads(self.apps[0].sent[-1])
        self.assertEqual(payload["action"], "send_group_msg")
        self.assertEqual(payload["params"]["group_id"], 315471269)
        self.assertEqual(payload["echo"], "e-1")

    def test_stop_closes_and_clears_global(self):
        self.transport.start()
        app = self.apps[0]
        self.transport.stop()
        self.assertTrue(app.closed)
        self.assertFalse(self.transport.online)
        self.assertIsNone(utils.ws.ws)
        self.assertIsNone(self.transport.ws)

    def test_store_receives_inbound_and_wraps_ws(self):
        store = FakeStore()
        apps = []

        def factory(url, **kwargs):
            app = FakeApp(url, **kwargs)
            apps.append(app)
            return app

        transport = NapcatTransport(
            "ws://127.0.0.1:1/?access_token=x", self.events.append,
            reconnect_sec=0, app_factory=factory, store=store, log=lambda _m: None)
        transport.start()
        self.addCleanup(transport.stop)
        self.assertEqual(store.wrapped[0][1], "napcat")
        event = _group_event()
        apps[0].on_message(apps[0], json.dumps(event))
        self.assertEqual(store.inbound, [("napcat", event)])
        # API 回执不进消息库
        apps[0].on_message(apps[0], json.dumps({"echo": "e", "status": "ok", "retcode": 0}))
        self.assertEqual(len(store.inbound), 1)
        self.assertEqual(self.events, [event])

    def test_capabilities(self):
        caps = self.transport.capabilities()
        self.assertTrue(caps.supports("forward"))
        self.assertTrue(caps.supports("video"))
        self.assertTrue(caps.supports("member_list"))
        self.assertFalse(caps.supports("markdown"))
        self.assertFalse(caps.supports("ark_send"))


class FakeRuntime:
    def __init__(self, instance_dir):
        self.dir = instance_dir
        self.started = False
        self.stopped = False
        self._online = False
        self.on_event = None
        self.shim = mock.Mock(bot_id="bot-1")

        class _Cfg:
            app_id = "102000000"

        self.official = _Cfg()

    def start(self):
        self.started = True
        self._online = True

    def stop(self):
        self.stopped = True
        self._online = False


class OfficialTransportTest(unittest.TestCase):
    def _make(self, on_event=None, store=None):
        return OfficialTransport(
            ROOT, on_event=on_event, store=store, runtime_factory=FakeRuntime)

    def test_lifecycle_and_online(self):
        transport = self._make()
        self.assertFalse(transport.online)
        transport.start()
        self.assertTrue(transport.runtime.started)
        self.assertTrue(transport.online)
        transport.stop()
        self.assertTrue(transport.runtime.stopped)
        self.assertFalse(transport.online)

    def test_external_handler_is_installed(self):
        got = []
        transport = self._make(on_event=got.append)
        self.assertEqual(transport.runtime.on_event, got.append)

    def test_without_handler_runtime_keeps_own_dispatch(self):
        transport = self._make()
        self.assertIsNone(transport.runtime.on_event)

    def test_store_is_installed_on_runtime(self):
        store = FakeStore()
        transport = self._make(store=store)
        self.assertIs(transport.runtime.store, store)

    def test_capabilities(self):
        caps = self._make().capabilities()
        self.assertTrue(caps.supports("markdown"))
        self.assertTrue(caps.supports("card_tuwen"))
        self.assertFalse(caps.supports("forward"))
        self.assertFalse(caps.supports("member_list"))

    def test_health(self):
        transport = self._make()
        health = transport.health()
        self.assertEqual(health["transport"], "official")
        self.assertEqual(health["app_id"], "102000000")
        self.assertFalse(health["online"])


class BaseTransportTest(unittest.TestCase):
    def test_unknown_capability_is_false(self):
        self.assertFalse(Capabilities().supports("whatever"))

    def test_send_delegates_to_utils_api(self):
        transport = Transport()
        with mock.patch("utils.api.send_message", return_value="ok") as send:
            self.assertEqual(transport.send({"message_type": "group"}, "hi"), "ok")
            send.assert_called_once_with({"message_type": "group"}, "hi")

    def test_health_shape(self):
        self.assertEqual(Transport().health(), {"transport": "base", "online": False})


if __name__ == "__main__":
    unittest.main()
