"""批次 C：线程与队列（2026-12-04，对应审查 S1-4 / S1-5 / S1-6）。

- S1-4 `TokenProvider.get` 原来把整个刷新过程包在 `_lock` 里：token 过期时所有
  `request()`（发送/撤回/上传/网关重连）一起排队，最长 30 秒。现在锁外做网络 IO，
  只有拿 `_refresh_lock` 的线程去换 token，其余线程走内存字段。
- S1-5 按钮回调的 5 秒 ack 原来排在事件 worker 后面，worker 忙时必然超时。
  现在网关线程收到 INTERACTION_CREATE 就起线程 ack，`_ack_once` 去重。
- S1-6 dual 的身份配对原来在收线程上 `store.flush(0.2)` + 查库，**每条消息**一次；
  现在内存索引同步命中，库回查丢后台线程。

跑法：python -m unittest tests.test_threading_batch -v
"""

import os
import sys
import threading
import time
import unittest

from core.dispatch import Dispatcher
from platforms.qq_official import (
    OfficialConfig, QQGatewayClient, QQOfficialRuntime, TokenProvider,
)


def _ev(gid="315471269", uid=123456, text="你好", t=None):
    return {
        "post_type": "message", "message_type": "group", "group_id": gid,
        "user_id": uid, "time": int(t or time.time()),
        "message": [{"type": "text", "data": {"text": text}}],
        "sender": {"user_id": uid, "nickname": "n", "card": ""},
        "raw_message": text,
    }


class TokenRefreshTest(unittest.TestCase):
    """S1-4：刷新时不能持 `_lock` 做网络 IO。"""

    def setUp(self):
        import platforms.qq_official as qo

        self.qo = qo
        self._orig_post = qo.requests.post
        self.cfg = OfficialConfig()
        self.cfg.app_id = "app"
        self.cfg.app_secret = "secret"
        self.cfg.token_url = "https://example.invalid/token"
        self.calls = 0

    def tearDown(self):
        self.qo.requests.post = self._orig_post

    def _install_slow_post(self, delay=0.3):
        calls = self.calls

        class _R:
            status_code = 200

            @staticmethod
            def json():
                return {"access_token": "tok-%d" % (calls + 1), "expires_in": 7200}

        def slow_post(*a, **kw):
            nonlocal calls
            self.calls += 1
            time.sleep(delay)
            return _R()

        self.qo.requests.post = slow_post

    def test_valid_token_not_blocked_by_refresh(self):
        self._install_slow_post(0.4)
        tp = TokenProvider(self.cfg)
        tp.get()                                   # 先拿到 token
        self.assertEqual(1, self.calls)

        t = threading.Thread(target=lambda: tp.get(force=True), daemon=True)
        t.start()
        time.sleep(0.05)                           # 让刷新线程进入慢请求
        t0 = time.monotonic()
        tok = tp.get()                             # 已有有效 token，必须立刻返回
        dt = time.monotonic() - t0
        self.assertEqual("tok-1", tok)
        self.assertLess(dt, 0.15, f"刷新期间读 token 被阻塞了 {dt:.2f}s")
        t.join(timeout=2)

    def test_concurrent_force_refresh_only_one_request(self):
        self._install_slow_post(0.2)
        tp = TokenProvider(self.cfg)
        tp.get()
        base = self.calls
        # Windows 的 time.time() 只有 ~15ms 粒度：让两个 worker 的 t0 明确晚于"上次刷新"，
        # 否则会被"同一 tick 内复用"的规则吃掉（那是刻意行为，见 TokenProvider.get）。
        time.sleep(0.05)
        barrier = threading.Barrier(3)
        errs = []

        def worker():
            try:
                barrier.wait()
                tp.get(force=True)
            except Exception as e:      # pragma: no cover
                errs.append(e)

        ts = [threading.Thread(target=worker, daemon=True) for _ in range(2)]
        for x in ts:
            x.start()
        barrier.wait()
        for x in ts:
            x.join(timeout=3)
        self.assertEqual([], errs)
        self.assertEqual(base + 1, self.calls, "并发 force 刷新应该只发一次请求")


