"""P3 投递器离线测试：能力路由 / 渲染 / 跨账号分段 / sends 审计 / 官方 markdown。

不联网；官方侧用 FakeApi，NapCat 侧用假 sender。
跑法：python3 -m unittest tests.test_delivery -v
"""

import json
import os
import sqlite3
from contextlib import closing
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from delivery import render_napcat, render_official
from delivery.planner import plan
from delivery.router import DeliveryRouter
from core.store import MessageStore
from platforms.qq_official import OneBotWsShim, ReplyBook
from transports.base import Capabilities
import utils.group_state as _group_state

MIGRATIONS = os.path.join(ROOT, "db", "migrations")

OFFICIAL_CAPS = Capabilities(text=True, image=True, voice=True, video=True, file=True,
                             forward=False, card_tuwen=True, markdown=True, keyboard=True,
                             at_all=False, quote=True, member_list=False, like=False)
NAPCAT_CAPS = Capabilities(text=True, image=True, sticker=True, voice=True, video=True,
                           file=True, forward=True, card_tuwen=True, markdown=False,
                           keyboard=False, at_all=True, quote=True, member_list=True, like=True)


def _event():
    return {"post_type": "message", "message_type": "group", "group_id": 315471269,
            "user_id": 2840771765, "message_id": 1, "self_id": 740979632,
            "raw_message": "", "sender": {"nickname": "t"}}


class PlannerTest(unittest.TestCase):
    def _parts(self, segs, order=("official", "napcat"), caps=None):
        return plan(segs, caps or {"official": OFFICIAL_CAPS, "napcat": NAPCAT_CAPS}, order=order)

    def test_text_and_video_split_by_capability(self):
        # 2026-12-01 起：NapCat 在群（或未知）时视频优先 NapCat
        parts = self._parts([{"type": "text", "data": {"text": "看"}},
                             {"type": "video", "data": {"url": "u"}}])
        self.assertEqual([p.transport for p in parts], ["official", "napcat"])
        self.assertEqual(parts[1].reason, "napcat-in-group")

    def test_official_only_video_degrades(self):
        parts = self._parts([{"type": "video", "data": {}}],
                            caps={"official": OFFICIAL_CAPS})
        self.assertEqual(parts[0].transport, "official")
        self.assertEqual(parts[0].degrade, "summary")

    def test_napcat_only_markdown_degrades_to_text(self):
        parts = self._parts([{"type": "markdown", "data": {"content": "# hi"}}],
                            caps={"napcat": NAPCAT_CAPS})
        self.assertEqual(parts[0].transport, "napcat")
        self.assertEqual(parts[0].degrade, "text")

    def test_consecutive_same_transport_grouped(self):
        parts = self._parts([{"type": "text", "data": {"text": "a"}},
                             {"type": "text", "data": {"text": "b"}}])
        self.assertEqual(len(parts), 1)
        self.assertEqual(len(parts[0].segments), 2)

    def test_sticker_prefers_official(self):
        segs = [{"type": "image", "data": {"file": "base64://AA", "sub_type": 1,
                                           "summary": "[动画表情]"}}]
        parts = self._parts(segs)
        self.assertEqual(parts[0].transport, "official")
        self.assertEqual(parts[0].reason, "sticker->image")

    def test_sticker_official_only_is_image(self):
        segs = [{"type": "image", "data": {"file": "base64://AA", "sub_type": 1}}]
        parts = self._parts(segs, caps={"official": OFFICIAL_CAPS})
        self.assertEqual(parts[0].transport, "official")
        self.assertEqual(parts[0].degrade, "")

    def test_record_routes_as_voice(self):
        """record 段必须按 voice 能力路由，不能被当成"不支持"而降级丢弃。"""
        segs = [{"type": "record", "data": {"file": "base64://AAAA"}}]
        parts = self._parts(segs)
        self.assertEqual(parts[0].transport, "official")
        self.assertEqual(parts[0].degrade, "")
        self.assertEqual(render_official.to_onebot(parts[0].segments, degrade=parts[0].degrade),
                         [{"type": "record", "data": {"file": "base64://AAAA"}}])

    def test_forward_prefers_napcat(self):
        parts = self._parts([{"type": "forward", "data": {"messages": []}}])
        self.assertEqual(parts[0].transport, "napcat")


