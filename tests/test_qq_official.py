"""QQ 官方机器人接入层离线测试（不联网、不需要 AppID）

覆盖：
- 官方事件 → OneBot v11 形状（群 / 私聊 / 附件 / @）
- 文本切分、消息段拆条（官方不支持图文混排）
- 发送 shim：msg_id 被动回复、msg_seq 递增、超限回退主动消息
- base64 图片上传、撤回映射、http_get 兜底映射

跑法：python3 -m unittest tests.test_qq_official -v
"""

import base64
import json
import os
import socket
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from platforms.qq_official import (  # noqa: E402
    OfficialConfig, OneBotWsShim, QQOpenApi, ReplyBook, TokenProvider,
    _parts_from_segments, _split_text, event_to_onebot,
)


class FakeApi:
    """记录所有发送动作的假 API（结构对齐 QQOpenApi 的公开方法）。"""

    app_id = "102000000"

    def __init__(self):
        self.calls = []
        self.next_id = 100
        self.last_id = ""

        class _T:
            def get(self, force=False):
                return "fake-token"

        self._token = _T()

    def _resp(self):
        self.next_id += 1
        self.last_id = f"mid-{self.next_id}"
        return {"id": self.last_id}

    def send_group_text(self, gid, content, **ids):
        self.calls.append(("group_text", gid, content, ids))
        return self._resp()

    def send_c2c_text(self, uid, content, **ids):
        self.calls.append(("c2c_text", uid, content, ids))
        return self._resp()

    def send_group_media(self, gid, info, **ids):
        self.calls.append(("group_media", gid, info, ids))
        return self._resp()

    def send_c2c_media(self, uid, info, **ids):
        self.calls.append(("c2c_media", uid, info, ids))
        return self._resp()

    def upload(self, target, target_id, data=None, *, url="", file_type=1, file_name="image.png"):
        self.calls.append(("upload", target, target_id, len(data or b""), url, file_type, file_name))
        return "file-info-1"

    def recall(self, target, target_id, message_id):
        self.calls.append(("recall", target, target_id, message_id))
        return {}


