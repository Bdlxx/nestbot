"""官方侧渲染：官方原生吃 text/image/record/video/file/markdown/card/at，
合并转发与 NapCat 的原始 json 卡需要降级。实际发送由 `platforms/qq_official`
的 OneBot shim 完成（新增 markdown/card 段支持）。
"""

from __future__ import annotations

from delivery.render_napcat import card_to_text, summary_of, _shrink_sticker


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
        if t == "forward":
            text = summary_of(seg)
            out.append({"type": "text", "data": {"text": text}})
        elif t == "json":
            # 官方没有原始的 OneBot json 卡；能识别 tuwen 结构就按卡片发，否则文字摘要
            if isinstance(data.get("card"), dict) and data["card"].get("type") == "tuwen":
                out.append({"type": "card", "data": {"card": data["card"]}})
            else:
                out.append({"type": "text", "data": {"text": card_to_text(data)}})
        elif t == "markdown":
            out.append({"type": "markdown", "data": {
                "content": str(data.get("content") or data.get("markdown") or ""),
                "keyboard": data.get("keyboard"),
            }})
        elif t == "image" and data.get("sub_type") == 1:
            out.append(_shrink_sticker(seg))   # 表情包：官方当图片发，缩到 QQ_STICKER_MAX_PX（默认 140）
        else:
            out.append(seg)
    return out
