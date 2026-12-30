#!/usr/bin/env python3
"""NestBot Windows 一键启动（双击仓库根的 start.bat 就是跑这个）。

步骤（2026-12-25 起：没有控制台首次向导了，账号都在网页面板里加）：
  1. 依赖：开发布局下有 .deps 就加进 sys.path；缺依赖时 pip install -r requirements.txt
  2. 面板密钥：<root>/data/panel_auth.json 没 secret_key 就生成；
     没有口令就生成一个随机口令（只在首次打印，请记下来）
  3. 起两个进程：main_multi.py（机器人，0 账号也常驻） + web/api.py（网页面板）
  4. 自动打开带一次性 token 的本地链接（免密登录；每次启动新发）http://127.0.0.1:8080/#t=...
     —— 没有账号时直接进「账号总览」空态，在网页里添加账号
  5. Ctrl+C 一起停

用法：
    python 脚本/windows_start.py [--root DIR] [--port 8080] [--password PWD] [--no-browser]
                                  [--no-bot] [--no-panel]
"""
from __future__ import annotations

import argparse
import json
import os
import secrets
import socket
import subprocess
import sys

if sys.version_info < (3, 12):
    raise SystemExit("NestBot 需要 Python 3.12 及以上版本，当前是 %s" % sys.version.split()[0])
import time
import webbrowser

ROOT_DEFAULT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WEB_DIR = os.path.join(ROOT_DEFAULT, "web")


def say(msg: str = "") -> None:
    print(msg, flush=True)


def _utf8_console() -> None:
    """Windows 控制台默认 GBK，遇到 emoji/特殊字符会抛 UnicodeEncodeError。"""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass


# --------------------------------------------------------------------------- #
# 依赖
# --------------------------------------------------------------------------- #
def _add_deps_path(root: str) -> None:
    """开发环境：pip install --target .deps 的依赖目录，加到 sys.path 最前面。

    依赖在「代码根」（ROOT_DEFAULT）下——--root 只是数据根，可能不同。
    """
    for d in (os.path.join(ROOT_DEFAULT, ".deps"), os.path.join(root, ".deps")):
        if os.path.isdir(d) and d not in sys.path:
            sys.path.insert(0, d)


def _missing_imports() -> list:
    missing = []
    for m in ("flask", "requests", "websocket"):
        try:
            __import__(m)
        except Exception:
            missing.append(m)
    return missing


def ensure_deps(root: str) -> None:
    _add_deps_path(root)
    missing = _missing_imports()
    if not missing:
        return
    say(f"[依赖] 缺少 {', '.join(missing)}，尝试 pip install -r requirements.txt ...")
    req = os.path.join(root, "requirements.txt")

    def run(cmd: list) -> int:
        try:
            return subprocess.call(cmd, cwd=root)
        except Exception as e:  # noqa: BLE001
            say(f"  调用失败：{e}")
            return 1

    rc = run([sys.executable, "-m", "pip", "install", "-r", req])
    if rc != 0:
        say("[依赖] pip 不可用，尝试 ensurepip ...")
        run([sys.executable, "-m", "ensurepip", "--upgrade"])
        rc = run([sys.executable, "-m", "pip", "install", "-r", req])
    missing = _missing_imports()
    if missing:
        say(f"[!] 依赖仍缺：{', '.join(missing)}。请手动运行：")
        say(f'    "{sys.executable}" -m pip install -r requirements.txt')
        raise SystemExit(1)


def child_env(root: str) -> dict:
    env = dict(os.environ)
    parts = [os.path.join(ROOT_DEFAULT, ".deps"), ROOT_DEFAULT, root]
    old = env.get("PYTHONPATH")
    if old:
        parts.append(old)
    env["PYTHONPATH"] = os.pathsep.join(parts)
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUNBUFFERED"] = "1"
    env["ASTERCORE_HOME"] = root
    return env


# --------------------------------------------------------------------------- #
# 面板鉴权配置（secret_key / 密码）
# --------------------------------------------------------------------------- #
def panel_auth_path(root: str) -> str:
    return (os.environ.get("NESTBOT_PANEL_CONFIG")
            or os.path.join(root, "data", "panel_auth.json"))