class EventConvertTest(unittest.TestCase):
    def test_group_at_message(self):
        d = {
            "id": "ROBOT1.0_abc",
            "content": " 签到 ",
            "group_openid": "G1",
            "timestamp": "2026-07-21T10:00:00+08:00",
            "author": {"id": "A1", "member_openid": "M1", "username": "小明",
                       "member_nickname": "群名片", "member_role": "admin"},
            "mentions": [{"member_openid": "M2", "member_nickname": "小红"}],
            "attachments": [{"content_type": "image/jpeg", "url": "https://x/a.jpg",
                             "filename": "a.jpg"}],
        }
        ev = event_to_onebot("GROUP_AT_MESSAGE_CREATE", d, "EV1", self_id="BOT1")
        self.assertEqual(ev["message_type"], "group")
        self.assertEqual(ev["group_id"], "G1")
        self.assertEqual(ev["user_id"], "M1")
        self.assertEqual(ev["raw_message"], " 签到 ")
        self.assertEqual(ev["message_id"], "ROBOT1.0_abc")
        self.assertEqual(ev["sender"]["card"], "群名片")
        types = [s["type"] for s in ev["message"]]
        # 合成 at(自己) + 文本 + mentions + 图片
        self.assertEqual(types, ["at", "text", "at", "image"])
        self.assertEqual(ev["message"][0]["data"]["qq"], "BOT1")
        self.assertEqual(ev["_qq_official"]["msg_id"], "ROBOT1.0_abc")

    def test_c2c_message(self):
        d = {
            "id": "ROBOT1.0_p",
            "content": "你好",
            "timestamp": "2026-07-21T10:00:00+08:00",
            "author": {"user_openid": "U1", "username": "阿伟"},
        }
        ev = event_to_onebot("C2C_MESSAGE_CREATE", d, "EV2", self_id="BOT1")
        self.assertEqual(ev["message_type"], "private")
        self.assertEqual(ev["user_id"], "U1")
        self.assertEqual(ev["group_id"], "")
        self.assertEqual(ev["message"][0]["data"]["text"], "你好")

    def test_unknown_event(self):
        self.assertIsNone(event_to_onebot("GUILD_CREATE", {}, "EV3"))

    def test_group_quote_sets_reply_segment(self):
        d = {
            "id": "Q1", "content": "这是什么",
            "group_openid": "G1", "timestamp": "2026-07-21T10:00:00+08:00",
            "author": {"member_openid": "U1", "username": "小明"},
            "message_scene": {"ext": ["msg_idx=REFIDX_Q1", "ref_msg_idx=REFIDX_IMG"]},
        }
        ev = event_to_onebot("GROUP_AT_MESSAGE_CREATE", d, "EVQ", self_id="BOT1")
        self.assertEqual(ev["message"][0], {"type": "reply", "data": {"id": "REFIDX_IMG"}})
        self.assertEqual(ev["_qq_official"]["msg_idx"], "REFIDX_Q1")
        self.assertEqual(ev["_qq_official"]["ref_msg_idx"], "REFIDX_IMG")

    def test_get_msg_from_cache(self):
        import tempfile
        from platforms.qq_official import QQOfficialRuntime
        tmp = tempfile.mkdtemp(prefix="qq-cache-")
        try:
            r = QQOfficialRuntime(tmp)
            shim = OneBotWsShim(FakeApi(), ReplyBook(), msg_cache=r._msg_cache)
            ev = {
                "message_id": "M1", "message": [
                    {"type": "text", "data": {"text": "看图"}},
                    {"type": "image", "data": {"url": "https://x/a.jpg", "file": "https://x/a.jpg"}},
                ],
                "raw_message": "看图", "sender": {"nickname": "小明"}, "user_id": "123456789",
                "group_id": "987654321", "time": 1,
                "_qq_official": {"msg_idx": "REFIDX_M1", "event_id": "E"},
            }
            r._cache_message(ev)
            got = shim.http_api("get_msg", {"message_id": "REFIDX_M1"})
            self.assertEqual(got["status"], "ok")
            self.assertEqual(got["data"]["message"][1]["data"]["url"], "https://x/a.jpg")
            self.assertEqual(got["data"]["sender"]["nickname"], "小明")
        finally:
            import shutil
            shutil.rmtree(tmp, ignore_errors=True)

    def test_group_full_message_without_at(self):
        d = {
            "id": "F1", "content": "<@other> 大家早上好",
            "group_openid": "G1", "timestamp": "2026-07-21T10:00:00+08:00",
            "author": {"member_openid": "U1", "username": "小明"},
            "mentions": [{"member_openid": "other", "username": "小红"}],
        }
        ev = event_to_onebot("GROUP_MESSAGE_CREATE", d, "EVF1", self_id="BOT1")
        self.assertFalse(ev["_qq_official"]["is_at_bot"])
        self.assertTrue(ev["_qq_official"]["full_message"])
        self.assertEqual(ev["raw_message"], "大家早上好")
        self.assertEqual([s["type"] for s in ev["message"]], ["text", "at"])

    def test_group_full_message_with_at(self):
        d = {
            "id": "F2", "content": "<@BOTOPENID> /签到",
            "group_openid": "G1", "timestamp": "2026-07-21T10:00:00+08:00",
            "author": {"member_openid": "U1", "username": "小明"},
            "mentions": [{"member_openid": "BOTOPENID", "is_you": True}],
        }
        ev = event_to_onebot("GROUP_MESSAGE_CREATE", d, "EVF2", self_id="BOT1")
        self.assertTrue(ev["_qq_official"]["is_at_bot"])
        self.assertEqual(ev["raw_message"], "/签到")
        self.assertEqual(ev["message"][0]["type"], "at")


class SegmentTest(unittest.TestCase):
    def test_split_text(self):
        self.assertEqual(_split_text("", 10), [])
        self.assertEqual(_split_text("abc", 10), ["abc"])
        chunks = _split_text("a" * 25, 10)
        self.assertEqual(len(chunks), 3)
        self.assertEqual("".join(chunks), "a" * 25)
        # 优先在换行处切
        chunks = _split_text("12345\n67890\nxyz", 8)
        self.assertEqual(chunks[0], "12345")

    def test_parts_merge_text_and_isolate_media(self):
        segs = [
            {"type": "text", "data": {"text": "看："}},
            {"type": "image", "data": {"file": "base64://" + base64.b64encode(b"PNG").decode()}},
            {"type": "text", "data": {"text": " 好"}},
        ]
        parts = _parts_from_segments(segs)
        self.assertEqual([p["kind"] for p in parts], ["text", "image", "text"])
        self.assertEqual(parts[0]["text"], "看：")
        self.assertEqual(parts[1]["data"], b"PNG")


