"""指令文本提取（统一口径）。

背景：群里发「@机器人 /签到」「@依星 签到」时，`raw_message` 里会带
`[CQ:at,qq=...]` 或「@昵称 」前缀，直接拿 raw_message 跟指令词做
`==` / `startswith` 会**对不上**（`#状态` 就踩过这个坑）。

这里统一成：只取 message 里的 text 段（@ 段本身不算），去掉开头残留的
CQ at 码 / 「@昵称 」，再去掉前导 `/`（全角 `／` 也算）与空白。
"""

import re

_AT_CQ = re.compile(r"^(?:\[CQ:at,[^\]]+\]\s*)+")
_AT_NICK = re.compile(r"^@\S+\s*")


def command_text(event):
    """把一条消息压成"指令文本"；非文本消息返回空串。"""
    segs = event.get("message") or []
    text = "".join(
        str((s.get("data") or {}).get("text") or "")
        for s in segs
        if isinstance(s, dict) and s.get("type") == "text"
    )
    if not text.strip():
        text = str(event.get("raw_message") or "")
    text = _AT_CQ.sub("", text).strip()
    text = _AT_NICK.sub("", text).strip()
    return text.lstrip("/／").strip()
