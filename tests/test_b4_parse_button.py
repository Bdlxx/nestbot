"""B4「解析视频」按钮的单元测试（2026-12-23）。

覆盖不联网的部分：
  - pending 的 kind="url" token：24h TTL、群绑定、落盘、set_paths 回填；
  - video_parser._deliver_pending：NapCat 优先 / 官方单通道按 30MB·200MB 降级；
  - _start_direct_parse：重复点击 → 「正在解析中」；正常 → 回「正在解析」并起线程；
  - _cmd_watch 把 kind=url 且无 paths 的 token 交给直发入口。

跑法：python -m unittest tests.test_b4_parse_button -v
"""

import os
import sys
import tempfile
import threading
import time
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_SRC = os.path.join(ROOT, ".plugin-src")

if ROOT not in sys.path:
    sys.path.insert(0, ROOT)          # 先让主仓的 utils 包占住 sys.modules["utils"]
import utils                          # noqa: F401  （否则会被 video_parser_core/utils.py 遮蔽）

_saved_path = list(sys.path)
_saved_utils = sys.modules.get("utils")
sys.path.insert(0, _SRC)
try:
    from video_parser_core import pending
    import video_parser as vp
finally:
    sys.path[:] = _saved_path
    _cur = sys.modules.get("utils")
    if _cur is not None and (getattr(_cur, "__file__", "") or "").endswith("video_parser_core/utils.py"):
        if _saved_utils is None:
            sys.modules.pop("utils", None)
        else:
            sys.modules["utils"] = _saved_utils


class PendingUrlTokenTest(unittest.TestCase):
    def setUp(self):
        self._old_data = pending._DATA
        self._old_items = dict(pending._items)
        self._old_ttl = (pending.TTL, pending.URL_TTL)
        self.tmp = os.path.join(tempfile.mkdtemp(prefix="pending-b4-"), "pending_videos.json")
        pending._DATA = self.tmp
        pending._items.clear()

    def tearDown(self):
        pending._DATA = self._old_data
        pending.TTL, pending.URL_TTL = self._old_ttl
        pending._items.clear()
        pending._items.update(self._old_items)

    def test_url_token_roundtrip_and_group_binding(self):
        tok = pending.put_url("https://www.bilibili.com/video/BV1xx411c7mD",
                              group_id="123", title="视频标题")
        item = pending.get(tok, group_id="123")
        self.assertEqual("url", item["kind"])
        self.assertEqual("https://www.bilibili.com/video/BV1xx411c7mD", item["url"])
        self.assertEqual([], item["paths"])
        self.assertEqual("123", item["group"])
        self.assertEqual("视频标题", item["title"])
        self.assertIsNone(pending.get(tok, group_id="999"))      # 群不符 → 拿不到
        self.assertIsNotNone(pending.get(tok))                    # 不传群 = 不过滤

    def test_url_ttl_is_24h_default(self):
        self.assertEqual(86400, pending.URL_TTL)
        tok = pending.put_url("https://x", group_id="1")
        pending._items[tok]["ts"] -= 86400 - 10
        self.assertIsNotNone(pending.get(tok, group_id="1"))
        pending._items[tok]["ts"] -= 20                            # 过期
        self.assertIsNone(pending.get(tok, group_id="1"))

    def test_legacy_video_ttl_unchanged_10min(self):
        tok = pending.put(["/tmp/a.mp4"], group_id="1")
        self.assertEqual("video", pending.get(tok)["kind"])
        pending._items[tok]["ts"] -= pending.TTL - 5
        self.assertIsNotNone(pending.get(tok))
        pending._items[tok]["ts"] -= 10
        self.assertIsNone(pending.get(tok))

    def test_reload_keeps_url_token_without_paths(self):
        tok = pending.put_url("https://x", group_id="1", title="t")
        pending._items.clear()
        pending._load()                                            # 重启：从落盘读回
        self.assertIsNotNone(pending.get(tok, group_id="1"))

    def test_set_paths_then_reload(self):
        tok = pending.put_url("https://x", group_id="1")
        pending.set_paths(tok, ["/tmp/v.mp4"])
        it = pending.get(tok, group_id="1")
        self.assertEqual(["/tmp/v.mp4"], it["paths"])
        self.assertEqual("url", it["kind"])
        pending._items.clear()
        pending._load()
        it2 = pending.get(tok, group_id="1")
        self.assertEqual(["/tmp/v.mp4"], it2["paths"])