class ShimTest(unittest.TestCase):
    def setUp(self):
        self.api = FakeApi()
        self.book = ReplyBook(ttl=60, max_seq=3)
        self.shim = OneBotWsShim(self.api, self.book)
        self.shim.passive_reply = True
        self.shim.text_limit = 100

    def test_group_text_passive_reply_seq(self):
        self.book.begin(("group", "G1"), msg_id="m1", event_id="e1")
        self.shim.send('{"action":"send_group_msg","params":{"group_id":"G1",'
                       '"message":[{"type":"text","data":{"text":"你好"}}]},"echo":"x1"}')
        self.shim.send('{"action":"send_group_msg","params":{"group_id":"G1",'
                       '"message":"再一条"},"echo":"x2"}')
        kinds = [c for c in self.api.calls if c[0] == "group_text"]
        self.assertEqual(len(kinds), 2)
        self.assertEqual(kinds[0][3], {"msg_id": "m1", "event_id": "e1", "msg_seq": 1})
        self.assertEqual(kinds[1][3], {"msg_id": "m1", "event_id": "e1", "msg_seq": 2})

    def test_reply_limit_falls_back_to_active(self):
        self.book.begin(("group", "G1"), msg_id="m1")
        for _ in range(4):
            self.shim.send('{"action":"send_group_msg","params":{"group_id":"G1",'
                           '"message":"x"},"echo":null}')
        calls = [c for c in self.api.calls if c[0] == "group_text"]
        self.assertEqual(calls[2][3]["msg_seq"], 3)
        self.assertEqual(calls[3][3], {})  # 第 4 条起不再带 msg_id

    def test_image_upload_then_media(self):
        self.book.begin(("group", "G1"), msg_id="m1")
        b64 = base64.b64encode(b"PNGDATA").decode()
        self.shim.send('{"action":"send_group_msg","params":{"group_id":"G1",'
                       '"message":[{"type":"image","data":{"file":"base64://' + b64 + '"}}]}}')
        self.assertEqual(self.api.calls[0][0], "upload")
        self.assertEqual(self.api.calls[0][3], len(b"PNGDATA"))
        self.assertEqual(self.api.calls[1][0], "group_media")
        self.assertEqual(self.api.calls[1][2], "file-info-1")
        self.assertEqual(self.api.calls[1][3]["msg_id"], "m1")

    def test_forward_becomes_text(self):
        self.shim.send('{"action":"send_group_forward_msg","params":{"group_id":"G1",'
                       '"messages":[{"type":"node","data":{"name":"A","content":'
                       '[{"type":"text","data":{"text":"hi"}}]}}]}}')
        call = [c for c in self.api.calls if c[0] == "group_text"][0]
        self.assertIn("A：hi", call[2])

    def test_recall_uses_sent_map(self):
        self.book.begin(("group", "G1"), msg_id="m1")
        self.shim.send('{"action":"send_group_msg","params":{"group_id":"G1","message":"x"}}')
        mid = self.api.last_id
        self.shim.send('{"action":"delete_msg","params":{"message_id":"%s"}}' % mid)
        self.assertEqual(self.api.calls[-1], ("recall", "group", "G1", mid))

    def test_http_api_mapping(self):
        self.shim.bot_id = "BOT1"
        self.shim.bot_name = "小助手"
        self.assertTrue(self.shim.http_api("get_login_info")["data"]["nickname"] == "小助手")
        self.assertEqual(self.shim.http_api("get_group_member_list")["data"], [])
        self.assertEqual(self.shim.http_api("send_like")["status"], "failed")
        self.assertIsNone(self.shim.http_api("get_stranger_info"))


class ConfigTest(unittest.TestCase):
    def test_from_dict(self):
        c = OfficialConfig.from_dict({
            "QQ_APP_ID": "123", "QQ_APP_SECRET": "s", "QQ_INTENTS": "33554432",
            "QQ_REPLY_MAX": "5", "QQ_GROUP_ALIASES": {"G1": "测试群"},
        })
        self.assertEqual(c.app_id, "123")
        self.assertEqual(c.intents, 33554432)
        self.assertEqual(c.group_aliases["G1"], "测试群")
        self.assertEqual(c.missing(), [])

    def test_missing(self):
        self.assertEqual(OfficialConfig.from_dict({}).missing(), ["QQ_APP_ID", "QQ_APP_SECRET"])


class TokenTest(unittest.TestCase):
    def test_token_request_payload(self):
        # 不发网络请求，只验证 URL 列表与 payload 组装逻辑的可导入性
        c = OfficialConfig(app_id="a", app_secret="b")
        t = TokenProvider(c)
        self.assertEqual(t._token, "")