def ensure_panel_auth(root: str, password: str | None = None,
                      name: str = "本地管理"):
    """保证面板有 secret_key 与至少一个密码。

    返回 (path, new_password)。new_password 只在「首次自动生成」时非 None。
    """
    if WEB_DIR not in sys.path:
        sys.path.insert(0, WEB_DIR)
    import passwords as _pw  # noqa: PLC0415

    path = panel_auth_path(root)
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    data = {}
    if os.path.isfile(path):
        try:
            with open(path, encoding="utf-8") as f:
                data = json.load(f) or {}
        except Exception as e:  # noqa: BLE001
            say(f"[面板] 读取 {path} 失败（将重建）：{e}")
            data = {}

    changed = False
    if len(str(data.get("secret_key") or "")) < 32:
        data["secret_key"] = secrets.token_urlsafe(48)
        changed = True
        say("[面板] 已生成 secret_key")

    pws = dict(data.get("passwords") or {})
    new_password = None
    if password:
        pws = {_pw.hash_password(password): name}
        changed = True
        data["password_is_default"] = False
        say("[面板] 已写入指定的面板密码")
    elif not pws:
        alphabet = "abcdefghjkmnpqrstuvwxyz23456789"
        new_password = "".join(secrets.choice(alphabet) for _ in range(12))
        pws = {_pw.hash_password(new_password): name}
        changed = True
        data["password_is_default"] = True    # 首次登录时提示「改密码 / 继续用默认」

    if changed:
        data["passwords"] = pws
        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        try:
            os.chmod(path, 0o600)
        except Exception:
            pass
    # 让子进程（web/api.py）用同一份配置
    os.environ["NESTBOT_PANEL_CONFIG"] = path
    return path, new_password


# --------------------------------------------------------------------------- #
# 首次向导：建账号
# --------------------------------------------------------------------------- #
def account_ids(root: str) -> list:
    acc = os.path.join(root, "accounts")
    try:
        return sorted(n for n in os.listdir(acc)
                      if os.path.isfile(os.path.join(acc, n, "config.json")))
    except OSError:
        return []


def build_account_config(qq: str, name: str, masters: list,
                         ws_url: str, http_url: str, token: str) -> dict:
    ws = (ws_url or "ws://127.0.0.1:3001/").strip()
    if token and "access_token=" not in ws:
        ws += ("&" if "?" in ws else "?") + "access_token=" + token
    return {
        "BOT_NAME": name,
        "BOT_QQ": str(qq),
        "MASTER_QQ": [str(x) for x in masters],
        "NAPCAT_HTTP": (http_url or "http://127.0.0.1:3000").strip(),
        "ACCESS_TOKEN": (token or "").strip(),
        "WS_URL": ws,
    }


def issue_local_login_token(root: str, accs: list) -> str:
    """本地启动用的免密令牌（一次性，每次 start 新发；有账号→该账号，无账号→空态总览）。

    走 utils.panel_token（sha256 落盘）+ /api/panel-token-login；只在 127.0.0.1 的链接里。
    """
    try:
        if ROOT_DEFAULT not in sys.path:
            sys.path.insert(0, ROOT_DEFAULT)
        from utils import panel_token
    except Exception as e:
        say(f"[!] 免密登录令牌不可用：{type(e).__name__}: {e}")
        return ""
    qq = str(accs[0]) if accs else ""
    try:
        tok, _exp = panel_token.issue(qq, role="master", allowed="*", ttl=120, local=True)
        return tok
    except Exception as e:
        say(f"[!] 签发自登录令牌失败：{type(e).__name__}: {e}")
        return ""


# --------------------------------------------------------------------------- #
# 进程
# --------------------------------------------------------------------------- #
def _port_open(host: str, port: int, timeout: float = 0.4) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def _wait_port(host: str, port: int, seconds: float = 25.0) -> bool:
    deadline = time.time() + seconds
    while time.time() < deadline:
        if _port_open(host, port):
            return True
        time.sleep(0.4)
    return _port_open(host, port)


