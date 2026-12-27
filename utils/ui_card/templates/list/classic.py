# -*- coding: utf-8 -*-
"""list 的 classic 模板：沿用旧 utils.model_card.render_model_list 的白卡版式。"""
from utils.ui_card.canvas import Canvas
from utils.ui_card.registry import TemplateSpec

W, H = 750, 1000
PAD = 44

_TAG_STYLE = {
    "success": ("#15803d", "#e9f8f0"),
    "info": ("#2563eb", "#eaf1ff"),
    "muted": ("#94a3b8", "#f2f4f8"),
    "warn": ("#b45309", "#fdf3e6"),
    "accent": ("#6841bc", "#f3ecff"),
}


def _tag(c, right, cy, text, kind):
    fg, bg = _TAG_STYLE.get(kind, _TAG_STYLE["muted"])
    tw = c.measure_text(str(text), size=14, bold=True)[0]
    w = min(150, tw + 22)
    h = 28
    x1 = right - w
    c.rounded_rect(x1, cy - h / 2, w, h, radius=14, fill=bg)
    c.text((x1 + right) / 2, cy, str(text), anchor="mm", size=14, bold=True,
           color=fg, max_width=w - 10)
    return x1


def draw(data: dict) -> Canvas:
    c = Canvas(width=W, height=H)
    c.rounded_rect(0, 0, W - 1, H - 1, radius=28, fill="#ffffff",
                   outline="#e6ebf3", outline_width=2)

    title = data.get("title") or "列表"
    subtitle = data.get("subtitle") or ""
    c.text(PAD, PAD + 6, title, size=32, bold=True, color="#1b2432",
           max_width=W - 2 * PAD)
    c.text(PAD, PAD + 54, subtitle, size=17, color="#5d6b7c",
           max_width=W - 2 * PAD)
    c.line(PAD, PAD + 100, W - PAD, PAD + 100, color="#eef1f6", width=2)

    top, bottom = PAD + 120, H - 92
    items = list(data.get("items") or [])
    fit = max(1, int((bottom - top) // 56))
    hidden = 0
    if len(items) > fit:
        hidden = len(items) - (fit - 1) if fit > 1 else len(items)
        items = items[: fit - 1] if fit > 1 else []
    slots = len(items) + (1 if hidden else 0)
    row_h = min((bottom - top) / max(1, slots), 98)

    for i, item in enumerate(items):
        cy = top + row_h * i + row_h / 2
        muted = bool(item.get("muted"))
        tags = item.get("tags") or []
        # 先把标签从右往左摆好，再给标题留 max_width
        tag_w = 0
        for t in tags:
            tw = min(150, c.measure_text(str(t.get("text") or ""), size=14, bold=True)[0] + 22)
            tag_w += tw + 8
        name_w = max(60, W - 2 * PAD - tag_w - 14)
        c.text(PAD, cy - 12, item.get("title") or "", anchor="lm", size=22,
               bold=True, color="#a8b3c1" if muted else "#243244",
               max_width=name_w)
        c.text(PAD, cy + 14, item.get("subtitle") or "", anchor="lm", size=15,
               color="#8b97a6", max_width=name_w)
        x = W - PAD
        for t in reversed(tags):
            x = _tag(c, x, cy, t.get("text") or "", t.get("kind") or "muted") - 8
        if i < slots - 1:
            c.line(PAD, cy + row_h / 2, W - PAD, cy + row_h / 2,
                   color="#f4f6fa", width=1)
    if hidden:
        cy = top + row_h * (len(items) + 0.5)
        c.text(W / 2, cy, f"… 还有 {hidden} 项未显示", anchor="mm", size=17,
               color="#94a3b8")
    c.text(W / 2, H - 46, data.get("footer") or "", anchor="mm", size=15,
           color="#8b97a6", max_width=W - 2 * PAD)
    return c


SAMPLE = {
    "title": "模型列表",
    "subtitle": "当前模型：Gemini 2.5 Flash",
    "items": [
        {"title": "Gemini 2.5 Flash", "subtitle": "gemini-2.5-flash",
         "tags": [{"text": "当前", "kind": "success"}, {"text": "识图", "kind": "info"}]},
        {"title": "DeepSeek Chat", "subtitle": "deepseek-chat",
         "tags": [{"text": "纯文本", "kind": "muted"}]},
        {"title": "GLM-4V-Flash", "subtitle": "glm-4v-flash",
         "tags": [{"text": "识图", "kind": "info"}, {"text": "已关闭", "kind": "warn"}],
         "muted": True},
    ],
    "footer": "依星 · 自动生成",
}

TEMPLATE = TemplateSpec(
    purpose="list", name="classic",
    display_name="经典列表卡",
    description="旧版白卡：标题 + 副标题 + 右侧状态标签。",
    version="1.0.0", is_default=True, sample_data=SAMPLE, draw=draw,
)
