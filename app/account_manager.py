"""单进程多账号的账号级协调层（AccountManager）+ 本地控制口。

每个账号（accounts/<qq>/）有独立的 runtime：
  - 插件模块（utils.plugin_loader 按账号加载，状态隔离）
  - MessageStore
  - transport（DualHost / NapcatTransport）
可以单独 start / stop / restart 某个账号，主进程常驻。

控制口：<root>/data/account_ctl.sock（0600），JSON 行协议：
  {"cmd":"list"} / {"cmd":"status","qq":"..."}
  {"cmd":"start"|"stop"|"restart","qq":"..."}
  {"cmd":"reload","qq":"..."} / {"cmd":"reload_all"}
"""
import json
import os
import socket
import threading
import time

from app.event_pipeline import handle_event as _handle_event
from utils.account import load_accounts, use_account
from utils.config import get_config, load_config
from utils.plugin_loader import handlers_of, load_account_plugins, unload_account_plugins

ACTIVE_STATES = ("starting", "running", "stopping")


class AccountRuntime:
    def __init__(self, account):
        self.account = account
        self.state = "stopped"
        self.error = ""
        self.plugins = {}
        self.broken = {}
        self.plugin_names = []
        self.plugin_handlers = []
        self.plugin_meta_by_handler = {}
        self.store = None
        self.host = None
        self.transport_kind = ""
        self.started_at = 0.0

    def dispatch(self, event):
        """transport 回调 → 绑定账号上下文后走主处理链。"""
        with use_account(self.account):
            return _handle_event(self, event)

    def describe(self):
        return {
            "qq": self.account.qq,
            "name": self.account.name,
            "state": self.state,
            "error": self.error,
            "plugins": list(self.plugin_names),
            "broken": dict(self.broken),
            "transport": self.transport_kind,
            "started_at": self.started_at,
        }


