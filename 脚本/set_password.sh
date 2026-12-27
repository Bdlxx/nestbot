#!/bin/bash
# 设置 Web 面板登录密码（PBKDF2 存储）
#
# 2026-12-04 起不再写 MD5/明文：口令用 PBKDF2-HMAC-SHA256 + 独立盐存进
# /etc/mybot-panel/config.json，由 web/passwords.py 统一实现（面板登录时也用它校验）。
# 顺带：脚本会补一个缺失的 secret_key（面板启动要求 ≥32 字符，缺了会拒绝启动）。
#
# 用法: bash set_password.sh <bot名称> <密码>
# 示例: bash set_password.sh 依星 'my pass word'
#
# 注意：密码走环境变量传给 python，不拼进命令行/字符串（旧版是拼进 python 源码里，
# 密码带引号就会出错，理论上还能注入）。
set -euo pipefail

if [ $# -lt 2 ]; then
    echo "用法: bash set_password.sh <bot名称> <密码>"
    echo "示例: bash set_password.sh 依星 123456"
    echo "      bash set_password.sh 羽笙 abcdef"
    exit 1
fi

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(dirname "$SCRIPT_DIR")"
CONFIG="/etc/mybot-panel/config.json"

if [ ! -f "$CONFIG" ]; then
    echo "✗ 找不到面板配置：$CONFIG（先跑一次 install.sh 的 Web 面板安装）"
    exit 1
fi

NAME="$1" PASSWORD="$2" CONFIG_PATH="$CONFIG" ROOT="$ROOT" python3 - <<'PY'
import json, os, secrets, sys

root = os.environ["ROOT"]
cfg_path = os.environ["CONFIG_PATH"]
sys.path.insert(0, os.path.join(root, "web"))
from passwords import hash_password, is_current   # noqa: E402

name = os.environ["NAME"]
pwd = os.environ["PASSWORD"]

with open(cfg_path, encoding="utf-8") as f:
    cfg = json.load(f) or {}

old = dict(cfg.get("passwords") or {})
# 只清掉"同一个 bot 的旧格式条目"（别的 bot 的旧条目留到它自己登录时自动升级）
kept = {k: v for k, v in old.items() if is_current(k) or v != name}
kept[hash_password(pwd)] = name
cfg["passwords"] = kept

if not cfg.get("secret_key"):
    cfg["secret_key"] = secrets.token_urlsafe(48)
    print("ℹ 顺手生成了 secret_key（面板启动必需）")

tmp = cfg_path + ".tmp"
with open(tmp, "w", encoding="utf-8") as f:
    json.dump(cfg, f, indent=2, ensure_ascii=False)
os.chmod(tmp, 0o600)
os.replace(tmp, cfg_path)

print("✅ 密码已设置（PBKDF2-HMAC-SHA256）")
print(f"  Bot: {name}")
if os.path.isdir(os.path.join(root, "accounts")):
    print("  重启服务生效：systemctl restart mybot-all")
else:
    print("  重启面板生效：systemctl restart mybot-api")
PY
