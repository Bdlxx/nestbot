"""B站 CDN 备用地址回退（2026-12-23）的单元测试。

背景：playurl 的每条流有 base_url 与 backup_url。实测某次 base_url 被分到
upos-hz-mirrorakam.akamaized.net（Akamai 403 Access Denied），而 backup_url
（upos-sz-mirrorcosov.bilivideo.com）正常。修法：解析器把 base+backup 都交出来，
下载器按顺序试；本文件覆盖：

  1) _candidate_urls：str / list / 去重 / 空；
  2) _try_candidates：主失败→备用成功；全失败→抛最后一个；SizeLimit 这类内容问题不换主机；
  3) download_av_and_merge：接受候选列表，视频/音频各自回退，merge 用最终路径；
  4) 解析器 _stream_urls（AST 提取，不 import 整个 bilibili 解析器——本机缺 PIL）。

跑法：python -m unittest tests.test_bili_cdn_fallback -v
"""

import ast
import asyncio
import os
import sys
import unittest
from pathlib import Path

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_SRC = os.path.join(ROOT, ".plugin-src")

_saved_path = list(sys.path)
_saved_utils = sys.modules.get("utils")
sys.path.insert(0, _SRC)
try:
    from video_parser_core import download as dmod
    from video_parser_core.exception import (
        DownloadException,
        SizeLimitException,
        ZeroSizeException,
    )
finally:
    sys.path[:] = _saved_path
    _cur = sys.modules.get("utils")
    if _cur is not None and getattr(_cur, "__file__", "").endswith("video_parser_core/utils.py"):
        if _saved_utils is None:
            sys.modules.pop("utils", None)
        else:
            sys.modules["utils"] = _saved_utils


class _NullLogger:
    def warning(self, *a, **k): pass
    def info(self, *a, **k): pass
    def error(self, *a, **k): pass
    def debug(self, *a, **k): pass


class CandidateUrlsTest(unittest.TestCase):
    def test_str(self):
        self.assertEqual(["https://a/x"], dmod._candidate_urls("https://a/x"))

    def test_list_dedupe_and_drop_empty(self):
        self.assertEqual(["https://a", "https://b"],
                         dmod._candidate_urls(["https://a", "", None, "https://b", "https://a"]))

    def test_none_and_empty(self):
        self.assertEqual([], dmod._candidate_urls(None))
        self.assertEqual([], dmod._candidate_urls([]))
        self.assertEqual([], dmod._candidate_urls(""))

    def test_tuple(self):
        self.assertEqual(["a", "b"], dmod._candidate_urls(("a", "b")))


class TryCandidatesTest(unittest.TestCase):
    def setUp(self):
        self._old_logger = dmod.logger
        dmod.logger = _NullLogger()

    def tearDown(self):
        dmod.logger = self._old_logger

    def test_first_success_no_more_calls(self):
        calls = []

        async def call(u):
            calls.append(u)
            return "ok" + u

        r = asyncio.run(dmod._try_candidates(["https://a"], call))
        self.assertEqual("okhttps://a", r)
        self.assertEqual(["https://a"], calls)

    def test_fallback_to_backup_on_download_exception(self):
        calls = []

        async def call(u):
            calls.append(u)
            if u == "https://bad":
                raise DownloadException("媒体下载失败")
            return "ok"

        r = asyncio.run(dmod._try_candidates(["https://bad", "https://good"], call))
        self.assertEqual("ok", r)
        self.assertEqual(["https://bad", "https://good"], calls)

    def test_all_fail_raises_last(self):
        calls = []

        async def call(u):
            calls.append(u)
            raise DownloadException("fail " + u)

        with self.assertRaises(DownloadException) as cm:
            asyncio.run(dmod._try_candidates(["https://bad", "https://bad2"], call))
        self.assertIn("bad2", str(cm.exception))
        self.assertEqual(["https://bad", "https://bad2"], calls)

    def test_size_limit_not_retried_on_other_host(self):
        calls = []

        async def call(u):
            calls.append(u)
            raise SizeLimitException()

        with self.assertRaises(SizeLimitException):
            asyncio.run(dmod._try_candidates(["https://a", "https://b"], call))
        self.assertEqual(["https://a"], calls)          # 内容层面问题，换主机没用

    def test_zero_size_not_retried(self):
        calls = []

        async def call(u):
            calls.append(u)
            raise ZeroSizeException()

        with self.assertRaises(ZeroSizeException):
            asyncio.run(dmod._try_candidates(["https://a", "https://b"], call))
        self.assertEqual(["https://a"], calls)

    def test_empty_urls_raises_download_exception(self):
        with self.assertRaises(DownloadException):
            asyncio.run(dmod._try_candidates([], lambda u: None))


async def _run_merge(dl, *args, **kw):
    """download_av_and_merge 带 @auto_task（create_task）→ 必须在运行中的事件循环里调用。"""
    return await dl.download_av_and_merge(*args, **kw)


