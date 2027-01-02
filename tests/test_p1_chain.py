# -*- coding: utf-8 -*-
"""P1-6/P1-7：单通道 canonical 注入 + 统一能力字典 + DualHost 兜底判定。"""
import os
import sys
import tempfile
import unittest

import utils.api as uapi
from core.canonical import ensure_canonical


class CanonicalEnsureTest(unittest.TestCase):
    def test_pure_official_event_gets_canonical(self):
        ev = {"post_type": "message", "message_type": "group", "group_id": "GOPEN",
              "user_id": "UOPEN", "message_id": 1, "time": 1790000000,
              "message": [{"type": "text", "data": {"text": "hi"}}],
              "raw_message": "hi", "_qq_official": {"user_openid": "UOPEN"}}
        out = ensure_canonical(ev, "official", mode="official")
        self.assertEqual(out["_canonical"]["transport"], "official")
        self.assertEqual(out["_canonical"]["mode"], "official")
        self.assertNotIn("_canonical", ev)          # 不改原 dict

    def test_existing_canonical_kept_and_mode_filled(self):
        ev = {"_canonical": {"transport": "napcat", "sid": "qq:123"}}
        out = ensure_canonical(ev, "napcat", mode="dual")
        self.assertEqual(out["_canonical"]["mode"], "dual")


class CapabilityTest(unittest.TestCase):
    def tearDown(self):
        uapi.set_capability_provider(None)

    def test_provider_markdown_from_pure_official(self):
        from transports.base import Capabilities
        uapi.set_capability_provider(lambda event=None: Capabilities(text=True, markdown=True))
        caps = uapi.capabilities({})
        self.assertTrue(caps["markdown"])
        self.assertTrue(caps["text"])
        self.assertFalse(caps["forward"])

    def test_no_provider_is_conservative(self):
        uapi.set_capability_provider(None)
        caps = uapi.capabilities({})
        self.assertTrue(caps["text"])
        self.assertFalse(caps["markdown"])


class DualFallbackTest(unittest.TestCase):
    def setUp(self):
        uapi.reset_api_states()
        cfg = {"BOT_QQ": "740979632", "WS_URL": "ws://127.0.0.1:9/?access_token=x",
               "PRIMARY_GROUPS": [], "DELIVERY": {"gap_sec": 0}}
        from transports.dual import DualHost
        self.tmp = tempfile.TemporaryDirectory()
        os.makedirs(os.path.join(self.tmp.name, "data"), exist_ok=True)
        self.host = DualHost(self.tmp.name, lambda e: None, store=None,
                             get_config=lambda k, d=None: cfg.get(k, d), log=lambda m: None)
        self.host.official.runtime.bindings.bind_group("GOPEN", "901287155", "测试群")
        self.host.official.runtime._online = True

    def tearDown(self):
        self.tmp.cleanup()

    def test_prefer_and_bound_without_canonical(self):
        ev = {"message_type": "group", "group_id": 901287155}
        self.assertTrue(self.host._official_bound(ev))
        self.assertEqual(self.host._prefer_transport(ev), "official")
        caps = self.host._capabilities_for(ev)
        self.assertTrue(caps.markdown)

    def test_prefer_is_empty_for_napcat_only_group(self):
        """2027-01-02 审查：官方在线但不在这个群（NapCat-only 群）时不能优先官方发。"""
        from unittest import mock
        ev = {"message_type": "group", "group_id": 777777}
        with mock.patch("utils.group_state.official_in_group", return_value=False):
            self.assertEqual(self.host._prefer_transport(ev), "")
            caps = self.host._capabilities_for(ev)
            self.assertFalse(caps.markdown)
        with mock.patch("utils.group_state.official_in_group", return_value=True):
            self.assertEqual(self.host._prefer_transport(ev), "official")


if __name__ == "__main__":
    unittest.main()
