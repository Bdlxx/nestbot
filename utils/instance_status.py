# -*- coding: utf-8 -*-
"""实例在线状态指令（`#在线状态` / `#实例状态`）。

数据来自 online-watch 服务写的 ``<home>/data/online_watch_state.json``（约 60s 一次）：
``instances[<qq>] = {framework, napcat, official, checked_at, offline_since, ...}``。
本模块只读它，不自己探测 systemd/HTTP。

输出：与 ``#状态`` 同风格的卡片图（utils.status_card.render_instance_status）；
渲染/发送失败（或没装 Pillow）时回退纯文本。
"""
from __future__ import annotations

import base64
import json
import os
import time

from utils.timeutil import fmt as _tz_fmt, stamp as _tz_stamp

DEFAULT_WORDS = ("#在线状态", "#实例状态")
STALE_AFTER = 180            # 秒：online-watch 60s 一次，3 次没更新就算过期

_MODE_LABELS = {"dual": "合并版", "official": "官方 QQ 版", "napcat": "普通 QQ 版"}
_STATE_MARK = {"on": "✅", "off": "❌", "unknown": "❔"}
_OVERALL_ICON = {"on": "🟢", "off": "🔴", "unknown": "⚪"}
_STATE_TEXT = {"on": "在线", "off": "离线", "unknown": "未知"}
_STATE_LABEL = {"on": "全部在线", "off": "有离线", "unknown": "未知"}


def _cfg(key, default=None):
    try:
        from utils.config import get_config
        return get_config(key, default)
    except Exception:
        return default


def command_words():
    """指令词：config 的 INSTANCE_STATUS_COMMAND（字符串或列表）优先，否则默认两个。"""
    w = _cfg("INSTANCE_STATUS_COMMAND", None)
    if isinstance(w, (list, tuple)):
        out = [str(x).strip() for x in w if str(x).strip()]
        if out:
            return out
    elif isinstance(w, str) and w.strip():
        return [w.strip()]
    return list(DEFAULT_WORDS)


def _command_text(event):
    """从消息段里取纯文本（@ 段不算），去掉前导 / 与空白。

    与 group_status._command_text 同规则：``@依星 /#在线状态``、``/ #在线状态`` 都能命中。
    """
    segs = event.get("message") or []
    text = "".join(str((s.get("data") or {}).get("text") or "")
                   for s in segs if isinstance(s, dict) and s.get("type") == "text")
    if not text.strip():
        text = str(event.get("raw_message") or "")
    return text.strip().lstrip("/／").strip()


def _home():
    """公共 home（含各实例目录与 data/）：优先 ASTERCORE_HOME；否则从 __file__ 往上找。"""
    env = os.environ.get("ASTERCORE_HOME")
    if env:
        return env
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))   # 实例目录 / 仓库根
    if os.path.isfile(os.path.join(here, "config.json")):
        return os.path.dirname(here)                                   # 实例目录的上级 = home
    return here


def _discover(home):
    """扫 home（新布局：home/accounts/<QQ>/）下带 config.json 的目录（跳过 RETIRED）。

    返回 [{qq,name,mode,dir,cfg}]；也兼容旧布局（home 下直接是 <QQ>/ 目录）。
    """
    out = []
    bases = []
    acc = os.path.join(home, "accounts")
    if os.path.isdir(acc):
        bases.append(acc)
    bases.append(home)
    names = []
    for base in bases:
      try:
        for nm in sorted(os.listdir(base)):
            d = os.path.join(base, nm)
            if d not in [x[0] for x in names]:
                names.append((d, nm))
      except Exception:
        pass
    stopped = set()
    try:
        with open(os.path.join(home, "data", "account_state.json"), encoding="utf-8") as f:
            stopped = {str(x) for x in (json.load(f) or {}).get("stopped") or []}
    except Exception:
        stopped = set()
    for d, nm in names:
        if False:
            pass
        cfgp = os.path.join(d, "config.json")
        if not os.path.isfile(cfgp):
            continue
        try:
            with open(cfgp, encoding="utf-8") as f:
                cfg = json.load(f) or {}
        except Exception:
            continue
        if not isinstance(cfg, dict) or cfg.get("RETIRED") or cfg.get("DISABLED"):
            continue
        qq = str(cfg.get("BOT_QQ") or nm)
        if qq in stopped or str(nm) in stopped:
            continue        # 用户主动停止 → 不列成「未知」
        name = str(cfg.get("BOT_NAME") or nm)
        platform = str(cfg.get("PLATFORM") or "")
        tr = cfg.get("TRANSPORTS") or []
        dual = isinstance(tr, (list, tuple)) and "official" in [str(x) for x in tr]
        mode = "official" if platform == "qq_official" else ("dual" if dual else "napcat")
        out.append({"qq": qq, "name": name, "mode": mode, "dir": d, "cfg": cfg})
    out.sort(key=lambda x: (0, int(x["qq"])) if str(x["qq"]).isdigit() else (1, str(x["qq"])))
    return out


