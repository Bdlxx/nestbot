"""实例/数据目录解析（单进程多账号：按当前账号；旧单实例：按 __file__）。"""
import os

from utils.account import current_account_optional


def home_dir():
    env = os.environ.get("ASTERCORE_HOME")
    if env:
        return env
    acct = current_account_optional()
    if acct is not None:
        return os.path.dirname(os.path.dirname(acct.root))   # <root>（accounts/<QQ> 的上两级）
    d = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    if os.path.isfile(os.path.join(d, "config.json")):
        return os.path.dirname(d)              # 旧单实例：实例目录的上一级 = repo root
    return d


def instance_dir():
    acct = current_account_optional()
    if acct is not None:
        return acct.root
    # 旧单实例：utils/ 在实例目录下，上一级就是实例根
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def data_dir():
    return os.path.join(instance_dir(), "data")


def plugin_dir():
    """新布局：根目录共享 `plugins/`；旧单实例：<实例>/plugins。"""
    acct = current_account_optional()
    if acct is not None:
        return os.path.join(home_dir(), "plugins")
    return os.path.join(instance_dir(), "plugins")


def napcat_cache_host():
    """解析 NapCat 宿主机缓存目录（P2-14：不再按作者 QQ 硬编码分支）。

    优先级：显式 `NAPCAT_CACHE_HOST` → 按当前账号 QQ 探测 `<root>/accounts/<QQ>/napcat/cache/images`
    与旧布局 `<root>/<QQ>/napcat/cache/images` → `~/napcat/cache/images`。
    Windows 直接走 `~/napcat/cache/images`，绝不把 `/root/...` 当本盘根目录。
    """
    from utils.config import get_config
    explicit = str(get_config("NAPCAT_CACHE_HOST", "") or "").strip()
    if explicit:
        return explicit
    fallback = os.path.join(os.path.expanduser("~"), "napcat", "cache", "images")
    if os.name == "nt":
        return fallback
    root = home_dir()
    qq = str(get_config("BOT_QQ", "") or "").strip()
    if qq:
        for base in (os.path.join(root, "accounts", qq), os.path.join(root, qq)):
            cand = os.path.join(base, "napcat", "cache", "images")
            if os.path.isdir(cand):
                return cand
    return fallback
