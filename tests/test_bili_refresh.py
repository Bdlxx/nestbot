#!/usr/bin/env python3
"""B站凭证刷新（video_parser_core/parsers/bilibili/login.py）的单元测试。

覆盖（均不联网）：
  1) cookies 串 <-> dict 的健壮转换；
  2) ac_time_value（refresh_token）合并：面板「B站 Cookie」串里缺 refresh_token 时，
     从凭证文件合并，避免保存时覆盖丢失；
  3) 闲鱼「B站 Cookie 刷新」API 响应解析：回写新 SESSDATA、轮换 refresh_token、
     保留 buvid/ticket 等辅助字段。

跑法：cd /root/botnest && python3 -m unittest tests.test_bili_refresh -v
"""
import asyncio
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_SRC = os.path.join(ROOT, ".plugin-src")

try:
    from bilibili_api import Credential
except Exception:
    Credential = None

# ASTERCORE_HOME 指向临时目录，避免 PluginConfig 去 mkdir /root/data 或 /data
_TMP = tempfile.mkdtemp(prefix="bili-refresh-test-")
os.environ["ASTERCORE_HOME"] = _TMP

# 只加 .plugin-src 让 video_parser_core 可导入；导入后立即恢复 sys.path ——
# video_parser_core/main.py 会把 video_parser_core/（内含 utils.py）插进 sys.path，
# 从而遮蔽顶层 utils 命名空间包、破坏同进程里其它测试的 `import utils.*`。
_saved_path = list(sys.path)
_saved_utils = sys.modules.get("utils")
sys.path.insert(0, _SRC)
try:
    from video_parser_core.config import PluginConfig            # noqa: E402
    from video_parser_core.parsers.bilibili.login import (       # noqa: E402
        BilibiliLogin,
        DEFAULT_REFRESH_URL,
    )
finally:
    sys.path[:] = _saved_path
    # 导入链里某个依赖会把 video_parser_core/utils.py 当成顶层 `utils` 缓存进
    # sys.modules，污染真正的命名空间包 /root/botnest/utils —— 这里摘掉它。
    _cur = sys.modules.get("utils")
    if _cur is not None and getattr(_cur, "__file__", "").endswith("video_parser_core/utils.py"):
        if _saved_utils is None:
            sys.modules.pop("utils", None)
        else:
            sys.modules["utils"] = _saved_utils


@unittest.skipIf(Credential is None, "bilibili_api 未安装")
class BiliCookieRefreshTest(unittest.TestCase):
    def _make_login(self, raw_cookies="", file_cookies=None):
        tmp = Path(tempfile.mkdtemp(prefix="bili-login-"))
        cfg = PluginConfig(config_dir=str(tmp / "cache"), data_dir=str(tmp / "data"))
        cfg.cookie_dir = tmp
        cfg.parser.bilibili.cookies = raw_cookies
        cfg.bili_refresh_api_url = DEFAULT_REFRESH_URL
        cfg.bili_refresh_api_key = "sk-test"
        login = BilibiliLogin(cfg)
        if file_cookies is not None:
            login.credential_file.write_text(json.dumps(file_cookies, ensure_ascii=False))
        return login

    def test_cookies_to_dict_robust(self):
        d = BilibiliLogin._cookies_to_dict("a=1; ; b=2; x; SESSDATA=abc%2C1; ac_time_value=zz")
        self.assertEqual(d["a"], "1")
        self.assertEqual(d["b"], "2")
        self.assertNotIn("x", d)
        self.assertEqual(d["SESSDATA"], "abc%2C1")
        self.assertEqual(d["ac_time_value"], "zz")

    def test_cookies_to_str_skips_empty(self):
        s = BilibiliLogin._cookies_to_str({"SESSDATA": "x", "bili_jct": "y", "empty": ""})
        self.assertEqual(s, "SESSDATA=x; bili_jct=y")

    def test_merge_ac_time_value_from_file(self):
        login = self._make_login(
            raw_cookies="SESSDATA=new%2C1; bili_jct=newjct; DedeUserID=999",
            file_cookies={"SESSDATA": "old", "bili_jct": "oldjct",
                          "DedeUserID": "999", "ac_time_value": "RT_FROM_SCAN"},
        )
        with patch("bilibili_api.Credential.check_valid", new=AsyncMock(return_value=True)):
            asyncio.run(login._init_credential())
        self.assertTrue(login._credential.has_ac_time_value())
        self.assertEqual(login._credential.ac_time_value, "RT_FROM_SCAN")

    def test_refresh_via_api(self):
        login = self._make_login()
        login._credential = Credential.from_cookies({
            "SESSDATA": "old%2C1", "bili_jct": "oldjct", "DedeUserID": "999",
            "ac_time_value": "OLD_RT", "buvid3": "b3", "buvid4": "b4",
            "bili_ticket": "tkt", "sid": "s",
        })
        fake = MagicMock()
        fake.json.return_value = {
            "code": 200,
            "data": {"refreshed": True,
                     "cookie": "SESSDATA=new%2C2; bili_jct=newjct; DedeUserID=999",
                     "refresh_token": "NEW_RT"},
        }
        with patch("requests.get", return_value=fake):
            ok = asyncio.run(login._refresh_via_api())
        self.assertTrue(ok)
        c = login._credential
        self.assertEqual(c.sessdata, "new%2C2")
        self.assertEqual(c.ac_time_value, "NEW_RT")
        self.assertEqual(c.buvid3, "b3")
        self.assertEqual(c.bili_ticket, "tkt")

    def test_refresh_via_api_no_key_returns_false(self):
        login = self._make_login()
        login.config.bili_refresh_api_key = ""
        login._credential = Credential.from_cookies({
            "SESSDATA": "x%2C1", "bili_jct": "j", "DedeUserID": "9", "ac_time_value": "rt",
        })
        self.assertFalse(asyncio.run(login._refresh_via_api()))

    def test_try_refresh_builtin_first(self):
        login = self._make_login()
        login._credential = Credential.from_cookies({
            "SESSDATA": "x%2C1", "bili_jct": "j", "DedeUserID": "9", "ac_time_value": "rt",
        })
        with patch.object(login._credential, "refresh", new=AsyncMock(return_value=None)), \
             patch.object(login, "_refresh_via_api", new=AsyncMock(return_value=True)) as mock_api:
            ok = asyncio.run(login._try_refresh())
        self.assertTrue(ok)
        mock_api.assert_not_awaited()

    def test_try_refresh_falls_back_to_api(self):
        login = self._make_login()
        login._credential = Credential.from_cookies({
            "SESSDATA": "x%2C1", "bili_jct": "j", "DedeUserID": "9", "ac_time_value": "rt",
        })
        with patch.object(login._credential, "refresh", new=AsyncMock(side_effect=Exception("boom"))), \
             patch.object(login, "_refresh_via_api", new=AsyncMock(return_value=True)) as mock_api:
            ok = asyncio.run(login._try_refresh())
        self.assertTrue(ok)
        mock_api.assert_awaited_once()


if __name__ == "__main__":
    unittest.main()
