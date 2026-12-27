#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""BotNest 掉线监控（框架 + NapCat + 官方机器人），多通道告警。

设计要点（2026-11-22 建立；2026-11-24 按用户要求加 QQ 通道与恢复通知）：
  * 两类事件都通知：**掉线**（在线 → 离线）与**恢复**（离线 → 在线）。
      首次运行只建立基线，不告警；恢复只在「掉线确实通知过」时才发，
      避免出现"只有恢复没有掉线"的单边消息。
  * 两类对象分别判断：
      - 框架：systemd 单元 mybot-bot-<QQ>.service 是否 active
              （systemctl 不可用时依次回退 busctl / 进程表 / cgroup）
      - NapCat：POST {NAPCAT_HTTP}/get_status（账号在线，接口不通也算离线）
  * **多通道**：`channels.email`（SMTP，凭据复用 /etc/dsh-site/notify.json，0600）
    与 `channels.qqbot`（QQ 开放平台官方机器人，主动私聊）。
      - QQ 通道按 openid 发（官方平台标识），QQ 号 → openid 用
        qqbot/data/qq_bindings.json 反查；凭据直接读 qqbot/config.json，不另存一份。
      - QQ 私聊只发**极简**（机器人名称 + QQ 号 + 离线状态 + 掉线时间）；
        完整详情（检测细节/上次在线/建议）仍走邮件。
      - 通道失败分开处理：无好友/无权限/内容违规这类**永久失败**只记日志不再重试；
        网络抖动/频控**瞬时失败**按 channel_retry_sec 退避重试，最多 attempts 次。
  * 状态落盘 /root/botnest/data/online_watch_state.json，
    未送达的告警进 pending 队列，下一轮重试（不会重复发）。
  * 同一实例两路同时掉线只发一封（合并）。

用法：
    python3 脚本/online_watch.py --status       # 只打印当前状态，不改状态文件
    python3 脚本/online_watch.py --once         # 检测一次并更新状态（会发告警）
    python3 脚本/online_watch.py --dry-run      # 检测一次，只打印，不落盘不发信
    python3 脚本/online_watch.py --daemon       # 常驻循环（systemd 用这个）
    python3 脚本/online_watch.py --test-email   # 发一封测试邮件
    python3 脚本/online_watch.py --test-qq      # 发一条官方机器人测试私聊
