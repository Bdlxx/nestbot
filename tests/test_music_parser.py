"""音乐解析插件单元测试（不联网 / 不启线程 / 不跑 ffmpeg）。

覆盖：指令词、列表 markdown + keyboard 结构、一键选歌、按钮回调、数字选歌、
过期/错群、notice/无直链、replacementId、缺 API key、接口出错、卡片失败回退文本、
schema 路径与 DEFAULT_CONFIG 一致。
"""

import copy
import json
import os
import re
import sys
import threading
import time
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_SRC = os.path.join(ROOT, ".plugin-src")
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
import utils  # noqa: F401

_saved_path = list(sys.path)
sys.path.insert(0, _SRC)
try:
    import music_parser as mp
finally:
    sys.path[:] = _saved_path


def _ev(text, group="90001", user="10001", segs=None):
    return {"post_type": "message", "message_type": "group",
            "group_id": group, "user_id": user,
            "message": segs or [{"type": "text", "data": {"text": text}}],
            "raw_message": text}


ITEMS = [{"id": str(i), "title": ("晴天" if i == 1 else f"歌{i}"), "author": f"歌手{i}",
          "album": f"专辑{i}", "cover": f"http://c/{i}.jpg",
          "link": f"https://music.163.com/#/song?id={i}", "quality": "标准音质"}
         for i in range(1, 11)]

ARK = {"app": "com.tencent.music.lua", "bizsrc": "qqconnect.sdkshare_music",
       "meta": {"music": {"title": "晴天", "musicUrl": "http://m/1.mp3"}},
       "prompt": "[分享]晴天", "ver": "0.0.0.1", "view": "music"}

DETAIL = {"id": "1", "title": "晴天", "author": "RyaVocal", "album": "晴天",
          "cover": "http://c/1.jpg", "link": "https://music.163.com/#/song?id=1",
          "url": "http://m/1.mp3", "type": "mp3", "size": 1000,
          "quality": "标准音质", "lrc": "[00:00.00]晴天"}


class _Base(unittest.TestCase):
    def setUp(self):
        self._orig_cfg = mp._CONFIG
        self._orig_send = mp.send_message
        self._orig_api = mp._api_get
        self._orig_pt = mp._pt_enabled
        self._orig_use_card = mp._use_card
        self._orig_napcat_in = mp._napcat_in
        self.sent = []
        mp._CONFIG = mp._deep_merge(copy.deepcopy(mp.DEFAULT_CONFIG),
                                    {"settings": {"api_key": "sk-test", "min_interval_sec": 0}})
        mp.send_message = lambda event, message: self.sent.append(message)
        mp._pt_enabled = lambda gid, key: True
        mp._use_card = lambda event: True
        mp._napcat_in = lambda event: True
        mp._SESSIONS.clear()
        mp._LAST.clear()
        mp._LAST_API_AT.clear()
        mp._DETAIL_CACHE.clear()
        self.calls = []
        self.detail = dict(DETAIL)

    def tearDown(self):
        mp._CONFIG = self._orig_cfg
        mp.send_message = self._orig_send
        mp._api_get = self._orig_api
        mp._pt_enabled = self._orig_pt
        mp._use_card = self._orig_use_card
        mp._napcat_in = self._orig_napcat_in
        mp._setup_commands()
        mp._SESSIONS.clear()
        mp._LAST.clear()
        mp._LAST_API_AT.clear()
        mp._DETAIL_CACHE.clear()

    def _fake_api(self):
        def fake(path, params):
            self.calls.append((path, dict(params)))
            if path.endswith("music-search"):
                if params.get("id"):
                    if params["id"] in ("999",):
                        return {"code": 200, "data": dict(self.detail, id="999")}
                    return {"code": 200, "data": self.detail}
                return {"code": 200, "data": ITEMS}
            if path == "qq-musicark":
                return {"code": 200, "data": ARK}
            raise AssertionError(path)
        mp._api_get = fake

    def _search(self, platform="netease", kw="晴天"):
        self._fake_api()
        mp._do_search(_ev("点歌 " + kw), platform, kw)
        return list(mp._SESSIONS.values())[-1] if mp._SESSIONS else None