class RenderTest(unittest.TestCase):
    def test_markdown_to_text(self):
        out = render_napcat.to_onebot([{"type": "markdown",
                                        "data": {"content": "# 标题\n**粗体** [x](https://u)"}}])
        self.assertEqual(out[0]["type"], "text")
        self.assertIn("标题", out[0]["data"]["text"])
        self.assertNotIn("**", out[0]["data"]["text"])

    def setUp(self):
        os.environ["QQ_STICKER_MAX_PX"] = "140"

    def tearDown(self):
        os.environ.pop("QQ_STICKER_MAX_PX", None)

    def test_sticker_no_shrink_when_disabled(self):
        from PIL import Image
        from io import BytesIO
        import base64 as _b64
        os.environ["QQ_STICKER_MAX_PX"] = "0"
        buf = BytesIO()
        Image.new("RGB", (507, 512), (1, 2, 3)).save(buf, format="JPEG")
        data = "base64://" + _b64.b64encode(buf.getvalue()).decode()
        out = render_official.to_onebot([{"type": "image", "data": {"file": data, "sub_type": 1}}])
        self.assertEqual(out[0]["data"]["file"], data)

    def test_official_sticker_is_shrunk(self):
        from PIL import Image
        from io import BytesIO
        import base64 as _b64
        buf = BytesIO()
        Image.new("RGB", (507, 512), (10, 120, 40)).save(buf, format="JPEG")
        data = "base64://" + _b64.b64encode(buf.getvalue()).decode()
        seg = {"type": "image", "data": {"file": data, "sub_type": 1}}
        out = render_official.to_onebot([seg])
        raw = _b64.b64decode(out[0]["data"]["file"][len("base64://"):])
        with Image.open(BytesIO(raw)) as im:
            self.assertLessEqual(max(im.size), 140)

    def test_napcat_sticker_is_shrunk(self):
        from PIL import Image
        from io import BytesIO
        import base64 as _b64
        buf = BytesIO()
        Image.new("RGB", (507, 512), (200, 30, 30)).save(buf, format="JPEG")
        data = "base64://" + _b64.b64encode(buf.getvalue()).decode()
        seg = {"type": "image", "data": {"file": data, "sub_type": 1}}
        out = render_napcat.to_onebot([seg])
        self.assertEqual(out[0]["data"]["sub_type"], 1)
        raw = _b64.b64decode(out[0]["data"]["file"][len("base64://"):])
        with Image.open(BytesIO(raw)) as im:
            self.assertLessEqual(max(im.size), 140)

    def test_card_to_json_on_napcat(self):
        card = {"type": "tuwen", "title": "t", "desc": "d"}
        out = render_napcat.to_onebot([{"type": "card", "data": {"card": card}}])
        self.assertEqual(out[0]["type"], "json")
        self.assertEqual(out[0]["data"], card)

    def test_official_forward_becomes_text(self):
        seg = {"type": "forward", "data": {"messages": [
            {"type": "node", "data": {"content": [{"type": "text", "data": {"text": "hi"}}]}}]}}
        out = render_official.to_onebot([seg])
        self.assertEqual(out[0]["type"], "text")
        self.assertIn("合并转发", out[0]["data"]["text"])

    def test_official_json_tuwen_becomes_card(self):
        card = {"type": "tuwen", "title": "t"}
        out = render_official.to_onebot([{"type": "json", "data": {"card": card}}])
        self.assertEqual(out[0]["type"], "card")
        self.assertEqual(out[0]["data"]["card"], card)