def _as_list(v):
    if isinstance(v, (list, tuple, set)):
        return [str(x).strip() for x in v]
    if v in (None, ""):
        return []
    return [str(v).strip()]


def is_operator(event, home=None):
    """主人/管理员：任一实例的 MASTER_QQ / ADMIN_QQ 里有这个人（老实例回退 wordlib admins）。"""
    try:
        from utils.napcat_login import is_master_event
        if is_master_event(event):
            return True
    except Exception:
        pass
    cands = set()
    u = str(event.get("user_id") or "").strip()
    if u:
        cands.add(u)
    meta = event.get("_qq_official")
    if isinstance(meta, dict):
        o = str(meta.get("user_openid") or "").strip()
        if o:
            cands.add(o)
    if not cands:
        return False
    h = home or _home()
    for inst in _discover(h):
        cfg = inst["cfg"]
        masters = set(_as_list(cfg.get("MASTER_QQ")))
        admins = set(_as_list(cfg.get("ADMIN_QQ")))
        if cands & (masters | admins):
            return True
        if not admins:                       # 老实例：管理员只在词库 admins 里配过
            try:
                with open(os.path.join(inst["dir"], "data", "wordlib_config.json"),
                          encoding="utf-8") as f:
                    wl = json.load(f) or {}
                if cands & set(_as_list(wl.get("admins"))):
                    return True
            except Exception:
                pass
    return False


def _state(raw):
    """online_watch 的 True/False/缺省 → 'on'/'off'/'unknown'。"""
    if raw is True:
        return "on"
    if raw is False:
        return "off"
    return "unknown"


def _age_text(age):
    if age is None:
        return "无数据"
    age = max(0, int(age))
    if age < 60:
        return f"{age} 秒前"
    if age < 3600:
        return f"{age // 60} 分钟前"
    if age < 86400:
        return f"{age // 3600} 小时前"
    return f"{age // 86400} 天前"