class CommandTest(_Base):
    def test_search_commands(self):
        caps = []
        with mock.patch.object(mp, "_start_search",
                               side_effect=lambda e, p, k: caps.append((p, k)) or True):
            self.assertTrue(mp.handle(_ev("点歌 晴天 周杰伦")))
            self.assertTrue(mp.handle(_ev("网易云点歌 晴天")))
            self.assertTrue(mp.handle(_ev("QQ音乐点歌 晴天")))
            self.assertTrue(mp.handle(_ev("酷狗音乐点歌 晴天")))
            self.assertTrue(mp.handle(_ev("酷狗点歌 晴天")))
            # @机器人 + 前导斜杠
            ev = _ev("@依星 /点歌 晴天", segs=[
                {"type": "at", "data": {"qq": "740979632"}},
                {"type": "text", "data": {"text": " /点歌 晴天"}}])
            self.assertTrue(mp.handle(ev))
        self.assertEqual([("netease", "晴天 周杰伦"), ("netease", "晴天"), ("qq", "晴天"),
                          ("kugou", "晴天"), ("kugou", "晴天"), ("netease", "晴天")], caps)

    def test_plain_chat_not_matched(self):
        self.assertFalse(mp.handle(_ev("今天天气不错")))

    def test_default_platform_config(self):
        mp._CONFIG["settings"]["default_platform"] = "qq"
        caps = []
        with mock.patch.object(mp, "_start_search",
                               side_effect=lambda e, p, k: caps.append((p, k)) or True):
            self.assertTrue(mp.handle(_ev("点歌 晴天")))
        self.assertEqual([("qq", "晴天")], caps)

    def test_toggle_is_master_only(self):
        with mock.patch.object(mp, "_pt_set") as ps, mock.patch.object(mp, "is_master", return_value=False):
            self.assertFalse(mp.handle(_ev("开启点歌")))
            ps.assert_not_called()
        with mock.patch.object(mp, "_pt_set") as ps, mock.patch.object(mp, "is_master", return_value=True):
            self.assertTrue(mp.handle(_ev("开启点歌")))
            ps.assert_called_once_with("90001", "music_parser", True)
        self.assertTrue(any("开启" in str(x) for x in self.sent))

    def test_button_callback_regex(self):
        picked = []
        with mock.patch.object(mp, "_start_pick", side_effect=lambda e, t, i: picked.append((t, i)) or True), \
             mock.patch.object(mp, "_start_refresh", side_effect=lambda e, t: picked.append(("r", t)) or True):
            ev = _ev("@依星 点歌选 abcdef 2", segs=[
                {"type": "at", "data": {"qq": "740979632"}},
                {"type": "text", "data": {"text": " 点歌选 abcdef 2"}}])
            self.assertTrue(mp.handle(ev))
            self.assertTrue(mp.handle(_ev("点歌选 abcdef 2")))
            self.assertTrue(mp.handle(_ev("刷新列表 abcdef")))
        self.assertEqual([("abcdef", 2), ("abcdef", 2), ("r", "abcdef")], picked)


class TokenlessCommandTest(_Base):
    def test_tokenless_pick_and_voice_use_latest_chat_session(self):
        sess = self._search()
        token = sess["token"]
        picked = []
        with mock.patch.object(mp, "_start_pick", side_effect=lambda e, t, i: picked.append(("pick", t, i)) or True), \
             mock.patch.object(mp, "_start_voice", side_effect=lambda e, t, i: picked.append(("voice", t, i)) or True):
            self.assertTrue(mp.handle(_ev("点歌选 2")))
            self.assertTrue(mp.handle(_ev("点歌语音 3")))
        self.assertEqual([("pick", token, 2), ("voice", token, 3)], picked)

    def test_tokenless_without_session_ignored(self):
        self.assertFalse(mp.handle(_ev("点歌选 1")))
        self.assertFalse(mp.handle(_ev("点歌语音 1")))
        sess = self._search()
        tok = sess["token"]
        sess["ts"] = time.time() - 100000
        self.assertFalse(mp.handle(_ev("点歌选 1")))

    def test_legacy_token_commands_still_work(self):
        sess = self._search()
        token = sess["token"]
        picked = []
        with mock.patch.object(mp, "_start_pick", side_effect=lambda e, t, i: picked.append(("pick", t, i)) or True):
            self.assertTrue(mp.handle(_ev("点歌选 %s 4" % token)))
        self.assertEqual([("pick", token, 4)], picked)


class MultiPrefixTest(_Base):
    def test_default_aliases(self):
        caps = []
        with mock.patch.object(mp, "_start_search",
                               side_effect=lambda e, p, k: caps.append((p, k)) or True):
            for t in ("QQ音乐点歌 晴天", "QQ点歌 晴天", "qq点歌 晴天", "qq音乐点歌 晴天"):
                self.assertTrue(mp.handle(_ev(t)), t)
            for t in ("网易云点歌 晴天", "网易云音乐点歌 晴天"):
                self.assertTrue(mp.handle(_ev(t)), t)
            for t in ("酷狗音乐点歌 晴天", "酷狗点歌 晴天"):
                self.assertTrue(mp.handle(_ev(t)), t)
        self.assertEqual([("qq", "晴天")] * 4 + [("netease", "晴天")] * 2 + [("kugou", "晴天")] * 2, caps)

    def test_custom_multi_prefix_after_reload(self):
        mp._CONFIG["commands"]["search_qq"] = "QQ点歌|qq点歌"
        mp._setup_commands()
        caps = []
        with mock.patch.object(mp, "_start_search",
                               side_effect=lambda e, p, k: caps.append((p, k)) or True):
            self.assertTrue(mp.handle(_ev("QQ点歌 晴天")))
            self.assertTrue(mp.handle(_ev("qq点歌 晴天")))
            self.assertFalse(mp.handle(_ev("QQ音乐点歌 晴天")))   # 改词后旧词不再认
        self.assertEqual([("qq", "晴天")] * 2, caps)

    def test_cmdwords_split(self):
        kw = mp._cmdwords("search_qq")
        for w in ("QQ音乐点歌", "QQ点歌", "qq点歌", "qq音乐点歌"):
            self.assertIn(w, kw)
        self.assertEqual(["a", "b"], mp._cmdwords("nope", "a|b"))


