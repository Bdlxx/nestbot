"""B2：运行日志 / NapCat 日志 两页互相可切（原来 napcat_logs 是孤儿页）。"""
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WEB = os.path.join(ROOT, "web")
if WEB not in sys.path:
    sys.path.insert(0, WEB)

import ui_pages  # noqa: E402


class LogsTabsTest(unittest.TestCase):
    def _html(self, page):
        r = ui_pages.render_page(page, {})
        return r["html"] if isinstance(r, dict) else str(r)

    def test_both_pages_have_both_tabs(self):
        for page in ("logs", "napcat_logs"):
            html = self._html(page)
            self.assertIn('data-nav="logs"', html)
            self.assertIn('data-nav="napcat_logs"', html)
            self.assertIn("NapCat 日志", html)

    def test_active_tab_marks_current_page(self):
        logs = self._html("logs")
        self.assertIn('class="btn btn-default mini on" data-nav="logs"', logs)
        self.assertNotIn('class="btn btn-default mini on" data-nav="napcat_logs"', logs)
        nap = self._html("napcat_logs")
        self.assertIn('class="btn btn-default mini on" data-nav="napcat_logs"', nap)
        self.assertNotIn('class="btn btn-default mini on" data-nav="logs"', nap)


class NapCatLogApiTest(unittest.TestCase):
    def test_napcat_log_merges_stderr_without_capture_output_conflict(self):
        import subprocess
        from types import SimpleNamespace
        from unittest import mock
        import web.api as api

        num = "tnlog"
        self.addCleanup(lambda: api.BOTS.pop(num, None))
        api.BOTS[num] = {"name": "甲", "qq": "111", "dir": "", "platform": "onebot_v11"}
        c = api.app.test_client()
        with c.session_transaction() as sess:
            sess["authenticated"] = True

        def fake(*a, **kw):
            if kw.get("capture_output") and ("stdout" in kw or "stderr" in kw):
                raise TypeError("stdout and stderr arguments may not be used with capture_output.")
            return SimpleNamespace(stdout="napcat log line\n")

        with mock.patch.object(api.subprocess, "run", side_effect=fake) as m:
            r = c.get(f"/api/bot/{num}/napcat-log?lines=100")
        self.assertEqual(200, r.status_code)
        self.assertIn("napcat log line", r.get_json()["log"])
        kw = m.call_args.kwargs
        self.assertFalse(kw.get("capture_output"))
        self.assertEqual(subprocess.STDOUT, kw.get("stderr"))


if __name__ == "__main__":
    unittest.main()