def _mkfile(size, name="v.mp4"):
    d = tempfile.mkdtemp(prefix="b4-deliver-")
    p = os.path.join(d, name)
    with open(p, "wb") as f:
        f.truncate(size)                                           # 稀疏文件，不真占盘
    return p


class DeliverPendingTest(unittest.TestCase):
    """_deliver_pending：NapCat 优先 / 官方单通道 30MB→30~200MB→>200MB 降级。"""

    def setUp(self):
        self._old = {n: getattr(vp, n) for n in
                     ("send_message", "_napcat_in_group", "_container_path", "_send_file")
                     if hasattr(vp, n)}
        self.sent = []
        self.files = []
        vp.send_message = lambda event, segs: (self.sent.append(segs), True)[1]
        vp._container_path = lambda p: "CP:" + p
        vp._send_file = lambda gid, paths: (self.files.append((gid, list(paths))), True)[1]
        self.ev = {"group_id": 123, "message_type": "group"}

    def tearDown(self):
        for n, v in self._old.items():
            setattr(vp, n, v)

    def test_napcat_in_group_sends_video_even_if_huge(self):
        vp._napcat_in_group = lambda gid: True
        p = _mkfile(10)
        self.assertTrue(vp._deliver_pending(self.ev, {"paths": [p], "url": "u"}))
        self.assertEqual([{"type": "video", "data": {"file": "CP:" + p}}], self.sent[0])
        self.assertEqual([], self.files)

    def test_official_only_small_video(self):
        vp._napcat_in_group = lambda gid: False
        p = _mkfile(1024)
        vp._deliver_pending(self.ev, {"paths": [p], "url": "u"})
        self.assertEqual([{"type": "video", "data": {"file": "CP:" + p}}], self.sent[0])
        self.assertEqual([], self.files)

    def test_official_only_31mb_goes_by_file(self):
        vp._napcat_in_group = lambda gid: False
        p = _mkfile(31 << 20)
        vp._deliver_pending(self.ev, {"paths": [p], "url": "u"})
        self.assertEqual(("123", [p]), (self.files[0][0], self.files[0][1]))
        self.assertEqual([], self.sent)

    def test_official_only_over_200mb_sends_link_only(self):
        vp._napcat_in_group = lambda gid: False
        p = _mkfile(201 << 20)
        vp._deliver_pending(self.ev, {"paths": [p], "url": "https://t.bilibili.com/1"})
        self.assertTrue(self.sent)
        self.assertIn("只发链接", str(self.sent[0]))
        self.assertEqual([], self.files)


class StartDirectParseTest(unittest.TestCase):
    def setUp(self):
        self._old_send = vp.send_message
        self._old_worker = vp._direct_parse_worker
        self._old_busy = set(vp._DIRECT_BUSY)
        vp._DIRECT_BUSY.clear()
        self.texts = []
        vp.send_message = lambda event, msg: self.texts.append(msg)

    def tearDown(self):
        vp.send_message = self._old_send
        vp._direct_parse_worker = self._old_worker
        vp._DIRECT_BUSY.clear()
        vp._DIRECT_BUSY.update(self._old_busy)

    def test_busy_token_replies_and_does_not_start_again(self):
        vp._DIRECT_BUSY.add("tok12345")
        started = []
        vp._direct_parse_worker = lambda e, t, u: started.append(t)
        vp._start_direct_parse({"group_id": 1}, "tok12345", {"url": "https://x"})
        self.assertEqual(["正在解析中，请稍候…"], self.texts)
        self.assertEqual([], started)
        vp._DIRECT_BUSY.discard("tok12345")

    def test_starts_worker_replies_then_releases_token(self):
        done = threading.Event()
        vp._direct_parse_worker = lambda e, t, u: done.set()
        vp._start_direct_parse({"group_id": 1}, "tok12345", {"url": "https://x"})
        self.assertTrue(done.wait(3))
        self.assertIn("正在解析，请稍候…", self.texts)
        for _ in range(100):
            if "tok12345" not in vp._DIRECT_BUSY:
                break
            time.sleep(0.01)
        self.assertNotIn("tok12345", vp._DIRECT_BUSY)             # 结束/失败都会释放

    def test_missing_url(self):
        vp._start_direct_parse({"group_id": 1}, "tok12345", {"url": ""})
        self.assertTrue(any("缺少视频链接" in str(m) for m in self.texts))


