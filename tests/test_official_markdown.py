"""官方 markdown 报文形状：msg_type=2 必须用 markdown.content（不能用 content）。"""

import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from platforms.qq_official import OfficialConfig, QQOpenApi, TokenProvider  # noqa: E402


class OfficialMarkdownBodyTest(unittest.TestCase):
    def setUp(self):
        cfg = OfficialConfig(app_id="test", app_secret="test")
        self.api = QQOpenApi(cfg, TokenProvider(cfg))

    def test_msg_type_2_uses_markdown_field(self):
        body = self.api._msg_body(2, content="# 标题\n正文", keyboard={"content": {}})
        self.assertEqual(body["markdown"], {"content": "# 标题\n正文"})
        self.assertNotIn("content", body)
        self.assertEqual(body["msg_type"], 2)
        self.assertEqual(body["keyboard"], {"content": {}})

    def test_text_still_uses_content(self):
        body = self.api._msg_body(0, content="hello")
        self.assertEqual(body["content"], "hello")
        self.assertNotIn("markdown", body)


if __name__ == "__main__":
    unittest.main()
