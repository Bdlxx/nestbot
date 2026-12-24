"""B1：多账号没有 runtime.log 时，/api/bot/<n>/log 回退 journal（按账号名过滤）。"""
import os
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WEB = os.path.join(ROOT, "web")
if WEB not in sys.path:
    sys.path.insert(0, WEB)

import web.api as api  # noqa: E402


class JournalFallbackTest(unittest.TestCase):
    def test_filters_by_account_name_and_qq(self):
        out = ("12-25 00:40:00 [info] 依星 | 接收 <- 群聊 [测试群]\n"
               "12-25 00:40:01 [info] 羽笙 | 接收 <- 群聊\n"
               "12-25 00:40:02 [info] 依星 | 视频解析 | x\n"
               "[账号 740979632] 已停止\n"
               "connection reset\n")
        r = SimpleNamespace(returncode=0, stdout=out)
        with mock.patch.object(api.subprocess, "run", return_value=r) as m:
            rows = api._journal_account_log({"name": "依星", "qq": "740979632"}, 2)
        self.assertEqual(2, len(rows))
        self.assertIn("视频解析", rows[0])
        self.assertIn("[账号 740979632]", rows[1])
        args = m.call_args[0][0]
        self.assertEqual("journalctl", args[0])
        self.assertIn("mybot-all", args)

    def test_no_matching_output_returns_none(self):
        r = SimpleNamespace(returncode=0, stdout="unrelated line\n")
        with mock.patch.object(api.subprocess, "run", return_value=r):
            self.assertIsNone(api._journal_account_log({"name": "依星", "qq": "740979632"}, 5))

    def test_subprocess_error_returns_none(self):
        with mock.patch.object(api.subprocess, "run", side_effect=OSError("no journalctl")):
            self.assertIsNone(api._journal_account_log({"name": "依星", "qq": "740979632"}, 5))


class BotLogEndpointTest(unittest.TestCase):
    def test_bot_log_uses_journal_fallback_when_no_runtime_log(self):
        tmp = tempfile.TemporaryDirectory(prefix="weblog-")
        self.addCleanup(tmp.cleanup)
        num = "tlogtest"
        self.addCleanup(lambda: api.BOTS.pop(num, None))
        api.BOTS[num] = {"name": "甲", "qq": "111", "dir": tmp.name}
        client = api.app.test_client()
        with client.session_transaction() as sess:
            sess["authenticated"] = True
        with mock.patch.object(api, "_journal_account_log",
                               return_value=["12-25 00:00:00 [info] 甲 | hi"]) as m:
            r = client.get(f"/api/bot/{num}/log?lines=100")
        self.assertEqual(200, r.status_code)
        d = r.get_json()
        self.assertIn("甲 | hi", d["log"])
        self.assertEqual(1, d["total"])
        m.assert_called_once()

    def test_runtime_log_still_preferred_when_present(self):
        tmp = tempfile.TemporaryDirectory(prefix="weblog-")
        self.addCleanup(tmp.cleanup)
        with open(os.path.join(tmp.name, "runtime.log"), "w", encoding="utf-8") as f:
            f.write("from file line1\nfrom file line2\n")
        num = "tlogtest2"
        self.addCleanup(lambda: api.BOTS.pop(num, None))
        api.BOTS[num] = {"name": "甲", "qq": "111", "dir": tmp.name}
        client = api.app.test_client()
        with client.session_transaction() as sess:
            sess["authenticated"] = True
        with mock.patch.object(api, "_journal_account_log") as jm:
            r = client.get(f"/api/bot/{num}/log?lines=100")
        self.assertEqual(200, r.status_code)
        self.assertIn("from file line2", r.get_json()["log"])
        jm.assert_not_called()


if __name__ == "__main__":
    unittest.main()