class AsyncIsolationTest(_Base):
    def test_handle_does_not_wait_for_search_network(self):
        started = threading.Event()
        release = threading.Event()

        def slow(path, params):
            started.set()
            release.wait(3)
            return {"code": 200, "data": ITEMS}

        mp._api_get = slow
        t0 = time.time()
        self.assertTrue(mp.handle(_ev("点歌 晴天")))
        elapsed = time.time() - t0
        self.assertLess(elapsed, 0.3)             # handle 立刻返回，不等网络
        self.assertTrue(started.wait(1.0))         # 后台线程在跑
        release.set()
        for _ in range(60):
            if mp._SESSIONS:
                break
            time.sleep(0.05)
        self.assertTrue(mp._SESSIONS)               # 后台搜索完成后列表写好

    def test_handle_does_not_wait_for_voice_send(self):
        sess = self._search()
        started = threading.Event()
        release = threading.Event()

        def slow_voice(event, detail):
            started.set()
            release.wait(3)
            return True

        with mock.patch.object(mp, "_send_voice", side_effect=slow_voice):
            t0 = time.time()
            self.assertTrue(mp.handle(_ev("点歌语音 1")))
            self.assertLess(time.time() - t0, 0.3)
            self.assertTrue(started.wait(1.0))
            release.set()
            time.sleep(0.2)

    def test_worker_exception_is_contained(self):
        def boom(*a):
            raise RuntimeError("boom")
        t = mp._spawn(boom)
        t.join(2)
        self.assertFalse(t.is_alive())              # 异常只打日志，线程正常结束
        self.assertTrue(mp.handle(_ev("点歌 晴天")))  # 主流程照常

    def test_spawn_is_daemon(self):
        t = mp._spawn(lambda: None)
        self.assertTrue(t.daemon)


class VoiceCommandTest(_Base):
    def test_voice_regex_and_start(self):
        seen = []
        with mock.patch.object(mp, "_start_voice", side_effect=lambda e, t, i: seen.append((t, i)) or True):
            self.assertTrue(mp.handle(_ev("点歌语音 abcdef 2")))
            ev = _ev("@依星 点歌语音 abcdef 2", segs=[
                {"type": "at", "data": {"qq": "740979632"}},
                {"type": "text", "data": {"text": " 点歌语音 abcdef 2"}}])
            self.assertTrue(mp.handle(ev))
        self.assertEqual([("abcdef", 2), ("abcdef", 2)], seen)

    def test_do_voice_sends_voice_only_keeps_session(self):
        sess = self._search()
        token = sess["token"]
        got = []
        with mock.patch.object(mp, "_send_napcat_json", side_effect=lambda e, a: got.append("card") or True), \
             mock.patch.object(mp, "_send_voice", side_effect=lambda e, d: got.append("voice") or True):
            mp._do_voice(_ev("点歌语音 %s 2" % token), token, 2)
        self.assertEqual(["voice"], got)
        self.assertIn(token, mp._SESSIONS)        # 语音不消费 session

    def test_do_voice_expired(self):
        sess = self._search()
        token = sess["token"]
        sess["ts"] = time.time() - 100000
        self.sent.clear()
        mp._do_voice(_ev("x"), token, 1)
        self.assertIn("过期", str(self.sent[-1]))

    def test_do_voice_wrong_scope(self):
        sess = self._search()
        token = sess["token"]
        self.sent.clear()
        mp._do_voice(_ev("x", group="80000"), token, 1)
        self.assertEqual([], self.sent)


