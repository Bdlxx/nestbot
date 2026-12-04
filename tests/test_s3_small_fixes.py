"""S3 小项回归（2026-12-04）。

覆盖本轮修的 5 处：
- `utils.config` 加了 mtime+size 缓存：同一条消息里反复读配置不再反复 open/json.load，
  但文件真的改了必须立刻读到新值；
- `utils.api` 的 NapCat 地址/token 改成现读（原来是 import 期快照）；
- `OneBotWsShim._sent` 有上限（原来每条发出消息留一条，长跑膨胀）；
- `Dispatcher._official_full` 带 TTL（原来群主收回全量权限后官方永远还是主源）；
- `scan_plugin_metadata` 的 f-string 少转义（生成字面量 `{name_en}_config.json`）。

跑法：python -m unittest tests.test_s3_small_fixes -v
"""

import json
import os
import sys
import tempfile
import unittest

from core.dispatch import Dispatcher
from platforms.qq_official import OneBotWsShim, ReplyBook


class ConfigCacheTest(unittest.TestCase):
    def setUp(self):
        import utils.config as uc

        self.uc = uc
        self._orig = uc.CONFIG_FILE
        self._tools = os.path.join(os.path.dirname(os.path.dirname(
            os.path.abspath(__file__))), ".tools")
        os.makedirs(self._tools, exist_ok=True)
        self.path = os.path.join(self._tools, "cfg-%d.json" % os.getpid())
        uc.CONFIG_FILE = self.path
        self._write({"A": 1})
        uc._CACHE["key"] = None

    def tearDown(self):
        self.uc.CONFIG_FILE = self._orig
        self.uc._CACHE["key"] = None
        try:
            os.remove(self.path)
        except OSError:
            pass

    def _write(self, data):
        with open(self.path, "w", encoding="utf-8") as f:
            json.dump(data, f)

    def test_reads_and_sees_changes(self):
        self.assertEqual(1, self.uc.get_config("A"))
        # 缓存 key 是 (mtime_ns, size)：Windows 文件时间戳只有 ~15ms 粒度，
        # 同一 tick 内写同长度内容会被判成"没变"。生产上面板保存是 tmp+replace、
        # 人工节奏，不会撞；这里隔一拍再写，模拟真实写入。
        import time as _t
        _t.sleep(0.03)
        self._write({"A": 2})
        self.assertEqual(2, self.uc.get_config("A"), "缓存没失效，读到了旧值")

    def test_cache_avoids_reparse(self):
        """同一个文件第二次读不该再走 json.load。"""
        calls = {"n": 0}
        orig = self.uc.json.load

        def counting(fp, *a, **kw):
            calls["n"] += 1
            return orig(fp, *a, **kw)

        self.uc.json.load = counting
        try:
            self.uc.load_config()
            first = calls["n"]
            self.uc.load_config()
            self.uc.load_config()
            self.assertEqual(first, calls["n"], "缓存没命中，还在重复解析")
        finally:
            self.uc.json.load = orig

    def test_missing_file_returns_empty(self):
        os.remove(self.path)
        self.uc._CACHE["key"] = None
        self.assertEqual({}, self.uc.load_config())


class LazyNapcatConfigTest(unittest.TestCase):
    def test_base_and_token_read_each_call(self):
        import utils.api as api

        self._orig = (api.get_napcat_http, api.get_access_token)
        calls = {"base": 0, "token": 0}
        api.get_napcat_http = lambda: (calls.__setitem__("base", calls["base"] + 1),
                                       "http://127.0.0.1:3999")[1]
        api.get_access_token = lambda: (calls.__setitem__("token", calls["token"] + 1),
                                        "tk")[1]
        try:
            self.assertEqual("http://127.0.0.1:3999", api._napcat_base())
            self.assertEqual("tk", api._napcat_token())
            self.assertEqual({"base": 1, "token": 1}, calls, "地址/token 不是现读的")
        finally:
            api.get_napcat_http, api.get_access_token = self._orig


class ShimSentBoundTest(unittest.TestCase):
    def setUp(self):
        self.shim = OneBotWsShim(api=object(), book=ReplyBook())

    def test_sent_map_is_bounded(self):
        for i in range(2500):
            self.shim._remember_sent(str(i), ("group", "g"))
        self.assertLessEqual(len(self.shim._sent), 2000)
        self.assertIn("2499", self.shim._sent, "新记录不该被淘汰")
        self.assertNotIn("0", self.shim._sent, "旧记录应被淘汰")

    def test_empty_mid_ignored(self):
        self.shim._remember_sent("", ("group", "g"))
        self.assertEqual({}, self.shim._sent)


class OfficialFullTtlTest(unittest.TestCase):
    def _dispatcher(self, clock):
        d = Dispatcher([lambda e: False], now=lambda: clock["t"],
                       official_full_ttl=60, log=lambda _m: None)
        d.set_health("napcat", online=True)
        d.set_health("official", online=True)
        return d

    @staticmethod
    def _official_event(full=True):
        return {
            "post_type": "message", "message_type": "group", "group_id": 315471269,
            "user_id": "OPENID_U", "time": 1,
            "message": [{"type": "text", "data": {"text": "hi"}}],
            "sender": {"user_id": "OPENID_U", "nickname": "n"},
            "_qq_official": {"event": "GROUP_MESSAGE_CREATE" if full else "GROUP_AT_MESSAGE_CREATE",
                             "full_message": bool(full)},
        }

    def test_full_permission_expires(self):
        clock = {"t": 1000.0}
        d = self._dispatcher(clock)
        sid = "qq:315471269"
        d._note_official_capability("official", sid, self._official_event(True))
        self.assertTrue(d._full_is_fresh(sid))
        self.assertEqual("official", d._primary_for("official", sid))

        # 群主收回「获取全部群消息」：官方只收到 @ 消息
        d._note_official_capability("official", sid, self._official_event(False))
        clock["t"] += 30
        self.assertTrue(d._full_is_fresh(sid), "TTL 内仍视为有效")
        clock["t"] += 120
        self.assertFalse(d._full_is_fresh(sid))
        self.assertEqual("napcat", d._primary_for("official", sid),
                         "全量权限过期后官方不该再当主源")


class ScanMetaFstringTest(unittest.TestCase):
    def test_config_file_name_interpolated(self):
        import utils.plugin_toggle as pt

        tools = os.path.join(os.path.dirname(os.path.dirname(
            os.path.abspath(__file__))), ".tools", "scanmeta")
        os.makedirs(tools, exist_ok=True)
        p = os.path.join(tools, "demo_plugin.py")
        with open(p, "w", encoding="utf-8") as f:
            f.write('__plugin_name_cn__ = "示例"\n__plugin_version__ = "1.0"\n'
                    'def handle(event):\n    return False\n')
        try:
            meta = pt.scan_plugin_metadata(tools, "demo_plugin")
            self.assertEqual("demo_plugin_config.json", meta["config_file"])
            self.assertNotIn("{name_en}", meta["config_file"])
        finally:
            try:
                os.remove(p)
            except OSError:
                pass


if __name__ == "__main__":
    unittest.main()
