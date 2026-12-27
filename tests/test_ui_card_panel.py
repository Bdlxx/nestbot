# -*- coding: utf-8 -*-
"""设置页「渲染」tab + UI 卡片模板选择/预览接口。"""
import json
import os
import shutil
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for path in (ROOT, os.path.join(ROOT, "web")):
    if path not in sys.path:
        sys.path.insert(0, path)

import api as panel_api  # noqa: E402  web/api.py

CSRF = {"X-Requested-With": "XMLHttpRequest"}


class UiCardPanelTest(unittest.TestCase):
    num = "987656"

    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="ui-card-panel-")
        with open(os.path.join(self.dir, "config.json"), "w", encoding="utf-8") as f:
            json.dump({"BOT_NAME": "测试bot", "BOT_QQ": 740979632,
                       "MASTER_QQ": [2840771765]}, f, ensure_ascii=False)
        os.makedirs(os.path.join(self.dir, "data"), exist_ok=True)
        os.makedirs(os.path.join(self.dir, "plugins"), exist_ok=True)
        panel_api.BOTS[self.num] = {"name": "测试bot", "qq": "740979632",
                                    "dir": self.dir, "master": "2840771765"}
        self.client = panel_api.app.test_client()
        with self.client.session_transaction() as sess:
            sess["authenticated"] = True

    def tearDown(self):
        panel_api.BOTS.pop(self.num, None)
        shutil.rmtree(self.dir, ignore_errors=True)

    def _cfg(self):
        with open(os.path.join(self.dir, "config.json"), encoding="utf-8") as f:
            return json.load(f)

    def test_page_has_render_tab_and_previews(self):
        r = self.client.get(f"/api/bot/{self.num}/ui/page/settings")
        self.assertEqual(r.status_code, 200, r.get_data(as_text=True))
        html = r.get_json()["data"]["html"]
        self.assertIn('data-st-tab-go="render"', html)
        self.assertIn('data-ui-card-purpose="content"', html)
        self.assertIn('data-ui-card-purpose="notice"', html)
        self.assertIn(f"/api/bot/{self.num}/ui-cards/preview/content/soft.png", html)

    def test_set_template_writes_and_resets(self):
        r = self.client.post(f"/api/bot/{self.num}/ui-cards/template",
                             json={"purpose": "content", "template": "soft"},
                             headers=CSRF)
        self.assertEqual(r.status_code, 200, r.get_data(as_text=True))
        self.assertTrue(r.get_json()["ok"])
        self.assertEqual(self._cfg().get("UI_CARD_TEMPLATES"), {"content": "soft"})
        r = self.client.post(f"/api/bot/{self.num}/ui-cards/template",
                             json={"purpose": "content", "template": ""}, headers=CSRF)
        self.assertEqual(r.status_code, 200)
        self.assertEqual(self._cfg().get("UI_CARD_TEMPLATES"), {})

    def test_bad_template_and_purpose_rejected(self):
        r = self.client.post(f"/api/bot/{self.num}/ui-cards/template",
                             json={"purpose": "content", "template": "__nope__"},
                             headers=CSRF)
        self.assertEqual(r.status_code, 400)
        self.assertNotIn("UI_CARD_TEMPLATES", self._cfg())
        r = self.client.post(f"/api/bot/{self.num}/ui-cards/template",
                             json={"purpose": "__nope__", "template": "soft"},
                             headers=CSRF)
        self.assertEqual(r.status_code, 400)

    def test_preview_endpoint_png(self):
        r = self.client.get(f"/api/bot/{self.num}/ui-cards/preview/notice/soft.png")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.mimetype, "image/png")
        self.assertTrue(r.data.startswith(b"\x89PNG"))
        r = self.client.get(f"/api/bot/{self.num}/ui-cards/preview/notice/__nope__.png")
        self.assertEqual(r.status_code, 404)

    def test_page_ctx_reports_selected(self):
        cfg = self._cfg()
        cfg["UI_CARD_TEMPLATES"] = {"content": "soft"}
        with open(os.path.join(self.dir, "config.json"), "w", encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False)
        ctx = panel_api._ui_card_page_ctx(panel_api.BOTS[self.num])
        self.assertEqual(ctx["error"], "")
        by = {p["purpose"]: p for p in ctx["purposes"]}
        self.assertEqual(by["content"]["selected"], "soft")
        self.assertEqual(by["notice"]["selected"], "soft")
        self.assertTrue(all(p["templates"] for p in ctx["purposes"]))


if __name__ == "__main__":
    unittest.main()
