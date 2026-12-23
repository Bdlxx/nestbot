"""B站「转发动态」不解析（2026-12-23）。

规则：B站解析遇到 DYNAMIC_TYPE_FORWARD 的链接 → 静默跳过（不发结果、不回「解析失败」）。
覆盖：
  - SkipParseException 是 ParseException 的子类；
  - ParserPlugin._parse_and_send 捕获它 → 返回 True（已处理、不抛 ParseFallbackError）；
  - 其它解析异常仍然 → ParseFallbackError（不回归）；
  - bilibili 解析器的 parse_dynamic 里有 DYNAMIC_TYPE_FORWARD → SkipParseException 的检查。

跑法：python -m unittest tests.test_bili_forward_skip -v
"""

import ast
import asyncio
import os
import re
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_SRC = os.path.join(ROOT, ".plugin-src")

if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
import utils                          # noqa: F401,E402

_saved_path = list(sys.path)
_saved_utils = sys.modules.get("utils")
sys.path.insert(0, _SRC)
try:
    from video_parser_core.main import ParserPlugin
    from video_parser_core.exception import ParseException, ParseFallbackError, SkipParseException
finally:
    sys.path[:] = _saved_path
    _cur = sys.modules.get("utils")
    if _cur is not None and (getattr(_cur, "__file__", "") or "").endswith("video_parser_core/utils.py"):
        if _saved_utils is None:
            sys.modules.pop("utils", None)
        else:
            sys.modules["utils"] = _saved_utils


def _make_plugin(parser_obj):
    class FD:
        def hit_link(self, *a):
            return False

        def hit_resource(self, *a):
            return False

    p = object.__new__(ParserPlugin)
    p.downloader = object()                       # _init_async 早退
    p.key_pattern_list = [("t.bili", re.compile(r"t\.bilibili\.com/(?P<dynamic_id>\d+)"))]
    p.parser_map = {"t.bili": parser_obj}
    p.debouncer = FD()
    p._send_fn = None
    return p


EV = {"post_type": "message", "message_type": "group", "group_id": 123, "user_id": 1,
      "message_id": "m", "raw_message": "https://t.bilibili.com/1284528102993559558"}


class SkipForwardDynamicTest(unittest.TestCase):
    def test_exception_is_parse_exception(self):
        self.assertTrue(issubclass(SkipParseException, ParseException))

    def test_parse_and_send_returns_true_silently_on_skip(self):
        class FP:
            async def parse(self, kw, m):
                raise SkipParseException("B站转发动态不解析")

        p = _make_plugin(FP())
        r = asyncio.run(p._parse_and_send(EV, EV["raw_message"]))
        self.assertTrue(r)                        # 已处理 → 不抛异常、不提示失败

    def test_other_exception_still_raises_fallback(self):
        class FP:
            async def parse(self, kw, m):
                raise ValueError("boom")

        p = _make_plugin(FP())
        with self.assertRaises(ParseFallbackError):
            asyncio.run(p._parse_and_send(EV, EV["raw_message"]))

    def test_parse_direct_skips_without_error(self):
        class FP:
            async def parse(self, kw, m):
                raise SkipParseException("B站转发动态不解析")

        p = _make_plugin(FP())
        r = asyncio.run(p.parse_direct(EV, EV["raw_message"]))
        self.assertEqual({"ok": True, "paths": [], "skipped": True}, r)

    def test_bilibili_parse_dynamic_checks_forward(self):
        path = os.path.join(_SRC, "video_parser_core", "parsers", "bilibili", "__init__.py")
        with open(path, encoding="utf-8") as f:
            src = f.read()
        tree = ast.parse(src)
        fn = next(n for n in ast.walk(tree)
                  if isinstance(n, ast.AsyncFunctionDef) and n.name == "parse_dynamic")
        seg = ast.get_source_segment(src, fn) or ""
        self.assertIn("DYNAMIC_TYPE_FORWARD", seg)
        self.assertIn("SkipParseException", seg)
        self.assertIn("raise SkipParseException", seg)

    def test_parse_dynamic_includes_text_content(self):
        """图文动态：正文要作为 TextContent 放进 contents（否则只发图没有文）。"""
        path = os.path.join(_SRC, "video_parser_core", "parsers", "bilibili", "__init__.py")
        with open(path, encoding="utf-8") as f:
            src = f.read()
        tree = ast.parse(src)
        fn = next(n for n in ast.walk(tree)
                  if isinstance(n, ast.AsyncFunctionDef) and n.name == "parse_dynamic")
        seg = ast.get_source_segment(src, fn) or ""
        self.assertIn("TextContent(", seg)
        self.assertLess(seg.index("TextContent("), seg.index("for image_url in dynamic_info.image_urls"))

    def test_main_catches_skip_before_generic(self):
        path = os.path.join(_SRC, "video_parser_core", "main.py")
        with open(path, encoding="utf-8") as f:
            src = f.read()
        self.assertIn("except SkipParseException as e:", src)
        # 顺序：Skip 在前，通用 Exception 在后
        self.assertLess(src.index("except SkipParseException as e:"),
                        src.index("except Exception as e:\n            # 抛给上层"))


if __name__ == "__main__":
    unittest.main()
