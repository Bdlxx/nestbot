# -*- coding: utf-8 -*-
"""utils.ui_card 引擎：validate / registry / render / send_card 的契约测试。"""
import base64
import io
import unittest
from unittest import mock

from PIL import Image

from utils import ui_card
from utils.ui_card import Canvas, list_templates, render, send_card, validate
from utils.ui_card import registry


def _sample(purpose):
    ts = list_templates(purpose)
    assert ts, purpose
    return ts[0]["sample_data"]


class CanvasTest(unittest.TestCase):
    def test_canvas_bounds_and_png(self):
        c = Canvas(height=240)
        self.assertEqual((c.width, c.height), (750, 240))
        c.rounded_rect(0, 0, 749, 239, radius=28, fill="#ffffff")
        c.text(44, 44, "你好 world", size=24, max_width=600, max_lines=1)
        c.pill(44, 120, "标签", size=14)
        c.line(44, 160, 700, 160)
        data = c.save_png()
        self.assertTrue(data.startswith(b"\x89PNG"))
        with Image.open(io.BytesIO(data)) as im:
            self.assertEqual(im.size, (750, 240))

    def test_image_missing_returns_false(self):
        c = Canvas(height=240)
        self.assertFalse(c.image("__not_exists__.png", 0, 0, 50, 50))

    def test_image_bytes_round(self):
        buf = io.BytesIO()
        Image.new("RGB", (120, 80), "#ff0000").save(buf, "PNG")
        c = Canvas(height=240)
        self.assertTrue(c.image(buf.getvalue(), 10, 10, 100, 50, radius=10))
        self.assertTrue(c.image(buf.getvalue(), 10, 70, 100, 50, mode="contain"))


class ValidateTest(unittest.TestCase):
    def test_p1_samples_validate(self):
        for purpose in ("content", "profile", "ranking", "notice"):
            validate(purpose, _sample(purpose))

    def test_unknown_purpose(self):
        with self.assertRaises(ValueError):
            validate("nope", {})

    def test_content_missing_and_limits(self):
        s = _sample("content")
        with self.assertRaises(ValueError):
            validate("content", {k: v for k, v in s.items() if k != "title"})
        bad = dict(s, tags=[{"text": "x"}] * 7)
        with self.assertRaises(ValueError):
            validate("content", bad)
        bad = dict(s, images=[None] * 7)
        with self.assertRaises(ValueError):
            validate("content", bad)
        bad = dict(s, author={"subtitle": "no name"})
        with self.assertRaises(ValueError):
            validate("content", bad)

    def test_profile_limits_and_value(self):
        s = _sample("profile")
        bad = dict(s, metrics=[{"label": "a", "value": 1}] * 5)
        with self.assertRaises(ValueError):
            validate("profile", bad)
        bad = dict(s, metrics=[{"label": "a", "value": True}])
        with self.assertRaises(ValueError):
            validate("profile", bad)
        bad = dict(s, fields=[{"label": "a", "value": "b"}] * 9)
        with self.assertRaises(ValueError):
            validate("profile", bad)

    def test_ranking_limits(self):
        s = _sample("ranking")
        with self.assertRaises(ValueError):
            validate("ranking", dict(s, entries=[]))
        many = dict(s, entries=[{"rank": i, "name": "n", "value": 1}
                                for i in range(1, 32)])
        with self.assertRaises(ValueError):
            validate("ranking", many)
        with self.assertRaises(ValueError):
            validate("ranking", dict(s, entries=[{"rank": True, "name": "n", "value": 1}]))

    def test_notice_tone_and_items(self):
        s = _sample("notice")
        with self.assertRaises(ValueError):
            validate("notice", dict(s, tone="info2"))
        with self.assertRaises(ValueError):
            validate("notice", dict(s, items=["x"] * 13))

    def test_status_and_list(self):
        ok = {"title": "状态", "rows": [{"name": "词库", "on": True}]}
        validate("status", ok)
        with self.assertRaises(ValueError):
            validate("status", {"title": "状态"})
        with self.assertRaises(ValueError):
            validate("list", {"title": "x", "items": []})
        validate("list", {"title": "x", "items": [{"title": "a"}]})
        with self.assertRaises(ValueError):
            validate("list", {"title": "x", "items": [
                {"title": "a", "tags": [{"text": "t"}] * 5}]})


