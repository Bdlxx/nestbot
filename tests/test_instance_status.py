"""#在线状态 指令：全实例在线状态（数据模型 + 文本回退 + 权限 + 指令命中）。

数据源是 online-watch 写的 data/online_watch_state.json；本测试用临时 home 造假数据。
渲染器 smoke test 需要 Pillow（本地没有就 skip）。
"""

import json
import os
import shutil
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from utils import instance_status as inst  # noqa: E402

NOW = 1798063607
DAY = 86400


def _write(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False)


class _HomeCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="inst-status-")
        h = self.tmp
        _write(os.path.join(h, "740979632", "config.json"),
               {"BOT_QQ": "740979632", "BOT_NAME": "依星",
                "TRANSPORTS": ["napcat", "official"], "MASTER_QQ": ["2840771765"]})
        _write(os.path.join(h, "2551736206", "config.json"),
               {"BOT_QQ": "2551736206", "BOT_NAME": "羽笙"})
        _write(os.path.join(h, "1831879435", "config.json"),
               {"BOT_QQ": "1831879435", "BOT_NAME": "凛紫"})
        _write(os.path.join(h, "qqbot", "config.json"),
               {"BOT_QQ": "qqbot", "BOT_NAME": "依星（官方）", "RETIRED": True})
        _write(os.path.join(h, "data", "online_watch_state.json"), {
            "updated_at": NOW - 30,
            "instances": {
                "740979632": {"framework": True, "napcat": True, "official": True,
                              "checked_at": NOW - 30},
                "2551736206": {"framework": True, "napcat": True},
                "1831879435": {"framework": True, "napcat": False,
                               "offline_since": {"napcat": NOW - 2 * DAY}},
                "qqbot": {"framework": False},
            }})
        self._old_home = os.environ.get("ASTERCORE_HOME")
        os.environ["ASTERCORE_HOME"] = h

    def tearDown(self):
        if self._old_home is None:
            os.environ.pop("ASTERCORE_HOME", None)
        else:
            os.environ["ASTERCORE_HOME"] = self._old_home
        shutil.rmtree(self.tmp, ignore_errors=True)


class OverviewTest(_HomeCase):
    def test_three_instances_retired_excluded(self):
        ov = inst.collect_overview(self.tmp, now=NOW)
        self.assertEqual(NOW - 30, ov["updated_at"])
        self.assertEqual(30, ov["age"])
        self.assertFalse(ov["stale"])
        self.assertEqual(3, len(ov["instances"]))
        by = {x["qq"]: x for x in ov["instances"]}
        self.assertNotIn("qqbot", by)
        self.assertEqual("依星", by["740979632"]["name"])
        self.assertEqual("dual", by["740979632"]["mode"])
        self.assertEqual("napcat", by["2551736206"]["mode"])
        self.assertIs(by["740979632"]["official"], True)
        self.assertIsNone(by["2551736206"]["official"])
        self.assertIs(by["1831879435"]["napcat"], False)
        self.assertEqual(2 * DAY, by["1831879435"]["offline_for"]["napcat"])

    def test_missing_state_marks_unknown_and_stale(self):
        os.remove(os.path.join(self.tmp, "data", "online_watch_state.json"))
        ov = inst.collect_overview(self.tmp, now=NOW)
        self.assertEqual(0, ov["updated_at"])
        self.assertTrue(ov["stale"])
        self.assertTrue(all(not x["has_state"] for x in ov["instances"]))
        model = inst.build_card_model(ov)
        self.assertIn("不可用", model["warn"])
        self.assertIn("⚠️", inst.format_text(ov))

    def test_stale_warning(self):
        p = os.path.join(self.tmp, "data", "online_watch_state.json")
        d = json.load(open(p, encoding="utf-8"))
        d["updated_at"] = NOW - 600
        _write(p, d)
        ov = inst.collect_overview(self.tmp, now=NOW)
        self.assertTrue(ov["stale"])
        model = inst.build_card_model(ov)
        self.assertIn("已过期 10 分钟", model["warn"])


