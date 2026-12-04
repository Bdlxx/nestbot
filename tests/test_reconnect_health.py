"""重连退避 / 健康信息 / 网关静默判定（2026-12-04，对应审查 S1-8、S1-2）。

- S1-8：NapCat 原来是 `run_forever(reconnect=5)` 固定间隔，协议端重启时无退避、
  日志刷屏、可能被对端限流。现在外层自己循环：1→2→4→8→16→30。
- S1-2：官方网关只发心跳、不看"有没有收到帧"，半开连接会永久显示在线。

跑法：python -m unittest tests.test_reconnect_health -v
"""

import threading
import time
import unittest

from transports.napcat import NapcatTransport


class _FakeWs:
    def __init__(self):
        self.sent = []

    def send(self, raw):
        self.sent.append(raw)

    def close(self):
        pass


class _FakeApp:
    """run_forever 立刻 on_open 然后返回（模拟"连上就断"）。"""

    def __init__(self, **kwargs):
        self.kwargs = kwargs
        self.runs = 0
        self.closed = False

    def run_forever(self):
        self.runs += 1
        self.kwargs["on_open"](_FakeWs())
        time.sleep(0.01)

    def close(self):
        self.closed = True


def _factory(url, **kwargs):
    app = _FakeApp(**kwargs)
    _factory.last = app
    return app


class BackoffTest(unittest.TestCase):
    def test_backoff_sequence(self):
        seq = []
        b = 1
        for _ in range(7):
            seq.append(b)
            b = NapcatTransport.next_backoff(b)
        self.assertEqual([1, 2, 4, 8, 16, 30, 30], seq)

    def test_backoff_floor_and_cap(self):
        self.assertEqual(2, NapcatTransport.next_backoff(0))       # 不产生 0 延迟
        self.assertEqual(30, NapcatTransport.next_backoff(30))
        self.assertEqual(30, NapcatTransport.next_backoff(999))


class NoReconnectModeTest(unittest.TestCase):
    def test_reconnect_zero_runs_once_then_exits(self):
        """reconnect_sec=0 表示不重连：线程跑完一次就结束，不会空转。"""
        t = NapcatTransport("ws://127.0.0.1:3001/", lambda _e: None,
                            reconnect_sec=0, app_factory=_factory,
                            log=lambda _m: None)
        t.start()
        time.sleep(0.15)
        self.assertFalse(t._thread.is_alive(), "reconnect_sec=0 时不该继续重连")
        self.assertEqual(1, _factory.last.runs)
        t.stop()


class HealthTest(unittest.TestCase):
    def test_health_exposes_reconnect_and_last_rx(self):
        t = NapcatTransport("ws://x/", lambda _e: None, reconnect_sec=0,
                            app_factory=_factory, log=lambda _m: None)
        t.start()
        time.sleep(0.1)
        h = t.health()
        self.assertEqual("napcat", h["transport"])
        self.assertIn("reconnects", h)
        self.assertIn("last_rx_at", h)
        self.assertTrue(h["online"])
        self.assertGreater(h["last_rx_at"], 0)
        t.stop()
        self.assertFalse(t.online)


class GatewaySilenceTest(unittest.TestCase):
    def setUp(self):
        from platforms.qq_official import QQGatewayClient

        self.f = QQGatewayClient.silent_too_long

    def test_silent_when_over_two_heartbeats(self):
        self.assertTrue(self.f(now=100, last_rx=0, interval=45))     # 100 > 90

    def test_alive_when_recent_frame(self):
        self.assertFalse(self.f(now=50, last_rx=0, interval=45))     # 50 < 90
        self.assertFalse(self.f(now=100, last_rx=95, interval=45))

    def test_minimum_floor_avoids_false_positive(self):
        """心跳间隔很小时至少给 10 秒，别因为抖动误判断线。"""
        self.assertFalse(self.f(now=8, last_rx=0, interval=1))
        self.assertTrue(self.f(now=11, last_rx=0, interval=1))

    def test_bad_interval_falls_back(self):
        self.assertTrue(self.f(now=1000, last_rx=0, interval="bad"))


if __name__ == "__main__":
    unittest.main()
