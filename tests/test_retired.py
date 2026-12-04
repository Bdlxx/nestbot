"""已合并实例（RETIRED）在面板里的表现：标记 + 禁止启动。"""

import json
import os
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
WEB = os.path.join(ROOT, "web")
if WEB not in sys.path:
    sys.path.insert(0, WEB)

import web.api as api  # noqa: E402
from web.ui_pages import _manage  # noqa: E402


class RetiredTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = self.tmp.name
        with open(os.path.join(self.dir, "config.json"), "w", encoding="utf-8") as f:
            json.dump({"RETIRED": True, "BOT_NAME": "依星（官方）"}, f)

    def tearDown(self):
        self.tmp.cleanup()

    def test_is_retired(self):
        self.assertTrue(api._is_retired({"dir": self.dir}))
        self.assertFalse(api._is_retired({"dir": ROOT}))

    def test_manage_page_shows_banner(self):
        html = _manage({"retired": True})
        self.assertIn("已合并停用", html)


if __name__ == "__main__":
    unittest.main()
