"""按账号加载插件（单进程多账号）：同一份插件代码，每个账号一套独立的模块命名空间。

为什么这样：插件里有大量模块级可变状态（session/缓存/registry/对话历史…），
如果 3 个账号共用一个模块对象就会串。这里每个账号用 `<pkg>.<name>` 这样的
独立模块名 exec 同一份插件文件 → 状态天然按账号隔离，不必把 200+ 个全局变量
逐个改成对象属性。

- 插件代码文件只有一份（共享 `plugins/` 目录）
- 每个账号的模块对象各自持有 `__file__` 等
- 账号 config 的 `PLUGINS`（字符串列表）决定该账号加载哪些插件；缺省 = 全部
- 加载在 `use_account(account)` 上下文里进行 → 插件 import 期读配置就是该账号的
"""
import importlib.util
import os
import sys
import types

from utils.account import use_account


def pkg_name(account):
    return f"nestbot_acct_{account.qq}_plugins"


def plugin_names_for(account, plugins_dir):
    """该账号可用插件名：config 的 PLUGINS 白名单；缺省 = plugins_dir 下全部 .py。"""
    try:
        with use_account(account):
            from utils.config import get_config
            names = get_config("PLUGINS", None)
    except Exception:
        names = None
    if isinstance(names, (list, tuple, set)):
        return [str(x) for x in names if str(x).strip()]
    try:
        return sorted(f[:-3] for f in os.listdir(plugins_dir)
                      if f.endswith(".py") and f != "__init__.py")
    except OSError:
        return []


def unload_account_plugins(account):
    pkg = pkg_name(account)
    names = [k for k in sys.modules if k == pkg or k.startswith(pkg + ".")]
    # 可选 _on_unload() 钩子：在移除 sys.modules 之前调用（同一账号上下文）。
    # 插件用它停后台 writer、最终刷盘、注销 atexit；未声明钩子的旧插件照旧卸载。
    with use_account(account):
        for name in list(names):
            if name == pkg:
                continue
            mod = sys.modules.get(name)
            hook = getattr(mod, "_on_unload", None)
            if callable(hook):
                try:
                    hook()
                except Exception as e:
                    print(f"[插件卸载] {name} 的 _on_unload 失败: {type(e).__name__}: {e}")
    for k in names:
        sys.modules.pop(k, None)


def load_account_plugins(account, plugins_dir, names=None):
    """为该账号加载插件模块 → ({name: module}, {name: error})。

    names=None → 看账号 config 的 PLUGINS，缺省全部。
    已加载过的同名账号包先卸载 → 用于账号 restart。
    """
    plugins_dir = os.path.abspath(plugins_dir)
    if plugins_dir not in sys.path:
        sys.path.insert(0, plugins_dir)          # video_parser_core 等跟随 plugins 的 import

    unload_account_plugins(account)
    pkg = types.ModuleType(pkg_name(account))
    pkg.__path__ = [plugins_dir]
    pkg.__package__ = pkg_name(account)
    sys.modules[pkg_name(account)] = pkg

    chosen = plugin_names_for(account, plugins_dir) if names is None else list(names)
    chosen_set = {str(x) for x in chosen}

    mods, broken = {}, {}
    for fname in sorted(os.listdir(plugins_dir)):
        if not fname.endswith(".py") or fname == "__init__.py":
            continue
        name = fname[:-3]
        if name not in chosen_set:
            continue
        modname = f"{pkg_name(account)}.{name}"
        path = os.path.join(plugins_dir, fname)
        try:
            spec = importlib.util.spec_from_file_location(modname, path)
            if spec is None or spec.loader is None:
                raise ImportError("no loader")
            mod = importlib.util.module_from_spec(spec)
            sys.modules[modname] = mod
            with use_account(account):          # 插件 import 期读配置 = 这个账号的
                spec.loader.exec_module(mod)
            mods[name] = mod
        except Exception as e:                  # 单插件坏不拖垮其它插件
            broken[name] = f"{type(e).__name__}: {e}"
            sys.modules.pop(modname, None)
    return mods, broken


def handlers_of(mods):
    """[{name, module, handle, meta}] —— 按名字排序（与旧 main 的 pkgutil 一致）。"""
    out = []
    for name in sorted(mods):
        m = mods[name]
        h = getattr(m, "handle", None)
        if not callable(h):
            continue
        meta = {
            "name_cn": getattr(m, "__plugin_name_cn__", None) or name,
            "name_en": getattr(m, "__plugin_name_en__", None) or name,
            "version": getattr(m, "__plugin_version__", None) or "1.0.0",
            "desc": getattr(m, "__plugin_desc__", None) or "",
            "author": getattr(m, "__plugin_author__", None) or "",
        }
        out.append({"name": name, "module": m, "handle": h, "meta": meta})
    return out
