#!/usr/bin/env python3
"""单进程多账号入口：一个 Python 进程同时跑 accounts/<QQ>/ 下的所有账号。

用法：
    python3 main_multi.py [--root DIR] [--no-ctl] [--accounts QQ ...]

- 账号目录：<root>/accounts/<qq>/{config.json,data/}
- 共享插件：<root>/plugins/（账号 config 的 PLUGINS 列表决定该账号加载哪些）
- 账号级启停：panel / 脚本/accountctl.py → <root>/data/account_ctl.sock
- 旧单实例入口 main.py 仍保留（回滚/对照）
"""
import argparse
import os
import signal
import sys
import threading
import time

ROOT = os.path.dirname(os.path.abspath(__file__))


def main(argv=None):
    ap = argparse.ArgumentParser(description="单进程多账号入口")
    ap.add_argument("--root", default=ROOT)
    ap.add_argument("--no-ctl", action="store_true", help="不起本地控制口")
    ap.add_argument("--accounts", nargs="*", default=None,
                    help="只启动这些 QQ（默认全部）")
    args = ap.parse_args(argv)
    args.root = os.path.abspath(args.root)

    from utils.account import install_thread_context
    install_thread_context()

    from app.account_manager import AccountManager, AccountControlServer

    manager = AccountManager(args.root)
    if args.accounts:
        # 2026-12-26：白名单交给 manager —— load 与之后的 rescan 共用同一过滤，
        # 否则 rescan 会把 --accounts 排除掉的账号又发现并自动启动。
        manager.set_allowed_accounts(args.accounts)
    manager.load()
    if not manager.runtimes:
        # 2026-12-25：0 账号不再退出，常驻等网页面板「添加账号」后 rescan 拉起
        print(f"[main_multi] {args.root}/accounts 下还没有账号 —— 等网页面板添加（accountctl rescan 会重扫）")

    print(f"[main_multi] root={manager.root} 账号={list(manager.runtimes)}")
    for r in manager.start_all():
        if not r.get("ok"):
            print(f"[main_multi] 账号启动失败: {r}")

    srv = None
    if not args.no_ctl:
        srv = AccountControlServer(manager, os.path.join(manager.root, "data", "account_ctl.sock"))
        try:
            srv.start()
        except Exception as e:
            print(f"[main_multi] 控制口启动失败: {type(e).__name__}: {e}")
            srv = None

    stop_ev = threading.Event()

    def _on_term(signum, frame):
        stop_ev.set()

    def _on_usr1(signum, frame):
        threading.Thread(target=manager.reload_all, daemon=True, name="reload-all").start()

    signal.signal(signal.SIGTERM, _on_term)
    signal.signal(signal.SIGINT, _on_term)
    if hasattr(signal, "SIGUSR1"):
        signal.signal(signal.SIGUSR1, _on_usr1)

    try:
        while not stop_ev.wait(1):
            pass
    finally:
        if srv is not None:
            srv.stop()
        manager.stop_all()
        print("[main_multi] 已退出")
    return 0


if __name__ == "__main__":
    sys.exit(main())
