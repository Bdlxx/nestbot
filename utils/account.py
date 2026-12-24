"""账号上下文（单进程多账号）。

一个进程跑多个账号时，`utils/*` 是共享的一份代码——凡是「当前是哪个账号」的
东西（config、data 目录、api 状态、日志）都从这里取。

- 收线程/transport 回调在进入业务前 `with use_account(acct):`
- 插件后台线程：`install_thread_context()` 给 threading.Thread 包一层，
  新建线程自动继承创建时的 context（`copy_context()`）。
- 没有账号上下文时 `current_account()` 直接抛错，**绝不静默落到别的账号**。
"""
from __future__ import annotations

import contextlib
import contextvars
import os
import threading

CURRENT_ACCOUNT = contextvars.ContextVar("nestbot_account", default=None)


class AccountContextError(RuntimeError):
    pass


class Account:
    """一个账号 = `accounts/<QQ>/` 目录（config.json + data/ + runtime.log）。"""

    def __init__(self, qq, root, name=""):
        self.qq = str(qq)
        self.root = os.path.abspath(root)
        self.name = str(name or "")

    @property
    def config_path(self):
        return os.path.join(self.root, "config.json")

    @property
    def data_dir(self):
        return os.path.join(self.root, "data")

    def __repr__(self):
        return f"<Account {self.qq} {self.name!r} {self.root}>"


_ACCOUNTS = {}
_LOCK = threading.Lock()


def register(acct):
    with _LOCK:
        _ACCOUNTS[acct.qq] = acct
    return acct


def account_for_qq(qq):
    with _LOCK:
        return _ACCOUNTS.get(str(qq))


def all_accounts():
    with _LOCK:
        return list(_ACCOUNTS.values())


def load_accounts(root):
    """扫 `<root>/accounts/*/config.json` 建 Account（跳过字段不全的）。"""
    out = []
    base = os.path.join(root, "accounts")
    try:
        names = sorted(os.listdir(base))
    except OSError:
        return out
    for name in names:
        d = os.path.join(base, name)
        cfg = os.path.join(d, "config.json")
        if not (os.path.isdir(d) and os.path.isfile(cfg)):
            continue
        nm = ""
        try:
            import json
            with open(cfg, encoding="utf-8") as f:
                data = json.load(f) or {}
            nm = str(data.get("BOT_NAME") or "")
        except Exception:
            pass
        out.append(register(Account(name, d, nm)))
    return out


def current_account():
    acct = CURRENT_ACCOUNT.get()
    if acct is None:
        raise AccountContextError("no current_account (单进程多账号需要先 use_account)")
    return acct


def current_account_optional():
    return CURRENT_ACCOUNT.get()


@contextlib.contextmanager
def use_account(acct):
    tok = CURRENT_ACCOUNT.set(acct)
    try:
        yield acct
    finally:
        CURRENT_ACCOUNT.reset(tok)


def spawn(target, *args, **kwargs):
    """替代裸 threading.Thread：新线程跑在创建时的账号上下文里。"""
    ctx = contextvars.copy_context()

    def _run():
        ctx.run(target, *args, **kwargs)

    t = threading.Thread(target=_run, daemon=True, name=getattr(target, "__name__", "account-worker"))
    t.start()
    return t


def install_thread_context():
    """让所有 `threading.Thread(...)`（插件的 23 处、utils/transports 的）自动继承上下文。

    做法：包一下 Thread.__init__ 记下创建时的 context，run 时在该 context 里跑。
    幂等；只在 main_multi / 新 main 启动时调一次。
    """
    if getattr(threading.Thread, "_nestbot_ctx_wrapped", False):
        return
    orig_init = threading.Thread.__init__
    orig_run = threading.Thread.run

    def __init__(self, *a, **k):
        self._nestbot_ctx = contextvars.copy_context()
        orig_init(self, *a, **k)

    def run(self):
        ctx = getattr(self, "_nestbot_ctx", None)
        if ctx is None:
            return orig_run(self)
        return ctx.run(orig_run, self)

    threading.Thread.__init__ = __init__
    threading.Thread.run = run
    threading.Thread._nestbot_ctx_wrapped = True