class GatewayFastAckTest(unittest.TestCase):
    """S1-5：INTERACTION_CREATE 在网关线程里先 ack，不等 worker。"""

    def _client(self, dispatched, acked):
        cfg = OfficialConfig()
        client = QQGatewayClient(
            api=None, cfg=cfg,
            on_dispatch=lambda t, d, pid: dispatched.append((t, d, pid)),
            on_status=lambda ok, msg: None,
            log=lambda _m: None,
            on_interaction=lambda d: acked.append(d),
        )
        client._session_id = "s"          # 避免 READY 之外的分支差异
        return client

    def test_ack_happens_before_dispatch(self):
        dispatched, acked = [], []
        client = self._client(dispatched, acked)
        payload = {"op": 0, "t": "INTERACTION_CREATE", "id": "evt1",
                   "d": {"id": "i1", "data": {"resolved": {"button_data": "x"}}}}
        client._handle_payload(None, payload)
        # 分发是同步的，ack 在独立线程里：给线程一点时间
        for _ in range(50):
            if acked:
                break
            time.sleep(0.01)
        self.assertEqual(1, len(dispatched))
        self.assertEqual("i1", acked[0]["id"])

    def test_no_interaction_hook_is_safe(self):
        cfg = OfficialConfig()
        dispatched = []
        client = QQGatewayClient(
            api=None, cfg=cfg,
            on_dispatch=lambda t, d, pid: dispatched.append(t),
            on_status=lambda ok, msg: None, log=lambda _m: None)
        client._handle_payload(None, {"op": 0, "t": "INTERACTION_CREATE", "id": "e",
                                      "d": {"id": "i1"}})
        time.sleep(0.05)
        self.assertEqual(["INTERACTION_CREATE"], dispatched)


class AckOnceTest(unittest.TestCase):
    def setUp(self):
        self.runtime = QQOfficialRuntime.__new__(QQOfficialRuntime)
        self.runtime._acked = {}
        self.runtime._ack_lock = threading.Lock()
        self.calls = []

    def _shim(self, fail=False):
        calls = self.calls

        class _Shim:
            def reply_interaction(self, iid, code=0):
                calls.append(iid)
                if fail:
                    raise RuntimeError("boom")
                return {}

        return _Shim()

    def test_only_once(self):
        self.runtime.shim = self._shim()
        self.assertTrue(QQOfficialRuntime._ack_once(self.runtime, "i1"))
        self.assertFalse(QQOfficialRuntime._ack_once(self.runtime, "i1"))
        self.assertEqual(["i1"], self.calls)

    def test_failure_allows_retry(self):
        self.runtime.shim = self._shim(fail=True)
        self.assertFalse(QQOfficialRuntime._ack_once(self.runtime, "i2"))
        self.runtime.shim = self._shim()
        self.assertTrue(QQOfficialRuntime._ack_once(self.runtime, "i2"))
        # 第一次失败也发了一次请求，所以是两次调用（重点是不许"失败后永久拉黑"）
        self.assertEqual(["i2", "i2"], self.calls)


class _FakeStore:
    def __init__(self, peer=""):
        self.peer = peer
        self.flush_threads = []
        self.queries = []

    def flush(self, timeout=0.2):
        self.flush_threads.append(threading.current_thread().name)
        return True

    def find_peer_uid(self, transport, sid, text, ts, window=10):
        self.queries.append((transport, sid, text))
        return self.peer


class IdentityPairingTest(unittest.TestCase):
    """S1-6：收线程上不再 flush + 查库。"""

    def test_store_lookup_runs_off_receive_thread(self):
        store = _FakeStore(peer="")
        d = Dispatcher([lambda e: False], store=store,
                       on_identity=lambda *a: None, log=lambda _m: None)
        t0 = time.monotonic()
        d.submit("napcat", _ev(uid=123456))
        dt = time.monotonic() - t0
        self.assertLess(dt, 0.2, f"submit 被配对拖慢了 {dt:.2f}s")
        for _ in range(100):
            if store.flush_threads:
                break
            time.sleep(0.01)
        self.assertTrue(store.flush_threads, "后台线程没跑起来")
        self.assertNotIn(threading.current_thread().name, store.flush_threads,
                         "flush 不许在收线程上跑")
        d.close()

    def test_memory_path_pairs_official_and_qq(self):
        seen = []
        d = Dispatcher([lambda e: False], store=None,
                       on_identity=lambda off, nc, sid: seen.append((off, nc)),
                       log=lambda _m: None)
        official = _ev(uid="OPENID_ABC", text="同一句话", t=time.time())
        napcat = _ev(uid=123456, text="同一句话", t=time.time())
        d.submit("official", official)
        d.submit("napcat", napcat)
        self.assertEqual([("openid:OPENID_ABC", "qq:123456")], seen)

    def test_store_fallback_pairs_when_memory_missed(self):
        """内存窗口没命中（例如两侧间隔 8 秒）时，后台查库仍然能配上。"""
        seen = []
        store = _FakeStore(peer="qq:123456")
        d = Dispatcher([lambda e: False], store=store,
                       on_identity=lambda off, nc, sid: seen.append((off, nc)),
                       log=lambda _m: None)
        old = time.time() - 8
        d.submit("official", _ev(uid="OPENID_XYZ", text="间隔八秒", t=old))
        for _ in range(100):
            if seen:
                break
            time.sleep(0.01)
        self.assertEqual([("openid:OPENID_XYZ", "qq:123456")], seen)
        d.close()


if __name__ == "__main__":
    unittest.main()
