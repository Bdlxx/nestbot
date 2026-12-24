# utils/ws.py — 发送用 WebSocket（按账号；无账号上下文时用旧全局 ws 兼容单实例/测试）
import threading

from utils.account import current_account_optional

ws = None                      # 旧单实例/测试用全局

_lock = threading.Lock()
_ws_by_account = {}


def get_ws():
    acct = current_account_optional()
    if acct is None:
        return ws
    with _lock:
        return _ws_by_account.get(acct.qq)


def set_ws(obj):
    global ws
    acct = current_account_optional()
    if acct is None:
        ws = obj
        return
    with _lock:
        if obj is None:
            _ws_by_account.pop(acct.qq, None)
        else:
            _ws_by_account[acct.qq] = obj
