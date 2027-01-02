# -*- coding: utf-8 -*-
"""2027-01-02 审查重构回归：transport 模式判定单一实现 + 面板登录共用实现。"""
import os
import sys
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from app.panel_login import handle_panel_login  # noqa: E402
from utils.transport_mode import detect_mode, record_transport  # noqa: E402


def _cfg(d):
    def get(k, default=None):
        return d.get(k, default)
    return get


class TransportModeTest(unittest.TestCase):
    def test_detect_mode(self):
        self.assertEqual(detect_mode(_cfg({"TRANSPORTS": ["napcat"]})), "napcat")
        self.assertEqual(detect_mode(_cfg({})), "napcat")
        self.assertEqual(detect_mode(_cfg({"TRANSPORTS": ["official"]})), "official")
        self.assertEqual(detect_mode(_cfg({"TRANSPORTS": ["napcat", "official"]})), "dual")
        self.assertEqual(detect_mode(_cfg({"TRANSPORTS": "official"})), "official")
        self.assertEqual(detect_mode(_cfg({"PLATFORM": "qq_official", "TRANSPORTS": ["official"]})),
                         "official")
        self.assertEqual(detect_mode(_cfg({"PLATFORM": "qq_official", "TRANSPORTS": ["napcat"]})),
                         "official")

    def test_record_transport(self):
        self.assertEqual(record_transport({}, "dual"), "napcat")
        self.assertEqual(record_transport({}, "napcat"), "napcat")
        self.assertEqual(record_transport({" _qq_official": {}}, "dual"), "napcat")
        self.assertEqual(record_transport({"_qq_official": {"event": "X"}}, "dual"), "official")
        # 纯官方模式：即使事件没带 _qq_official 也按官方
        self.assertEqual(record_transport({}, "official"), "official")


class PanelLoginSharedTest(unittest.TestCase):
    def _run(self, event, *, master=False, admin=False, allowed=("123",)):
        sent = []
        r = handle_panel_login(
            event,
            _cfg({"PANEL_PUBLIC_URL": "https://panel.example", "BOT_QQ": "999",
                  "PANEL_TOKEN_TTL": 30}),
            lambda _u: master, lambda _u: admin,
            lambda _u: list(allowed), lambda ev, m: sent.append(m))
        return r, sent

    def test_non_command_returns_false(self):
        self.assertEqual(self._run({"post_type": "message", "raw_message": "你好"}), (False, []))

    def test_group_message_gets_notice_for_privileged(self):
        ev = {"post_type": "message", "message_type": "group", "raw_message": "/面板登录",
              "user_id": 1}
        r, sent = self._run(ev, master=True)
        self.assertTrue(r)
        self.assertIn("只在私聊里发", sent[0])

    def test_unauthorized_private_rejected(self):
        ev = {"post_type": "message", "message_type": "private", "raw_message": "面板登录",
              "user_id": 1}
        r, sent = self._run(ev)
        self.assertTrue(r)
        self.assertIn("仅主人/管理员可用", sent[0])

    def test_master_gets_one_time_link(self):
        ev = {"post_type": "message", "message_type": "private", "raw_message": "面板登录",
              "user_id": 1}
        with mock.patch("utils.panel_token.issue", return_value=("TOK123", 0)) as iss, \
             mock.patch("utils.panel_token.panel_public_url", return_value="https://panel.example"):
            r, sent = self._run(ev, master=True)
        self.assertTrue(r)
        iss.assert_called_once_with("999", "master", ["123"], 30)
        self.assertIn("https://panel.example/panel/#t=TOK123", sent[0])
        self.assertIn("30 秒内有效", sent[0])

    def test_no_allowed_instances_message(self):
        ev = {"post_type": "message", "message_type": "private", "raw_message": "面板登录",
              "user_id": 1}
        r, sent = self._run(ev, admin=True, allowed=())
        self.assertTrue(r)
        self.assertIn("没有任何实例的管理权限", sent[0])

    def test_both_entrypoints_use_shared_impl(self):
        with open(os.path.join(ROOT, "main.py"), encoding="utf-8") as f:
            main_src = f.read()
        with open(os.path.join(ROOT, "app", "event_pipeline.py"), encoding="utf-8") as f:
            ep_src = f.read()
        for src in (main_src, ep_src):
            self.assertIn("from app.panel_login import handle_panel_login", src)
            self.assertIn("handle_panel_login(", src)
            self.assertIn("_panel_allowed_bots, send_message)", src)
        self.assertIn("from utils.transport_mode import detect_mode, record_transport", main_src)
        self.assertIn("from utils.transport_mode import detect_mode, record_transport", ep_src)


if __name__ == "__main__":
    unittest.main()