class WatchRoutesUrlTokenTest(unittest.TestCase):
    """_cmd_watch：kind=url 且还没 paths → 走 _start_direct_parse；已有 paths → 直接发。"""

    def setUp(self):
        self._old_data = pending._DATA
        self._old_items = dict(pending._items)
        self.tmp = os.path.join(tempfile.mkdtemp(prefix="pending-b4w-"), "pending_videos.json")
        pending._DATA = self.tmp
        pending._items.clear()
        self._old_send = vp.send_message
        self._old_start = vp._start_direct_parse
        self._old_deliver = vp._deliver_pending
        self.texts = []
        vp.send_message = lambda event, msg: self.texts.append(msg)
        self.started = []
        vp._start_direct_parse = lambda event, token, item: self.started.append(token) or True
        self.delivered = []
        vp._deliver_pending = lambda event, item: self.delivered.append(item) or True

    def tearDown(self):
        pending._DATA = self._old_data
        pending._items.clear()
        pending._items.update(self._old_items)
        vp.send_message = self._old_send
        vp._start_direct_parse = self._old_start
        vp._deliver_pending = self._old_deliver

    def test_url_token_without_paths_goes_direct(self):
        tok = pending.put_url("https://www.bilibili.com/video/BV1xx411c7mD", group_id="123")
        ok = vp._cmd_watch({"group_id": 123, "message_type": "group"}, "看视频 " + tok)
        self.assertTrue(ok)
        self.assertEqual([tok], self.started)
        self.assertEqual([], self.delivered)

    def test_url_token_with_paths_is_delivered(self):
        tok = pending.put_url("https://www.bilibili.com/video/BV1xx411c7mD", group_id="123")
        pending.set_paths(tok, ["/tmp/v.mp4"])
        vp._cmd_watch({"group_id": 123, "message_type": "group"}, "看视频 " + tok)
        for _ in range(100):                      # 现在是在后台线程发，等它跑完
            if self.delivered:
                break
            time.sleep(0.02)
        self.assertEqual([], self.started)
        self.assertEqual(1, len(self.delivered))
        self.assertEqual(["/tmp/v.mp4"], self.delivered[0]["paths"])

    def test_watch_does_not_block_handle_thread(self):
        """_deliver_pending 慢（在群查询/发送）时，_cmd_watch 立刻返回。"""
        tok = pending.put_url("https://www.bilibili.com/video/BV1xx411c7mD", group_id="123")
        pending.set_paths(tok, ["/tmp/v.mp4"])
        started = threading.Event()
        release = threading.Event()

        def slow_deliver(event, item):
            started.set()
            release.wait(2)

        vp._deliver_pending = slow_deliver
        t0 = time.time()
        vp._cmd_watch({"group_id": 123, "message_type": "group"}, "看视频 " + tok)
        self.assertLess(time.time() - t0, 0.5)
        self.assertTrue(started.wait(1.0))
        release.set()

    def test_unknown_token_still_replies_expired(self):
        vp._cmd_watch({"group_id": 123, "message_type": "group"}, "看视频 zzzzzzzz")
        self.assertTrue(any("过期" in str(m) for m in self.texts))