class RouterTest(unittest.TestCase):
    def setUp(self):
        # 群状态来自运行期文件 <实例>/data/group_membership.json；单测不能依赖它，
        # 否则同一份代码在"有这个文件/没这个文件"的机器上一红一绿（2026-12-04 实测踩到）。
        self._orig_allowed = _group_state.allowed_transports
        self._orig_napcat_in_group = _group_state.napcat_in_group
        _group_state.allowed_transports = lambda gid: ["official", "napcat"]
        _group_state.napcat_in_group = lambda gid: None
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = self.tmp.name
        os.makedirs(os.path.join(self.dir, "data"))
        self.store = MessageStore(self.dir,
                                  db_path=os.path.join(self.dir, "data", "m.db"),
                                  migrations_dir=MIGRATIONS, log=lambda _m: None)
        self.assertTrue(self.store.start())
        self.sent = []
        self.ok = {"official": True, "napcat": True}

        def sender(name):
            def _send(event, segs, on_ok):
                self.sent.append((name, segs, on_ok is not None))
                return self.ok[name]
            return _send

        self.router = DeliveryRouter(
            {"official": sender("official"), "napcat": sender("napcat")},
            {"official": OFFICIAL_CAPS, "napcat": NAPCAT_CAPS},
            order=("official", "napcat"), gap_sec=0, store=self.store,
            log=lambda _m: None)

    def tearDown(self):
        _group_state.allowed_transports = self._orig_allowed
        _group_state.napcat_in_group = self._orig_napcat_in_group
        self.store.close()
        self.tmp.cleanup()

    def test_split_send_with_audit(self):
        called = []
        ok = self.router.send(_event(),
                              [{"type": "text", "data": {"text": "hi"}},
                               {"type": "video", "data": {"url": "u"}}],
                              on_ok=called.append)
        self.store.flush()
        self.assertTrue(ok)
        self.assertEqual([x[0] for x in self.sent], ["official", "napcat"])
        self.assertTrue(self.sent[0][2])      # on_ok 只挂第一段
        self.assertFalse(self.sent[1][2])
        with closing(sqlite3.connect(os.path.join(self.dir, "data", "m.db"))) as c:
            rows = c.execute("SELECT transport, status FROM sends ORDER BY created_at").fetchall()
        self.assertEqual(rows, [("official", "sent"), ("napcat", "sent")])

    def test_reply_prefers_event_transport(self):
        event = _event()
        event["_canonical"] = {"transport": "napcat"}
        self.router.send(event, [{"type": "text", "data": {"text": "hi"}}])
        self.assertEqual(self.sent[0][0], "napcat")

    def test_fallback_when_official_fails(self):
        self.ok["official"] = False
        ok = self.router.send(_event(), [{"type": "text", "data": {"text": "hi"}}])
        self.store.flush()
        self.assertTrue(ok)
        self.assertEqual([x[0] for x in self.sent], ["official", "napcat"])
        self.assertEqual(self.router.stats()["fallbacks"], 1)

    def test_all_fail_returns_false(self):
        self.ok = {"official": False, "napcat": False}
        ok = self.router.send(_event(), [{"type": "text", "data": {"text": "hi"}}])
        self.store.flush()
        self.assertFalse(ok)
        self.assertEqual(self.router.stats()["failed"], 1)

    def test_record_goes_to_sender(self):
        ok = self.router.send(_event(), [{"type": "record", "data": {"file": "base64://AA"}}])
        self.store.flush()
        self.assertTrue(ok)
        self.assertEqual(self.sent[0][0], "official")
        self.assertEqual([x.get("type") for x in self.sent[0][1]], ["record"])

    def test_forward_goes_napcat(self):
        ok = self.router.forward(_event(), [{"type": "node", "data": {"content": []}}])
        self.store.flush()
        self.assertTrue(ok)
        self.assertEqual(self.sent[0][0], "napcat")
        self.assertEqual(self.sent[0][1][0]["type"], "forward")


class FakeApi:
    app_id = "102000000"

    def __init__(self):
        self.calls = []
        self.n = 0

    def _resp(self):
        self.n += 1
        return {"id": f"mid-{self.n}"}

    def send_group_text(self, gid, content, **ids):
        self.calls.append(("text", content, ids))
        return self._resp()

    def send_c2c_text(self, uid, content, **ids):
        self.calls.append(("c2c_text", content, ids))
        return self._resp()

    def send_group_markdown(self, gid, content, *, keyboard=None, **ids):
        self.calls.append(("markdown", content, keyboard, ids))
        return self._resp()

    def send_c2c_markdown(self, uid, content, *, keyboard=None, **ids):
        self.calls.append(("c2c_markdown", content, keyboard, ids))
        return self._resp()

    def send_group_card(self, gid, card, **ids):
        self.calls.append(("card", card, ids))
        return self._resp()

    def upload(self, mt, tid, data=None, *, url="", file_type=1, file_name=""):
        self.calls.append(("upload", file_type, file_name, len(data or b"")))
        return "FI_sticker"

    def upload_markdown_image(self, data, filename="cover.jpg", content_type="image/jpeg"):
        self.calls.append(("upload_md", filename, content_type, len(data or b"")))
        return "qqbot-media://image/v1/abc"

    def send_group_media(self, gid, file_info, **ids):
        self.calls.append(("media", file_info, ids))
        return self._resp()

    def send_c2c_card(self, uid, card, **ids):
        self.calls.append(("c2c_card", card, ids))
        return self._resp()