if __name__ == "__main__":
    unittest.main()


@unittest.skipUnless(hasattr(socket, "AF_UNIX"), "本机 Python 无 AF_UNIX")
class ControlServerTest(unittest.TestCase):
    """面板调试通道：Unix socket 收发一行 JSON。"""

    def setUp(self):
        import tempfile
        from platforms.qq_official import ControlServer

        self.tmp = tempfile.mkdtemp(prefix="qq-ctrl-")
        self.path = os.path.join(self.tmp, "control.sock")
        self.api = FakeApi()
        self.book = ReplyBook()
        self.shim = OneBotWsShim(self.api, self.book)
        self.shim.bot_name = "小助手"
        self.srv = ControlServer(self.path, self.shim,
                                 status=lambda: {"online": True, "bot_name": "小助手"})
        self.srv.start()

    def tearDown(self):
        import shutil
        self.srv.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _call(self, req):
        import socket
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.settimeout(5)
        s.connect(self.path)
        s.sendall((__import__("json").dumps(req, ensure_ascii=False) + "\n").encode())
        buf = b""
        while b"\n" not in buf:
            chunk = s.recv(4096)
            if not chunk:
                break
            buf += chunk
        s.close()
        return __import__("json").loads(buf.decode().strip())

    def test_status(self):
        r = self._call({"action": "status"})
        self.assertTrue(r["ok"])
        self.assertTrue(r["online"])
        self.assertEqual(r["bot_name"], "小助手")

    def test_send_group_text(self):
        self.book.begin(("group", "G1"), msg_id="m1")
        r = self._call({"action": "send", "mode": "group", "target": "G1", "text": "调试"})
        self.assertTrue(r["ok"], r)
        self.assertEqual(self.api.calls[0][0], "group_text")
        self.assertEqual(self.api.calls[0][2], "调试")
        self.assertEqual(self.api.calls[0][3]["msg_id"], "m1")

    def test_rejects_bad_request(self):
        r = self._call({"action": "send", "mode": "group", "target": "", "text": "x"})
        self.assertFalse(r["ok"])
        self.assertIn("target", r["error"])


class PanelDebugSendTest(unittest.TestCase):
    """面板「设置 → 调试发送」接口（官方实例走控制 socket）。"""

    def setUp(self):
        import tempfile
        from platforms.qq_official import ControlServer

        web_dir = os.path.join(ROOT, "web")
        if web_dir not in sys.path:
            sys.path.insert(0, web_dir)
        import api as panel_api

        self.panel_api = panel_api
        self.tmp = tempfile.mkdtemp(prefix="qq-panel-debug-")
        os.makedirs(os.path.join(self.tmp, "data"), exist_ok=True)
        self.sock = os.path.join(self.tmp, "data", "control.sock")
        with open(os.path.join(self.tmp, "config.json"), "w", encoding="utf-8") as f:
            json.dump({"PLATFORM": "qq_official", "QQ_CONTROL_SOCKET": self.sock}, f)

        self.api = FakeApi()
        shim = OneBotWsShim(self.api, ReplyBook())
        self.srv = ControlServer(self.sock, shim, status=lambda: {"online": True})
        self.srv.start()

        self.key = "qbot_debug_test"
        panel_api.BOTS[self.key] = {
            "name": "测试官方", "qq": self.key, "dir": self.tmp, "master": "",
            "screen": "qbot_debug_test", "napcat_port": 3000,
            "platform": "qq_official", "app_id": "102000000",
        }
        self.client = panel_api.app.test_client()
        with self.client.session_transaction() as sess:
            sess["authenticated"] = True
            sess["allowed"] = "*"
            sess["exp"] = 9999999999

    def tearDown(self):
        import shutil
        self.panel_api.BOTS.pop(self.key, None)
        self.srv.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    @unittest.skipUnless(hasattr(socket, "AF_UNIX"), "本机 Python 无 AF_UNIX")
    def test_send_via_control_socket(self):
        r = self.client.post(
            f"/api/bot/{self.key}/debug-send",
            json={"mode": "group", "target": "G1", "text": "面板调试"},
            headers={"X-Requested-With": "XMLHttpRequest"})
        self.assertEqual(r.status_code, 200, r.get_data(as_text=True))
        data = r.get_json()
        self.assertTrue(data.get("ok"), data)
        self.assertEqual(self.api.calls[0][2], "面板调试")

    def test_validation(self):
        r = self.client.post(
            f"/api/bot/{self.key}/debug-send",
            json={"mode": "group", "target": "", "text": "x"},
            headers={"X-Requested-With": "XMLHttpRequest"})
        self.assertEqual(r.status_code, 400)
        self.assertFalse(r.get_json()["ok"])


