"""插件执行的失败隔离 + 慢插件打点（2026-12-04）。

背景：`main.py` 的插件链原来是

    for handler in plugin_handlers:
        try:
            handled = handler(event)
        finally:
            set_current_plugin(None)      # 只清插件名，没有 except

于是单个插件抛异常会一路冒到外层兜底 `except`：**这条消息后面所有插件
都收不到**（后续注入点也不会被调用），一条坏消息就把整条链路吃掉。官方侧 `platforms/qq_official.py` 的 worker
有 per-event try，但那是"整条链"级别，不是"每个插件"级别。

这里只做两件**不改变语义**的事：

1. 单个插件抛异常 → 记 error → 当作"没处理"，继续下一个插件；
2. 单个插件耗时超过 `warn_sec` → 记 warn。收线程是串行的，慢插件就是全站卡顿，
   先把"谁慢"找出来，再谈硬超时（同步函数包 asyncio.wait_for 取消不了，别自欺）。

不改的：返回值语义（`True` = 独占）、`set_current_plugin` 的调用时机（仍在 main.py）。
"""

from __future__ import annotations

import time
import traceback

# 超过这个秒数就打 warn（不打断，只观测）。5 秒已经会明显拖慢收线程。
WARN_SEC = 5.0


def _emit(level: str, msg: str) -> None:
    """默认日志出口：走 utils.log（带 bot 名与分级），失败则退化为 print。"""
    try:
        from utils.log import log as _log

        _log(level, msg)
    except Exception:
        print(msg)


def run_plugin(handler, event, *, name: str = "", warn_sec: float = WARN_SEC,
               log=None) -> bool:
    """执行一个插件 handler，把异常与慢调用挡在这里。

    返回 True 表示该插件独占了事件（与旧行为一致）；异常按 False 处理。
    """
    emit = log or _emit
    t0 = time.monotonic()
    try:
        return bool(handler(event))
    except Exception as e:
        emit("error", f"插件「{name or '?'}」异常（已隔离，继续下一个）："
                      f"{type(e).__name__}: {e}")
        try:
            traceback.print_exc()
        except Exception:
            pass
        return False
    finally:
        dt = time.monotonic() - t0
        if warn_sec and dt >= warn_sec:
            emit("warn", f"插件「{name or '?'}」耗时 {dt:.1f}s（收线程被阻塞，建议移到后台线程）")
