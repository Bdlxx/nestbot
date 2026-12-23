"""音乐解析插件单元测试（不联网 / 不启线程 / 不跑 ffmpeg）。

覆盖：指令词、列表 markdown + keyboard 结构、一键选歌、按钮回调、数字选歌、
过期/错群、notice/无直链、replacementId、缺 API key、接口出错、卡片失败回退文本、
schema 路径与 DEFAULT_CONFIG 一致。
"""

import copy
import os
import re
import sys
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
        self.sent = []
        mp._CONFIG = mp._deep_merge(copy.deepcopy(mp.DEFAULT_CONFIG),
                                    {"settings": {"api_key": "sk-test", "min_interval_sec": 0}})
        mp.send_message = lambda event, message: self.sent.append(message)
        mp._pt_enabled = lambda gid, key: True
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


class ListCardTest(_Base):
    def test_markdown_list(self):
        sess = self._search()
        self.assertIsNotNone(sess)
        msg = self.sent[0]
        self.assertIsInstance(msg, list)
        self.assertEqual("markdown", msg[0]["type"])
        content = msg[0]["data"]["content"]
        self.assertIn("♫ 网易云点歌 ♫", content)
        self.assertIn("共 10 首", content)
        self.assertIn("01. [晴天](https://music.163.com/song?id=1) ↗", content)
        self.assertIn("🎤 歌手1", content)
        self.assertIn("💿 专辑1", content)
        self.assertIn("10. ", content)

    def test_netease_link_no_hash(self):
        """网易云链接去掉 /#/ —— video_parser 的 ncm 正则匹配 music.163.com/#/song?id=…"""
        self._search()
        content = self.sent[0][0]["data"]["content"]
        self.assertNotIn("/#/song", content)
        self.assertIn("https://music.163.com/song?id=1", content)
        self.assertEqual("https://music.163.com/song?id=1",
                         mp._norm_link("https://music.163.com/#/song?id=1"))

    def test_keyboard_structure(self):
        sess = self._search()
        token = sess["token"]
        kb = self.sent[0][0]["data"]["keyboard"]
        rows = kb["content"]["rows"]
        self.assertLessEqual(len(rows), 5)
        for row in rows:
            self.assertLessEqual(len(row["buttons"]), 5)
        btns = [b for r in rows[:-1] for b in r["buttons"]]
        self.assertEqual(10, len(btns))
        self.assertEqual("点歌选 %s 1" % token, btns[0]["action"]["data"])
        self.assertEqual("点歌选 %s 10" % token, btns[9]["action"]["data"])
        self.assertEqual(2, btns[0]["action"]["type"])
        self.assertTrue(btns[0]["action"]["enter"])
        self.assertEqual({"type": 2}, btns[0]["action"]["permission"])
        self.assertEqual("music_%s_1" % token, btns[0]["id"])
        rbtn = rows[-1]["buttons"][0]
        self.assertEqual("刷新列表 %s" % token, rbtn["action"]["data"])
        # token 唯一、存在 session
        self.assertIn(token, mp._SESSIONS)
        self.assertEqual("netease", sess["platform"])

    def test_custom_max_results(self):
        mp._CONFIG["settings"]["max_results"] = 3
        sess = self._search()
        content = self.sent[0][0]["data"]["content"]
        self.assertNotIn("04. ", content)
        kb = self.sent[0][0]["data"]["keyboard"]
        btns = [b for r in kb["content"]["rows"][:-1] for b in r["buttons"]]
        self.assertEqual(3, len(btns))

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
        self.assertIn("voice", got)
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
        self.assertNotIn(token, mp._SESSIONS)
        self.assertIn("voice", got)
        arkcalls = [p for p in self.calls if p[0] == "qq-musicark"]
        self.assertEqual(1, len(arkcalls))
        params = arkcalls[0][1]
        self.assertEqual("netease", params["format"])
        self.assertEqual("晴天", params["song"])
        self.assertEqual("RyaVocal", params["singer"])
        self.assertEqual("http://m/1.mp3", params["url"])
        self.assertEqual("https://music.163.com/#/song?id=1", params["jump"])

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
            self.assertFalse(mp.handle(_ev("1", user="99999")))     # 别人数字不接管
            self.assertFalse(mp.handle(_ev("1", group="80000")))
        self.assertEqual([(token, 1)], picked)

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
        self.assertIn("voice", got)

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
        self.assertIs(True, s["send_voice"])
        self.assertEqual(30, s["voice_seconds"])
        self.assertEqual("点歌", mp.DEFAULT_CONFIG["commands"]["search"])
        self.assertEqual("开启点歌", mp.DEFAULT_CONFIG["commands"]["enable"])
        self.assertEqual("关闭点歌", mp.DEFAULT_CONFIG["commands"]["disable"])

    def test_keyboard_max_rows(self):
        items = ITEMS * 2
        kb = mp.build_keyboard("tok123", items[:20])
        self.assertLessEqual(len(kb["content"]["rows"]), 5)
        for row in kb["content"]["rows"]:
            self.assertLessEqual(len(row["buttons"]), 5)

    def test_kugou_duration_in_md(self):
        it = [{"id": "H", "title": "晴天", "author": "周杰伦", "album": "叶惠美",
               "duration_str": "04:29", "quality": "标准音质"}]
        md = mp.build_list_md("kugou", "晴天", it)
        self.assertIn("⏱ 04:29", md)
        self.assertIn("https://www.kugou.com/song/#hash=H", md)


if __name__ == "__main__":
    unittest.main()