class BindingStoreTest(unittest.TestCase):
    def setUp(self):
        import tempfile
        from platforms.bindings import BindingStore
        self.tmp = tempfile.mkdtemp(prefix="qq-bind-")
        self.store = BindingStore(os.path.join(self.tmp, "qq_bindings.json"))

    def tearDown(self):
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_user_bind_and_lookup(self):
        ok, _ = self.store.bind_user("OPENID1", "123456789", "小明")
        self.assertTrue(ok)
        self.assertEqual(self.store.get_user("OPENID1")["qq"], "123456789")
        self.assertEqual(self.store.user_openid("123456789"), "OPENID1")

    def test_user_conflict(self):
        self.store.bind_user("OPENID1", "123456789")
        ok, msg = self.store.bind_user("OPENID2", "123456789")
        self.assertFalse(ok)
        self.assertIn("已经绑定", msg)
        self.assertIsNone(self.store.get_user("OPENID2"))

    def test_verified_auto_bind_replaces_stale_openid(self):
        self.store.bind_user("OLDOPENID", "123456789", "旧openid")
        ok, msg = self.store.bind_user("NEWOPENID", "123456789", "新openid", replace=True)
        self.assertTrue(ok, msg)
        self.assertEqual(self.store.user_openid("123456789"), "NEWOPENID")
        self.assertIsNone(self.store.get_user("OLDOPENID"))
        self.assertEqual(self.store.get_user("NEWOPENID")["nickname"], "新openid")

    def test_unbind_disables_auto_bind_until_manual_rebind(self):
        from platforms.bindings import BindingStore
        self.store.bind_user("OPENID1", "123456789")
        self.assertTrue(self.store.unbind_user("OPENID1"))
        self.assertTrue(self.store.auto_bind_disabled("OPENID1"))
        again = BindingStore(self.store.path)             # 停用状态要持久化
        self.assertTrue(again.auto_bind_disabled("OPENID1"))
        ok, _ = again.bind_user("OPENID1", "123456789")   # 手动 /绑定QQ 仍可重绑
        self.assertTrue(ok)
        again.clear_auto_bind_off("OPENID1")
        self.assertFalse(again.auto_bind_disabled("OPENID1"))

    def test_group_bind_and_conflict(self):
        ok, _ = self.store.bind_group("GOPENID", "987654321", "测试群")
        self.assertTrue(ok)
        self.assertEqual(self.store.group_openid("987654321"), "GOPENID")
        ok, msg = self.store.bind_group("GOTHER", "987654321")
        self.assertFalse(ok)
        self.assertIn("已经绑定", msg)

    def test_members(self):
        self.store.bind_group("G1", "987654321")
        self.store.touch_member("G1", "U1", "123456789", "小明")
        members = self.store.members("G1")
        self.assertEqual(members[0]["user_id"], "123456789")
        self.assertEqual(members[0]["nickname"], "小明")

    def test_persist_reload(self):
        from platforms.bindings import BindingStore
        self.store.bind_user("U1", "123456789")
        again = BindingStore(os.path.join(self.tmp, "qq_bindings.json"))
        self.assertEqual(again.get_user("U1")["qq"], "123456789")


class BindingResolveTest(unittest.TestCase):
    def test_shim_resolves_qq_to_openid(self):
        from platforms.bindings import BindingStore
        import tempfile
        tmp = tempfile.mkdtemp(prefix="qq-resolve-")
        try:
            store = BindingStore(os.path.join(tmp, "b.json"))
            store.bind_user("UOPEN", "123456789")
            store.bind_group("GOPEN", "987654321")
            api = FakeApi()
            shim = OneBotWsShim(api, ReplyBook(), bindings=store)
            shim.send_segments("group", "987654321", "hi")
            shim.send_segments("private", "123456789", "hi")
            self.assertEqual(api.calls[0][1], "GOPEN")
            self.assertEqual(api.calls[0][2], "hi")
            self.assertEqual(api.calls[1][1], "UOPEN")
            self.assertEqual(api.calls[1][2], "hi")
        finally:
            import shutil
            shutil.rmtree(tmp, ignore_errors=True)