class RegistryTest(unittest.TestCase):
    def test_p1_defaults(self):
        for purpose in ("content", "profile", "ranking", "notice"):
            ts = list_templates(purpose)
            self.assertTrue(any(t["is_default"] for t in ts), purpose)
            self.assertEqual(sum(1 for t in ts if t["is_default"]), 1, purpose)

    def test_every_purpose_has_exactly_one_default(self):
        for purpose in ui_card.list_purposes():
            ts = list_templates(purpose)
            self.assertTrue(ts, f"{purpose} 没有模板")
            self.assertEqual(sum(1 for t in ts if t["is_default"]), 1, purpose)

    def test_load_errors_empty(self):
        self.assertEqual(registry.load_errors(), [])


class RenderTest(unittest.TestCase):
    def test_render_default_and_deterministic(self):
        for t in list_templates():
            p1 = render(t["purpose"], t["sample_data"])
            p2 = render(t["purpose"], t["sample_data"])
            self.assertEqual(p1, p2)
            with Image.open(io.BytesIO(p1)) as im:
                self.assertEqual(im.width, 750)
                self.assertTrue(240 <= im.height <= 4096)

    def test_render_unknown_template(self):
        with self.assertRaises(ValueError):
            render("notice", _sample("notice"), template="__nope__")

    def test_render_invalid_data(self):
        with self.assertRaises(ValueError):
            render("notice", {"tone": "warn"})      # 缺 title

    def test_config_mapping_ignored_if_unknown(self):
        with mock.patch("utils.config.get_config",
                        return_value={"notice": "__nope__"}):
            png = render("notice", _sample("notice"))
        self.assertTrue(png.startswith(b"\x89PNG"))

    def test_config_mapping_picks_template(self):
        with mock.patch("utils.config.get_config",
                        return_value={"notice": "soft"}):
            png = render("notice", _sample("notice"))
        self.assertTrue(png.startswith(b"\x89PNG"))

    def test_status_classic_sections_and_mixed(self):
        sec = {"name": "依星", "sub": "740979632 · 合并版", "overall": "on",
               "state_label": "全部在线",
               "chips": [{"label": "框架", "state": "on"},
                         {"label": "NapCat", "state": "on"}],
               "note": ""}
        only_sec = {"title": "实例在线状态", "subtitle": "1 个实例",
                    "sections": [sec], "footer": "自动生成"}
        validate("status", only_sec)
        with Image.open(io.BytesIO(render("status", only_sec))) as im:
            self.assertEqual(im.size, (750, 1000))
        mixed = {"title": "混合状态", "subtitle": "",
                 "rows": [{"name": "词库", "on": True}],
                 "sections": [sec]}
        validate("status", mixed)
        with Image.open(io.BytesIO(render("status", mixed))) as im:
            self.assertEqual(im.width, 750)
            self.assertTrue(240 <= im.height <= 4096)


class SendCardTest(unittest.TestCase):
    def test_send_image_segment(self):
        calls = []

        def fake_send(ev, msg):
            calls.append(msg)
            return None

        with mock.patch("utils.api.send_message", side_effect=fake_send):
            ok = send_card({}, "notice", _sample("notice"))
        self.assertTrue(ok)
        self.assertEqual(len(calls), 1)
        seg = calls[0][0]
        self.assertEqual(seg["type"], "image")
        self.assertTrue(seg["data"]["file"].startswith("base64://"))
        raw = base64.b64decode(seg["data"]["file"][len("base64://"):])
        self.assertTrue(raw.startswith(b"\x89PNG"))

    def test_invalid_data_falls_back_text(self):
        with mock.patch("utils.api.send_message") as m:
            ok = send_card({}, "notice", {"tone": "warn"}, fallback_text="降级")
        self.assertFalse(ok)
        m.assert_called_once_with({}, "降级")

    def test_send_false_falls_back_text(self):
        with mock.patch("utils.api.send_message", side_effect=[False, None]) as m:
            ok = send_card({}, "notice", _sample("notice"), fallback_text="降级")
        self.assertFalse(ok)
        self.assertEqual(m.call_count, 2)
        self.assertEqual(m.call_args_list[-1].args[1], "降级")


if __name__ == "__main__":
    unittest.main()
