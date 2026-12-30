import json
import os
import threading

from utils.account import current_account_optional

# 旧单实例模式的配置路径（测试会 monkeypatch 它）；多账号模式用 current_account().config_path
CONFIG_FILE = os.path.join(os.path.dirname(__file__), "..", "config.json")

# CLI 传入的系统参数（由 main.py 在启动时设置，优先于 config.json）
CLI_BOT_NAME = None
CLI_BOT_QQ = None

# 配置缓存（2026-12-04）：原来每调一次 get_config 就 open + json.load，
# 一条消息里主程序加插件会读十几次（群状态、权限、开关都要读）。
# 用 (mtime_ns, size) 做 key：面板保存时是 tmp+replace，mtime 必变；
# 磁盘上的文件被直接改/删除时也能正确失效。
# P2-1（2026-12-30）：按 path 分槽（原来单槽全局，多账号交替读几乎次次失效）。
_CACHE = {}                 # path -> (mtime_ns, size, data)
_CACHE_LOCK = threading.RLock()


def set_cli_params(bot_name=None, bot_qq=None):
    """由 main.py 在启动时调用，将命令行参数写入模块全局变量"""
    global CLI_BOT_NAME, CLI_BOT_QQ
    if bot_name is not None:
        CLI_BOT_NAME = bot_name
    if bot_qq is not None:
        CLI_BOT_QQ = bot_qq


def _config_file():
    """当前账号的 config.json；没有账号上下文时回退旧的单实例路径。"""
    acct = current_account_optional()
    if acct is not None:
        return acct.config_path
    return CONFIG_FILE


def load_config():
    """加载配置文件，返回字典；如果文件不存在或解析失败，返回空字典（带 mtime+size 缓存）。"""
    path = _config_file()
    try:
        st = os.stat(path)
        key = (path, st.st_mtime_ns, st.st_size)
    except OSError:
        with _CACHE_LOCK:
            _CACHE.pop(path, None)
        return {}
    with _CACHE_LOCK:
        ent = _CACHE.get(path)
        if ent is not None and ent[0] == st.st_mtime_ns and ent[1] == st.st_size:
            return ent[2]
    if not os.path.exists(path):
        print("警告：配置文件 config.json 不存在，将使用默认值（空字典）。")
        with _CACHE_LOCK:
            _CACHE[path] = (st.st_mtime_ns, st.st_size, {})
        return {}
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict):
            raise ValueError("配置不是 JSON 对象")
    except Exception as e:
        print(f"读取配置文件失败: {e}")
        data = {}
    with _CACHE_LOCK:
        _CACHE[path] = (st.st_mtime_ns, st.st_size, data)
        if len(_CACHE) > 128:
            for k in list(_CACHE)[:64]:
                _CACHE.pop(k, None)
    return data

def get_config(key, default=None):
    """获取指定配置项的值，若不存在则返回 default"""
    config = load_config()
    return config.get(key, default)

# 常用配置项的便捷函数
def get_bot_name():
    """账号上下文优先（Account.name），否则 CLI 参数 --bot-name / config.json 的 BOT_NAME"""
    acct = current_account_optional()
    if acct is not None and acct.name:
        return acct.name
    return CLI_BOT_NAME if CLI_BOT_NAME else get_config("BOT_NAME", "羽笙")

def get_master_qq():
    return get_config("MASTER_QQ", [])

def get_bot_qq():
    """账号上下文优先（Account.qq），否则 CLI 参数 --bot-qq / config.json 的 BOT_QQ"""
    acct = current_account_optional()
    qq = acct.qq if acct is not None else (CLI_BOT_QQ if CLI_BOT_QQ else get_config("BOT_QQ", 0))
    try:
        return int(qq)
    except (ValueError, TypeError):
        return 0

def get_napcat_http():
    return get_config("NAPCAT_HTTP", "http://127.0.0.1:3000")

def get_access_token():
    return get_config("ACCESS_TOKEN", "")

def get_52api_key():
    return get_config("52api_key", "")

def get_52api_secret():
    return get_config("52api_secret", "")