class DirectWorkerNoVideoTest(unittest.TestCase):
    """图文动态（无视频）：parse_direct 返回 no_video → 静默走普通解析流程发图。"""

    def _run(self, error):
        import types
        from unittest import mock
        calls = {}
        orig = vp._fallback_to_parse
        vp._fallback_to_parse = lambda event, url, token, notice="直发失败，已转普通解析（出卡片后点「在线观看」）": calls.update(url=url, token=token, notice=notice)
        fake = types.ModuleType("plugins.parser_bridge")
        fake.handle_direct_parse = lambda ev, url: {"ok": False, "error": error}
        pkg = types.ModuleType("plugins")
        pkg.__path__ = []
        try:
            with mock.patch.dict(sys.modules, {"plugins": pkg, "plugins.parser_bridge": fake}), mock.patch.object(vp, "_pb", fake):
                vp._direct_parse_worker({"group_id": 123}, "tok12345", "https://t.bilibili.com/1284866956594249782")
        finally:
            vp._fallback_to_parse = orig
        return calls

    def test_no_video_goes_silent_to_normal_parse(self):
        calls = self._run("no_video")
        self.assertEqual("https://t.bilibili.com/1284866956594249782", calls.get("url"))
        self.assertEqual("", calls.get("notice"))          # 不出「直发失败」提示

    def test_other_error_keeps_notice(self):
        calls = self._run("timeout")
        self.assertIn("直发失败", calls.get("notice") or "")

    def test_skipped_non_video_returns_without_fallback(self):
        """按规则跳过（skipped）→ worker 直接返回，不提示失败。"""
        import types
        from unittest import mock
        called = []
        orig = vp._fallback_to_parse
        vp._fallback_to_parse = lambda *a, **k: called.append(a)
        fake = types.ModuleType("plugins.parser_bridge")
        fake.handle_direct_parse = lambda ev, url: {"ok": True, "paths": [], "skipped": True}
        pkg = types.ModuleType("plugins")
        pkg.__path__ = []
        try:
            with mock.patch.dict(sys.modules, {"plugins": pkg, "plugins.parser_bridge": fake}), mock.patch.object(vp, "_pb", fake):
                vp._direct_parse_worker({"group_id": 123}, "tok12345", "https://t.bilibili.com/1284528102993559558")
        finally:
            vp._fallback_to_parse = orig
        self.assertEqual([], called)

    def test_sent_non_video_returns_without_fallback(self):
        """新契约：parse_direct 对图文已直接发完（ok+sent）→ worker 直接返回，不再回退。"""
        import types
        from unittest import mock
        called = []
        orig = vp._fallback_to_parse
        vp._fallback_to_parse = lambda *a, **k: called.append(a)
        fake = types.ModuleType("plugins.parser_bridge")
        fake.handle_direct_parse = lambda ev, url: {"ok": True, "paths": [], "sent": True}
        pkg = types.ModuleType("plugins")
        pkg.__path__ = []
        try:
            with mock.patch.dict(sys.modules, {"plugins": pkg, "plugins.parser_bridge": fake}), mock.patch.object(vp, "_pb", fake):
                vp._direct_parse_worker({"group_id": 123}, "tok12345", "https://t.bilibili.com/1284866956594249782")
        finally:
            vp._fallback_to_parse = orig
        self.assertEqual([], called)


class NapcatInGroupCacheTest(unittest.TestCase):
    """2027-01-02 审查：_napcat_in_group 里写了 time.time()（模块只导入 time as _time）→ NameError。"""

    def test_cache_timestamp_updated_via__time(self):
        from unittest import mock
        orig = vp._napcat_group_cache
        vp._napcat_group_cache = {"ts": 0.0, "ids": set()}
        try:
            with mock.patch("utils.group_state.napcat_in_group", return_value=None), \
                 mock.patch("utils.api.capabilities", return_value={"forward": True}), \
                 mock.patch("utils.api.http_get",
                            return_value={"status": "ok", "data": [{"group_id": 555}]}):
                self.assertTrue(vp._napcat_in_group(555))
            self.assertGreater(vp._napcat_group_cache["ts"], 0)
            self.assertIn("555", vp._napcat_group_cache["ids"])
        finally:
            vp._napcat_group_cache = orig


if __name__ == "__main__":
    unittest.main()