"""

import argparse
import json
import os
import re
import smtplib
import socket
import ssl
import subprocess
import sys
import time
import traceback
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage

BASE_DIR = "/root/botnest"
SCRIPT_DIR = os.path.join(BASE_DIR, "脚本")
CONFIG_FILE = os.path.join(SCRIPT_DIR, "online_watch.json")
STATE_FILE = os.path.join(BASE_DIR, "data", "online_watch_state.json")
LOG_FILE = os.path.join(BASE_DIR, "data", "online_watch.log")
NOTIFY_FILE = "/etc/dsh-site/notify.json"

TZ = timezone(timedelta(hours=8))
HOSTNAME = socket.gethostname()

DEFAULT_CONFIG = {
    # 两次检测的间隔（秒）
    "interval": 60,
    # 单次 HTTP / 命令超时（秒）
    "timeout": 6,
    # 连续失败多少次才判离线（防单次超时误报）；默认 3 次
    "fail_threshold": 3,
    # 邮件配置（复用 DSH 网关那份，0600）
    "notify_json": NOTIFY_FILE,
    # 收件人覆盖：空列表 = 用 notify.json 的 to
    "to": [],
    "subject_prefix": "[机器人掉线]",
    "recovery_subject_prefix": "[机器人恢复]",
    # 恢复上线也发一条（2026-11-24 用户要求）；关掉即回到"只报掉线"
    "notify_recovery": True,
    # 同一实例两次告警的最小间隔（秒），防抖/防刷屏
    "alert_min_interval": 300,
    # 瞬时失败（网络/频控）的通道重试间隔（秒）；永久失败不重试
    "channel_retry_sec": 120,
    # 每个通道单条告警最多尝试次数（超过按"放弃"处理并记日志）
    "channel_max_attempts": 10,
    # 通道配置：email=SMTP，qqbot=QQ 开放平台官方机器人主动私聊
    "channels": {
        "email": {"enabled": True},
        "qqbot": {
            "enabled": True,
            "config": os.path.join(BASE_DIR, "qqbot", "config.json"),
            "bindings": os.path.join(BASE_DIR, "qqbot", "data", "qq_bindings.json"),
            # 收件人覆盖（QQ 号或 openid）；空 = 用各实例 config.json 的 MASTER_QQ
            "to": [],
            "timeout": 20,
        },
    },
    # 指定实例 QQ 列表：空列表 = 自动发现 /root/botnest/<QQ>/config.json
    "instances": [],
    # 额外实例目录名（非纯数字的实例，如官方机器人 "qqbot"）
    "extra_instances": ["qqbot"],
    # NapCat 接口地址覆盖（一般不用改）
    "napcat_http": {},
}

KIND_LABEL = {"framework": "框架", "napcat": "NapCat 账号", "official": "官方接入"}

# 2026-12-27：嵌入 main_multi 时注入（独立运行/测试时为 None）
_acct_state = None      # (qq) -> AccountRuntime.state ("running"/"error"/"stopped"...)
_allowed_qq = None      # --accounts 白名单 set；None = 不限
# QQ 通道的错误码分类（见 QQ 开放平台「发送单聊消息」文档）
QQBOT_PERMANENT_CODES = {
    40054004,   # 无好友关系
    40034105,   # 主动消息无权限
    40054013,   # 用户拒收消息
    40034006,   # 消息内容违规
    40054007,   # 消息长度超限
    40054018,   # 消息过长或异常
}


# ---------------------------------------------------------------- 基础工具

def now_ts():
    return int(time.time())


def fmt_ts(ts):
    if not ts:
        return "（未知）"
    return datetime.fromtimestamp(int(ts), TZ).strftime("%Y-%m-%d %H:%M:%S %z")


def now_str():
    return datetime.now(TZ).strftime("%Y-%m-%d %H:%M:%S %z")


def log(msg):
    line = f"[{now_str()}] {msg}"
    print(line, flush=True)
    try:
        if os.path.exists(LOG_FILE) and os.path.getsize(LOG_FILE) > 5 * 1024 * 1024:
            os.replace(LOG_FILE, LOG_FILE + ".1")
        os.makedirs(os.path.dirname(LOG_FILE), exist_ok=True)
        with open(LOG_FILE, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception as e:
        print(f"[online_watch] 写日志失败: {e}", file=sys.stderr)


def load_json(path):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return None
    except Exception as e:
        log(f"读取 {path} 失败: {type(e).__name__}: {e}")
        return None


def save_json_atomic(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


def _norm_channels(raw):
    """把 channels 配置补全成统一结构；`"email": false` 这种简写也认。"""
    base = {name: dict(v) for name, v in DEFAULT_CONFIG["channels"].items()}
    if isinstance(raw, dict):
        for name, val in raw.items():
            if name not in base:
                continue
            if isinstance(val, dict):
                base[name].update({k: v for k, v in val.items() if v is not None})
            elif isinstance(val, bool):
                base[name]["enabled"] = val
    for name, ch in base.items():
        ch["enabled"] = bool(ch.get("enabled", True))
    return base


def load_config():
    cfg = dict(DEFAULT_CONFIG)
    cfg.update({k: v for k, v in (load_json(CONFIG_FILE) or {}).items() if v is not None})
    # 保证类型
    try:
        cfg["interval"] = max(15, int(cfg.get("interval") or 60))
    except Exception:
        cfg["interval"] = 60
    try:
        cfg["timeout"] = max(2, int(cfg.get("timeout") or 6))
    except Exception:
        cfg["timeout"] = 6
    try:
        cfg["fail_threshold"] = max(1, int(cfg.get("fail_threshold") or 3))
    except Exception:
        cfg["fail_threshold"] = 3
    try:
        cfg["alert_min_interval"] = max(0, int(cfg.get("alert_min_interval") or 0))
    except Exception:
        cfg["alert_min_interval"] = 300
    try:
        cfg["channel_retry_sec"] = max(30, int(cfg.get("channel_retry_sec") or 120))
    except Exception:
        cfg["channel_retry_sec"] = 120
    try:
        cfg["channel_max_attempts"] = max(1, int(cfg.get("channel_max_attempts") or 10))
    except Exception:
        cfg["channel_max_attempts"] = 10
    cfg["notify_recovery"] = bool(cfg.get("notify_recovery", True))
    if not isinstance(cfg.get("to"), list):
        cfg["to"] = [str(cfg["to"])] if cfg.get("to") else []
    if not isinstance(cfg.get("instances"), list):
        cfg["instances"] = []
    if not isinstance(cfg.get("extra_instances"), list):
        cfg["extra_instances"] = []
    if not isinstance(cfg.get("napcat_http"), dict):
        cfg["napcat_http"] = {}
    cfg["channels"] = _norm_channels(cfg.get("channels"))
    return cfg


# ---------------------------------------------------------------- 实例发现

def discover_instances(cfg):
    """自动发现 /root/botnest/<QQ>/config.json；可用配置里的 instances 限定。

    `extra_instances` 用来纳入非纯数字的实例目录（例如 QQ 官方机器人实例 `qqbot`）——
    旧实现只认 `\\d{5,12}`，导致官方机器人自己挂了也没人知道。
    """
    wanted = [str(q) for q in (cfg.get("instances") or [])]
    extra = {str(q) for q in (cfg.get("extra_instances") or [])}
    out = []
    try:
        names = sorted(os.listdir(BASE_DIR))
    except Exception as e:
        log(f"扫描实例失败: {e}")
        return out
    for name in names:
        if not (re.fullmatch(r"\d{5,12}", name) or name in extra):
            continue
        if wanted and name not in wanted:
            continue
        inst_dir = os.path.join(BASE_DIR, name)
        conf_path = os.path.join(inst_dir, "config.json")
        if not os.path.isfile(conf_path):
            continue
        bot_cfg = load_json(conf_path) or {}
        if bot_cfg.get("RETIRED"):
            continue          # 已合并/停用的实例（如 qqbot）不再监控
        platform = str(bot_cfg.get("PLATFORM") or "").strip()
        transports = bot_cfg.get("TRANSPORTS") or []
        if isinstance(transports, str):
            transports = [transports]
        has_official = (platform == "qq_official") or ("official" in [str(t) for t in transports])
        disp_name = str(bot_cfg.get("BOT_NAME") or name)
        if platform == "qq_official" and "官方" not in disp_name:
            disp_name = f"{disp_name}（官方）"
        masters = bot_cfg.get("MASTER_QQ") or []
        if not isinstance(masters, list):
            masters = [masters]
        out.append({
            "qq": name,
            "name": disp_name,
            "platform": platform,
            "official": has_official,
            "masters": [str(m).strip() for m in masters if str(m).strip()],
            "dir": inst_dir,
            "napcat_http": str(cfg["napcat_http"].get(name) or bot_cfg.get("NAPCAT_HTTP") or ""),
            "token": str(bot_cfg.get("ACCESS_TOKEN") or ""),
        })

    # 2026-12-27：单进程多账号新布局 <BASE_DIR>/accounts/<QQ>/config.json
    # （2026-12-24 迁移之后旧 <BASE_DIR>/<QQ>/config.json 没了 → 这里一直“没有发现任何实例”，
    #   所以 12-27 依星 NapCat 掉线也没有任何通知。）
    acc_root = os.path.join(BASE_DIR, "accounts")
    try:
        acc_names = sorted(os.listdir(acc_root))
    except Exception:
        acc_names = []
    seen_qq = {x["qq"] for x in out}
    try:
        with open(os.path.join(BASE_DIR, "data", "account_state.json"), encoding="utf-8") as f:
            stopped_qq = {str(x) for x in (json.load(f) or {}).get("stopped") or []}
    except Exception:
        stopped_qq = set()
    for name in acc_names:
        if not re.fullmatch(r"\d{5,12}", name) or name in seen_qq:
            continue
        if wanted and name not in wanted:
            continue
        inst_dir = os.path.join(acc_root, name)
        conf_path = os.path.join(inst_dir, "config.json")
        if not os.path.isfile(conf_path):
            continue
        bot_cfg = load_json(conf_path) or {}
        if bot_cfg.get("RETIRED") or bot_cfg.get("DISABLED"):
            continue
        if name in stopped_qq:
            continue        # 用户主动停止（期望 stopped）→ 不监控、不告警
        platform = str(bot_cfg.get("PLATFORM") or "").strip()
        transports = bot_cfg.get("TRANSPORTS") or []
        if isinstance(transports, str):
            transports = [transports]
        has_official = (platform == "qq_official") or ("official" in [str(t) for t in transports])
        disp_name = str(bot_cfg.get("BOT_NAME") or name)
        if platform == "qq_official" and "官方" not in disp_name:
            disp_name = f"{disp_name}（官方）"
        masters = bot_cfg.get("MASTER_QQ") or []
        if not isinstance(masters, list):
            masters = [masters]
        out.append({
            "qq": name,
            "name": disp_name,
            "platform": platform,
            "official": has_official,
            "masters": [str(m).strip() for m in masters if str(m).strip()],
            "dir": inst_dir,
            "napcat_http": str(cfg["napcat_http"].get(name) or bot_cfg.get("NAPCAT_HTTP") or ""),
            "token": str(bot_cfg.get("ACCESS_TOKEN") or ""),
            "multi": True,
        })
    if _allowed_qq is not None:
        out = [x for x in out if str(x.get("qq")) in _allowed_qq]
    return out


# ---------------------------------------------------------------- 框架状态

def _parse_quoted(text):
    m = re.search(r'"([^"]*)"', text or "")
    return m.group(1) if m else ""


def _systemd_state(qq, unit=None):
    """返回 systemd 的 ActiveState，或 None（unit 不存在/无法查询）。"""
    if unit is None:
        unit = f"mybot-bot-{qq}.service"
    try:
        r = subprocess.run(["systemctl", "is-active", unit],
                           capture_output=True, text=True, timeout=5)
        state = (r.stdout or "").strip().splitlines()
        if state:
            s = state[0].strip()
            if s:
                return s
    except Exception:
        pass
    # systemctl 连不上 bus 时（本机沙箱常见）用 busctl 走 dbus
    try:
        obj = "/org/freedesktop/systemd1/unit/" + unit.replace("-", "_2d").replace(".", "_2e")
        r = subprocess.run(
            ["busctl", "--system", "get-property",
             "org.freedesktop.systemd1", obj,
             "org.freedesktop.systemd1.Unit", "ActiveState"],
            capture_output=True, text=True, timeout=5)
        if r.returncode == 0:
            s = _parse_quoted(r.stdout)
            if s:
                return s
    except Exception:
        pass
    return None


def _proc_has_main(qq):
    """在 /proc 里找 main.py 进程（宿主上可用；沙箱 PID 命名空间看不到宿主进程）。"""
    main_path = f"/{BASE_DIR.strip('/')}/{qq}/main.py"
    try:
        pids = [p for p in os.listdir("/proc") if p.isdigit()]
    except Exception:
        pids = []
    for pid in pids:
        try:
            with open(f"/proc/{pid}/cmdline", "rb") as f:
                cmd = f.read().replace(b"\x00", b" ").decode("utf-8", "ignore")
        except Exception:
            continue
        if main_path in cmd and "--bot-qq" in cmd:
            return True
    try:
        r = subprocess.run(["pgrep", "-f", rf"{re.escape(main_path)}.*--bot-qq[ =]{qq}"],
                           capture_output=True, text=True, timeout=5)
        return r.returncode == 0 and bool(r.stdout.strip())
    except Exception:
        return False


def _cgroup_populated(qq):
    path = f"/sys/fs/cgroup/system.slice/mybot-bot-{qq}.service/cgroup.events"
    try:
        with open(path, "r", encoding="utf-8") as f:
            for line in f:
                if line.startswith("populated "):
                    return line.split()[1].strip() == "1"
    except Exception:
        pass
    return None


def check_framework(inst):
    """返回 (online: bool|None, detail: str)。None=无法判定（不告警）。"""
    qq = inst["qq"]
    if inst.get("multi"):
        if _allowed_qq is not None and str(qq) not in _allowed_qq:
            return None, "不在 --accounts 白名单"
        # 2026-12-27：嵌入主程序后先看账号自己的 runtime state（systemd active 不代表账号没挂：
        # 启动失败 state=error，之前会被当成「在线」永不告警）。
        ast = _acct_state(qq) if _acct_state else None
        if ast == "running":
            return True, "账号 running"
        if ast in ("error", "stopped", "stopping"):
            return False, f"账号 {ast}"
        # 单进程多账号：所有账号共享 mybot-all.service（旧 mybot-bot-<qq>.service 已停用）
        state = _systemd_state(qq, unit="mybot-all.service")
        if state:
            if state in ("inactive", "failed", "maintenance"):
                return False, f"mybot-all {state}"
            return True, f"mybot-all {state}"
        try:
            r = subprocess.run(["pgrep", "-f", "main_multi.py"],
                               capture_output=True, text=True, timeout=5)
            if r.returncode == 0 and (r.stdout or "").strip():
                return True, "进程存在（main_multi.py）"
        except Exception:
            pass
        return None, "无法判定（无 mybot-all.service / main_multi 进程）"
    state = _systemd_state(qq)
    if state:
        if state in ("active", "activating", "reloading", "deactivating"):
            return True, f"systemd {state}"
        if state in ("inactive", "failed", "maintenance"):
            return False, f"systemd {state}"
        # 其它状态（如 auto-restart 中间态）按在线处理，避免误报
        return True, f"systemd {state}"
    if _proc_has_main(qq):
        return True, "进程存在（main.py）"
    pop = _cgroup_populated(qq)
    if pop is not None:
        return pop, f"cgroup populated={1 if pop else 0}"
    return None, "无法判定（无 systemd 单元/进程/cgroup）"


# ---------------------------------------------------------------- NapCat 状态

def check_official(inst, cfg):
    """官方接入状态：双接入实例看 data/qqbot_status.json（runtime 每 15 秒写一次）。"""
    if not inst.get("official"):
        return None, ""
    path = os.path.join(inst["dir"], "data", "qqbot_status.json")
    st = load_json(path) or {}
    updated = int(st.get("updated_at") or 0)
    age = now_ts() - updated if updated else 10 ** 9
    if age > max(60, int(cfg.get("interval") or 60) * 2):
        return False, f"官方状态 {age}s 未更新（进程/网关可能已停）"
    if st.get("online") is True:
        return True, f"官方在线（{(st.get('bot_name') or '')}）"
    return False, f"官方离线：{st.get('error') or '未上线'}"


def check_napcat(inst, cfg):
    """返回 (online: bool|None, detail: str)。接口不通按离线（与面板口径一致）。"""
    http = (inst.get("napcat_http") or "").rstrip("/")
    if not http:
        return None, "未配置 NAPCAT_HTTP"
    url = http + "/get_status"
    if inst.get("token"):
        url += "?access_token=" + urllib.parse.quote(inst["token"], safe="")
    req = urllib.request.Request(
        url, data=b"{}", method="POST",
        headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=cfg["timeout"]) as resp:
            raw = resp.read().decode("utf-8", "replace")
        try:
            j = json.loads(raw)
        except Exception:
            return False, f"get_status 返回非 JSON: {raw[:80]}"
        if j.get("status") == "ok":
            data = j.get("data") or {}
            online = bool(data.get("online"))
            return online, f"get_status online={online}"
        return False, f"get_status 异常: {str(j.get('message') or j.get('wording') or raw)[:120]}"
    except urllib.error.HTTPError as e:
        detail = f"NapCat HTTP {e.code}"
        try:
            body = e.read().decode("utf-8", "replace")[:120]
            if body:
                detail += f": {body}"
        except Exception:
            pass
        return False, detail
    except Exception as e:
        return False, f"NapCat 接口无响应: {type(e).__name__}: {str(e)[:100]}"


# ---------------------------------------------------------------- 邮件

def _smtp_send(cfg, subject, body, prefix=None):
    """按 /etc/dsh-site/notify.json 的配置发信。返回 (ok, error)。

    `prefix` 不给时用 cfg["subject_prefix"]（掉线）；恢复通知传 recovery_subject_prefix。
    """
    notify = load_json(cfg["notify_json"])
    if not notify:
        return False, f"读不到邮件配置 {cfg['notify_json']}"
    if not notify.get("enabled", True):
        return False, "邮件配置 enabled=false"
    smtp = notify.get("smtp") or {}
    host = smtp.get("host")
    port = int(smtp.get("port") or 465)
    security = str(smtp.get("security") or "ssl").lower()
    user = smtp.get("user")
    password = smtp.get("password")
    timeout = int(smtp.get("timeout") or cfg["timeout"])
    tls_verify = smtp.get("tls_verify", True)
    recipients = [str(x).strip() for x in (cfg.get("to") or notify.get("to") or []) if str(x).strip()]
    sender = str(notify.get("from") or user or "")
    if not (host and user and password and recipients and sender):
        return False, "邮件配置不完整（host/user/password/to/from）"

    msg = EmailMessage()
    _prefix = cfg.get('subject_prefix', '') if prefix is None else prefix
    msg["Subject"] = f"{_prefix} {subject}".strip()
    msg["From"] = sender
    msg["To"] = ", ".join(recipients)
    msg["Date"] = datetime.now(TZ).strftime("%a, %d %b %Y %H:%M:%S %z")
    msg.set_content(body, cte="quoted-printable")

    try:
        if security == "ssl":
            ctx = ssl.create_default_context() if tls_verify else ssl._create_unverified_context()
            server = smtplib.SMTP_SSL(host, port, timeout=timeout, context=ctx)
        else:
            server = smtplib.SMTP(host, port, timeout=timeout)
            if security == "starttls":
                ctx = ssl.create_default_context() if tls_verify else ssl._create_unverified_context()
                server.starttls(context=ctx)
        try:
            server.login(user, password)
            server.send_message(msg)
        finally:
            try:
                server.quit()
            except Exception:
                pass
        return True, ""
    except Exception as e:
        return False, f"{type(e).__name__}: {e}"


# ---------------------------------------------------------------- QQ 官方机器人通道

_QQBOT_CACHE = {"path": "", "api": None, "err": "", "err_at": 0.0}


def _qqbot_client(chcfg):
    """惰性初始化 QQ 开放平台客户端（凭据直接读 qqbot/config.json，不另存一份）。

    返回 (api, err)。初始化失败缓存 5 分钟，避免每轮刷同一行日志。
    """
    path = str(chcfg.get("config") or "")
    now = time.time()
    if _QQBOT_CACHE.get("api") is not None and _QQBOT_CACHE.get("path") == path:
        return _QQBOT_CACHE["api"], ""
    if _QQBOT_CACHE.get("err") and now - float(_QQBOT_CACHE.get("err_at") or 0) < 300:
        return None, _QQBOT_CACHE["err"]
    try:
        inst_dir = os.path.dirname(os.path.abspath(path))
        if inst_dir not in sys.path:
            sys.path.insert(0, inst_dir)
        from platforms.qq_official import OfficialConfig, QQOpenApi, TokenProvider
        raw = load_json(path) or {}
        oc = OfficialConfig.from_dict(raw)
        miss = oc.missing()
        if miss:
            raise RuntimeError(f"{path} 缺 {miss}")
        api = QQOpenApi(oc, TokenProvider(oc))
        _QQBOT_CACHE.update({"path": path, "api": api, "err": "", "err_at": 0.0})
        return api, ""
    except Exception as e:
        err = f"官方机器人客户端初始化失败: {type(e).__name__}: {e}"
        _QQBOT_CACHE.update({"path": path, "api": None, "err": err, "err_at": now})
        return None, err


def _qqbot_openids(qqs, bindings_path):
    """QQ 号 → openid（官方平台标识）；直接填 openid 也认。"""
    users = {}
    data = load_json(bindings_path) or {}
    for oid, u in (data.get("users") or {}).items():
        if isinstance(u, dict) and u.get("qq"):
            users[str(u["qq"]).strip()] = str(oid).strip()
    out = []
    for q in qqs:
        q = str(q).strip()
        if not q:
            continue
        oid = q.upper() if re.fullmatch(r"[0-9A-Fa-f]{32}", q) else users.get(q, "")
        if oid and oid not in out:
            out.append(oid)
    return out


def _qqbot_targets(alert_or_inst, cfg):
    """该告警发给谁：channels.qqbot.to 优先，否则用实例自己 config.json 的 MASTER_QQ。"""
    ch = cfg["channels"]["qqbot"]
    qqs = [str(x) for x in (ch.get("to") or [])]
    if not qqs:
        qqs = [str(x) for x in (alert_or_inst.get("masters") or [])]
    return _qqbot_openids(qqs, str(ch.get("bindings") or ""))


def _qqbot_send(cfg, target, text):
    """把短消息发到 target（需含 masters）的主人们。

    返回 (ok, err, permanent)：permanent=True 是配置/权限类问题，重试没意义。
    不带 msg_id/event_id → QQ 开放平台的**主动消息**：
    要求与机器人是好友、用户没关「允许主动发送」。
    """
    ch = cfg["channels"]["qqbot"]
    if not ch.get("enabled", True):
        return False, "通道未启用", True
    api, err = _qqbot_client(ch)
    if api is None:
        return False, err, True
    targets = _qqbot_targets(target, cfg)
    if not targets:
        return False, "找不到主人 openid（qq_bindings.json 里没这个 QQ）", True
    text = (text or "")[:400]           # 单聊文本有长度上限，短版足够
    sent, last_err, all_permanent = 0, "", True
    for oid in targets:
        try:
            # 不带 msg_id/event_id → 主动消息（已在 2026-11-24 实测可送达）
            api.send_c2c_text(oid, text)
            sent += 1
        except Exception as e:
            code = getattr(e, "code", None)
            last_err = (f"{type(e).__name__}: {str(e)[:120]}"
                        + (f"（code={code}）" if code else ""))
            all_permanent = all_permanent and (code in QQBOT_PERMANENT_CODES)
    if sent:
        return True, "", False
    return False, last_err or "发送失败（原因未知）", all_permanent


def fmt_short_ts(ts):
    """QQ 私聊里的时间：2026-11-24 03:26:25（东八区、不带时区后缀，手机上看更清爽）。"""
    return datetime.fromtimestamp(int(ts), TZ).strftime("%Y-%m-%d %H:%M:%S")


def build_short_drop(inst, kinds=None, when=None):
    """QQ 私聊用的极简掉线通知：机器人名称 + QQ 号 + 离线状态 + 掉线时间。

    用户要求（2026-11-24）：私聊就这几样；哪一项掉的、处理建议都在邮件里。
    2026-12-19：NapCat 账号掉线时补一行「回复『扫码登录 <名字>』获取登录二维码」
    （扫码登录指令只在主人私聊里可用；群聊/非主人不响应）。
    """
    text = f"{inst['name']}（{inst['qq']}）离线\n掉线时间：{when or now_str()}"
    if not kinds or "napcat" in (kinds or []):
        text += f"\n回复「扫码登录 {inst['name']}」获取登录二维码"
    return text


def build_short_recover(inst, kinds=None, offline_sec=0):
    """QQ 私聊用的极简恢复通知：机器人名称 + QQ 号 + 已恢复。"""
    return f"{inst['name']}（{inst['qq']}）已恢复"


def build_recovery_mail(inst, kinds, details=None, offline_sec=0):
    """恢复通知的邮件正文（比掉线邮件短，但保留上下文）。"""
    lines = [
        "机器人恢复上线",
        "",
        f"机器人：{inst['name']}（QQ {inst['qq']}）",
        f"恢复项：{'、'.join(KIND_LABEL.get(k, k) for k in kinds)}",
        f"恢复时间：{now_str()}",
    ]
    if offline_sec:
        lines.append(f"离线时长：约 {max(1, int(round(offline_sec / 60.0)))} 分钟")
    lines += [f"主机：{HOSTNAME}", ""]
    if details:
        lines.append("当前状态：")
        for k in kinds:
            lines.append(f"  · {KIND_LABEL.get(k, k)}：{details.get(k, '')}")
        lines.append("")
    lines += ["—— BotNest 掉线监控"]
    subject = f"{inst['name']}({inst['qq']}) {'+'.join(KIND_LABEL.get(k, k) for k in kinds)} 已恢复"
    return subject, "\n".join(lines) + "\n"


# ---------------------------------------------------------------- 状态文件

def load_state():
    state = load_json(STATE_FILE)
    if not isinstance(state, dict):
        state = {}
    state.setdefault("version", 1)
    state.setdefault("pending", [])
    state.setdefault("instances", {})
    if not isinstance(state["pending"], list):
        state["pending"] = []
    if not isinstance(state["instances"], dict):
        state["instances"] = {}
    return state


def build_alert(inst, kinds, details, prev, fw_detail=None, nc_detail=None):
    lines = [
        "机器人掉线通知",
        "",
        f"机器人：{inst['name']}（QQ {inst['qq']}）",
        f"掉线项：{'、'.join(KIND_LABEL.get(k, k) for k in kinds)}",
        f"检测时间：{now_str()}",
        f"上次在线：{fmt_ts(prev.get('last_online_at', {}).get(kinds[0]))}",
        f"主机：{HOSTNAME}",
        "",
        "检测详情：",
    ]
    for k in kinds:
        lines.append(f"  · {KIND_LABEL.get(k, k)}：{details.get(k, '')}")
    lines += [
        "",
        f"框架状态：{'在线' if prev.get('framework') else ('离线' if prev.get('framework') is False else '未知')}",
        f"NapCat 状态：{'在线' if prev.get('napcat') else ('离线' if prev.get('napcat') is False else '未知')}",
        "",
        "处理建议：",
        "  · NapCat 掉线：面板「运行管理」→ 查看二维码扫码登录，或重启 NapCat 容器；",
        ("  · 框架掉线：journalctl -u mybot-all；面板「运行管理」重启账号。"
         if inst.get("multi") else
         "  · 框架掉线：检查 systemctl status mybot-bot-<QQ>.service 与 runtime.log。"),
        "",
        "—— BotNest 掉线监控（恢复上线会另发一条）",
    ]
    subject = f"{inst['name']}({inst['qq']}) {'+'.join(KIND_LABEL.get(k, k) for k in kinds)} 掉线"
    return subject, "\n".join(lines) + "\n"


# ---------------------------------------------------------------- 通道投递

def _enabled_channels(cfg):
    return [name for name, ch in cfg["channels"].items() if ch.get("enabled", True)]


def _channel_send(cfg, name, alert):
    """调一个通道。返回 (ok, err, permanent)。"""
    if name == "email":
        prefix = (cfg.get("recovery_subject_prefix")
                  if alert.get("kind") == "recover" else None)
        ok, err = _smtp_send(cfg, alert.get("subject") or "",
                             alert.get("body") or "", prefix=prefix)
        return ok, err, False
    if name == "qqbot":
        return _qqbot_send(cfg, alert, alert.get("qq_text") or alert.get("subject") or "")
    return False, f"未知通道 {name}", True


def _deliver_alert(cfg, alert, now):
    """把一条告警投递到所有启用通道。

    每个通道独立记账：`channels_ok` 已送达 / `channels_permanent` 永久放弃 /
    `next_retry_at` 瞬时失败退避。全部通道都有结论时返回 (decided, any_ok)，
    any_ok=True 表示"至少有一个通道送达过"（用于决定要不要发恢复通知）。
    """
    alert.setdefault("channels_ok", {})
    alert.setdefault("channels_permanent", {})
    alert.setdefault("next_retry_at", {})
    alert.setdefault("attempts", {})
    ok_map = alert["channels_ok"]
    perm_map = alert["channels_permanent"]
    enabled = _enabled_channels(cfg)
    any_ok = bool(ok_map)
    for name in enabled:
        if ok_map.get(name) or perm_map.get(name):
            continue
        if now < int(alert["next_retry_at"].get(name) or 0):
            continue
        ok, err, permanent = _channel_send(cfg, name, alert)
        if ok:
            ok_map[name] = now
            any_ok = True
            log(f"已发送（{name}）: {alert.get('name')}({alert.get('qq')}) "
                f"{'、'.join(KIND_LABEL.get(k, k) for k in (alert.get('kinds') or []))}")
            continue
        n = int(alert["attempts"].get(name) or 0) + 1
        alert["attempts"][name] = n
        if permanent or n >= cfg["channel_max_attempts"]:
            perm_map[name] = err or "放弃"
            log(f"通道未送达（{name}，永久放弃）: {alert.get('subject')} → {err}")
        else:
            alert["next_retry_at"][name] = now + cfg["channel_retry_sec"]
            log(f"通道发送失败（{name}，{cfg['channel_retry_sec']}s 后重试）: "
                f"{alert.get('subject')} → {err}")
    decided = all(ok_map.get(n) or perm_map.get(n) for n in enabled)
    return decided, any_ok


def _print_dry_alert(cfg, alert):
    kind_txt = "、".join(KIND_LABEL.get(k, k) for k in (alert.get("kinds") or []))
    print(f"[dry-run] {alert.get('kind')} {alert.get('name')}({alert.get('qq')}) {kind_txt}")
    for name in _enabled_channels(cfg):
        if name == "email":
            print(f"         邮件主题：{alert.get('subject')}")
            print("         邮件正文：" + (alert.get("body") or "").replace("\n", "\n                   "))
        elif name == "qqbot":
            targets = _qqbot_targets(alert, cfg)
            print(f"         QQ 私聊（{len(targets)} 个 openid）："
                  + (alert.get("qq_text") or "").replace("\n", "\n                   "))


# ---------------------------------------------------------------- 主流程

def run_once(cfg, dry_run=False, verbose=True):
    instances = discover_instances(cfg)
    if not instances:
        log("没有发现任何实例（accounts/<QQ>/config.json 或 <QQ>/config.json）")
        return 0

    state = load_state()
    now = now_ts()
    new_alerts = []

    for inst in instances:
        qq = inst["qq"]
        prev = dict(state["instances"].get(qq) or {})
        prev.setdefault("last_online_at", {})
        prev.setdefault("last_alert_at", {})
        prev.setdefault("last_recover_at", {})
        prev.setdefault("offline_since", {})
        prev.setdefault("notified_drop", {})
        prev.setdefault("fail_streak", {})
        prev.setdefault("first_fail_at", {})

        fw_online, fw_detail = check_framework(inst)
        nc_online, nc_detail = check_napcat(inst, cfg)
        off_online, off_detail = check_official(inst, cfg)

        if verbose:
            def tag(v):
                return "在线" if v is True else ("离线" if v is False else "未知")
            extra = (f"  官方: {tag(off_online)} [{off_detail}]"
                     if inst.get("official") else "")
            print(f"  {inst['name']}({qq})  框架: {tag(fw_online)} [{fw_detail}]  "
                  f"NapCat: {tag(nc_online)} [{nc_detail}]{extra}")

        dropped = []
        details = {}
        recovered = []                 # [(kind, 离线秒数)]
        checks = [("framework", fw_online, fw_detail),
                  ("napcat", nc_online, nc_detail)]
        if inst.get("official"):
            checks.append(("official", off_online, off_detail))
        for kind, cur, detail in checks:
            if cur is None:
                continue
            old = prev.get(kind)
            if cur is True:
                prev["last_online_at"][kind] = now
                prev["fail_streak"][kind] = 0
                prev["first_fail_at"].pop(kind, None)
                if old is False:
                    since = int(prev["offline_since"].pop(kind, 0) or 0)
                    dur = max(0, now - since) if since else 0
                    recovered.append((kind, dur))
                    log(f"已恢复: {inst['name']}({qq}) {KIND_LABEL[kind]}"
                        + (f"（离线约 {max(1, int(round(dur / 60.0)))} 分钟）" if dur else ""))
                prev[kind] = True
                continue
            # cur is False：先累计连续失败，达到阈值才判掉线
            streak = int(prev["fail_streak"].get(kind) or 0) + 1
            prev["fail_streak"][kind] = streak
            first = int(prev["first_fail_at"].get(kind) or now)
            prev["first_fail_at"][kind] = first
            if old is True and streak < int(cfg.get("fail_threshold") or 3):
                log(f"暂时失败（{streak}/{cfg.get('fail_threshold')}）: "
                    f"{inst['name']}({qq}) {KIND_LABEL[kind]}：{detail}")
                prev[kind] = True          # 保持在线，等下一次
                continue
            if old is True and streak >= int(cfg.get("fail_threshold") or 3):
                dropped.append(kind)
                details[kind] = detail
                prev["offline_since"][kind] = first
                log(f"检测到掉线: {inst['name']}({qq}) {KIND_LABEL[kind]}：{detail}")
            prev[kind] = False

        prev["name"] = inst["name"]
        prev["checked_at"] = now
        state["instances"][qq] = prev

        # ---- 掉线告警（同一实例最小间隔，防抖）----
        if dropped:
            last_alert = int(prev.get("last_alert_at", {}).get("any") or 0)
            if now - last_alert < cfg["alert_min_interval"]:
                log(f"告警冷却中（{cfg['alert_min_interval']}s），跳过 {inst['name']}({qq})")
            else:
                subject, body = build_alert(inst, dropped, details, prev)
                new_alerts.append({
                    "id": f"{qq}:drop:{now}",
                    "kind": "drop",
                    "qq": qq,
                    "name": inst["name"],
                    "masters": inst.get("masters") or [],
                    "kinds": dropped,
                    "subject": subject,                        # 邮件主题
                    "body": body,                              # 邮件正文（完整详情）
                    "qq_text": build_short_drop(inst, dropped,
                                             when=fmt_short_ts(now)),  # QQ 私聊（极简）
                    "created_at": now,
                })

        # ---- 恢复通知：只对该项「确实通知过掉线」才发，避免单边消息 ----
        if recovered and cfg.get("notify_recovery", True):
            kinds = [k for k, _d in recovered
                     if int(prev["notified_drop"].get(k) or 0) > 0]
            skipped = [k for k, _d in recovered if k not in kinds]
            if skipped:
                log(f"恢复不通知（掉线未送达过）: {inst['name']}({qq}) "
                    f"{'、'.join(KIND_LABEL.get(k, k) for k in skipped)}")
            if kinds:
                last_rec = int(prev.get("last_recover_at", {}).get("any") or 0)
                if now - last_rec < cfg["alert_min_interval"]:
                    log(f"恢复通知冷却中（{cfg['alert_min_interval']}s），"
                        f"跳过 {inst['name']}({qq})")
                else:
                    dur = max([d for k, d in recovered if k in kinds] or [0])
                    subject, body = build_recovery_mail(inst, kinds, details, dur)
                    new_alerts.append({
                        "id": f"{qq}:recover:{now}",
                        "kind": "recover",
                        "qq": qq,
                        "name": inst["name"],
                        "masters": inst.get("masters") or [],
                        "kinds": kinds,
                        "subject": subject,
                        "body": body,
                        "qq_text": build_short_recover(inst, kinds, dur),
                        "created_at": now,
                    })

    # 合并进 pending 队列（同实例 + 同类型 + 同 kinds 去重，避免重复发）
    pending = state["pending"]
    existing = {(a.get("qq"), a.get("kind") or "drop", tuple(sorted(a.get("kinds") or [])))
                for a in pending}
    for a in new_alerts:
        key = (a["qq"], a["kind"], tuple(sorted(a["kinds"])))
        if key in existing:
            continue
        pending.append(a)
        existing.add(key)

    # 逐条投递：多通道、失败退避、永久失败放弃
    remaining = []
    for a in pending:
        a.setdefault("kind", "drop")
        cur = state["instances"].get(a["qq"]) or {}
        kinds = a.get("kinds") or []
        # 掉线通知：已经恢复的就不补发了（过期的掉线消息没有意义）
        if a["kind"] == "drop" and kinds and all(cur.get(k) is True for k in kinds):
            log(f"告警作废（已恢复）: {a['name']} {kinds}")
            continue
        if dry_run:
            _print_dry_alert(cfg, a)
            remaining.append(a)
            continue
        decided, any_ok = _deliver_alert(cfg, a, now)
        inst_state = state["instances"].get(a["qq"]) or {}
        # 记下通道级失败原因（面板/--status 可查），成功送达则清掉旧错误
        perm = a.get("channels_permanent") or {}
        if perm:
            ce = inst_state.setdefault("channel_errors", {})
            for name, err in perm.items():
                ce[name] = {"err": str(err)[:200], "at": now}
        if a.get("channels_ok"):
            ce = inst_state.get("channel_errors") or {}
            for name in a["channels_ok"]:
                ce.pop(name, None)
            if ce:
                inst_state["channel_errors"] = ce
            else:
                inst_state.pop("channel_errors", None)
        if any_ok:
            if a["kind"] == "drop":
                inst_state.setdefault("last_alert_at", {})["any"] = now
                nd = inst_state.setdefault("notified_drop", {})
                for k in kinds:
                    nd[k] = now
            else:
                inst_state.setdefault("last_recover_at", {})["any"] = now
        if decided:
            state["instances"][a["qq"]] = inst_state
            continue
        state["instances"][a["qq"]] = inst_state
        remaining.append(a)

    state["pending"] = remaining
    state["updated_at"] = now
    if not dry_run:
        save_json_atomic(STATE_FILE, state)
    if verbose:
        print()
        for a in remaining:
            print(f"待发送告警：{a.get('subject')}")
    return 0


def print_status(cfg):
    instances = discover_instances(cfg)
    if not instances:
        print("没有发现任何实例")
        return 1
    state = load_state()
    print(f"主机 {HOSTNAME}  {now_str()}")
    for inst in instances:
        fw_online, fw_detail = check_framework(inst)
        nc_online, nc_detail = check_napcat(inst, cfg)

        def tag(v):
            return "在线" if v is True else ("离线" if v is False else "未知")
        print(f"\n{inst['name']}（QQ {inst['qq']}）")
        print(f"  框架   : {tag(fw_online):<4}  {fw_detail}")
        print(f"  NapCat : {tag(nc_online):<4}  {nc_detail}")
        ce = (state["instances"].get(inst["qq"]) or {}).get("channel_errors") or {}
        for ch_name, info in ce.items():
            print(f"  通道   : {ch_name} 上次失败 {fmt_ts((info or {}).get('at'))}"
                  f"  {(info or {}).get('err')}")
    chans = ", ".join(f"{n}={'开' if cfg['channels'][n].get('enabled', True) else '关'}"
                      for n in cfg["channels"])
    print(f"\n通道：{chans}  恢复通知：{'开' if cfg.get('notify_recovery', True) else '关'}")
    return 0


def run_forever(stop_event=None):
    """嵌入主程序（main_multi）用：和 --daemon 一样的循环，每轮重读配置。"""
    cfg = load_config()
    interval = cfg["interval"]
    log(f"掉线监控启动：间隔 {interval}s，主机 {HOSTNAME}")
    while not (stop_event is not None and stop_event.is_set()):
        try:
            cfg = load_config()
            interval = cfg["interval"]
            run_once(cfg, dry_run=False)
        except Exception:
            log("检测异常:\n" + traceback.format_exc())
        if stop_event is not None:
            stop_event.wait(interval)
        else:
            time.sleep(interval)


def main():
    parser = argparse.ArgumentParser(description="BotNest 框架/NapCat 掉线监控")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--status", action="store_true", help="打印当前状态（不改状态文件）")
    group.add_argument("--once", action="store_true", help="检测一次并更新状态（发告警）")
    group.add_argument("--dry-run", action="store_true", help="检测一次，只打印不落盘/不发信")
    group.add_argument("--daemon", action="store_true", help="常驻循环")
    group.add_argument("--test-email", action="store_true", help="发一封测试邮件")
    group.add_argument("--test-qq", action="store_true", help="发一条官方机器人测试私聊")
    args = parser.parse_args()

    cfg = load_config()

    if args.status:
        return print_status(cfg)
    if args.test_email:
        subject = "测试邮件"
        body = (f"这是一封 BotNest 掉线监控的测试邮件。\n\n"
                f"发送时间：{now_str()}\n主机：{HOSTNAME}\n"
                f"监控周期：{cfg['interval']} 秒\n\n"
                f"收到这封说明 SMTP 配置与收件地址都是通的。\n")
        ok, err = _smtp_send(cfg, subject, body)
        print("测试邮件已发送，请检查收件箱" if ok else f"发送失败：{err}")
        return 0 if ok else 1
    if args.test_qq:
        ch = cfg["channels"]["qqbot"]
        if not ch.get("enabled", True):
            print("QQ 通道在配置里是关闭的（channels.qqbot.enabled=false）")
            return 1
        targets = [str(x) for x in (ch.get("to") or [])]
        if not targets:
            for inst in discover_instances(cfg):
                if inst.get("masters"):
                    targets = list(inst["masters"])
                    break
        if not targets:
            print("没有收件人：在 online_watch.json 的 channels.qqbot.to 填 QQ 号，"
                  "或给实例 config.json 配 MASTER_QQ")
            return 1
        text = (f"【通道测试】BotNest 掉线监控：官方机器人主动私聊。\n"
                f"时间：{now_str()}\n主机：{HOSTNAME}\n"
                f"收到说明 QQ 通道可用（真实掉线/恢复会发短版通知）。")
        ok, err, _perm = _qqbot_send(cfg, {"masters": targets}, text)
        print("测试私聊已发送，请查收 QQ" if ok else f"发送失败：{err}")
        return 0 if ok else 1
    if args.dry_run:
        return run_once(cfg, dry_run=True)
    if args.once:
        return run_once(cfg, dry_run=False)
    # 默认 / --daemon：每轮重读配置，改收件人/周期不用重启服务
    run_forever()
    return 0


if __name__ == "__main__":
    sys.exit(main())
