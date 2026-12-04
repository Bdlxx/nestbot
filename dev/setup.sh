#!/usr/bin/env bash
# ============================================================
# 本地开发环境初始化（WSL2 Ubuntu / 原生 Linux）
#
# 用法:
#   bash dev/setup.sh <测试QQ> [机器人昵称] [主人QQ]
#   例: bash dev/setup.sh 123456789 测试机 2840771765
#
# 可选环境变量:
#   PANEL_PASSWORD=botnest   面板登录密码
#   NAPCAT_IMAGE=...         NapCat 镜像（默认走 1ms 镜像源）
#
# 可选参数:
#   --skip-docker        不创建/启动 NapCat 容器
#   --skip-pip           不安装 Python 依赖
#   --skip-panel-auth    不写 /etc/mybot-panel/config.json
# ============================================================
set -euo pipefail

SELF_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd "$SELF_DIR/.." && pwd)"

die()  { echo -e "\033[31m✗ $*\033[0m" >&2; exit 1; }
ok()   { echo -e "\033[32m✓ $*\033[0m"; }
info() { echo -e "\033[36mℹ $*\033[0m"; }
warn() { echo -e "\033[33m⚠ $*\033[0m"; }

SKIP_DOCKER=0; SKIP_PIP=0; SKIP_AUTH=0
POS=()
for a in "$@"; do
    case "$a" in
        --skip-docker)     SKIP_DOCKER=1 ;;
        --skip-pip)        SKIP_PIP=1 ;;
        --skip-panel-auth) SKIP_AUTH=1 ;;
        -h|--help) sed -n '2,22p' "$0"; exit 0 ;;
        *) POS+=("$a") ;;
    esac
done

QQ="${POS[0]:-}"; NAME="${POS[1]:-}"; MASTER="${POS[2]:-}"
if [ -z "$QQ" ]; then
    read -r -p "测试 QQ 号（本地要扫码登录的账号，不能用生产 QQ）: " QQ
fi
[ -n "$QQ" ] || die "没有 QQ 号"
[[ "$QQ" =~ ^[0-9]{5,12}$ ]] || die "QQ 号必须是 5~12 位数字：$QQ"

if [ -z "$NAME" ]; then
    read -r -p "机器人昵称 [测试机]: " NAME
    NAME="${NAME:-测试机}"
fi
if [ -z "$MASTER" ]; then
    read -r -p "主人 QQ [$QQ]: " MASTER
    MASTER="${MASTER:-$QQ}"
fi
[[ "$MASTER" =~ ^[0-9]{5,12}$ ]] || die "主人 QQ 不合法：$MASTER"

INST="$ROOT/$QQ"
CONTAINER="napcat-dev"
NAPCAT_IMAGE="${NAPCAT_IMAGE:-docker.1ms.run/mlikiowa/napcat-docker:latest}"

echo
info "代码根: $ROOT"
info "新实例: $INST（QQ=$QQ，昵称=$NAME，主人=$MASTER）"
echo

# ------------------------------------------------------------
# 0) 环境检查
# ------------------------------------------------------------
command -v python3 >/dev/null 2>&1 || die "缺少 python3"
python3 -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)' \
    || die "需要 Python 3.11+（推荐 3.12，与服务器一致）"
command -v curl >/dev/null 2>&1 || die "缺少 curl：sudo apt install -y curl"
command -v screen >/dev/null 2>&1 || die "缺少 screen：sudo apt install -y screen"
if [ "$SKIP_DOCKER" = 0 ]; then
    command -v docker >/dev/null 2>&1 || die "缺少 docker（见迁移手册「Docker」一节）"
    docker info >/dev/null 2>&1 || die "docker 没跑起来：先启动 docker（或见手册改用 WSL 内 Docker Engine）"
fi
[ -e "$INST" ] && die "目录已存在：$INST（换一个 QQ，或先手动删除）"

# ------------------------------------------------------------
# 1) 实例骨架：模板实例 + 从代码根同步核心代码
# ------------------------------------------------------------
info "[1/5] 创建实例骨架"
mkdir -p "$INST"
cp -a "$ROOT/template_instance/." "$INST/"
cp -a "$ROOT/main.py" "$ROOT/main_legacy.py" "$INST/"
for d in core delivery transports platforms db utils; do
    cp -a "$ROOT/$d" "$INST/"
done
ok "实例已创建"

# ------------------------------------------------------------
# 2) 生成 config.json / NapCat onebot 配置（随机令牌）
# ------------------------------------------------------------
info "[2/5] 生成配置（随机令牌）"
HTTP_TOKEN="$(python3 -c 'import secrets;print(secrets.token_urlsafe(24))')"
WS_TOKEN="$(python3 -c 'import secrets;print(secrets.token_urlsafe(24))')"
export QQ NAME MASTER INST HTTP_TOKEN WS_TOKEN
python3 - <<'PY'
import json, os