class BindingApplyTest(unittest.TestCase):
    def test_event_ids_translated(self):
        import tempfile
        from platforms.qq_official import QQOfficialRuntime
        tmp = tempfile.mkdtemp(prefix="qq-apply-")
        try:
            r = QQOfficialRuntime(tmp)
            r.bindings.bind_user("UOPEN", "123456789", "小明")
            r.bindings.bind_group("GOPEN", "987654321", "测试群")
            ev = {
                "message_type": "group",
                "group_id": "GOPEN",
                "user_id": "UOPEN",
                "sender": {"user_id": "UOPEN", "nickname": "小明"},
                "_qq_official": {"user_openid": "UOPEN", "group_openid": "GOPEN"},
            }
            r._apply_binding(ev)
            self.assertEqual(ev["group_id"], "987654321")
            self.assertEqual(ev["user_id"], "123456789")
            self.assertEqual(ev["sender"]["user_id"], "123456789")
            self.assertEqual(ev["_qq_official"]["group_openid"], "GOPEN")
            self.assertEqual(r.bindings.members("GOPEN")[0]["user_id"], "123456789")
        finally:
            import shutil
            shutil.rmtree(tmp, ignore_errors=True)

class AtMentionBindTest(unittest.TestCase):
    """2026-12-23：官方提醒用 markdown 真 @（<qqbot-at-user id="openid" />）。

    NapCat 侧收到同一条消息 → at 段 = 真实 QQ 号 → 按绑定码对上 openid → 自动绑定。
    """

    def setUp(self):
        import tempfile
        import time
        from platforms.qq_official import QQOfficialRuntime
        self.tmp = tempfile.mkdtemp(prefix="qq-atbind-")
        self.r = QQOfficialRuntime(self.tmp)
        self.r._cfg["QQ_AUTOBIND_SELF_QQ"] = "4016403846"
        self.r.bindings.bind_group("GOPEN", "901287155", "测试群")
        self.code = "ABCD23"
        self.r._bind_codes[("GOPEN", "UOPEN")] = (self.code, time.time() + 300)

    def tearDown(self):
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _ev(self, text=None, at="2840771765", sender="4016403846", group="901287155"):
        return {"post_type": "message", "message_type": "group",
                "user_id": sender, "group_id": group,
                "message": [{"type": "markdown", "data": {"content": "..."}},
                            {"type": "at", "data": {"qq": at}},
                            {"type": "text",
                             "data": {"text": text if text is not None else "\n绑定码：ABCD23"}}]}

    def test_mention_reminder_binds_openid_to_qq(self):
        self.r.observe_napcat_event(self._ev())
        self.assertEqual("2840771765", (self.r.bindings.get_user("UOPEN") or {}).get("qq"))
        self.assertNotIn(("GOPEN", "UOPEN"), self.r._bind_codes)

    def test_other_sender_ignored(self):
        # 冒充：换成别人发的「含绑定码 + at」消息 → 不绑
        self.r.observe_napcat_event(self._ev(sender="123456789"))
        self.assertIsNone(self.r.bindings.get_user("UOPEN"))

    def test_wrong_group_ignored(self):
        self.r.observe_napcat_event(self._ev(group="111111"))
        self.assertIsNone(self.r.bindings.get_user("UOPEN"))

    def test_expired_code_ignored(self):
        import time
        self.r._bind_codes[("GOPEN", "UOPEN")] = (self.code, time.time() - 1)
        self.r.observe_napcat_event(self._ev())
        self.assertIsNone(self.r.bindings.get_user("UOPEN"))

    def test_reply_binding_sends_real_at_markdown(self):
        import utils.api as uapi
        calls = []
        orig = uapi.ws_send
        uapi.ws_send = lambda event, segs, on_ok=None: calls.append(segs)
        try:
            ev = {"message_type": "group", "group_id": "901287155",
                  "user_id": "UOPEN",
                  "_qq_official": {"user_openid": "UOPEN", "group_openid": "GOPEN"},
                  "sender": {"nickname": "小明"}}
            self.r._reply_binding(ev, "⚠️ 你还没有绑定 QQ 号。", need_user=True)
        finally:
            uapi.ws_send = orig
        seg = calls[0][0]
        self.assertEqual("markdown", seg["type"])
        content = seg["data"]["content"]
        self.assertIn('<qqbot-at-user id="UOPEN" />', content)
        self.assertIn("绑定码：", content)
        self.assertNotIn("keyboard", seg["data"])
        code = self.r._bind_codes[("GOPEN", "UOPEN")][0]
        self.assertIn(code, content)
