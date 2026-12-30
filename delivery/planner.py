"""能力路由：一条消息 → 若干投递段（谁发、降级还是拒绝）。

规则（计划书 §7.3/§7.4）：
- **硬需求**（NapCat 优先）：`forward`——官方没有合并转发；没有可用 transport 时降级摘要。
- **按大小分流**：`video` / `file` 在官方富媒体软限制以内（视频 30MB / 文件 200MB）走官方，
  超限或拿不到大小走 NapCat（用户 2026-12-01 要求；官方超软限会被降级成"文件"，形态就变了）。
- **软降级**：`markdown` / `card` 官方原生支持；只有 NapCat 时降级成纯文本/JSON。
- 其余（text / image / at / reply / record / face）按 `order` 选第一个支持的主源。
- 连续同 transport 的段合并；跨 transport 的段由 router 之间隔 1–2 秒。
"""

from __future__ import annotations

from dataclasses import dataclass, field
import os
from typing import Iterable, Optional

from transports.base import Capabilities

HARD = ("forward",)
# 官方富媒体**软限制**（超过软限会被降级成"文件"，形态就变了，所以按软限判断）
# 文档：图片 20MB / 视频 30MB / 语音 20MB / 文件 200MB（硬限统一 200MB）
OFFICIAL_MEDIA_SOFT = {"image": 20 << 20, "video": 30 << 20, "voice": 20 << 20, "file": 200 << 20}
RICH = ("markdown", "card", "json")


@dataclass
class PlanPart:
    transport: str
    segments: list
    degrade: str = ""      # "" | "text" | "summary"
    reason: str = ""

    def as_dict(self) -> dict:
        return {"transport": self.transport, "count": len(self.segments),
                "degrade": self.degrade, "reason": self.reason}


def normalize(message) -> list:
    if isinstance(message, list):
        return [s for s in message if isinstance(s, dict)]
    if isinstance(message, str):
        return [{"type": "text", "data": {"text": message}}]
    return []


# 消息段类型 → Capabilities 能力名（两者不是一一同名：record→voice、json→card_tuwen…）
_FEATURE_ALIAS = {
    "record": "voice",
    "json": "card_tuwen",
    "card": "card_tuwen",
    "face": "text",
    "at": "text",
    "reply": "quote",
    "markdown": "markdown",
}


def _supports(caps: Optional[Capabilities], kind: str) -> bool:
    if caps is None:
        return kind == "text"
    return caps.supports(_FEATURE_ALIAS.get(kind, kind))


def _seg_size(seg) -> Optional[int]:
    """尽力估算媒体段字节数；拿不到返回 None（拿不到就按"超限"处理走 NapCat，宁稳不翻车）。"""
    data = (seg or {}).get("data") or {}
    raw = str(data.get("file") or data.get("path") or data.get("url") or "")
    if raw.startswith("file://"):
        raw = raw[len("file://"):]
    if raw.startswith("base64://"):
        try:
            return int(len(raw) * 3 / 4)
        except Exception:
            return None
    if raw.startswith(("http://", "https://")):
        for k in ("size", "file_size"):
            try:
                v = int(data.get(k) or 0)
                if v:
                    return v
            except Exception:
                pass
        return None
    # 插件写的是 NapCat 容器路径，按 NAPCAT_CACHE_HOST 映射回宿主机再 stat
    if raw.startswith("/app/cache/images/"):
        try:
            from utils.config import get_config
            base = str(get_config("NAPCAT_CACHE_HOST", "") or "").strip()
            if base:
                raw = os.path.join(base, raw[len("/app/cache/images/"):])
        except Exception:
            pass
    try:
        return os.path.getsize(os.path.expanduser(raw)) if raw else None
    except Exception:
        return None


def _route(kind: str, order: list[str], caps: dict, seg=None,
           napcat_in_group=None) -> tuple[str, str, str]:
    """返回 (transport, degrade, reason)。"""
    if not order:
        return "", "skip", "no-transport"

    if kind in ("video", "file"):
        limit = OFFICIAL_MEDIA_SOFT.get(kind)
        size = _seg_size(seg) if seg is not None else None
        napcat_ok = "napcat" in order and _supports(caps.get("napcat"), kind)
        # NapCat 在群里（或状态未知）时优先 NapCat：官方上传实测很慢会超时
        # （2026-12-01：12.8MB 视频官方上传 121.7s 超时失败，NapCat 0.0s 成功）。
        # 只有**确认 NapCat 不在这个群**时，才按官方软限走官方视频/文件。
        if napcat_ok and napcat_in_group is not False:
            return "napcat", "", "napcat-in-group"
        if (size is not None and limit and size <= limit and "official" in order
                and _supports(caps.get("official"), kind)):
            return "official", "", f"official-media<={limit // (1 << 20)}MB"
        if napcat_ok:
            return "napcat", "", "over-limit"
        return order[0], "summary", f"unsupported:{kind}"

    if kind in HARD:
        # 硬需求只走非官方 transport（计划书 §7.3：官方没有/限制太多）；
        # 官方单发时按 fallback 降级成文字摘要，不硬发视频/文件。
        for t in order:
            if t != "official" and _supports(caps.get(t), kind):
                return t, "", "hard"
        return order[0], "summary", f"unsupported:{kind}"

    if kind == "markdown":
        if "official" in order and _supports(caps.get("official"), "markdown"):
            return "official", "", "native-markdown"
        return order[0], "text", "markdown->text"

    if kind == "sticker":
        # 表情包：优先官方（普通图片，发送前缩到 QQ_STICKER_MAX_PX）；官方不在时才给 NapCat。
        for t in order:
            if _supports(caps.get(t), "image"):
                return t, "", "sticker->image"
        return order[0], "", "sticker->image"

    if kind == "json":
        # OneBot json 段只有 NapCat 能原样发（QQ 音乐 Ark）；官方侧只会被降级成文字。
        for t in order:
            if t != "official" and _supports(caps.get(t), "card_tuwen"):
                return t, "", "native-json"
        return order[0], "text", "json->text"

    if kind == "card":
        for t in order:
            if _supports(caps.get(t), kind):
                return t, "", "native-card"
        return order[0], "text", "card->text"

    for t in order:
        if _supports(caps.get(t), kind):
            return t, "", ""
    return order[0], "text", f"unsupported:{kind}"


def plan(segments, capabilities: dict, *, order: Iterable[str] = ("official", "napcat"),
         allow_degrade: bool = True, napcat_in_group=None) -> list[PlanPart]:
    """把一条消息拆成按顺序发送的段；`allow_degrade=False` 时丢弃不可发的段。"""
    segs = normalize(segments)
    order = [str(t) for t in order if str(t) in capabilities]
    parts: list[PlanPart] = []
    for seg in segs:
        kind = str(seg.get("type") or "")
        if kind == "image" and (seg.get("data") or {}).get("sub_type") == 1:
            kind = "sticker"   # 表情包：优先 NapCat（有 QQ 表情形态），官方只能当图片
        transport, degrade, reason = _route(kind, order, capabilities, seg, napcat_in_group)
        if not transport or (degrade == "skip" and not allow_degrade):
            continue
        if degrade and not allow_degrade:
            continue
        if parts and parts[-1].transport == transport and parts[-1].degrade == degrade:
            parts[-1].segments.append(seg)
            if reason and reason not in parts[-1].reason:
                parts[-1].reason = (parts[-1].reason + "," + reason).strip(",")
        else:
            parts.append(PlanPart(transport=transport, segments=[seg],
                                  degrade=degrade, reason=reason))
    return parts