class AccountManager:
    def __init__(self, root, plugins_dir=None):
        self.root = os.path.abspath(root)
        self.plugins_dir = os.path.abspath(plugins_dir or os.path.join(self.root, "plugins"))
        self.runtimes = {}
        self._lock = threading.RLock()
        self._stopped = self._load_desired_stopped()   # 用户主动停止的账号（跨重启保留）
        self.allowed = None      # --accounts 白名单（None=全部）；load 和 rescan 共用同一过滤

    def set_allowed_accounts(self, qqs):
        """--accounts：只允许这些 QQ（load/rescan 共用同一过滤）。None/空 = 不限。"""
        self.allowed = {str(x) for x in qqs} if qqs else None

    # ---------- 期望状态（用户主动 stop 记录；跨进程重启保留） ----------
    def _state_file(self):
        return os.path.join(self.root, "data", "account_state.json")

    def _load_desired_stopped(self):
        """上次用户主动停止的账号集合（2026-12-25：updater 重启曾把凛紫也拉起来）。"""
        try:
            with open(self._state_file(), encoding="utf-8") as f:
                d = json.load(f) or {}
            return {str(x) for x in (d.get("stopped") or [])}
        except Exception:
            return set()

    def _save_desired_stopped(self):
        try:
            p = self._state_file()
            os.makedirs(os.path.dirname(p), exist_ok=True)
            tmp = p + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump({"stopped": sorted(self._stopped)}, f, ensure_ascii=False, indent=2)
            os.replace(tmp, p)
        except Exception as e:
            print(f"[账号] 保存启停状态失败: {type(e).__name__}: {e}")

    def desired_stopped(self, qq):
        return str(qq) in self._stopped

    # ---------- 发现 ----------
    def load(self):
        """扫 accounts/*/config.json；跳过 RETIRED 与用户「停用」（DISABLED）。"""
        out = []
        for acct in load_accounts(self.root):
            try:
                with open(acct.config_path, encoding="utf-8") as f:
                    cfg = json.load(f) or {}
            except Exception:
                cfg = {}
            if cfg.get("RETIRED") or cfg.get("DISABLED"):
                continue
            if self.allowed is not None and str(acct.qq) not in self.allowed:
                continue
            if not acct.name:
                acct.name = str(cfg.get("BOT_NAME") or acct.qq)
            rt = AccountRuntime(acct)
            self.runtimes[acct.qq] = rt
            out.append(rt)
        return out

    def rescan(self):
        """重扫 accounts/：新增的建 runtime，没了 / 停用的移除（2026-12-25）。

        控制口 `rescan` 命令用：网页面板添加账号后调它，再自动 start 新增账号。
        返回 {"ok":True,"added":[...],"removed":[...]}。
        """
        wanted = {}
        for acct in load_accounts(self.root):
            try:
                with open(acct.config_path, encoding="utf-8") as f:
                    cfg = json.load(f) or {}
            except Exception:
                cfg = {}
            if cfg.get("RETIRED") or cfg.get("DISABLED"):
                continue
            if self.allowed is not None and str(acct.qq) not in self.allowed:
                continue
            if not acct.name:
                acct.name = str(cfg.get("BOT_NAME") or acct.qq)
            wanted[acct.qq] = acct
        with self._lock:
            added = [qq for qq in wanted if qq not in self.runtimes]
            removed = [qq for qq in list(self.runtimes) if qq not in wanted]
        for qq in removed:
            try:
                self.stop(qq, remember=False)
            except Exception:
                pass
            with self._lock:
                self.runtimes.pop(qq, None)
        for qq in added:
            with self._lock:
                self.runtimes[qq] = AccountRuntime(wanted[qq])
        # 账号目录真被删了（不是 DISABLED）→ 清掉它的 desired-stopped，重加同 QQ 时才会自动启动
        try:
            _all_qq = {a.qq for a in load_accounts(self.root)}
        except Exception:
            _all_qq = set(wanted)
        _stale = [q for q in list(self._stopped) if q not in _all_qq]
        if _stale:
            with self._lock:
                for q in _stale:
                    self._stopped.discard(q)
            self._save_desired_stopped()
        return {"ok": True, "added": added, "removed": removed}

    def get(self, qq):
        return self.runtimes.get(str(qq))

    def list(self):
        return [rt.describe() for rt in self.runtimes.values()]

    def status(self):
        return {"ok": True, "accounts": self.list(), "pid": os.getpid()}

    # ---------- 生命周期 ----------
    def start(self, qq):
        qq = str(qq)
        with self._lock:
            rt = self.runtimes.get(qq)
            if rt is None:
                return {"ok": False, "error": f"未知账号 {qq}"}
            if rt.state in ("running", "starting"):
                return {"ok": True, "already": True, "account": rt.describe()}
            if rt.state == "stopping":
                return {"ok": False, "error": "该账号正在停止，稍后再试"}
            rt.state = "starting"
            rt.error = ""
        # 用户主动 start：把「上次主动停止」的标记清掉（期望状态 = running）
        if qq in self._stopped:
            self._stopped.discard(qq)
            self._save_desired_stopped()
        try:
            with use_account(rt.account):
                rt.plugin_handlers = []
                rt.plugin_meta_by_handler = {}
                rt.plugin_names = []
                rt.broken = {}
                mods, broken = load_account_plugins(rt.account, self.plugins_dir)
                rt.plugins = mods
                rt.broken = broken
                hlist = handlers_of(mods)
                rt.plugin_handlers = [h["handle"] for h in hlist]
                rt.plugin_meta_by_handler = {h["handle"]: h["meta"]["name_cn"] for h in hlist}
                rt.plugin_names = [h["name"] for h in hlist]
                for nm, err in broken.items():
                    print(f"[账号 {qq}] 插件 {nm} 加载失败: {err}")

                # 本地消息库
                rt.store = None
                try:
                    from core.store import MessageStore
                    store = MessageStore.from_instance(rt.account.root)
                    if store is not None and not store.start():
                        store = None
                    rt.store = store
                except Exception as e:
                    print(f"[账号 {qq}] 消息库初始化失败，已旁路：{type(e).__name__}: {e}")

                # 选择 transport
                transports_cfg = get_config("TRANSPORTS", ["napcat"])
                if isinstance(transports_cfg, str):
                    transports_cfg = [transports_cfg]
                _trs = [str(t) for t in (transports_cfg or [])]
                dual = ("official" in _trs and "napcat" in _trs
                        and bool(get_config("QQ_APP_ID")) and bool(get_config("QQ_APP_SECRET")))
                # 纯官方版（2026-12-25）：PLATFORM=qq_official 或 TRANSPORTS 只有 official
                _official_only = (not dual) and (
                    str(get_config("PLATFORM", "") or "").strip() == "qq_official"
                    or ("official" in _trs and "napcat" not in _trs))
                rt.transport_kind = "dual" if dual else ("official" if _official_only else "napcat")
                if dual:
                    try:
                        from transports.dual import DualHost
                        host = DualHost(rt.account.root, rt.dispatch,
                                        store=rt.store, get_config=get_config)
                        if host.start():
                            rt.host = host
                        else:
                            print(f"[账号 {qq}] 双接入启动失败，回落 NapCat-only")
                            rt.transport_kind = "napcat"
                            rt.host = None
                    except (Exception, SystemExit) as e:
                        print(f"[账号 {qq}] 双接入装配失败，回落 NapCat-only：{type(e).__name__}: {e}")
                        rt.transport_kind = "napcat"
                        rt.host = None
                if rt.host is None and _official_only:
                    # 纯官方版单通道（没有 NapCat；OfficialTransport 直接接 rt.dispatch）
                    try:
                        from transports.official import OfficialTransport
                        # install_global=True：纯官方没有 DualHost 的 DeliveryRouter，
                        # 要靠官方 runtime 给本账号装 ws 发送后端（utils.ws / utils.api 都是
                        # 按 use_account 上下文隔离的，所以只会装到这个账号）。
                        host = OfficialTransport(rt.account.root, rt.dispatch, store=rt.store,
                                                 load_plugins=False, install_global=True)
                        host.start()
                        rt.host = host
                    except (Exception, SystemExit) as e:
                        print(f"[账号 {qq}] 官方单通道启动失败：{type(e).__name__}: {e}")
                        raise RuntimeError(f"官方通道启动失败：{type(e).__name__}: {e}")
                if rt.host is None:
                    from transports.napcat import NapcatTransport
                    ws_url = str(get_config("WS_URL", "ws://127.0.0.1:3001/"))
                    host = NapcatTransport(ws_url, rt.dispatch, store=rt.store)
                    host.start()
                    rt.host = host
                rt.state = "running"
                rt.started_at = time.time()
                print(f"[账号 {qq}] {rt.account.name} 启动，插件 {rt.plugin_names}")
            return {"ok": True, "account": rt.describe()}
        except Exception as e:
            import traceback
            traceback.print_exc()
            # 启动失败回滚：关掉已开的 store / 停掉半启动的 host / 清发送路由
            try:
                with use_account(rt.account):
                    try:
                        if rt.host is not None:
                            rt.host.stop()
                    except Exception:
                        pass
                    rt.host = None
                    try:
                        if rt.store is not None:
                            rt.store.close()
                    except Exception:
                        pass
                    rt.store = None
                    try:
                        unload_account_plugins(rt.account)
                    except Exception:
                        pass
                    try:
                        import utils.api as _api
                        _api.reset_account_state()
                    except Exception:
                        pass
                    try:
                        import utils.ws as _ws
                        _ws.set_ws(None)
                    except Exception:
                        pass
            except Exception:
                pass
            rt.plugins = {}
            rt.plugin_handlers = []
            rt.plugin_meta_by_handler = {}
            rt.plugin_names = []
            rt.state = "error"
            rt.error = f"{type(e).__name__}: {e}"
            return {"ok": False, "error": rt.error, "account": rt.describe()}

    def stop(self, qq, remember=True):
        qq = str(qq)
        with self._lock:
            rt = self.runtimes.get(qq)
            if rt is None:
                return {"ok": False, "error": f"未知账号 {qq}"}
            if rt.state == "stopped":
                if remember and qq not in self._stopped:
                    self._stopped.add(qq)
                    self._save_desired_stopped()
                return {"ok": True, "already": True, "account": rt.describe()}
            rt.state = "stopping"
        host, rt.host = rt.host, None
        with use_account(rt.account):
            try:
                if host is not None:
                    host.stop()
            except Exception as e:
                print(f"[账号 {qq}] 停 transport 出错：{type(e).__name__}: {e}")
            try:
                if rt.store is not None:
                    rt.store.close()
            except Exception as e:
                print(f"[账号 {qq}] 关 store 出错：{type(e).__name__}: {e}")
            rt.store = None
            try:
                unload_account_plugins(rt.account)
            except Exception:
                pass
            # 清掉这个账号的发送路由 / 回调 / 撤回记录 / 官方 ws（按上下文，不会误清别的账号）
            try:
                import utils.api as _api
                _api.reset_account_state()
            except Exception:
                pass
            try:
                import utils.ws as _ws
                _ws.set_ws(None)
            except Exception:
                pass
        rt.plugins = {}
        rt.plugin_handlers = []
        rt.plugin_meta_by_handler = {}
        rt.plugin_names = []
        rt.state = "stopped"
        if remember:
            # 记下：这是用户主动停止的，进程重启/更新后不要自动拉起
            self._stopped.add(qq)
            self._save_desired_stopped()
        print(f"[账号 {qq}] 已停止")
        return {"ok": True, "account": rt.describe()}

    def restart(self, qq):
        qq = str(qq)
        st = self.stop(qq)
        if not st.get("ok"):
            return st
        return self.start(qq)

    def start_all(self):
        out = []
        for qq in list(self.runtimes):
            if qq in self._stopped:
                # 用户主动停止过的账号：进程重启/更新后也不自动拉起
                print(f"[账号 {qq}] 上次是用户停止的，跳过自动启动")
                out.append({"ok": True, "skipped": True, "reason": "stopped-by-user",
                            "account": self.runtimes[qq].describe()})
                continue
            out.append(self.start(qq))
        return out

    def stop_all(self):
        """进程退出时停所有账号 —— 这不算「用户主动停止」，不写期望状态。"""
        for qq in list(self.runtimes):
            try:
                self.stop(qq, remember=False)
            except Exception:
                pass

    def reload(self, qq):
        """调该账号所有插件的 reload_config（配置热更）。"""
        qq = str(qq)
        rt = self.runtimes.get(qq)
        if rt is None:
            return {"ok": False, "error": f"未知账号 {qq}"}
        if rt.state != "running":
            return {"ok": False, "error": f"账号未运行: {rt.state}"}
        n = 0
        with use_account(rt.account):
            for m in rt.plugins.values():
                fn = getattr(m, "reload_config", None)
                if callable(fn):
                    try:
                        fn()
                        n += 1
                    except Exception as e:
                        print(f"[账号 {qq}] reload_config 失败 {type(e).__name__}: {e}")
        return {"ok": True, "reloaded": n}

    def reload_all(self):
        return [dict(self.reload(qq), qq=qq) for qq in list(self.runtimes)]


