# -*- coding: utf-8 -*-
"""群状态指令（`#状态`）：从词库插件迁到主程序，并把结果渲染成图片发送。

迁出来的两个原因：
  1. 原来在词库插件里 → 词库在某个群被关掉就看不到状态了；
  2. 纯文本不好看，现在用 PIL 画成卡片图（不启浏览器，见 status_card.py 的说明）。
"""
import base64
import json
import os
import time

import utils.status_card as _card
from utils.api import send_message

def _base():
    from utils.paths import instance_dir
    return instance_dir()


def _data_dir():
    from utils.paths import data_dir
    return data_dir()


def _plugins_dir():
    from utils.paths import plugin_dir
    return plugin_dir()

_C_FG = {"on": "#15803d", "off": "#94a3b8", "mode": "#6d28d9"}
_C_BG = {"on": "#e9f8f0", "off": "#f2f4f8", "mode": "#f3ecff"}


def _cfg(key, default=None):
    try:
        from utils.config import get_config
        return get_config(key, default)
    except Exception:
        return default


def status_words():
    w = _cfg("STATUS_COMMAND", None)
    if isinstance(w, (list, tuple)):
        out = [str(x).strip() for x in w if str(x).strip()]
        if out:
            return out
    elif isinstance(w, str) and w.strip():
        return [w.strip()]
    return ["#状态"]


def _toggle_hint(commands, default, enable="enable", disable="disable"):
    start = commands.get(enable, "开启" + default if default else "")
    stop = commands.get(disable, "关闭" + default if default else "")
    if not all(isinstance(s, str) and s.strip() for s in (start, stop)):
        return ""
    start, stop = start.strip(), stop.strip()
    if start.startswith("开启") and stop == "关闭" + start[2:]:
        return "开启/" + stop
    return f"{start} / {stop}"


def _plugin_rows(gid):
    """插件状态和开关命令；伪人模式挂在 AI 对话下面。"""
    defaults = {"wordlib": "词库", "pseudo": "AI对话", "video_parser": "视频解析",
                "marry": "结婚", "jm_downloader": "jm下载", "music_parser": "点歌",
                "haruka": "B站推送"}
    rows = []
    try:
        import utils.plugin_toggle as pt
        meta = pt.get_plugin_meta(None, _plugins_dir()) or {}
        order = ["wordlib", "pseudo", "video_parser", "marry", "jm_downloader"]
        keys = [k for k in order if k in meta] + [k for k in meta if k not in order]
        for k in keys:
            m = meta.get(k) or {}
            on = bool(pt.is_enabled(gid, k))
            commands = {}
            if m.get("config_file") and k != "video_parser":
                from utils.command_table import _read_json
                config = _read_json(os.path.join(_data_dir(), m["config_file"]))
                if isinstance(config, dict) and isinstance(config.get("commands"), dict):
                    commands = config["commands"]
            rows.append({"name": m.get("name_cn") or k, "on": on, "kind": "on" if on else "off",
                         "command": _toggle_hint(commands, defaults.get(k))})
            if k == "pseudo":
                if on:
                    pseudo = _group_mode(gid) == "pseudo"
                    rows.append({"name": "伪人模式", "on": pseudo, "kind": "mode", "indent": True,
                                 "label": "伪人" if pseudo else "普通"})
                else:
                    rows.append({"name": "伪人模式", "on": False, "kind": "off", "indent": True,
                                 "label": "普通"})
                rows[-1]["command"] = _toggle_hint(commands, "伪人模式", "mode_on", "mode_off")
    except Exception as e:
        print(f"[状态] 读插件开关失败: {e}")
    return rows


def _group_avatar(gid):
    """群头像（缓存 1 天）；取不到返回 None"""
    cache_dir = os.path.join(_data_dir(), "status_img", "avatars")
    path = os.path.join(cache_dir, f"{gid}.png")
    try:
        if os.path.isfile(path) and (time.time() - os.path.getmtime(path)) < 86400:
            return path
        os.makedirs(cache_dir, exist_ok=True)
        import requests
        r = requests.get(f"https://p.qlogo.cn/gh/{gid}/{gid}/100", timeout=6)
        if r.status_code == 200 and r.content:
            with open(path, "wb") as f:
                f.write(r.content)
            return path
    except Exception as e:
        print(f"[状态] 取群头像失败（用兜底）: {e}")
    return None