class CardModelTest(_HomeCase):
    def test_states_and_text(self):
        ov = inst.collect_overview(self.tmp, now=NOW)
        model = inst.build_card_model(ov)
        by = {b["name"]: b for b in model["blocks"]}
        self.assertEqual("on", by["依星"]["overall"])
        self.assertEqual("on", by["羽笙"]["overall"])
        self.assertEqual("off", by["凛紫"]["overall"])
        self.assertEqual(3, len(by["依星"]["chips"]))
        self.assertEqual(2, len(by["羽笙"]["chips"]))
        self.assertIn("已离线 2 天", by["凛紫"]["note"])
        txt = inst.format_text(ov)
        self.assertIn("🟢 依星 740979632 · 合并版", txt)
        self.assertIn("🔴 凛紫", txt)
        self.assertIn("框架 ✅", txt)
        self.assertIn("NapCat ❌", txt)
        self.assertIn("官方 ✅", txt)
        self.assertIn("已离线 2 天", txt)

    def test_unknown_when_state_missing_for_one_instance(self):
        p = os.path.join(self.tmp, "data", "online_watch_state.json")
        d = json.load(open(p, encoding="utf-8"))
        d["instances"].pop("2551736206")
        _write(p, d)
        ov = inst.collect_overview(self.tmp, now=NOW)
        model = inst.build_card_model(ov)
        by = {b["name"]: b for b in model["blocks"]}
        self.assertEqual("unknown", by["羽笙"]["overall"])
        self.assertEqual("unknown", by["羽笙"]["chips"][0]["state"])
        self.assertIn("❔", inst.format_text(ov))


class CommandTest(_HomeCase):
    def setUp(self):
        super().setUp()
        self.sent = []
        import utils.api as uapi
        self._uapi = uapi
        self._old_send = uapi.send_message
        uapi.send_message = lambda e, m: self.sent.append(m)
        self._old_op = inst.is_operator
        self._old_render = inst._render
        inst.is_operator = lambda event, home=None: True
        inst._render = lambda ov: ""            # 强制走文本回退，不依赖 PIL
        self.ev = {"post_type": "message", "message_type": "group",
                   "group_id": 901287155, "user_id": 2840771765,
                   "message": [{"type": "text", "data": {"text": "#在线状态"}}],
                   "raw_message": "#在线状态"}

    def tearDown(self):
        self._uapi.send_message = self._old_send
        inst.is_operator = self._old_op
        inst._render = self._old_render
        super().tearDown()

    def test_command_forms_hit(self):
        for segs in (
            [{"type": "text", "data": {"text": "#在线状态"}}],
            [{"type": "text", "data": {"text": "/#在线状态"}}],
            [{"type": "at", "data": {"qq": "740979632"}},
             {"type": "text", "data": {"text": " /#在线状态"}}],
            [{"type": "text", "data": {"text": "#实例状态"}}],
        ):
            self.sent.clear()
            ev = dict(self.ev, message=segs)
            self.assertTrue(inst.try_handle(ev))
            self.assertEqual(1, len(self.sent))
            self.assertIn("依星", self.sent[0])

    def test_plain_chat_not_matched(self):
        ev = dict(self.ev, message=[{"type": "text", "data": {"text": "你好"}}],
                  raw_message="你好")
        self.assertFalse(inst.try_handle(ev))
        self.assertEqual([], self.sent)

    def test_non_operator_gets_refusal_only(self):
        inst.is_operator = lambda event, home=None: False
        self.assertTrue(inst.try_handle(self.ev))
        self.assertEqual(1, len(self.sent))
        self.assertIn("仅主人/管理员可用", self.sent[0])
        self.assertNotIn("依星", self.sent[0])

    def test_operator_check(self):
        inst.is_operator = self._old_op
        self.assertFalse(inst.is_operator({"user_id": "111"}, home=self.tmp))
        self.assertTrue(inst.is_operator({"user_id": "2840771765"}, home=self.tmp))
        self.assertTrue(inst.is_operator({"user_id": "x", "_qq_official":
                                          {"user_openid": "2840771765"}}, home=self.tmp))

    def test_stale_state_still_replies(self):
        p = os.path.join(self.tmp, "data", "online_watch_state.json")
        d = json.load(open(p, encoding="utf-8"))
        d["updated_at"] = NOW - 10000
        _write(p, d)
        self.assertTrue(inst.try_handle(self.ev))
        self.assertIn("过期", self.sent[0])


class RenderSmokeTest(_HomeCase):
    def test_render_instance_status(self):
        try:
            from utils import status_card
        except Exception as e:                       # 本地没装 Pillow → skip
            self.skipTest(f"Pillow 不可用: {e}")
        ov = inst.collect_overview(self.tmp, now=NOW)
        model = inst.build_card_model(ov)
        out = os.path.join(self.tmp, "card.png")
        path = status_card.render_instance_status(model, out_path=out)
        self.assertTrue(os.path.isfile(path))
        self.assertGreater(os.path.getsize(path), 1000)


if __name__ == "__main__":
    unittest.main()