class OfficialMarkdownTest(unittest.TestCase):
    def test_shim_sends_markdown_with_keyboard(self):
        api = FakeApi()
        shim = OneBotWsShim(api, ReplyBook())
        req = {"action": "send_group_msg",
               "params": {"group_id": "G1",
                          "message": [{"type": "markdown",
                                       "data": {"content": "# hi",
                                                "keyboard": {"content": {"rows": []}}}}]},
               "echo": "e1"}
        self.assertTrue(shim.send(json.dumps(req)))
        kind, content, keyboard, _ids = api.calls[0]
        self.assertEqual(kind, "markdown")
        self.assertEqual(content, "# hi")
        self.assertEqual(keyboard, {"content": {"rows": []}})

    def test_shim_plain_image_stays_media(self):
        from PIL import Image
        from io import BytesIO
        import base64 as _b64
        buf = BytesIO()
        Image.new("RGB", (40, 40), (0, 0, 255)).save(buf, format="PNG")
        data = "base64://" + _b64.b64encode(buf.getvalue()).decode()
        api = FakeApi()
        shim = OneBotWsShim(api, ReplyBook())
        req = {"action": "send_group_msg",
               "params": {"group_id": "G1",
                          "message": [{"type": "image", "data": {"file": data}}]},
               "echo": "e10"}
        self.assertTrue(shim.send(json.dumps(req)))
        kinds = [c[0] for c in api.calls]
        self.assertIn("media", kinds)
        self.assertNotIn("markdown", kinds)

    def test_shim_sends_tuwen_card(self):
        api = FakeApi()
        shim = OneBotWsShim(api, ReplyBook())
        card = {"type": "tuwen", "title": "t"}
        req = {"action": "send_group_msg",
               "params": {"group_id": "G1",
                          "message": [{"type": "card", "data": {"card": card}}]},
               "echo": "e2"}
        self.assertTrue(shim.send(json.dumps(req)))
        self.assertEqual(api.calls[0][0], "card")
        self.assertEqual(api.calls[0][1], card)


if __name__ == "__main__":
    unittest.main()


class OfficialMediaSizeTest(unittest.TestCase):
    """video/file 按官方富媒体软限制分流：限内官方发，超限/未知走 NapCat。

    官方文档：图片 20MB / 视频 30MB / 语音 20MB / 文件 200MB 为软限，
    超过软限会被降级成「文件」形态，所以按软限判断（2026-12-01 用户要求）。
    """

    def _caps(self):
        from transports.base import Capabilities
        return {'official': Capabilities(text=True, image=True, video=True, file=True,
                                         voice=True, markdown=True),
                'napcat': Capabilities(text=True, image=True, video=True, file=True, voice=True)}

    def test_video_within_limit_goes_official_when_napcat_absent(self):
        import tempfile, os
        from delivery.planner import plan
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, 'a.mp4')
            with open(p, 'wb') as f:
                f.write(b'0' * (5 << 20))
            # 明确知道 NapCat 不在这个群 → 官方发
            parts = plan([{'type': 'video', 'data': {'file': p}}], self._caps(),
                         order=('official', 'napcat'), napcat_in_group=False)
        self.assertEqual([(x.transport, x.reason) for x in parts],
                         [('official', 'official-media<=30MB')])

    def test_video_within_limit_goes_napcat_when_present(self):
        import tempfile, os
        from delivery.planner import plan
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, 'a.mp4')
            with open(p, 'wb') as f:
                f.write(b'0' * (5 << 20))
            # NapCat 在群 → 即便 ≤30MB 也走 NapCat（官方上传实测会超时）
            parts = plan([{'type': 'video', 'data': {'file': p}}], self._caps(),
                         order=('official', 'napcat'), napcat_in_group=True)
        self.assertEqual([(x.transport, x.reason) for x in parts],
                         [('napcat', 'napcat-in-group')])

    def test_video_over_limit_goes_napcat(self):
        import tempfile, os
        from delivery.planner import plan
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, 'b.mp4')
            with open(p, 'wb') as f:
                f.write(b'0' * (40 << 20))
            parts = plan([{'type': 'video', 'data': {'file': p}}], self._caps(),
                         order=('official', 'napcat'), napcat_in_group=False)
        self.assertEqual([(x.transport, x.reason) for x in parts],
                         [('napcat', 'over-limit')])

    def test_unknown_size_goes_napcat(self):
        from delivery.planner import plan
        parts = plan([{'type': 'file', 'data': {'file': 'https://example.com/a.zip'}}],
                     self._caps(), order=('official', 'napcat'), napcat_in_group=False)
        self.assertEqual([(x.transport, x.reason) for x in parts],
                         [('napcat', 'over-limit')])