def _fmt_dur(sec):
    sec = max(0, int(sec))
    if sec < 60:
        return f"{sec} 秒"
    if sec < 3600:
        return f"{sec // 60} 分钟"
    if sec < 86400:
        return f"{sec // 3600} 小时"
    d, h = divmod(sec // 3600, 24)
    return f"{d} 天" + (f" {h} 小时" if h else "")


def collect_overview(home=None, now=None):
    """汇总所有实例的在线状态（只读 online_watch_state.json）。"""
    h = home or _home()
    now = time.time() if now is None else float(now)
    insts = _discover(h)
    raw_instances, updated = {}, 0
    try:
        with open(os.path.join(h, "data", "online_watch_state.json"), encoding="utf-8") as f:
            st = json.load(f) or {}
        if isinstance(st, dict):
            raw_instances = st.get("instances") if isinstance(st.get("instances"), dict) else {}
            try:
                updated = int(st.get("updated_at") or 0)
            except Exception:
                updated = 0
    except Exception:
        raw_instances, updated = {}, 0

    age = int(now - updated) if updated else None
    stale = (not updated) or age > STALE_AFTER
    out = []
    for it in insts:
        raw = raw_instances.get(it["qq"]) or {}
        if not isinstance(raw, dict):
            raw = {}
        off = raw.get("offline_since") or {}
        offline_for = {}
        if isinstance(off, dict):
            for k, ts in off.items():
                try:
                    offline_for[str(k)] = max(0, int(now - float(ts)))
                except Exception:
                    pass
        out.append({
            "qq": it["qq"], "name": it["name"], "mode": it["mode"],
            "framework": raw.get("framework"),
            "napcat": raw.get("napcat"),
            "official": raw.get("official") if it["mode"] in ("dual", "official") else None,
            "checked_at": raw.get("checked_at"),
            "offline_for": offline_for,
            "has_state": bool(raw),
        })
    return {"updated_at": updated, "age": age, "stale": stale, "instances": out}


def build_card_model(ov):
    """overview → 卡片/文本共用的数据模型。"""
    updated = ov.get("updated_at") or 0
    age = ov.get("age")
    blocks = []
    for it in ov.get("instances") or []:
        mode = it.get("mode") or "napcat"
        chips = [{"label": "框架", "state": _state(it.get("framework"))},
                 {"label": "NapCat", "state": _state(it.get("napcat"))}]
        vals = [it.get("framework"), it.get("napcat")]
        if mode in ("dual", "official"):
            chips.append({"label": "官方", "state": _state(it.get("official"))})
            vals.append(it.get("official"))
        if not it.get("has_state"):
            overall = "unknown"
        elif any(v is False for v in vals):
            overall = "off"
        elif all(v is True for v in vals):
            overall = "on"
        else:
            overall = "unknown"
        notes = []
        for kind, label in (("framework", "框架"), ("napcat", "NapCat"), ("official", "官方")):
            if it.get(kind) is False:
                sec = (it.get("offline_for") or {}).get(kind)
                if sec is not None:
                    notes.append(f"{label} 已离线 {_fmt_dur(sec)}")
        blocks.append({
            "name": it.get("name") or it.get("qq") or "",
            "sub": f"{it.get('qq')} · {_MODE_LABELS.get(mode, mode)}",
            "qq": it.get("qq") or "",
            "mode": mode,
            "chips": chips,
            "overall": overall,
            "state_label": _STATE_LABEL[overall],
            "note": "；".join(notes),
        })
    if not updated:
        warn = "在线状态数据不可用（online-watch 还没写状态）"
    elif ov.get("stale"):
        warn = f"状态数据已过期 {_age_text(age)}（online-watch 可能停了）"
    else:
        warn = ""
    bot = str(_cfg("BOT_NAME", "") or "").strip()
    return {
        "title": "实例在线状态",
        "subtitle": (f"{_tz_fmt(updated, '%m-%d %H:%M:%S')} 更新 · {_age_text(age)}"
                     if updated else _tz_stamp("%m-%d %H:%M:%S")),
        "blocks": blocks,
        "warn": warn,
        "footer": f"{bot} · 自动生成" if bot else "自动生成",
    }


def format_text(ov):
    """纯文本回退版（卡片渲染/发送失败时用）。"""
    model = build_card_model(ov)
    lines = [f"📡 {model['title']} · {model['subtitle']}"]
    for b in model["blocks"]:
        icon = _OVERALL_ICON.get(b["overall"], "⚪")
        lines.append(f"{icon} {b['name']} {b['sub']}")
        parts = [f"{c['label']} {_STATE_MARK.get(c['state'], '❔')}" for c in b["chips"]]
        tail = f"（{b['note']}）" if b["note"] else ""
        lines.append("    " + "  ".join(parts) + tail)
    if model["warn"]:
        lines.append("⚠️ " + model["warn"])
    return "\n".join(lines)


def _render(ov):
    """渲染卡片图；PIL 缺失时抛异常（由 try_handle 回退文本）。"""
    from utils import status_card
    return status_card.render_instance_status(build_card_model(ov))


def _send_png(event, path):
    try:
        with open(path, "rb") as f:
            b64 = base64.b64encode(f.read()).decode()
        from utils.api import send_message
        send_message(event, [{"type": "image", "data": {"file": "base64://" + b64}}])
        return True
    except Exception as e:
        print(f"[在线状态] 图片发送失败: {e}")
        return False
    finally:
        # 已读进内存并发出，临时 PNG 可以删了（审查 #5）
        try:
            from utils.status_card import unlink_quiet
            unlink_quiet(path)
        except Exception:
            pass


def try_handle(event):
    """命中 #在线状态 就处理并返回 True；否则 False（交回插件链）。"""
    raw = _command_text(event)
    words = command_words()
    if raw not in words:
        return False
    try:
        from utils.api import send_message
        if not is_operator(event):
            send_message(event, f"「{words[0]}」仅主人/管理员可用。")
            return True
        ov = collect_overview()
        path = ""
        try:
            path = _render(ov)
        except Exception as e:
            print(f"[在线状态] 渲染失败，回退文本: {e}")
        if path and _send_png(event, path):
            return True
        send_message(event, format_text(ov))
    except Exception as e:
        print(f"[在线状态] 处理失败: {type(e).__name__}: {e}")
        try:
            from utils.api import send_message as _sm
            _sm(event, f"读取实例状态失败: {type(e).__name__}: {e}")
        except Exception:
            pass
    return True
