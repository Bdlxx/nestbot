#!/usr/bin/env python3
"""把官方机器人接入合并进 NapCat 实例（默认：qqbot → 740979632，沿用 740979632 的 data）。

干跑（默认只打印）：
    python3 脚本/switch_dual.py --groups 315471269

真正写入：
    python3 脚本/switch_dual.py --groups 315471269 --apply

它做四件事：
1. 把 qqbot config 里的官方凭据/参数复制到目标实例 config（不复制 qqbot 的 data 业务数据）；
2. 目标 config 加 `TRANSPORTS=["napcat","official"]` 与 `PRIMARY_GROUPS=[...]`，
   并关掉官方自动绑定（避免它去探测 NapCat）；
3. 把 qqbot 的 `qq_bindings.json`（openid↔QQ号、group_openid↔群号）合并进目标 data；
4. 备份目标 config / bindings，打印切换与回退步骤。

切换顺序（脚本不替你重启，避免官方机器人意外掉线）：
    面板「依星（官方）」→ 停止；再「依星」→ 重启。
回退：
    cp <备份的 config> <实例>/config.json；cp <备份 bindings> <实例>/data/qq_bindings.json
    面板「依星」→ 重启；「依星（官方）」→ 启动。
"""

import argparse
import json
import os
import shutil
import time
from datetime import datetime, timedelta, timezone

# 备份文件名里的时间戳按北京时间（2026-12-04）：原来用 time.strftime 跟机器时区，
# 服务器是 UTC 时备份名会比本地时间差 8 小时，排查时容易对不上。
_BJ = timezone(timedelta(hours=8))

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

OFFICIAL_KEYS = (
    "QQ_APP_ID", "QQ_APP_SECRET", "QQ_SANDBOX", "QQ_API_BASE", "QQ_TOKEN_URL",
    "QQ_INTENTS", "QQ_TEXT_LIMIT", "QQ_REPLY_MAX", "QQ_PASSIVE_REPLY",
    "QQ_REQUIRE_BINDING", "QQ_BIND_REMIND_SEC", "QQ_GROUP_ALIASES",
    "QQ_AUTOBIND_SELF_QQ",
)


def _load(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f) or default
    except Exception:
        return default


def _dump(path, data):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


def main():
    ap = argparse.ArgumentParser(description="把官方机器人合并进 NapCat 实例")
    ap.add_argument("--target", default="740979632", help="承载实例（默认 740979632 依星）")
    ap.add_argument("--source", default="qqbot", help="官方实例目录（默认 qqbot）")
    ap.add_argument("--groups", nargs="*", default=["315471269"],
                    help="官方为主源的群号（灰度；默认测试群 315471269）")
    ap.add_argument("--apply", action="store_true", help="真正写入（默认干跑）")
    args = ap.parse_args()

    tdir = os.path.join(ROOT, args.target)
    sdir = os.path.join(ROOT, args.source)
    tconf = os.path.join(tdir, "config.json")
    sconf = os.path.join(sdir, "config.json")
    if not os.path.isfile(tconf) or not os.path.isfile(sconf):
        raise SystemExit("目标/源实例目录不对（缺 config.json）")

    target = _load(tconf, {})
    source = _load(sconf, {})
    groups = [str(g) for g in (args.groups or [])]

    changes = {}
    changes["TRANSPORTS"] = ["napcat", "official"]
    if groups:
        changes["PRIMARY_GROUPS"] = groups
    for k in OFFICIAL_KEYS:
        if source.get(k) not in (None, ""):
            changes[k] = source[k]
    changes["QQ_AUTOBIND"] = False

    print(f"目标：{tdir}")
    print(f"源  ：{sdir}")
    for k, v in changes.items():
        old = target.get(k, "<无>")
        shown = "***" if "SECRET" in k else v
        print(f"  {k}: {old!r} → {shown!r}")

    bind_src = os.path.join(sdir, "data", "qq_bindings.json")
    bind_dst = os.path.join(tdir, "data", "qq_bindings.json")
    groups_src = os.path.join(sdir, "data", "qqbot_groups.json")
    groups_dst = os.path.join(tdir, "data", "qqbot_groups.json")

    ts = datetime.now(_BJ).strftime("%Y%m%d-%H%M%S")
    cfg_bak = f"{tconf}.bak-dual-{ts}"
    bind_bak = f"{bind_dst}.bak-dual-{ts}" if os.path.isfile(bind_dst) else ""

    if not args.apply:
        print("\n[dry-run] 未写入。加 --apply 执行。")
        return

    shutil.copy2(tconf, cfg_bak)
    if os.path.isfile(bind_dst):
        shutil.copy2(bind_dst, bind_bak)
    target.update(changes)
    _dump(tconf, target)

    if os.path.isfile(bind_src):
        merged = _load(bind_dst, {})
        incoming = _load(bind_src, {})
        if isinstance(merged, dict) and isinstance(incoming, dict):
            merged.update(incoming)
        else:
            merged = incoming
        os.makedirs(os.path.dirname(bind_dst), exist_ok=True)
        _dump(bind_dst, merged)
        print(f"bindings 已合并：{bind_src} → {bind_dst}")
    if os.path.isfile(groups_src):
        shutil.copy2(groups_src, groups_dst)
        print(f"官方群记录已复制：{groups_dst}")

    print(f"""
已写入。备份：
  {cfg_bak}
  {bind_bak or '（原来没有 bindings，无需备份）'}

切换（务必按顺序，避免两个进程同时连官方网关）：
  1. 面板 →「依星（官方）」→ 停止
  2. 面板 →「依星」→ 重启
  3. 看 740979632/runtime.log 出现「[双接入] 已启动」「已上线」

回退：
  cp '{cfg_bak}' '{tconf}'
  {"cp '" + bind_bak + "' '" + bind_dst + "'" if bind_bak else ""}
  面板「依星」→ 重启；「依星（官方）」→ 启动
""")


if __name__ == "__main__":
    main()
