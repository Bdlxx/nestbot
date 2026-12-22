"""B1/B2 修复的规则测试（2026-12-23）。

不 import 解析器（依赖 bilibili_api 等重依赖、还会污染 sys.path）：直接用 ast 从
`.plugin-src/video_parser_core/parsers/...` 读 `@handle(keyword, pattern)` 装饰器，
按 BaseParser.search_url 的真实规则（keyword in url、按 keyword 长度降序）模拟匹配。

覆盖：
  B1：`/zh-Hans/video/BV...`（b23.tv 重定向后的形态）可匹配；原有 `/video/BV`、`/BV` 不变；
      `av` 规则同样兼容语言段；带 buvid 等长 query 的 URL 也能匹配。
  B2：抖音不再有空关键字规则；18~20 位纯数字不再匹配任何抖音规则；
      v.douyin / douyin.com/video / aweme_id 等正常链接照常匹配。

跑法：python -m unittest tests.test_bili_url_match -v
"""

import ast
import os
import re
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(ROOT, ".plugin-src")
BILI = os.path.join(SRC, "video_parser_core", "parsers", "bilibili", "__init__.py")
DOUYIN = os.path.join(SRC, "video_parser_core", "parsers", "douyin", "__init__.py")


def _handlers(path):
    """读一个解析器源码里的 @handle(keyword, pattern) → [(keyword, compiled, func_name)]。"""
    with open(path, encoding="utf-8") as f:
        tree = ast.parse(f.read())
    out = []
    for node in ast.walk(tree):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        for dec in node.decorator_list:
            if not (isinstance(dec, ast.Call) and getattr(dec.func, "id", "") == "handle"):
                continue
            if len(dec.args) < 2:
                continue
            try:
                keyword = ast.literal_eval(dec.args[0])
                pattern = ast.literal_eval(dec.args[1])
            except Exception:
                continue
            if isinstance(keyword, str) and isinstance(pattern, str):
                out.append((keyword, pattern, node.name))
    return out


def _search(handlers, url):
    """复刻 BaseParser.search_url：keyword in url；按 keyword 长度降序。"""
    for keyword, pattern, _fn in sorted(handlers, key=lambda x: -len(x[0])):
        if keyword not in url:
            continue
        m = re.search(pattern, url)
        if m:
            return keyword, m
    return None


@unittest.skipUnless(os.path.isfile(BILI) and os.path.isfile(DOUYIN),
                     "需要 .plugin-src（本机开发目录）")
class BiliUrlMatchTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.handlers = _handlers(BILI)

    # -- B1: 语言段 --------------------------------------------------------
    def test_b23_redirect_zh_hans_bv(self):
        url = ("https://www.bilibili.com/zh-Hans/video/BV15rWs6REUd?"
               "buvid=YF4EEEF2D10831D24AA6BCD262EB3BB12B28&from_spmid=tm.recommend.0.0"
               "&is_story_h5=false")
        hit = _search(self.handlers, url)
        self.assertIsNotNone(hit, "带 /zh-Hans/ 的 URL 应当能匹配")
        kw, m = hit
        self.assertEqual("/BV", kw)
        self.assertEqual("BV15rWs6REUd", m.group("bvid"))

    def test_zh_hans_av(self):
        url = "https://www.bilibili.com/zh-Hans/video/av170001?p=3"
        hit = _search(self.handlers, url)
        self.assertIsNotNone(hit)
        kw, m = hit
        self.assertEqual("/av", kw)
        self.assertEqual("170001", m.group("avid"))
        self.assertEqual("3", m.group("page_num"))

    def test_zh_hant_and_short_lang(self):
        for url in ("https://www.bilibili.com/zh-Hant/video/BV15rWs6REUd",
                    "https://www.bilibili.com/en/video/BV15rWs6REUd"):
            hit = _search(self.handlers, url)
            self.assertIsNotNone(hit, url)
            self.assertEqual("BV15rWs6REUd", hit[1].group("bvid"))

    # -- B1: 原行为不变 ----------------------------------------------------
    def test_original_forms_unchanged(self):
        cases = {
            "https://www.bilibili.com/video/BV1xx411c7mD": "BV1xx411c7mD",
            "https://www.bilibili.com/video/BV1xx411c7mD?p=2": "BV1xx411c7mD",
            "https://m.bilibili.com/video/BV1xx411c7mD": "BV1xx411c7mD",
            "https://bilibili.com/BV1xx411c7mD": "BV1xx411c7mD",
        }
        for url, want in cases.items():
            hit = _search(self.handlers, url)
            self.assertIsNotNone(hit, url)
            self.assertEqual(want, hit[1].group("bvid"), url)

    def test_page_param_still_parsed(self):
        hit = _search(self.handlers, "https://www.bilibili.com/video/BV1xx411c7mD?p=7")
        self.assertEqual("7", hit[1].group("page_num"))

    def test_av_original_unchanged(self):
        hit = _search(self.handlers, "https://www.bilibili.com/video/av170001")
        self.assertIsNotNone(hit)
        self.assertEqual("170001", hit[1].group("avid"))

    def test_bare_bv_text_still_works(self):
        hit = _search(self.handlers, "BV15rWs6REUd")
        self.assertIsNotNone(hit)
        self.assertEqual("BV", hit[0])
        self.assertEqual("BV15rWs6REUd", hit[1].group("bvid"))

    def test_other_host_not_matched_as_bili(self):
        self.assertIsNone(_search(self.handlers, "https://example.com/video/BV15rWs6REUd"))


@unittest.skipUnless(os.path.isfile(DOUYIN), "需要 .plugin-src（本机开发目录）")
class DouyinNumericRuleTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.handlers = _handlers(DOUYIN)

    def test_no_empty_keyword_handler_left(self):
        empties = [h for h in self.handlers if h[0] == ""]
        self.assertEqual([], empties, "抖音解析器不应再有空关键字规则")

    def test_plain_18_to_20_digit_numbers_do_not_match(self):
        for digits in ("20261221102217821304", "20261222124929441953",
                       "20261222222958430654", "123456789012345678"):
            self.assertIsNone(_search(self.handlers, digits), digits)

    def test_normal_douyin_links_still_match(self):
        url = "https://v.douyin.com/_2ljF4AmKL8/"
        self.assertIsNotNone(_search(self.handlers, url))
        url = "https://www.douyin.com/video/7521023890996514083"
        hit = _search(self.handlers, url)
        self.assertIsNotNone(hit)
        self.assertEqual("7521023890996514083", hit[1].group("vid"))
        url = "https://www.iesdouyin.com/share/video/7521023890996514083/"
        self.assertIsNotNone(_search(self.handlers, url))

    def test_aweme_id_forms_still_match(self):
        hit = _search(self.handlers, "aweme_id=7521023890996514083")
        self.assertIsNotNone(hit)
        self.assertEqual("7521023890996514083", hit[1].group("vid"))


if __name__ == "__main__":
    unittest.main()