class ListCardTest(_Base):
    def test_markdown_list(self):
        from urllib.parse import unquote
        import re
        sess = self._search()
        self.assertIsNotNone(sess)
        token = sess["token"]
        msg = self.sent[0]
        self.assertIsInstance(msg, list)
        self.assertEqual("markdown", msg[0]["type"])
        self.assertNotIn("keyboard", msg[0]["data"])
        content = msg[0]["data"]["content"]
        self.assertIn("♫ 网易云点歌 ♫", content)
        self.assertIn("共 10 首", content)
        self.assertIn("01. 晴天 - 歌手1", content)
        self.assertIn("10. 歌10 - 歌手10", content)
        # 列表只显示 歌名 + 歌手（不要专辑/音质/时长/链接）
        self.assertNotIn("专辑", content)
        self.assertNotIn("标准音质", content)
        self.assertNotIn("💿", content)
        self.assertNotIn("🎧", content)
        self.assertNotIn("music.163.com", content)
        # 每首歌下面三个蓝色指令文字：序号N / 语音N / 下载N（urlencode 的 cmd-input）
        pairs = re.findall(r'<qqbot-cmd-input text="([^"]+)" show="([^"]+)" reference="false" />', content)
        self.assertEqual(30, len(pairs))
        self.assertEqual("点歌选 1", unquote(pairs[0][0]))
        self.assertEqual("就这首", unquote(pairs[0][1]))
        self.assertEqual("点歌语音 1", unquote(pairs[1][0]))
        self.assertEqual("语音", unquote(pairs[1][1]))
        self.assertEqual("点歌下载 1", unquote(pairs[2][0]))
        self.assertEqual("下载", unquote(pairs[2][1]))
        self.assertEqual("点歌选 10", unquote(pairs[27][0]))
        self.assertEqual("下载", unquote(pairs[29][1]))
        self.assertEqual(["就这首", "语音", "下载"] * 10, [unquote(p[1]) for p in pairs])
        self.assertIn("%20", pairs[0][0])           # 空格 urlencode

    def test_official_only_single_voice_link(self):
        """普通机器人不在群 → 每首只留一个「就这首」，点了直接发语音（命令=点歌语音）。"""
        from urllib.parse import unquote
        import re
        mp._napcat_in = lambda event: False
        sess = self._search()
        token = sess["token"]
        content = self.sent[0][0]["data"]["content"]
        pairs = re.findall(r'<qqbot-cmd-input text="([^"]+)" show="([^"]+)" reference="false" />', content)
        self.assertEqual(10, len(pairs))
        self.assertEqual("点歌语音 1", unquote(pairs[0][0]))
        self.assertEqual("就这首", unquote(pairs[0][1]))
        self.assertEqual("点歌语音 10", unquote(pairs[9][0]))
        self.assertNotIn("点歌选", content)

    def test_deliver_skips_card_when_napcat_absent(self):
        mp._napcat_in = lambda event: False
        sess = self._search()
        token = sess["token"]
        got = []
        with mock.patch.object(mp, "_send_napcat_json", side_effect=lambda e, a: got.append("card") or True), \
             mock.patch.object(mp, "_send_voice", side_effect=lambda e, d: got.append("voice") or True):
            mp._do_pick(_ev("点歌选 %s 1" % token), token, 1)
        self.assertEqual(["voice"], got)

    def test_list_text_fallback_when_no_official(self):
        mp._use_card = lambda event: False
        sess = self._search()
        self.assertIsNotNone(sess)
        msg = self.sent[0]
        self.assertIsInstance(msg, str)
        self.assertIn("♫ 网易云点歌 ♫", msg)
        self.assertIn("01. 晴天 - 歌手1", msg)
        self.assertNotIn("qqbot-cmd-input", msg)
        self.assertNotIn("<", msg)
        # 纯文本仍可回序号（session 存在）
        self.assertIn(sess["token"], mp._SESSIONS)

    def test_custom_max_results(self):
        mp._CONFIG["settings"]["max_results"] = 3
        self._search()
        content = self.sent[0][0]["data"]["content"]
        self.assertNotIn("04. ", content)
        self.assertEqual(9, content.count("qqbot-cmd-input"))   # 3 首 × 3

    def test_text_list_shows_shunhao_and_yuyin(self):
        mp._use_card = lambda event: False
        mp._napcat_in = lambda event: True
        self._search()
        msg = self.sent[0]
        self.assertIsInstance(msg, str)
        self.assertIn("01. 晴天 - 歌手1", msg)
        self.assertIn("    序号1 | 语音1 | 下载1", msg)
        self.assertIn("    序号10 | 语音10 | 下载10", msg)
        self.assertIn("发送「序号1」", msg)
        self.assertNotIn("qqbot-cmd-input", msg)

    def test_shunhao_yuyin_text_commands(self):
        sess = self._search()
        token = sess["token"]
        picked = []
        with mock.patch.object(mp, "_start_pick", side_effect=lambda e, t, i: picked.append(("pick", t, i)) or True), \
             mock.patch.object(mp, "_start_voice", side_effect=lambda e, t, i: picked.append(("voice", t, i)) or True):
            self.assertTrue(mp.handle(_ev("序号2")))
            self.assertTrue(mp.handle(_ev("语音2")))
            self.assertTrue(mp.handle(_ev("序号 3")))
            self.assertTrue(mp.handle(_ev("序号2", user="99999")))    # 同会话别人也能用最近一次列表
            self.assertFalse(mp.handle(_ev("语音2", group="80000")))
        self.assertEqual([("pick", token, 2), ("voice", token, 2), ("pick", token, 3), ("pick", token, 2)], picked)

    def test_not_found(self):
        mp._api_get = lambda path, params: {"code": 200, "data": []}
        mp._do_search(_ev("点歌 x"), "netease", "x")
        self.assertIn("没搜到", str(self.sent[0]))


