"""OneBot 事件 → 本地规范事件（P2）。

《主程序改造计划书》§5/§6：入站先翻译成"本地类型"，再做主源判定与双源去重；
**插件契约不变** —— `dispatch` 时仍投影回 OneBot v11 dict（额外挂 `_canonical` 元信息）。

这一层只做纯计算（不落库、不分发），方便单测：
- `canonicalize(transport, event, self_ids=…, my_msg_ids=…)` → dict
- `is_at_me` / `is_reply_to_me`：按"我"的集合判定（NapCat 的 QQ、官方 bot_id/群内 QQ）
- `dedupe_key`：文本按 `(sid, uid, text)`；媒体按 `(sid, uid, modality, 段数)`。
  **key 不掺时间片** —— 时间接近与否由 `Deduper` 按"到达时间 + 窗口"判断，
  否则两端跨过 3 秒时间片边界时同一条消息会被拆成两条（2026-11-25 线上实测踩到）。

`core/store.py` 的 P1 入站规范化也复用这里（避免同一语义两份实现）。
"""

from __future__ import annotations

import hashlib
import time
from typing import Iterable, Optional

# 消息段 → modality（多个互斥形态 → mixed）
_SEG_MODALITY = {
    "image": "image",
    "mface": "sticker",
    "face": "sticker",
    "record": "voice",
    "video": "video",
    "file": "file",
    "json": "card",
    "markdown": "markdown",
    "forward": "forward",
    "location": "location",
    "contact": "contact",
}

TEXT_WINDOW_SEC = 3      # 两端到达同一条消息通常相差 0~1 秒；3 秒足够合并、又不会误并
MEDIA_WINDOW_SEC = 2


def _now() -> int:
    return int(time.time())


def segments_of(event: dict) -> list:
    msg = event.get("message")
    if isinstance(msg, list):
        return msg
    if isinstance(msg, str) and msg:
        return [{"type": "text", "data": {"text": msg}}]
    return []


def modality_of(segs: list) -> str:
    kinds = set()
    for seg in segs:
        if isinstance(seg, dict) and seg.get("type") in _SEG_MODALITY:
            kinds.add(_SEG_MODALITY[seg["type"]])
    if not kinds:
        return "text"
    if len(kinds) == 1:
        return next(iter(kinds))
    return "mixed"


def text_norm_of(segs: list) -> str:
    parts = []
    for seg in segs:
        if isinstance(seg, dict) and seg.get("type") == "text":
            parts.append(str((seg.get("data") or {}).get("text") or ""))
    return "".join(parts).strip()[:4000]


def reply_to_of(segs: list) -> Optional[str]:
    for seg in segs:
        if isinstance(seg, dict) and seg.get("type") == "reply":
            v = (seg.get("data") or {}).get("id")
            if v not in (None, ""):
                return str(v)
    return None


def target_of(event: dict) -> tuple[str, str]:
    """返回 (session_kind, target)。"""
    mt = event.get("message_type")
    if mt == "group" or (not mt and event.get("group_id")):
        return "group", str(event.get("group_id") or "")
    return "private", str(event.get("user_id") or "")


def sid_for(target: str) -> str:
    # 数字 = QQ 号/群号；非数字 = 官方 openid（绑定后会在 P2 归并成 qq:<群号>）
    return f"{'qq' if target.isdigit() else 'openid'}:{target}"


def uid_for(user_id) -> Optional[str]:
    if user_id in (None, ""):
        return None
    u = str(user_id)
    return f"{'qq' if u.isdigit() else 'openid'}:{u}"


def _at_ids(segs: list) -> set[str]:
    out = set()
    for seg in segs:
        if isinstance(seg, dict) and seg.get("type") == "at":
            data = seg.get("data") or {}
            v = data.get("qq") or data.get("user_id") or data.get("id")
            if v not in (None, ""):
                out.add(str(v))
    return out


def is_at_me(segs: list, self_ids: Iterable[str]) -> bool:
    ids = {str(x) for x in self_ids if str(x)}
    return bool(ids & _at_ids(segs))


def is_reply_to_me(segs: list, my_msg_ids: Iterable[str]) -> bool:
    mid = reply_to_of(segs)
    if not mid:
        return False
    return mid in {str(x) for x in my_msg_ids if str(x)}


def dedupe_key_for(ce: dict) -> str:
    """同一会话+同一发送者+同样内容的 key；时间窗口由 Deduper 判（不用时间片）。"""
    sid = ce.get("sid") or ""
    uid = ce.get("uid") or ""
    base = f"{sid}|{uid}"
    if ce.get("text_norm"):
        return hashlib.sha1(f"{base}|{ce['text_norm']}".encode()).hexdigest()
    # 媒体/卡片：没有文本时用 形态 + 段数（同一发送者短时间内两条同形态消息极少）
    return hashlib.sha1(
        f"{base}|{ce.get('modality')}|{len(ce.get('segments') or [])}".encode()).hexdigest()