def _group_mode(gid):
    try:
        with open(os.path.join(_data_dir(), "persona_config.json"), encoding="utf-8") as f:
            pc = json.load(f)
    except Exception:
        return "normal"
    gm = (pc.get("group_chat_modes") or {}).get(str(gid))
    m = str(gm or pc.get("chat_mode") or "normal").strip().lower()
    return "pseudo" if m == "pseudo" else "normal"


def _chat_mode_desc(gid):
    try:
        with open(os.path.join(_data_dir(), "persona_config.json"), encoding="utf-8") as f:
            pc = json.load(f)
    except Exception:
        return ""
    gm = (pc.get("group_chat_modes") or {}).get(str(gid))
    m = str(gm or pc.get("chat_mode") or "normal").strip().lower()
    if m == "pseudo":
        return "🤖 AI 对话模式：伪人模式（会主动接话）"
    return "🤖 AI 对话模式：普通模式（只认 @ 与唤醒词）"


def _send_png(event, path):
    try:
        with open(path, "rb") as f:
            b64 = base64.b64encode(f.read()).decode()
        send_message(event, [{"type": "image", "data": {"file": "base64://" + b64}}])
        return True
    except Exception as e:
        print(f"[状态] 图片发送失败: {e}")
        return False
    finally:
        # 已读进内存并发出，临时 PNG 可以删了（审查 #5：避免 data/status_img 无限膨胀）
        try:
            _card.unlink_quiet(path)
        except Exception:
            pass


def _command_text(event):
    """从消息段里取纯文本（@ 段不算），并去掉前导 / 与空白——
    这样「@机器人 /#状态」「/ #状态」都能命中，而不是只认整条 raw_message 完全相等。"""
    segs = event.get("message") or []
    text = "".join(str((s.get("data") or {}).get("text") or "")
                   for s in segs if isinstance(s, dict) and s.get("type") == "text")
    if not text.strip():
        text = str(event.get("raw_message") or "")
    return text.strip().lstrip("/／").strip()


def try_handle(event):
    """命中 #状态 就处理并返回 True；否则 False（交回插件链）"""
    raw = _command_text(event)
    words = status_words()
    if raw not in words:
        return False
    if event.get("message_type") != "group":
        send_message(event, f"「{words[0]}」要在群里发哦（每个群的插件开关是独立的）")
        return True

    gid = str(event.get("group_id"))
    gname = ""
    try:
        from utils.log import get_group_name
        gname = get_group_name(event.get("group_id")) or ""
    except Exception:
        pass
    # 2026-12-04：统一走 utils.timeutil（北京时间），去掉"拿不到 tzdata 就退回机器本地"的分支
    from utils.timeutil import stamp as _tz_stamp
    now = _tz_stamp("%Y-%m-%d %H:%M")

    rows = _plugin_rows(gid)
    title = gname or f"群 {gid}"      # 标题只放群名（不写"群状态"字样）
    subtitle = f"群号 {gid} · {now}"
    try:
        path = _card.render_status(title, subtitle, rows, avatar=_group_avatar(gid),
                                   footer=f"{_cfg('BOT_NAME', '')} · 自动生成")
    except Exception as e:
        print(f"[状态] 渲染失败，回退纯文本: {e}")
        lines = [f"📋 {title}", f"群号 {gid}"]
        lines += ["  " * (1 if r.get("indent") else 0)
                  + f"{'🟢 开启' if r.get('on') else '⚪ 关闭'} {r.get('name')}"
                  + (f"（{r.get('label')}）" if r.get("label") else "")
                  for r in rows]
        send_message(event, "\n".join(lines))
        return True
    if not _send_png(event, path):
        lines = [f"📋 {title}"] + [f"{r.get('name')}：{'开启' if r.get('on') else '关闭'}" for r in rows]
        send_message(event, "\n".join(lines))
    print(f"[状态] 已发送群状态图（{len(rows)} 个插件）: {path}")
    return True