class PickTest(_Base):
    def test_one_click_first(self):
        mp._CONFIG["settings"]["one_click_first"] = True
        self._fake_api()
        got = []
        with mock.patch.object(mp, "_send_napcat_json", side_effect=lambda e, a: got.append(a) or True), \
             mock.patch.object(mp, "_send_voice", side_effect=lambda e, d: got.append("voice") or True):
            mp._do_search(_ev("点歌 晴天"), "netease", "晴天")
        self.assertFalse(mp._SESSIONS)                  # 不发列表
        self.assertTrue(any(isinstance(x, dict) and x.get("app") == "com.tencent.music.lua" for x in got))
        self.assertNotIn("voice", got)                 # 就这首只发卡片
        # 检查详情调用带了 br
        det_calls = [p for p in self.calls if p[0].endswith("music-search") and p[1].get("id")]
        self.assertEqual(1, len(det_calls))
        self.assertEqual("standard", det_calls[0][1]["br"])

    def test_pick_button_flow(self):
        sess = self._search()
        token = sess["token"]
        self.calls.clear()
        got = []
        with mock.patch.object(mp, "_send_napcat_json", side_effect=lambda e, a: got.append(a) or True), \
             mock.patch.object(mp, "_send_voice", side_effect=lambda e, d: got.append("voice") or True):
            mp._do_pick(_ev("点歌选 %s 1" % token), token, 1)
        self.assertIn(token, mp._SESSIONS)             # 选中后 session 保留，之后还能点语音
        self.assertNotIn("voice", got)                 # 就这首只发卡片
        arkcalls = [p for p in self.calls if p[0] == "qq-musicark"]
        self.assertEqual(1, len(arkcalls))
        params = arkcalls[0][1]
        self.assertEqual("netease", params["format"])
        self.assertEqual("晴天", params["song"])
        self.assertEqual("RyaVocal", params["singer"])
        self.assertEqual("http://m/1.mp3", params["url"])
        self.assertEqual("https://music.163.com/song?id=1", params["jump"])   # jump 也去 #/，防 video_parser ncm 误匹配

    def test_voice_after_pick_works(self):
        """点歌选 1 之后不消费 session：再点歌语音 1 还能出语音。"""
        sess = self._search()
        token = sess["token"]
        got = []
        with mock.patch.object(mp, "_send_napcat_json", side_effect=lambda e, a: got.append("card") or True), \
             mock.patch.object(mp, "_send_voice", side_effect=lambda e, d: got.append("voice") or True):
            mp._do_pick(_ev("点歌选 1"), token, 1)
            self.assertIn(token, mp._SESSIONS)
            self.assertEqual(token, mp._latest_token(_ev("x")))     # 无 token 指令还能找到列表
            mp._do_voice(_ev("点歌语音 1"), token, 1)
        self.assertEqual(["card", "voice"], got)

    def test_ark_jump_normalized(self):
        self._fake_api()
        mp._make_ark("netease", DETAIL)
        call = [c for c in self.calls if c[0] == "qq-musicark"][0]
        self.assertEqual("https://music.163.com/song?id=1", call[1]["jump"])
        self.assertNotIn("/#/song", call[1]["jump"])

    def test_expired_token(self):
        sess = self._search()
        token = sess["token"]
        sess["ts"] = time.time() - 100000
        self.sent.clear()
        mp._do_pick(_ev("点歌选 %s 1" % token), token, 1)
        self.assertIn("过期", str(self.sent[-1]))

    def test_wrong_scope_ignored(self):
        sess = self._search()
        token = sess["token"]
        self.sent.clear()
        mp._do_pick(_ev("点歌选 %s 1" % token, group="80000"), token, 1)
        self.assertEqual([], self.sent)

    def test_number_pick(self):
        sess = self._search()
        token = sess["token"]
        picked = []
        with mock.patch.object(mp, "_start_pick", side_effect=lambda e, t, i: picked.append((t, i)) or True):
            self.assertTrue(mp.handle(_ev("1")))
            self.assertTrue(mp.handle(_ev("1", user="99999")))      # 同会话别人也能用最近一次列表
            self.assertFalse(mp.handle(_ev("1", group="80000")))
        self.assertEqual([(token, 1), (token, 1)], picked)

    def test_notice_no_url(self):
        self.detail = dict(DETAIL, url="", notice="该歌曲暂无播放链接", link="http://link")
        sess = self._search()
        token = sess["token"]
        self.sent.clear()
        with mock.patch.object(mp, "_send_napcat_json") as ns, mock.patch.object(mp, "_send_voice") as vs:
            mp._do_pick(_ev("x"), token, 1)
            ns.assert_not_called()
            vs.assert_not_called()
        self.assertIn("该歌曲暂无播放链接", str(self.sent[-1]))

    def test_replacement_id(self):
        self.detail = dict(DETAIL, url="", replacementId="999")
        self._fake_api_orig = mp._api_get

        def fake(path, params):
            self.calls.append((path, dict(params)))
            if path.endswith("music-search"):
                if params.get("id") == "999":
                    return {"code": 200, "data": dict(DETAIL, id="999", url="http://m/999.mp3")}
                return {"code": 200, "data": dict(self.detail, id="1") if params.get("id") == "1" else ITEMS}
            if path == "qq-musicark":
                return {"code": 200, "data": ARK}
            raise AssertionError
        mp._api_get = fake
        sess = self._search()
        token = sess["token"]
        mp._api_get = fake                    # _search() 内部会重设 fake，这里再放回替代版
        got = []
        with mock.patch.object(mp, "_send_napcat_json", side_effect=lambda e, a: got.append(a) or True), \
             mock.patch.object(mp, "_send_voice", side_effect=lambda e, d: got.append("voice") or True):
            mp._do_pick(_ev("x"), token, 1)
        self.assertTrue(got)

    def test_missing_api_key(self):
        mp._CONFIG["settings"]["api_key"] = ""
        mp._do_search(_ev("点歌 晴天"), "netease", "晴天")
        self.assertIn("API Token", str(self.sent[0]))

    def test_api_error(self):
        def boom(path, params):
            raise mp.MusicApiError("HTTP 500 服务器内部错误")
        mp._api_get = boom
        mp._do_search(_ev("点歌 晴天"), "netease", "晴天")
        self.assertIn("HTTP 500", str(self.sent[0]))


