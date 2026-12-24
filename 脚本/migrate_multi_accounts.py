#!/usr/bin/env python3
"""把旧布局「一个账号一个实例目录」迁到单进程多账号布局。

旧：<root>/<QQ>/{config.json, data/, plugins/, venv/, napcat/, core/, utils/, main.py, ...}
新：<root>/accounts/<QQ>/{config.json, data/, venv/}  + <root>/plugins/（共享，union）
    config.json 的 PLUGINS = 该账号原来 plugins/ 下的插件名（白名单）
    config.json 的 NAPCAT_CACHE_HOST 不动：napcat/ 不搬（docker 按绝对路径挂载）

默认 dry-run（只打印计划）；--apply 才真正迁移；--cleanup 额外删掉 accounts/<QQ>/ 里
剩下的旧共享代码副本（core/utils/... 与 plugins/）。
不改 systemd（另按 ops/systemd/mybot-all.service + OPS 步骤切）。

用法：
    python3 脚本/migrate_multi_accounts.py            # 看计划
    python3 脚本/migrate_multi_accounts.py --apply     # 执行
    python3 脚本/migrate_multi_accounts.py --apply --cleanup
"""
import argparse
import json
import os
import shutil
import time

# 旧实例里的「共享代码副本」——不跟着账号走（共享根有一份）
OLD_CODE_DIRS = {"app", "core", "db", "delivery", "nestbot", "nonebot_plugins", "ops",
                 "platforms", "searxng", "templates", "transports", "utils", "web"}
OLD_CODE_FILES = {"main.py", "main_legacy.py", "qqbot_main.py", "qqbot_main_legacy.py",
                  "main_multi.py", "requirements.txt"}
MOVE_ENTRIES = ("config.json", "data", "venv")


def _load_cfg(path):
    try:
        with open(path, encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def _junk_name(name):
    low = name.lower()
    return ("__pycache__" in name or name.endswith((".pyc", ".pyo", ".md", ".orig"))
            or ".bak" in low or name.startswith("."))


def _plugin_files(pdir):
    """<old>/plugins 下的相对文件列表（去掉备份/缓存/文档）。"""
    out = []
    if not os.path.isdir(pdir):
        return out
    for cur, dirs, files in os.walk(pdir):
        dirs[:] = [d for d in dirs if d != "__pycache__"]
        for f in files:
            if _junk_name(f):
                continue
            rel = os.path.relpath(os.path.join(cur, f), pdir).replace("\\", "/")
            out.append(rel)
    return sorted(out)


def _plugin_names(pdir):
    """账号 config 的 PLUGINS：原 plugins/ 下 .py 的模块名（不含备份）。"""
    out = set()
    if os.path.isdir(pdir):
        for f in os.listdir(pdir):
            if f.endswith(".py") and not _junk_name(f) and f != "__init__.py":
                out.add(f[:-3])
    return sorted(out)


def _same_file(a, b):
    try:
        if os.path.getsize(a) != os.path.getsize(b):
            return False
        with open(a, "rb") as fa, open(b, "rb") as fb:
            return fa.read() == fb.read()
    except OSError:
        return False


def find_old_instances(root):
    out = []
    try:
        names = sorted(os.listdir(root))
    except OSError:
        return out
    for name in names:
        if name == "accounts":
            continue
        d = os.path.join(root, name)
        cfgp = os.path.join(d, "config.json")
        if os.path.isdir(d) and os.path.isfile(cfgp):
            cfg = _load_cfg(cfgp)
            if cfg.get("RETIRED"):
                continue
            out.append(d)
    return out


def build_plan(root):
    root = os.path.abspath(root)
    plan = {"root": root, "accounts": [], "plugins_copy": [], "plugins_conflict": [],
            "errors": [], "warn": []}
    insts = find_old_instances(root)
    if not insts:
        plan["errors"].append("没有发现旧布局实例（<root>/<QQ>/config.json）")
    shared = os.path.join(root, "plugins")
    seen = set()
    for d in insts:
        qq = os.path.basename(d)
        cfg = _load_cfg(os.path.join(d, "config.json"))
        new = os.path.join(root, "accounts", qq)
        if os.path.exists(new):
            plan["errors"].append(f"目标已存在: accounts/{qq}")
            continue
        if qq in seen:
            plan["errors"].append(f"重复账号目录: {qq}")
            continue
        seen.add(qq)
        pdir = os.path.join(d, "plugins")
        names = _plugin_names(pdir)
        if not names:
            plan["warn"].append(f"{qq}: plugins/ 下没有 .py（PLUGINS 将为空）")
        for rel in _plugin_files(pdir):
            src = os.path.join(pdir, rel)
            dst = os.path.join(shared, rel)
            if os.path.isfile(dst):
                if not _same_file(src, dst):
                    plan["plugins_conflict"].append(rel)
                continue
            plan["plugins_copy"].append((src, dst, rel))
        plan["accounts"].append({"qq": qq, "old": d, "new": new, "name": str(cfg.get("BOT_NAME") or qq),
                                 "plugins": names, "has_venv": os.path.isdir(os.path.join(d, "venv"))})
    return plan


def apply_plan(plan, cleanup=False):
    if plan.get("errors"):
        raise RuntimeError("迁移计划有错误，未执行: " + "; ".join(plan["errors"]))
    root = plan["root"]
    os.makedirs(os.path.join(root, "accounts"), exist_ok=True)
    os.makedirs(os.path.join(root, "plugins"), exist_ok=True)

    copied = 0
    for src, dst, rel in plan["plugins_copy"]:
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        shutil.copyfile(src, dst)
        copied += 1

    done = []
    for a in plan["accounts"]:
        old, new, qq = a["old"], a["new"], a["qq"]
        os.makedirs(new, exist_ok=False)
        for ent in MOVE_ENTRIES:
            sp, dp = os.path.join(old, ent), os.path.join(new, ent)
            if os.path.exists(sp):
                os.replace(sp, dp)
        cfgp = os.path.join(new, "config.json")
        cfg = _load_cfg(cfgp)
        cfg["PLUGINS"] = a["plugins"]
        tmp = cfgp + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False, indent=2)
        os.replace(tmp, cfgp)
        # 旧 main.py 必须删掉：面板会把「有 main.py 的目录」再认成实例
        old_main = os.path.join(old, "main.py")
        if os.path.isfile(old_main):
            try:
                os.remove(old_main)
            except OSError:
                pass
        if cleanup:
            for dn in OLD_CODE_DIRS:
                p = os.path.join(old, dn)
                if os.path.isdir(p):
                    shutil.rmtree(p, ignore_errors=True)
            for fn in OLD_CODE_FILES:
                p = os.path.join(old, fn)
                if os.path.isfile(p):
                    try:
                        os.remove(p)
                    except OSError:
                        pass
            pd = os.path.join(old, "plugins")
            if os.path.isdir(pd):
                shutil.rmtree(pd, ignore_errors=True)
            for pc in ("__pycache__",):
                p = os.path.join(old, pc)
                if os.path.isdir(p):
                    shutil.rmtree(p, ignore_errors=True)
        done.append(qq)
    manifest = {"at": int(time.time()), "accounts": done,
                "note": "napcat/ 留在旧目录（docker 挂载）；venv/data/config 已搬到 accounts/<qq>/"}
    try:
        with open(os.path.join(root, "multi_migration_manifest.json"), "w", encoding="utf-8") as f:
            json.dump(manifest, f, ensure_ascii=False, indent=2)
    except OSError:
        pass
    return {"copied_plugins": copied, "accounts": done}