qq = int(os.environ["QQ"])
name = os.environ["NAME"]
master = int(os.environ["MASTER"])
inst = os.environ["INST"]
http_token = os.environ["HTTP_TOKEN"]
ws_token = os.environ["WS_TOKEN"]

cfg = {
    "_note": ("本地开发实例（dev/setup.sh 生成）。BOT_QQ 必须是本机扫码登录的测试 QQ；"
              "不要填生产 QQ，否则会和服务器实例互踢。"),
    "BOT_NAME": name,
    "BOT_QQ": qq,
    "MASTER_QQ": [master],
    "ADMIN_QQ": [],
    "NAPCAT_HTTP": "http://127.0.0.1:3000",
    "ACCESS_TOKEN": http_token,
    "WS_URL": f"ws://127.0.0.1:3001/?access_token={ws_token}",
    "NAPCAT_CACHE_HOST": os.path.join(inst, "napcat", "cache", "images"),
    "STORE": {"enabled": True, "path": "data/msgstore.db", "retain_days": 30},
    "TRANSPORTS": ["napcat"],
    "PRIMARY_GROUPS": [],
    "PANEL_PUBLIC_URL": "http://127.0.0.1:8080",
    "QQ_REQUIRE_BINDING": False,
    "QQ_AUTOBIND": False,
    "QQ_AUTOBIND_USER": False,
    "QQ_PASSIVE_REPLY": False,
    "QQ_TEXT_LIMIT": 1500,
    "GROUP_CHANNEL_MODE": {},
}
with open(os.path.join(inst, "config.json"), "w", encoding="utf-8") as f:
    json.dump(cfg, f, ensure_ascii=False, indent=2)

onebot = {
    "network": {
        "httpServers": [{
            "enable": True, "name": "插件1", "host": "127.0.0.1", "port": 3000,
            "enableCors": True, "enableWebsocket": False,
            "messagePostFormat": "array", "token": http_token, "debug": False,
        }],
        "httpSseServers": [],
        "httpClients": [],
        "websocketServers": [{
            "enable": True, "name": "插件", "host": "127.0.0.1", "port": 3001,
            "reportSelfMessage": True, "enableForcePushEvent": True,
            "messagePostFormat": "array", "token": ws_token, "debug": True,
            "heartInterval": 30000,
        }],
        "websocketClients": [],
        "plugins": [],
    },
    "musicSignUrl": "",
    "enableLocalFile2Url": True,
    "parseMultMsg": False,
    "imageDownloadProxy": "",
    "timeout": {"baseTimeout": 10000, "uploadSpeedKBps": 256,
                "downloadSpeedKBps": 256, "maxTimeout": 1800000},
}
with open(os.path.join(inst, "napcat", "config", f"onebot11_{qq}.json"),
          "w", encoding="utf-8") as f:
    json.dump(onebot, f, ensure_ascii=False, indent=2)

# NapCat 通用配置：模板文件名按 QQ 落地
cfgdir = os.path.join(inst, "napcat", "config")
for src, dst in (("napcat_template.json", f"napcat_{qq}.json"),
                 ("napcat_protocol_template.json", f"napcat_protocol_{qq}.json")):
    p = os.path.join(cfgdir, src)
    if os.path.exists(p):
        os.replace(p, os.path.join(cfgdir, dst))

# 本地没有 tts-venv / piper 模型：先关语音，避免启动就报错
persona = os.path.join(inst, "data", "persona_config.json")
if os.path.exists(persona):
    with open(persona, encoding="utf-8") as f:
        d = json.load(f)
    d["tts_enabled"] = False
    d["tts_python"] = ""
    d["tts_model"] = ""
    d["web_search_base_url"] = "http://127.0.0.1:8888/search"
    with open(persona, "w", encoding="utf-8") as f:
        json.dump(d, f, ensure_ascii=False, indent=2)
PY
chmod 600 "$INST/config.json"
ok "config.json / onebot11_$QQ.json 已生成"

# ------------------------------------------------------------
# 3) 注册实例（面板靠 脚本/registry/<QQ>.sh 发现实例）
# ------------------------------------------------------------
info "[3/5] 注册实例"
mkdir -p "$ROOT/脚本/registry"
cat > "$ROOT/脚本/registry/$QQ.sh" <<EOF
INST_MODE="napcat"
INST_QQ="$QQ"
INST_CONTAINER="$CONTAINER"
INST_PROJECT_DIR="$INST"
INST_NAP_DIR="$INST/napcat"
INST_SCREEN="bot"
INST_HTTP="http://127.0.0.1:3000"
INST_WS="ws://127.0.0.1:3001/?access_token=$WS_TOKEN"
INST_TOKEN="$HTTP_TOKEN"
INST_BOT_NAME="$NAME"
INST_NAPCAT_WEBUI="http://127.0.0.1:6099/"
EOF
chmod 600 "$ROOT/脚本/registry/$QQ.sh"
ok "已写 脚本/registry/$QQ.sh"