def _stop(procs: list) -> None:
    for _name, p in procs:
        if p.poll() is None:
            try:
                p.terminate()
            except Exception:
                pass
    deadline = time.time() + 6
    for _name, p in procs:
        try:
            p.wait(timeout=max(0.1, deadline - time.time()))
        except Exception:
            try:
                p.kill()
            except Exception:
                pass


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="NestBot Windows 一键启动")
    ap.add_argument("--root", default=ROOT_DEFAULT, help="数据根目录（默认：仓库根）")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8080)
    ap.add_argument("--password", nargs="?", const="", default=None,
                    help="设置面板密码（只写 --password 会提示输入；不给则首次自动生成）")
    ap.add_argument("--no-browser", action="store_true")
    ap.add_argument("--no-bot", action="store_true", help="只起面板（调试/测试用）")
    ap.add_argument("--no-panel", action="store_true", help="只起机器人")
    args = ap.parse_args(argv)

    if args.password == "":
        import getpass
        while True:
            p1 = getpass.getpass("新面板密码: ")
            p2 = getpass.getpass("再输一次: ")
            if p1 and p1 == p2:
                args.password = p1
                break
            print("两次不一致或为空，请重试。")

    _utf8_console()
    root = os.path.abspath(args.root)
    if not os.path.isdir(root):
        say(f"[!] 根目录不存在：{root}")
        return 1

    ensure_deps(root)
    os.environ["NESTBOT_INSTANCES_ROOT"] = root
    os.environ["ASTERCORE_HOME"] = root       # panel_token 文件：<root>/data/panel_tokens.json

    auth_path, new_password = ensure_panel_auth(root, password=args.password)
    accs = account_ids(root)                  # 0 账号也照常起；网页面板里添加
    env = child_env(root)
    procs = []
    browse_host = "127.0.0.1" if args.host in ("0.0.0.0", "::", "") else args.host
    panel_url = f"http://{browse_host}:{args.port}/"
    login_url = panel_url

    try:
        if not args.no_panel:
            panel_cmd = [sys.executable, os.path.join(ROOT_DEFAULT, "web", "api.py"),
                         "--host", args.host, "--port", str(args.port)]
            procs.append(("网页面板", subprocess.Popen(panel_cmd, cwd=ROOT_DEFAULT, env=env)))
        if not args.no_bot:
            bot_cmd = [sys.executable, os.path.join(ROOT_DEFAULT, "main_multi.py"),
                       "--root", root]
            procs.append(("机器人", subprocess.Popen(bot_cmd, cwd=ROOT_DEFAULT, env=env)))

        if not args.no_panel:
            ok = _wait_port(args.host, args.port, 25)
            say(f"[面板] {'已就绪' if ok else '还没起来（看上面的日志）'}：{panel_url}")
            if ok:
                tok = issue_local_login_token(root, accs)
                if tok:
                    login_url = panel_url + "panel/#t=" + tok
                if not args.no_browser:
                    try:
                        webbrowser.open(login_url)
                    except Exception:
                        pass

        say("")
        say("=" * 56)
        say(f"  账号：{', '.join(accs) if accs else '还没有账号 → 在网页面板里「账号总览」添加'}")
        if not args.no_panel:
            say(f"  面板：{panel_url}")
            if login_url != panel_url:
                say(f"  免密登录链接（一次性，仅本机）：{login_url}")
            if new_password:
                say(f"  面板密码（首次生成，只显示这一次，请保存）：{new_password}")
            say(f"  面板鉴权配置：{auth_path}")
        say("  按 Ctrl+C 停止")
        say("=" * 56)

        while True:
            time.sleep(0.7)
            for name, p in procs:
                rc = p.poll()
                if rc is not None:
                    say(f"[!] {name} 已退出（代码 {rc}）")
                    return 1
    except KeyboardInterrupt:
        say("\n正在停止…")
        return 0
    finally:
        _stop(procs)


if __name__ == "__main__":
    raise SystemExit(main())