def dedupe_window_for(ce: dict) -> float:
    """文本 3 秒 / 媒体 2 秒：两端到达同一逻辑消息通常相差 0~1 秒。"""
    return float(TEXT_WINDOW_SEC if ce.get("text_norm") else MEDIA_WINDOW_SEC)


def canonicalize(transport: str, event: dict, *,
                 self_ids: Iterable[str] = (), my_msg_ids: Iterable[str] = ()) -> dict:
    """OneBot 事件 → 扁平规范事件。不依赖网络/DB，纯函数。"""
    post_type = str(event.get("post_type") or "")
    direction = "out" if post_type == "message_sent" else "in"
    is_chat = post_type in ("message", "message_sent")
    segs = segments_of(event) if is_chat else []
    kind = "chat" if is_chat else "system"

    if is_chat:
        s_kind, target = target_of(event)
    elif event.get("group_id"):
        s_kind, target = "group", str(event.get("group_id"))
    else:
        s_kind, target = "private", str(event.get("user_id") or "")

    ts = int(event.get("time") or _now())
    mid = event.get("message_id")
    if is_chat and mid not in (None, ""):
        evt_id = f"msg:{mid}"
    else:
        base = f"{post_type or 'event'}:{ts}:{json_dumps(event)}"
        evt_id = f"{post_type or 'event'}:{ts}:{hashlib.sha1(base.encode('utf-8', 'replace')).hexdigest()[:12]}"

    ce = {
        "transport": transport,
        "event_id": evt_id,
        "direction": direction,
        "kind": kind,
        "sid": sid_for(target) if target else None,
        "transport_sid": target,
        "session_kind": s_kind,
        "uid": uid_for(event.get("user_id")),
        "display": str((event.get("sender") or {}).get("card")
                       or (event.get("sender") or {}).get("nickname") or "")[:64],
        "modality": modality_of(segs),
        "segments": segs,
        "text_norm": text_norm_of(segs),
        "reply_to": reply_to_of(segs),
        "is_at_me": is_at_me(segs, self_ids),
        "is_reply_to_me": is_reply_to_me(segs, my_msg_ids),
        "transport_msg_id": str(mid or ""),
        "payload": event,
        "ts": ts,
    }
    ce["dedupe_key"] = dedupe_key_for(ce) if kind == "chat" else None
    ce["dedupe_window"] = dedupe_window_for(ce) if kind == "chat" else 0.0
    return ce


def json_dumps(obj) -> str:
    import json
    try:
        return json.dumps(obj, ensure_ascii=False, default=str)
    except Exception:
        return str(obj)


def project(ce: dict, *, role: str = "primary", cid: Optional[str] = None) -> dict:
    """规范事件 → 插件看到的 OneBot dict（原始字段只增不删，元信息挂 `_canonical`）。"""
    event = ce.get("payload") or {}
    out = dict(event) if isinstance(event, dict) else {"raw": event}
    out["_canonical"] = {
        "transport": ce.get("transport"),
        "sid": ce.get("sid"),
        "uid": ce.get("uid"),
        "direction": ce.get("direction"),
        "dedupe_key": ce.get("dedupe_key"),
        "role": role,
        "cid": cid,
    }
    return out


def ensure_canonical(event: dict, transport: str, *, self_ids=(), mode: str = "") -> dict:
    """确保插件链看到的事件带 ``_canonical``（2026-12-30 P1-6）。

    双接入在线路径本来就走 Dispatcher.project() 注入；但纯官方/纯 NapCat 单通道
    直接调 handle_event，之前没有任何 ``_canonical``。这里统一补上：
    ``transport`` = 入站通道（official / napcat），``mode`` = 账号版本
    （dual / official / napcat）。不修改原 dict，返回副本。
    """
    if not isinstance(event, dict):
        return event
    meta = event.get("_canonical")
    if isinstance(meta, dict) and meta.get("transport"):
        if mode:
            meta.setdefault("mode", mode)
        return event
    try:
        ce = canonicalize(transport, event, self_ids=self_ids)
        out = project(ce)
        out["_canonical"]["mode"] = mode or transport
        return out
    except Exception:
        out = dict(event)
        out["_canonical"] = {"transport": transport, "sid": None, "uid": None,
                             "direction": "in", "mode": mode or transport}
        return out