# ------------------------------------------------------------
# 4) Python 依赖
# ------------------------------------------------------------
info "[4/5] Python 依赖"
if [ ! -x "$ROOT/.venv/bin/python" ]; then
    python3 -m venv "$ROOT/.venv" || die "创建 venv 失败：先 sudo apt install -y python3-venv"
fi
if [ "$SKIP_PIP" = 0 ]; then
    "$ROOT/.venv/bin/pip" install --quiet --upgrade pip
    "$ROOT/.venv/bin/pip" install --quiet -r "$ROOT/requirements.txt"
    "$ROOT/.venv/bin/pip" install --quiet \
        aiohttp aiofiles beautifulsoup4 httpx json5 msgspec tqdm typing_extensions \
        yarl yt-dlp pillow jmcomic img2pdf curl_cffi lxml pycryptodome pikepdf
    ok "依赖安装完成（.venv）"
else
    warn "已跳过依赖安装（--skip-pip）"
fi

# ------------------------------------------------------------
# 5) 面板密码 + NapCat 容器
# ------------------------------------------------------------
info "[5/5] 面板密码 / NapCat 容器"
PANEL_PASSWORD="${PANEL_PASSWORD:-botnest}"
if [ "$SKIP_AUTH" = 0 ]; then
    TMPAUTH="$(mktemp)"
    NAME="$NAME" PANEL_PASSWORD="$PANEL_PASSWORD" python3 - "$TMPAUTH" <<'PY'
import hashlib, json, os, secrets, sys
pwd = os.environ["PANEL_PASSWORD"]
name = os.environ["NAME"]
cfg = {"secret_key": secrets.token_hex(32),
       "passwords": {hashlib.md5(pwd.encode()).hexdigest(): name}}
json.dump(cfg, open(sys.argv[1], "w", encoding="utf-8"), ensure_ascii=False, indent=2)
PY
    if [ -f /etc/mybot-panel/config.json ]; then
        sudo cp -a /etc/mybot-panel/config.json "/etc/mybot-panel/config.json.bak-$(date +%s)"
    fi
    sudo mkdir -p /etc/mybot-panel
    sudo install -m 600 "$TMPAUTH" /etc/mybot-panel/config.json
    rm -f "$TMPAUTH"
    ok "面板密码：$PANEL_PASSWORD"
else
    warn "已跳过面板密码（--skip-panel-auth）"
fi

mkdir -p "$INST/napcat/config" "$INST/napcat/cache/images" "$INST/napcat/qqdata"
if [ "$SKIP_DOCKER" = 0 ]; then
    if docker ps -a --format '{{.Names}}' | grep -qx "$CONTAINER"; then
        docker start "$CONTAINER" >/dev/null
        ok "NapCat 容器已存在，已启动"
    else
        info "拉取并启动 NapCat：$NAPCAT_IMAGE"
        docker run -d --name "$CONTAINER" --restart unless-stopped \
            -p 127.0.0.1:3000:3000 \
            -p 127.0.0.1:3001:3001 \
            -p 127.0.0.1:6099:6099 \
            -e ACCOUNT="$QQ" -e WS_ENABLE=true \
            -e NAPCAT_UID=0 -e NAPCAT_GID=0 -e TZ=Asia/Shanghai \
            -v "$INST/napcat/cache/images:/app/cache/images" \
            -v "$INST/napcat/config:/app/napcat/config" \
            -v "$INST/napcat/qqdata:/app/.config/QQ" \
            "$NAPCAT_IMAGE" >/dev/null
        ok "NapCat 容器已创建（$CONTAINER）"
    fi
else
    warn "已跳过 NapCat 容器（--skip-docker）"
fi

# 记录本地实例信息，供 dev-up / dev-down / status 使用
cat > "$ROOT/dev/instance.env" <<EOF
DEV_QQ="$QQ"
DEV_NAME="$NAME"
DEV_MASTER="$MASTER"
DEV_INST="$INST"
DEV_CONTAINER="$CONTAINER"
EOF

echo
ok "初始化完成"
echo "──────────────────────────────────────────────"
echo "  实例目录 : $INST"
echo "  面板地址 : http://localhost:8080"
echo "  面板密码 : $PANEL_PASSWORD"
echo "  NapCat   : http://localhost:6099（WebUI，一般不用直接开）"
echo
echo "下一步："
echo "  1) bash dev/dev-up.sh        启动 NapCat + bot + 面板"
echo "  2) 浏览器打开 http://localhost:8080 ，登录后进入实例"
echo "  3) 仪表盘点「查看二维码」，用测试 QQ 扫码登录 NapCat"
echo "  4) 扫码成功后再点「启动」（若 bot 已在运行可不点）"
echo "──────────────────────────────────────────────"