class DownloadAvAndMergeTest(unittest.TestCase):
    """download_av_and_merge 接受「主+备」列表：视频走备用后合并仍成功。"""

    def setUp(self):
        self._old_logger = dmod.logger
        dmod.logger = _NullLogger()

    def tearDown(self):
        dmod.logger = self._old_logger

    def _make(self):
        dl = object.__new__(dmod.Downloader)             # 不跑 __init__（不依赖配置）
        calls = []
        merged = []

        async def fake_video(url, headers=None, proxy=None):
            calls.append(("v", url))
            if "bad" in url:
                raise DownloadException("媒体下载失败")
            return Path("/tmp/v.mp4")

        async def fake_audio(url, headers=None, proxy=None):
            calls.append(("a", url))
            if "badaudio" in url:
                raise DownloadException("媒体下载失败")
            return Path("/tmp/a.m4a")

        dl.download_video = fake_video
        dl.download_audio = fake_audio
        return dl, calls, merged

    def test_video_falls_back_to_backup_then_merge(self):
        dl, calls, merged = self._make()
        orig = dmod.merge_av

        async def fake_merge(v_path=None, a_path=None, output_path=None):
            merged.append((str(v_path), str(a_path), str(output_path)))

        dmod.merge_av = fake_merge
        try:
            out = asyncio.run(_run_merge(dl, 
                ["https://bad/v.m4s", "https://good/v.m4s"], ["https://good/a.m4s"],
                output_path=Path("/tmp/out.mp4")))
        finally:
            dmod.merge_av = orig
        self.assertEqual(Path("/tmp/out.mp4"), Path(out))
        self.assertEqual([("v", "https://bad/v.m4s"), ("v", "https://good/v.m4s"),
                          ("a", "https://good/a.m4s")], calls)
        self.assertEqual([(Path("/tmp/v.mp4"), Path("/tmp/a.m4a"), Path("/tmp/out.mp4"))],
                         [(Path(a), Path(b), Path(c)) for a, b, c in merged])

    def test_audio_also_falls_back(self):
        dl, calls, merged = self._make()
        orig = dmod.merge_av
        seen = {}

        async def fake_merge(v_path=None, a_path=None, output_path=None):
            seen["a"] = str(a_path)

        dmod.merge_av = fake_merge
        try:
            asyncio.run(_run_merge(dl, 
                ["https://good/v.m4s"], ["https://badaudio/a.m4s", "https://good/a.m4s"],
                output_path=Path("/tmp/out.mp4")))
        finally:
            dmod.merge_av = orig
        self.assertEqual(Path("/tmp/a.m4a"), Path(seen["a"]))
        self.assertIn(("a", "https://badaudio/a.m4s"), calls)
        self.assertIn(("a", "https://good/a.m4s"), calls)

    def test_plain_str_still_works(self):
        """老的调用方式（单个字符串）不受影响。"""
        dl, calls, merged = self._make()
        orig = dmod.merge_av

        async def fake_merge(**kw):
            return kw["output_path"]

        dmod.merge_av = fake_merge
        try:
            asyncio.run(_run_merge(dl, "https://good/v.m4s", "https://good/a.m4s",
                                                 output_path=Path("/tmp/out.mp4")))
        finally:
            dmod.merge_av = orig
        self.assertEqual([("v", "https://good/v.m4s"), ("a", "https://good/a.m4s")], calls)


class StreamUrlsAstTest(unittest.TestCase):
    """解析器的 _stream_urls：base_url 在前 + backup_url 在后（AST 提取，不 import）。"""

    def _load(self):
        path = os.path.join(_SRC, "video_parser_core", "parsers", "bilibili", "__init__.py")
        with open(path, encoding="utf-8") as f:
            src = f.read()
        tree = ast.parse(src)
        fn = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "_stream_urls")
        mod = ast.Module(body=[fn], type_ignores=[])
        ns = {}
        exec(compile(mod, path, "exec"), ns)
        return src, ns["_stream_urls"]

    def test_base_then_backup_dedupe(self):
        _src, f = self._load()

        class S:
            url = "https://akamai.example/v.m4s"
            backup_url = ["https://akamai.example/v.m4s", "https://bilivideo.example/v.m4s"]

        self.assertEqual(["https://akamai.example/v.m4s", "https://bilivideo.example/v.m4s"],
                         f(S()))

    def test_no_backup(self):
        _src, f = self._load()

        class S:
            url = "https://x/v.m4s"
            backup_url = []

        self.assertEqual(["https://x/v.m4s"], f(S()))

    def test_source_uses_backup_in_extract(self):
        src, _f = self._load()
        self.assertIn("backup_url", src)
        self.assertIn("_stream_urls(video_stream)", src)
        self.assertIn("streamd_any", src)
        self.assertIn("download_av_and_merge(", src)


if __name__ == "__main__":
    unittest.main()
