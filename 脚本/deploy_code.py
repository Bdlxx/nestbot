#!/usr/bin/env python3
"""把仓库根的核心代码同步到各实例目录（P0/P1 之后的标准做法）。

为什么要有这个脚本：入口文件**按实例类型不同**——
NapCat 实例是 `main.py`，官方机器人实例是 `qqbot_main.py`。
2026-11-25 就出过一次事故：批量 `cp main.py <实例>/main.py` 把 qqbot 的官方入口覆盖成
NapCat 入口，官方机器人静默掉线。以后一律用这个脚本同步。

同步内容：
- `transports/` `core/` `db/` `delivery/` `platforms/` `utils/` `app/` → 所有实例
  （`app/` 自 2027-01-02 起被 main.py 的 handle_event 引用：`app.panel_login`）
- 入口：`config.json` 的 `PLATFORM == "qq_official"` → `qqbot_main.py`，否则 `main.py`
- 如果实例里还没有 `main_legacy.py`，用仓库里的旧入口模板补上
  （NapCat → `main_legacy.py`，官方 → `qqbot_main_legacy.py`；绝不拿新入口冒充回退文件）

用法：
    python3 脚本/deploy_code.py --dry-run
    python3 脚本/deploy_code.py
    python3 脚本/deploy_code.py 740979632 qqbot
"""

import argparse
import json
import os
import py_compile
import shutil
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CODE_DIRS = ("transports", "core", "db", "delivery", "platforms", "utils", "app")
IGNORE = shutil.ignore_patterns("__pycache__", "*.pyc")

# 2026-12-04：utils/ 改成整目录同步。原来只同步下面三个文件，改
# utils/group_state.py（通道管控）、utils/plugin_toggle.py（分群开关）、
# utils/log.py、utils/config.py 都不会生效 —— 会出现"代码修了但线上没变"的假象。
# 只有不属于上面任何目录的零散文件才需要写进这里。
CODE_FILES = ()


def _instances(names):
    if names:
        out = [os.path.join(ROOT, n) for n in names]
        for d in out:
            if not os.path.isfile(os.path.join(d, "config.json")):
                raise SystemExit(f"不是实例目录（缺 config.json）：{d}")
        return out
    out = []
    for name in sorted(os.listdir(ROOT)):
        d = os.path.join(ROOT, name)
        if os.path.isdir(d) and os.path.isfile(os.path.join(d, "config.json")):
            out.append(d)
    return out


def _retired(d):
    try:
        with open(os.path.join(d, "config.json"), encoding="utf-8") as f:
            return bool((json.load(f) or {}).get("RETIRED"))
    except Exception:
        return False


def _platform(d):
    try:
        with open(os.path.join(d, "config.json"), encoding="utf-8") as f:
            return str((json.load(f) or {}).get("PLATFORM") or "")
    except Exception:
        return ""


def _sync_dir(src, dst, dry):
    if not os.path.isdir(src):
        return False
    if dry:
        print(f"  [dry] rsync {os.path.relpath(src, ROOT)}/ → {dst}/")
        return True
    shutil.copytree(src, dst, dirs_exist_ok=True, ignore=IGNORE)
    return True


def deploy(d, dry):
    name = os.path.basename(d)
    if _retired(d):
        print(f"== {name}（已停用/RETIRED，跳过）")
        return
    official = _platform(d) == "qq_official"
    dual = False
    if not official:
        try:
            with open(os.path.join(d, "config.json"), encoding="utf-8") as f:
                tr = (json.load(f) or {}).get("TRANSPORTS") or []
            dual = isinstance(tr, (list, tuple)) and "official" in [str(x) for x in tr]
        except Exception:
            dual = False
    print(f"== {name}（{'官方' if official else ('合并' if dual else 'NapCat')}）")
    for sub in CODE_DIRS:
        _sync_dir(os.path.join(ROOT, sub), os.path.join(d, sub), dry)
    for rel in CODE_FILES:
        src = os.path.join(ROOT, rel)
        dst = os.path.join(d, rel)
        if not os.path.isfile(src):
            continue
        if dry:
            print(f"  [dry] cp {rel} → {rel}")
        else:
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            shutil.copy2(src, dst)

    entry = "qqbot_main.py" if official else "main.py"
    src = os.path.join(ROOT, entry)
    dst = os.path.join(d, "main.py")
    legacy = os.path.join(d, "main_legacy.py")
    legacy_src = os.path.join(ROOT, "qqbot_main_legacy.py" if official else "main_legacy.py")
    if not dry and not os.path.isfile(legacy) and os.path.isfile(legacy_src):
        # 只放"仓库里的旧入口模板"，绝不拿当前（新）入口冒充回退文件
        shutil.copy2(legacy_src, legacy)
        print("  main_legacy.py ← 仓库旧入口模板")
    if dry:
        print(f"  [dry] cp {entry} → main.py")
    else:
        shutil.copy2(src, dst)
        print(f"  入口：{entry} → main.py")

    if not dry:
        files = [os.path.join(d, "main.py")]
        for sub in CODE_DIRS:
            base = os.path.join(d, sub)
            for root, _dirs, names in os.walk(base):
                files += [os.path.join(root, n) for n in names if n.endswith(".py")]
        for f in files:
            py_compile.compile(f, doraise=True)
        print(f"  编译检查通过（{len(files)} 个 .py）")


def main():
    p = argparse.ArgumentParser(description="同步核心代码到实例（按实例类型选入口）")
    p.add_argument("instances", nargs="*", help="实例目录名（默认：仓库下所有带 config.json 的目录）")
    p.add_argument("--dry-run", action="store_true")
    args = p.parse_args()
    for d in _instances(args.instances):
        deploy(d, args.dry_run)
    if not args.dry_run:
        print("\n完成。重启才会生效：")
        print("  面板：运行管理 → 重启；或 systemctl restart mybot-bot-<QQ>.service")


if __name__ == "__main__":
    main()