class CardFallbackTest(_Base):
    def test_card_fallback_text(self):
        self._fake_api()
        calls = []
        with mock.patch.object(mp, "_send_napcat_json", return_value=False):
            mp._send_card(_ev("x"), "netease", DETAIL)
        txt = str(self.sent[-1])
        self.assertIn("晴天", txt)
        self.assertIn("music.163.com", txt)

    def test_card_make_ark_error(self):
        def boom(path, params):
            raise mp.MusicApiError("qq-musicark 400")
        mp._api_get = boom
        with mock.patch.object(mp, "_send_napcat_json") as ns:
            mp._send_card(_ev("x"), "netease", DETAIL)
            ns.assert_not_called()
        self.assertIn("晴天", str(self.sent[-1]))


class SchemaTest(unittest.TestCase):
    def _get(self, path):
        cur = mp.DEFAULT_CONFIG
        for part in path.split("."):
            if not isinstance(cur, dict) or part not in cur:
                return False, None
            cur = cur[part]
        return True, cur

    def test_schema_paths_exist(self):
        for key, field in mp.__config_schema__.items():
            path = field.get("path")
            self.assertTrue(path, key)
            ok, val = self._get(path)
            self.assertTrue(ok, f"{key}: {path} 不在 DEFAULT_CONFIG")
            self.assertEqual(val, field.get("default"), f"{key} default 不一致")

    def test_defaults_expected(self):
        s = mp.DEFAULT_CONFIG["settings"]
        self.assertIs(False, s["one_click_first"])
        self.assertEqual("netease", s["default_platform"])
        self.assertEqual(10, s["max_results"])
        self.assertEqual("standard", s["quality"])
        self.assertIs(True, s["send_card"])
        self.assertNotIn("send_voice", s)          # 点歌选不再自动发语音，语音由「语音」按钮单独发
        self.assertEqual(0, s["voice_seconds"])      # 0=整首（默认发完整音频）
        self.assertEqual("点歌", mp.DEFAULT_CONFIG["commands"]["search"])
        self.assertEqual("开启点歌", mp.DEFAULT_CONFIG["commands"]["enable"])
        self.assertEqual("关闭点歌", mp.DEFAULT_CONFIG["commands"]["disable"])

    def test_cmd_input_encoding(self):
        from urllib.parse import unquote
        tag = mp._cmd_input("点歌选 tok123 1", "序号1")
        self.assertIn("<qqbot-cmd-input ", tag)
        self.assertIn('reference="false"', tag)
        self.assertIn("%20", tag)
        self.assertIn("点歌选 tok123 1", unquote(tag))
        self.assertIn("序号1", unquote(tag))

    def test_voice_prefix_default(self):
        self.assertEqual("点歌语音", mp.DEFAULT_CONFIG["commands"]["voice_prefix"])

    def test_voice_seconds_allows_long_voice(self):
        # 2026-12-25 实测：官方 90s 语音上传成功（不是 60s 上限）；默认 0=整首，最大 3600
        f = mp.__config_schema__["setting_voice_seconds"]
        self.assertEqual(0, f["default"])
        self.assertEqual(0, f["min"])
        self.assertGreaterEqual(f["max"], 3600)


