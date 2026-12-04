"""统一时区（2026-12-04）：插件与框架的时间一律按 **Asia/Shanghai（UTC+8）**。

背景：插件里混着三种写法——`time.strftime()`、`datetime.now()`、`time.localtime()`，
全都跟随**机器本地时区**。开发机是 +8 看不出问题；服务器若是 UTC 就会：
日志时间差 8 小时、"今天"要到早上 8 点才翻页（签到/结婚按天重置）、推送卡片时间错位。

约定（新增代码必须遵守）：
- 与"天"有关的判断（签到 / 结婚 / 每日重置）**只能**用 `today_key()`；
- 给人看的时间用 `stamp()` / `log_stamp()` / `fmt()`；
- 不要再用无 tz 的 `datetime.now()`、`time.localtime()`、`date.today()`。

`tests/test_timezone_guard.py` 会扫源码，违反约定直接红。
"""

from __future__ import annotations

import time
from datetime import datetime, timedelta, timezone

TZ_NAME = "Asia/Shanghai"

try:                      # 正常路径：用系统/IANA 时区库
    from zoneinfo import ZoneInfo

    TZ = ZoneInfo(TZ_NAME)
except Exception:         # pragma: no cover - 没装 tzdata 的机器（部分 Windows）
    # UTC+8 没有夏令时，固定偏移与 Asia/Shanghai 完全等价
    TZ = timezone(timedelta(hours=8), name=TZ_NAME)


def now() -> datetime:
    """当前时间（带 +08:00 时区）。"""
    return datetime.now(TZ)


def now_ts() -> float:
    """当前 Unix 时间戳（与本地时区无关）。"""
    return time.time()


def stamp(fmt: str = "%Y-%m-%d %H:%M:%S") -> str:
    """当前时间字符串（默认 `2026-12-04 11:30:00`）。"""
    return now().strftime(fmt)


def log_stamp(fmt: str = "%m-%d %H:%M:%S") -> str:
    """日志行首时间（`12-04 11:30:00`）。"""
    return now().strftime(fmt)


def today_key(fmt: str = "%Y-%m-%d") -> str:
    """"今天"的键（签到/结婚/每日重置用它判断跨天）。"""
    return now().strftime(fmt)


def fmt(ts, fmt: str = "%Y-%m-%d %H:%M:%S", default: str = "") -> str:
    """把时间戳格式化成北京时间；ts 非法时返回 default。"""
    try:
        return datetime.fromtimestamp(float(ts), TZ).strftime(fmt)
    except Exception:
        return default