class AccountControlServer:
    """<root>/data/account_ctl.sock 的线程式 Unix socket 服务。"""

    def __init__(self, manager, sock_path):
        self.manager = manager
        self.sock_path = sock_path
        self._sock = None
        self._stop = threading.Event()
        self._thread = None

    def start(self):
        os.makedirs(os.path.dirname(self.sock_path), exist_ok=True)
        try:
            os.unlink(self.sock_path)
        except FileNotFoundError:
            pass
        if hasattr(socket, "AF_UNIX"):
            s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            s.bind(self.sock_path)
            try:
                os.chmod(self.sock_path, 0o600)
            except Exception:
                pass
            self._family = "unix"
        else:
            # Windows 本地开发没有 AF_UNIX：回 127.0.0.1 临时端口，端口号写在 <sock>.port
            s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            s.bind(("127.0.0.1", 0))
            self._family = "tcp"
            self._port = s.getsockname()[1]
            with open(self.sock_path + ".port", "w", encoding="utf-8") as f:
                f.write(str(self._port))
        s.listen(8)
        s.settimeout(0.5)
        self._sock = s
        self._thread = threading.Thread(target=self._loop, daemon=True,
                                        name="account-ctl")
        self._thread.start()
        print(f"[控制口] {self.sock_path}")
        return True

    def _loop(self):
        while not self._stop.is_set():
            try:
                conn, _ = self._sock.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            try:
                conn.settimeout(5)
                buf = b""
                while b"\n" not in buf and len(buf) < 65536:
                    chunk = conn.recv(4096)
                    if not chunk:
                        break
                    buf += chunk
                req = json.loads(buf.decode("utf-8") or "{}")
                resp = self.handle(req)
                conn.sendall((json.dumps(resp, ensure_ascii=False) + "\n").encode("utf-8"))
            except Exception as e:
                try:
                    conn.sendall((json.dumps({"ok": False, "error": f"{type(e).__name__}: {e}"},
                                             ensure_ascii=False) + "\n").encode("utf-8"))
                except Exception:
                    pass
            finally:
                try:
                    conn.close()
                except Exception:
                    pass

    def handle(self, req):
        cmd = str((req or {}).get("cmd") or "")
        qq = str((req or {}).get("qq") or "")
        if cmd == "list":
            return {"ok": True, "accounts": self.manager.list(), "pid": os.getpid()}
        if cmd == "status":
            return self.manager.status() if not qq else {"ok": True, "account": (self.manager.get(qq).describe() if self.manager.get(qq) else None)}
        if cmd == "start":
            return self.manager.start(qq)
        if cmd == "stop":
            return self.manager.stop(qq)
        if cmd == "restart":
            return self.manager.restart(qq)
        if cmd == "reload":
            return self.manager.reload(qq)
        if cmd == "reload_all":
            return {"ok": True, "results": self.manager.reload_all()}
        if cmd == "rescan":
            # 重扫 accounts/（网页添加/启用/停用账号后调用）→ 自动 start 新增的（除非期望 stopped）
            r = self.manager.rescan()
            started = []
            for qq in (r.get("added") or []):
                if not self.manager.desired_stopped(qq):
                    rr = self.manager.start(qq)
                    started.append({"qq": qq, "ok": bool(rr.get("ok"))})
            r["started"] = started
            return r
        return {"ok": False, "error": f"未知命令: {cmd}"}

    def stop(self):
        self._stop.set()
        try:
            if self._sock is not None:
                self._sock.close()
        except Exception:
            pass
        for p in (self.sock_path, self.sock_path + ".port"):
            try:
                os.unlink(p)
            except OSError:
                pass