class DownloadTest(_Base):
    def test_download_button_in_markdown(self):
        from urllib.parse import unquote
        self._search()
        content = self.sent[0][0]["data"]["content"]
        pairs = re.findall(r'<qqbot-cmd-input text="([^"]+)" show="([^"]+)" reference="false" />', content)
        self.assertEqual("点歌下载 1", unquote(pairs[2][0]))
        self.assertEqual("下载", unquote(pairs[2][1]))
        self.assertEqual("点歌下载 10", unquote(pairs[29][0]))
        self.assertEqual("下载", unquote(pairs[29][1]))

    def test_download_prefix_and_plain_commands(self):
        sess = self._search()
        token = sess["token"]
        got = []
        with mock.patch.object(mp, "_start_download",
                               side_effect=lambda e, t, i: got.append((t, i)) or True):
            self.assertTrue(mp.handle(_ev("点歌下载 1")))
            self.assertTrue(mp.handle(_ev("下载 3")))
            self.assertTrue(mp.handle(_ev("@依星 点歌下载 abcdef 4", segs=[
                {"type": "text", "data": {"text": " 点歌下载 abcdef 4"}}])))
            self.assertFalse(mp.handle(_ev("下载 1", group="80000")))
        self.assertEqual([(token, 1), (token, 3), ("abcdef", 4)], got)

    def test_do_download_sends_audio_and_keeps_session(self):
        sess = self._search()
        token = sess["token"]
        got = []
        with mock.patch.object(mp, "_send_audio_file",
                               side_effect=lambda e, d: got.append(d.get("title")) or True):
            mp._do_download(_ev("点歌下载 %s 2" % token), token, 2)
        self.assertEqual(["晴天"], got)
        self.assertIn(token, mp._SESSIONS)      # 下载不消费 session

    def test_do_download_fail_message(self):
        sess = self._search()
        token = sess["token"]
        self.sent.clear()
        with mock.patch.object(mp, "_send_audio_file", return_value=False):
            mp._do_download(_ev("点歌下载 %s 1" % token), token, 1)
        self.assertEqual([mp._m("download_fail")], self.sent)

    def test_send_audio_file_writes_share_dir_and_file_segment(self):
        import shutil
        tmp = os.path.join(mp.TMP_DIR, "dl_test_share")
        shutil.rmtree(tmp, ignore_errors=True)
        os.makedirs(tmp, exist_ok=True)
        self.addCleanup(lambda: shutil.rmtree(tmp, ignore_errors=True))

        class Resp:
            status_code = 200
            headers = {"Content-Type": "audio/mpeg"}

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def iter_content(self, n):
                yield b"ID3" + b"x" * 64

        with mock.patch.object(mp, "_audio_share_target",
                               return_value=(tmp, "/app/cache/images/music_dl")), \
             mock.patch.object(mp.requests, "get", return_value=Resp()):
            ok = mp._send_audio_file(_ev("x"), {"url": "http://m/1.mp3",
                                                "title": "晴天", "author": "歌手"})
        self.assertTrue(ok)
        segs = self.sent[-1]
        self.assertEqual("file", segs[0]["type"])
        sep = "\\" if os.name == "nt" else "/"
        self.assertEqual("/app/cache/images/music_dl" + sep + "晴天 - 歌手.mp3", segs[0]["data"]["file"])
        self.assertTrue(os.path.exists(os.path.join(tmp, "晴天 - 歌手.mp3")))

    def test_send_audio_file_no_target(self):
        with mock.patch.object(mp, "_audio_share_target", return_value=None):
            self.assertFalse(mp._send_audio_file(_ev("x"), {"url": "http://m/1.mp3"}))

    def test_safe_file_stem_and_ext(self):
        self.assertEqual("晴天 - 歌手", mp._safe_file_stem("晴天 - 歌手"))
        self.assertNotIn("/", mp._safe_file_stem("a/b:c"))
        self.assertEqual(".flac", mp._audio_ext("http://x/a.FLAC", ""))
        self.assertEqual(".m4a", mp._audio_ext("http://x/a", "audio/mp4"))
        self.assertEqual(".mp3", mp._audio_ext("http://x/a", ""))


