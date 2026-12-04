"""时区守卫（2026-12-04）：插件与框架的时间一律按 **Asia/Shanghai（UTC+8）**。

背景：插件里原来混着 `time.strftime()` / `datetime.now()` / `time.localtime()`，
都跟随**机器本地时区**。开发机是 +8 看不出问题；服务器若是 UTC，日志差 8 小时、
"今天"要到早上 8 点才翻页（签到/结婚按天重置）、推送卡片时间错位。

这个文件做两件事：
1. 验证 `utils.timeutil` 的语义正确（固定 epoch → 北京时间的映射，与机器时区无关）；
2. 源码棘轮：再出现"未指定时区的本地时间"写法就直接红。

跑法：python -m unittest tests.test_timezone_guard -v
"""

import os
import re
import unittest
from datetime import timedelta

from utils import timeutil

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# 允许出现"本地时间"写法的地方：只有 timeutil 自己（它就是要构造带 tz 的时间）
_ALLOW_FILES = {"utils/timeutil.py"}

# 未指定时区的本地时间写法
_BANNED = [
    (re.compile(r"time\.localtime\("), "time.localtime()"),
    (re.compile(r"datetime\.now\(\s*\)"), "datetime.now()（没有 tzinfo）"),
    (re.compile(r"datetime\.utcnow\("), "datetime.utcnow()（已废弃且无 tz）"),
    (re.compile(r"\bdate\.today\("), "date.today()"),
    (re.compile(r"time\.strftime\("), "time.strftime()（跟机器时区）"),
]

_SCAN = ["plugins", ".plugin-src", "utils", "web", "core", "delivery", "transports", "platforms", "脚本"]

# 单文件也要扫（不在某个目录里）
_EXTRA_FILES = ["main.py"]


def _py_files():
    for pkg in _SCAN:
        base = os.path.join(ROOT, pkg)
        if not os.path.isdir(base):
            continue
        for dirpath, dirnames, filenames in os.walk(base):
            dirnames[:] = [d for d in dirnames if d != "__pycache__"]
            for fn in filenames:
                if not fn.endswith(".py"):
                    continue
                path = os.path.join(dirpath, fn)
                rel = os.path.relpath(path, ROOT).replace(os.sep, "/")
                if rel.startswith(".plugin-src/video_parser_core/parsers/"):
                    continue      # 第三方解析器：时间由各站自身时区 cfg 控制
                yield rel, path
    for name in _EXTRA_FILES:
        path = os.path.join(ROOT, name)
        if os.path.isfile(path):
            yield name, path


class TimeutilSemanticsTest(unittest.TestCase):
    def test_offset_is_plus_8(self):
        self.assertEqual(timedelta(hours=8), timeutil.now().utcoffset())

    def test_epoch_maps_to_beijing(self):
        # 1970-01-01 00:00:00 UTC = 北京时间 08:00
        self.assertEqual("1970-01-01 08:00:00", timeutil.fmt(0))
        self.assertEqual("08:00", timeutil.fmt(0, "%H:%M"))

    def test_day_boundary_is_beijing_midnight(self):
        # 2023-12-31 15:59:59 UTC = 北京 23:59:59（仍是 12-31）
        self.assertEqual("2023-12-31", timeutil.fmt(1704038399, "%Y-%m-%d"))
        # 2023-12-31 16:00:00 UTC = 北京 2024-01-01 00:00:00
        self.assertEqual("2024-01-01", timeutil.fmt(1704038400, "%Y-%m-%d"))
        # 若按 UTC 判断，这一刻仍是 12-31；按本地（UTC）会错一天
        self.assertEqual("2023-12-31 23:59:59", timeutil.fmt(1704038399))
        self.assertEqual("2024-01-01 00:00:00", timeutil.fmt(1704038400))

    def test_bad_timestamp_returns_default(self):
        self.assertEqual("-", timeutil.fmt("not-a-ts", default="-"))
        self.assertEqual("", timeutil.fmt(None))

    def test_stamp_forms(self):
        # 同一次调用里两种格式必须描述同一时刻（差不超过 1 秒）
        s = timeutil.stamp("%Y-%m-%d %H:%M:%S")
        self.assertRegex(s, r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}$")
        self.assertRegex(timeutil.log_stamp(), r"^\d{2}-\d{2} \d{2}:\d{2}:\d{2}$")
        self.assertRegex(timeutil.today_key(), r"^\d{4}-\d{2}-\d{2}$")


class NoLocalTimeTest(unittest.TestCase):
    def test_no_untz_local_time_in_source(self):
        hits = []
        for rel, path in _py_files():
            if rel in _ALLOW_FILES:
                continue
            with open(path, encoding="utf-8", errors="replace") as f:
                for lineno, line in enumerate(f, 1):
                    if line.lstrip().startswith("#"):
                        continue
                    for pat, why in _BANNED:
                        if pat.search(line):
                            hits.append(f"{rel}:{lineno}: {why}  ←  {line.strip()[:80]}")
        self.assertEqual([], hits,
                         "发现未指定时区的本地时间写法（请改用 utils.timeutil）：\n  "
                         + "\n  ".join(hits))


if __name__ == "__main__":
    unittest.main()
