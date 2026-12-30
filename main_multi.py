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
import subprocess
import sys
import threading
import time

if sys.version_info < (3, 12):
    raise SystemExit("NestBot 需要 Python 3.12 及以上版本，当前是 %s" % sys.version.split()[0])

ROOT = os.path.dirname(os.path.abspath(__file__))


def start_online_watch(manager, stop_event=None):
    """2026-12-27：掉线监控并进主程序（原 systemd online-watch 服务下线）。

    用 脚本/online_watch.py 的检测/通知逻辑（邮件 + QQ 机器人 + 恢复通知），
    在 main_multi 进程里起一个守护线程（每 cfg.interval 秒一轮）。"""
    try:
        import importlib.util
        path = os.path.join(ROOT, "脚本", "online_watch.py")
        spec = importlib.util.spec_from_file_location("nestbot_online_watch", path)
        ow = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(ow)
        root = os.path.abspath(manager.root)
        if root != os.path.abspath(ow.BASE_DIR):
            # --root 自定义：所有 import 期按代码根算出来的路径都要跟着改
            ow.BASE_DIR = root
            ow.SCRIPT_DIR = os.path.join(root, "脚本")
            ow.CONFIG_FILE = os.path.join(ow.SCRIPT_DIR, "online_watch.json")
            ow.STATE_FILE = os.path.join(root, "data", "online_watch_state.json")
            ow.LOG_FILE = os.path.join(root, "data", "online_watch.log")
            _ch = ow.DEFAULT_CONFIG["channels"]["qqbot"]
            _ch["config"] = os.path.join(root, "qqbot", "config.json")
            _ch["bindings"] = os.path.join(root, "qqbot", "data", "qq_bindings.json")
        # 2026-12-27：注入账号 runtime state / --accounts 白名单
        ow._acct_state = lambda qq: (manager.get(qq).state if manager.get(qq) else None)
        ow._allowed_qq = set(manager.allowed) if manager.allowed else None
        t = threading.Thread(target=ow.run_forever, args=(stop_event,),
                             daemon=True, name="online-watch")
        t.start()
        return t
    except Exception as e:
        print(f"[main_multi] 掉线监控启动失败: {type(e).__name__}: {e}")
        return None


def main(argv=None):
    ap = argparse.ArgumentParser(description="单进程多账号入口")
    ap.add_argument("--root", default=ROOT)
    ap.add_argument("--no-ctl", action="store_true", help="不起本地控制口")
    ap.add_argument("--accounts", nargs="*", default=None,
                    help="只启动这些 QQ（默认全部）")
    ap.add_argument("--with-api", action="store_true",
                    help="同时拉起网页面板 web/api.py（systemd 单服务：mybot-all 托管 mybot-api）")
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

    start_online_watch(manager, stop_ev)      # 掉线监控（原 online-watch 服务，已并入）

    api_proc = None

    def _spawn_api():
        env_api = dict(os.environ)
        # 2026-12-27：--root 自定义要覆盖父进程已有值：web/api.py 读 NESTBOT_INSTANCES_ROOT
        env_api["ASTERCORE_HOME"] = manager.root
        env_api["NESTBOT_INSTANCES_ROOT"] = manager.root
        return subprocess.Popen([sys.executable, os.path.join(ROOT, "web", "api.py")],
                                cwd=ROOT, env=env_api)

    if args.with_api:
        try:
            api_proc = _spawn_api()
            print(f"[main_multi] 网页面板已随主程序启动（PID {api_proc.pid}）")
        except Exception as e:
            print(f"[main_multi] 网页面板启动失败: {type(e).__name__}: {e}")

    next_api_at, api_backoff = 0.0, 1.0

    try:
        while not stop_ev.wait(1):
            if api_proc is not None and api_proc.poll() is not None:
                # 2026-12-27：最小退避（缺 secret / 8080 被占时别每秒 fork 一次刷日志）
                if time.monotonic() >= next_api_at:
                    print(f"[main_multi] 网页面板退出（{api_proc.returncode}），重启…")
                    try:
                        api_proc = _spawn_api()
                        next_api_at = time.monotonic() + api_backoff
                        api_backoff = min(api_backoff * 2, 30)
                        print(f"[main_multi] 网页面板已重启（PID {api_proc.pid}）")
                    except Exception as e:
                        print(f"[main_multi] 网页面板重启失败: {type(e).__name__}: {e}")
                        api_proc = None
    finally:
        if api_proc is not None and api_proc.poll() is None:
            try:
                api_proc.terminate()
            except Exception:
                pass
            try:
                api_proc.wait(timeout=5)
            except Exception:
                try:
                    api_proc.kill()
                except Exception:
                    pass
        if srv is not None:
            srv.stop()
        manager.stop_all()
        print("[main_multi] 已退出")
    return 0


if __name__ == "__main__":
    sys.exit(main())
