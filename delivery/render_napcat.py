"""NapCat 侧的渲染：把本地段变成 OneBot v11 消息段。

NapCat 原生能发 text/image/record/video/file/forward/json；不认识的
`markdown` / `card` 在这里降级（planner 已经标了 degrade）。
"""

from __future__ import annotations

import base64
import os
import re
from io import BytesIO

_IMG = re.compile(r"!\[[^\]]*\]\(([^)]+)\)")
_LINK = re.compile(r"\[([^\]]+)\]\(([^)]+)\)")
_FENCE = re.compile(r"```[a-zA-Z0-9_+-]*\n?|```")


def markdown_to_text(md: str) -> str:
    """够用即可：去代码围栏/标题记号/粗斜体/链接，保留图片 URL。"""
    s = _FENCE.sub("", str(md or ""))
    # 官方素材引用（qqbot-media://）对 NapCat 无意义，整段图片都去掉，
    # 避免降级后把 qqbot-media://image/v1/... 原样发到群里。
    s = _IMG.sub("", s)
    s = re.sub(r"qqbot-media://[^\s)]+", "", s)
    s = _LINK.sub(lambda m: f"{m.group(1)} ({m.group(2)})", s)
    s = re.sub(r"(?m)^\s{0,3}#{1,6}\s*", "", s)
    s = re.sub(r"(?m)^\s*>\s?", "", s)
    s = s.replace("**", "").replace("__", "").replace("~~", "")
    s = re.sub(r"(?<!\*)\*(?!\*)", "", s)
    s = re.sub(r"\n{3,}", "\n\n", s)
    return s.strip()


def card_to_text(card) -> str:
    if not isinstance(card, dict):
        return str(card or "")
    lines = []
    title = card.get("title") or card.get("prompt") or ""
    desc = card.get("desc") or card.get("description") or ""
    url = card.get("jumpUrl") or card.get("url") or ""
    if title:
        lines.append(str(title))
    if desc:
        lines.append(str(desc))
    for item in card.get("lines") or []:
        lines.append(str(item))
    if url:
        lines.append(str(url))
    return "\n".join(lines).strip() or "（卡片）"


def _forward_summary(seg: dict) -> str:
    nodes = ((seg.get("data") or {}).get("messages") or [])
    texts = []
    for node in nodes[:3]:
        content = (node.get("data") or {}).get("content") or []
        for item in content:
            if item.get("type") == "text":
                texts.append(str((item.get("data") or {}).get("text") or ""))
    head = f"合并转发（{len(nodes)} 条）"
    return head + (("：" + " / ".join(t for t in texts if t)) if texts else "")


def summary_of(seg: dict) -> str:
    t = str(seg.get("type") or "")
    data = seg.get("data") or {}
    if t == "forward":
        return _forward_summary(seg)
    if t == "video":
        url = data.get("url") or data.get("file") or ""
        return f"视频：{url}" if url else "（视频）"
    if t == "file":
        return f"文件：{data.get('name') or data.get('file') or ''}"
    if t == "markdown":
        return markdown_to_text(data.get("content") or data.get("markdown") or "")
    if t in ("card", "json"):
        return card_to_text(data.get("card") if isinstance(data.get("card"), dict) else data)
    return ""


def _shrink_sticker(seg: dict) -> dict:
    """表情包缩到 QQ_STICKER_MAX_PX（默认 0（不缩放），0=不缩），返回新的 image 段。

    只在 NapCat 侧做：官方没有表情形态，图片尺寸由客户端决定。
    """
    try:
        side = int(os.environ.get("QQ_STICKER_MAX_PX") or 0)
    except Exception:
        side = 0
    if side <= 0:
        return seg
    data = seg.get("data") or {}
    f = str(data.get("file") or "")
    if not f.startswith("base64://"):
        return seg
    try:
        from PIL import Image
        raw = base64.b64decode(f[len("base64://"):])
        with Image.open(BytesIO(raw)) as im:
            im = im.convert("RGB")
            if max(im.size) <= side:
                return seg
            im.thumbnail((side, side), Image.LANCZOS)
        buf = BytesIO()
        im.save(buf, "JPEG", quality=90)
        out = dict(seg)
        out["data"] = dict(data)
        out["data"]["file"] = "base64://" + base64.b64encode(buf.getvalue()).decode()
        return out
    except Exception:
        return seg


def to_onebot(segments, *, degrade: str = "") -> list:
    out = []
    for seg in segments:
        if not isinstance(seg, dict):
            continue
        t = str(seg.get("type") or "")
        data = seg.get("data") or {}
        if degrade:
            text = summary_of(seg)
            if text:
                out.append({"type": "text", "data": {"text": text}})
            continue
        if t == "markdown":
            out.append({"type": "text", "data": {
                "text": markdown_to_text(data.get("content") or data.get("markdown") or "")}})
        elif t == "card":
            card = data.get("card") if isinstance(data.get("card"), dict) else data
            if isinstance(card, dict) and card.get("type") == "tuwen":
                out.append({"type": "json", "data": card})
            else:
                out.append({"type": "text", "data": {"text": card_to_text(card)}})
        elif t == "json":
            out.append(seg)
        elif t == "image" and data.get("sub_type") == 1:
            out.append(_shrink_sticker(seg))   # 表情包：缩到 QQ_STICKER_MAX_PX（默认 0（不缩放））
        else:
            out.append(seg)
    return out
