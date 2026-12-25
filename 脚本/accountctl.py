#!/usr/bin/env python3
"""账号级命令行：通过 mybot-all 的本地控制口 list/status/start/stop/restart 账号。

用法：
    python3 脚本/accountctl.py list
    python3 脚本/accountctl.py status 740979632
    python3 脚本/accountctl.py start 740979632
    python3 脚本/accountctl.py stop 740979632
    python3 脚本/accountctl.py restart 740979632
    python3 脚本/accountctl.py reload 740979632
    python3 脚本/accountctl.py reload_all

默认 socket：<root>/data/account_ctl.sock；可用 --sock 指定。
"""
import argparse
import json
import os
import socket
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _default_sock():
    env = os.environ.get("ACCOUNT_CTL_SOCK")
    if env:
        return env
    return os.path.join(ROOT, "data", "account_ctl.sock")


def main(argv=None):
    ap = argparse.ArgumentParser(description="账号级命令行（调 mybot-all 的控制口）")
    ap.add_argument("action", choices=["list", "status", "start", "stop", "restart", "reload", "reload_all", "rescan"])
    ap.add_argument("qq", nargs="?", default="")
    ap.add_argument("--sock", default=None)
    args = ap.parse_args(argv)

    if args.action not in ("list", "reload_all", "rescan") and not args.qq:
        ap.error(f"{args.action} 需要 QQ")

    path = args.sock or _default_sock()
    req = {"cmd": args.action}
    if args.qq:
        req["qq"] = str(args.qq)

    try:
        if hasattr(socket, "AF_UNIX"):
            s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            addr = path
        else:
            s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            with open(path + ".port", encoding="utf-8") as pf:
                addr = ("127.0.0.1", int(pf.read().strip()))
        s.settimeout(8)
        s.connect(addr)
        s.sendall((json.dumps(req, ensure_ascii=False) + "\n").encode("utf-8"))
        buf = b""
        while b"\n" not in buf:
            chunk = s.recv(65536)
            if not chunk:
                break
            buf += chunk
        s.close()
        resp = json.loads(buf.decode("utf-8").strip() or "{}")
    except FileNotFoundError:
        print(f"连不上控制口：{path}（mybot-all 在跑吗？）", file=sys.stderr)
        return 2
    except OSError as e:
        print(f"控制口错误：{type(e).__name__}: {e}", file=sys.stderr)
        return 2

    print(json.dumps(resp, ensure_ascii=False, indent=2))
    return 0 if resp.get("ok", False) else 1


if __name__ == "__main__":
    sys.exit(main())