class QQMusicLoginTest(unittest.TestCase):
    """2026-12-27：QQ 音乐扫码登录 + cookie 过期提醒。"""

    def setUp(self):
        self._orig_cfg = mp._CONFIG
        mp._CONFIG = mp._deep_merge(copy.deepcopy(mp.DEFAULT_CONFIG), {})
        self._orig_send = mp.send_message
        self._orig_get = mp.get_config
        self._orig_active = dict(mp._QQM_ACTIVE)
        mp._QQM_ACTIVE["on"] = False
        self.sent = []
        mp.send_message = lambda event, message: self.sent.append((event, message))

    def tearDown(self):
        mp._CONFIG = self._orig_cfg
        mp.send_message = self._orig_send
        mp.get_config = self._orig_get
        mp._QQM_ACTIVE.clear()
        mp._QQM_ACTIVE.update(self._orig_active)

    def test_hash33(self):
        self.assertEqual(108966, mp._qqm_hash33("abc"))
        self.assertEqual(193485963, mp._qqm_hash33("abc", 5381))
        self.assertEqual(0, mp._qqm_hash33(""))

    def test_parse_ptuicb(self):
        d = mp._qqm_parse("ptuiCB('66','0','','0','二维码未失效。', '')")
        self.assertEqual("66", d["code"])
        self.assertEqual("二维码未失效。", d["msg"])
        d2 = mp._qqm_parse("ptuiCB('0','0','https://ptlogin2.qq.com/check_sig?uin=123&service=1&ptsigx=abc&s_url=x','0','登录成功！','昵称')")
        self.assertEqual("0", d2["code"])
        self.assertIn("uin=123", d2["url"])
        self.assertEqual("昵称", d2["nick"])
        self.assertIsNone(mp._qqm_parse("not a ptuiCB response"))

    def test_command_master_private_only(self):
        calls = []

        class FakeThread:
            def __init__(self, target=None, **kw):
                self.target = target
            def start(self):
                self.target()

        with mock.patch.object(mp, "_qqm_run", lambda ev: calls.append(ev)), \
                mock.patch.object(mp.threading, "Thread", FakeThread):
            ok = mp.registry.dispatch({"message_type": "private", "user_id": "1"},
                                      "QQ音乐登录", True, master_cmds_only=True)
            self.assertTrue(ok)
            self.assertEqual(1, len(calls))
            self.assertFalse(mp.registry.dispatch({"message_type": "group", "group_id": "1", "user_id": "1"},
                                                  "QQ音乐登录", True, master_cmds_only=True))
            self.assertFalse(mp.registry.dispatch({"message_type": "private", "user_id": "2"},
                                                  "QQ音乐登录", False, master_cmds_only=True))
        self.assertEqual(1, len(calls), "群聊/非主人不能起 QQ 音乐登录会话")

    def test_notify_expired_throttled(self):
        import tempfile
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = os.path.join(tmp.name, "alert.json")
        with mock.patch.object(mp, "_qqm_cookie_alert_path", return_value=path), \
                mock.patch.object(mp, "get_config",
                                  side_effect=lambda k, d=None: ["2840771765"] if k == "MASTER_QQ" else d):
            self.assertTrue(mp._qqm_notify_expired())
            self.assertFalse(mp._qqm_notify_expired())
        self.assertEqual(1, len(self.sent))
        ev, text = self.sent[0]
        self.assertEqual("private", ev["message_type"])
        self.assertEqual(2840771765, ev["user_id"])
        self.assertIn("QQ音乐登录", text)

    def test_check_expired_only_qq_with_cookie(self):
        with mock.patch.object(mp, "_cookie", return_value="ck"), \
                mock.patch.object(mp, "_qqm_notify_expired") as m:
            mp._qqm_check_expired("qq")
            m.assert_called_once()
        with mock.patch.object(mp, "_cookie", return_value="ck"), \
                mock.patch.object(mp, "_qqm_notify_expired") as m2:
            mp._qqm_check_expired("netease")
            m2.assert_not_called()
        with mock.patch.object(mp, "_cookie", return_value=""), \
                mock.patch.object(mp, "_qqm_notify_expired") as m3:
            mp._qqm_check_expired("qq")
            m3.assert_not_called()

    def test_cookie_of_credential(self):
        c = mp._qqm_cookie_of({"musicid": 2840771765, "musickey": "MKEY"})
        self.assertEqual("uin=2840771765; qqmusic_uin=2840771765; qm_keyst=MKEY; qqmusic_key=MKEY", c)

    def test_save_cookie_writes_all_accounts(self):
        import json as _json
        import tempfile
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        for qq in ("111", "222"):
            d = os.path.join(tmp.name, "accounts", qq, "data")
            os.makedirs(d)
            with open(os.path.join(d, "music_parser_config.json"), "w", encoding="utf-8") as f:
                _json.dump({"settings": {"cookie_qq": "old", "enabled": True}, "commands": {}}, f)
        with mock.patch("utils.paths.home_dir", return_value=tmp.name), \
                mock.patch.object(mp, "CONFIG_FILE", os.path.join(tmp.name, "cur.json")), \
                mock.patch.object(mp, "_qqm_request_account_reload", return_value=True) as reload_mock:
            mp._qqm_save_cookie("uin=1; qqmusic_key=NEW")
            reload_mock.assert_called_once()
        for qq in ("111", "222"):
            p = os.path.join(tmp.name, "accounts", qq, "data", "music_parser_config.json")
            with open(p, encoding="utf-8") as f:
                d = _json.load(f)
            self.assertEqual("uin=1; qqmusic_key=NEW", d["settings"]["cookie_qq"])
            self.assertTrue(d["settings"]["enabled"], "写 cookie 不能丢其它设置")
        self.assertEqual("uin=1; qqmusic_key=NEW", mp._CONFIG["settings"]["cookie_qq"])

    def test_cookie_reload_uses_accountctl_not_sigusr1(self):
        import socket
        class FakeSock:
            def __init__(self, *a, **kw): pass
            def settimeout(self, v): pass
            def connect(self, addr): self.addr = addr
            def sendall(self, data): self.sent = data
            def close(self): pass
        fake = FakeSock()
        with mock.patch("utils.paths.home_dir", return_value=ROOT), \
             mock.patch.object(mp, "get_config", return_value="740979632"), \
             mock.patch.object(socket, "AF_UNIX", 1, create=True), \
             mock.patch.object(socket, "socket", return_value=fake), \
             mock.patch("os.kill") as kill:
            mp._qqm_request_account_reload()
        kill.assert_not_called()
        self.assertEqual(json.loads(fake.sent.decode("utf-8")), {"cmd": "reload", "qq": "740979632"})


if __name__ == "__main__":
    unittest.main()