def _print_plan(plan):
    print(f"root: {plan['root']}")
    for a in plan["accounts"]:
        print(f"  {a['qq']} {a['name']}: {a['old']} → {a['new']}")
        print(f"    PLUGINS={a['plugins']}")
        print(f"    venv: {'有' if a['has_venv'] else '无'}")
    print(f"插件合入 shared/plugins：{len(plan['plugins_copy'])} 个文件"
          f"（冲突保留现有 {len(plan['plugins_conflict'])} 个）")
    for rel in plan["plugins_conflict"][:20]:
        print("  冲突: " + rel)
    for w in plan["warn"]:
        print("  warn: " + w)
    for e in plan["errors"]:
        print("  ERROR: " + e)


def main(argv=None):
    ap = argparse.ArgumentParser(description="旧逐实例布局 → 单进程多账号 accounts/<QQ>/ 迁移")
    ap.add_argument("--root", default=os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    ap.add_argument("--apply", action="store_true", help="真正执行（默认只 dry-run 打印计划）")
    ap.add_argument("--cleanup", action="store_true", help="迁移后删掉旧实例里的共享代码副本/plugins")
    args = ap.parse_args(argv)
    root = os.path.abspath(args.root)
    plan = build_plan(root)
    _print_plan(plan)
    if plan["errors"]:
        print("计划有错误，未执行。")
        return 1
    if not args.apply:
        print("（dry-run：未改动任何文件；加 --apply 执行）")
        return 0
    try:
        r = apply_plan(plan, cleanup=args.cleanup)
    except Exception as e:
        print(f"迁移失败: {type(e).__name__}: {e}")
        return 1
    print(f"迁移完成：{r}")
    print("下一步：python3 脚本/updater.py（同步共享 plugins 到最新代码）→ 切 mybot-all.service")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
