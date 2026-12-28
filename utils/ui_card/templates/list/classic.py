"""经典列表：标题与标签分栏，长标签移到独立一行。"""
from utils.ui_card.canvas import Canvas
from utils.ui_card.registry import TemplateSpec


def _tags(c, item):
    tags = []
    for tag in item.get("tags", []):
        text = tag["text"]
        width = min(156, c.measure_text(text, size=16, bold=True)[0] + 24)
        tags.append((text, tag.get("kind"), width))
    return tags


def _row(c, y, item, tags, stacked, height):
    palette = {
        "success": ("#11734e", "#e3f7ed"), "info": ("#235eb4", "#eaf2ff"),
        "warn": ("#99540b", "#fff1dd"), "accent": ("#6841bc", "#f3ecff"),
        "muted": ("#59697e", "#eff2f6"),
    }
    muted = item.get("muted")
    mid = y + (height - (44 if stacked else 0)) // 2
    right = 706
    for text, kind, width in reversed(tags):
        cy = y + height - 34 if stacked else mid
        fg, bg = palette.get(kind, palette["muted"])
        if muted and kind != "warn":
            fg, bg = palette["muted"]
        c.rounded_rect(right - width, cy - 16, width, 32, radius=9, fill=bg)
        c.text(right - width / 2, cy, text, anchor="mm", size=16, bold=True,
               color=fg, max_width=width - 20)
        right -= width + 8
    width = 662 if stacked or not tags else right - 44 - 12
    sub = item.get("subtitle")
    c.text(44, mid - 15 if sub else mid, item["title"], anchor="lm", size=24,
           bold=True, color="#8692a3" if muted else "#1b293d", max_width=width)
    if sub:
        c.text(44, mid + 17, sub, anchor="lm", size=17, max_width=width,
               color="#8692a3" if muted else "#607086")


def draw(data: dict) -> Canvas:
    items = data.get("items", [])
    y = 144 if data.get("subtitle") else 112
    tail = 76 if data.get("footer") else 28
    measure = Canvas(height=240)
    rows = []
    end = y
    for i, item in enumerate(items):
        tags = _tags(measure, item)
        stacked = sum(w + 8 for _, _, w in tags) > 340
        height = (104 if item.get("subtitle") else 80) + (44 if stacked else 0)
        if end + height + tail + (56 if i + 1 < len(items) else 0) > 4096:
            break
        rows.append((item, tags, stacked, height))
        end += height
    hidden = len(items) - len(rows)
    h = max(240, end + (56 if hidden else 0) + tail)
    c = Canvas(width=750, height=h)
    c.rounded_rect(0, 0, 749, h - 1, radius=28, fill="#ffffff", outline="#dfe5ed", outline_width=2)
    c.text(44, 60, data["title"], size=34, bold=True, anchor="lm", max_width=510)
    c.text(706, 60, f"共 {len(items)} 项", size=18, anchor="rm", color="#52657e", max_width=132)
    if data.get("subtitle"):
        c.text(44, 104, data["subtitle"], size=19, color="#607086", anchor="lm", max_width=662)
    c.line(44, y, 706, y, color="#dfe5ed", width=2)
    c.rect(44, y - 1, 56, 4, fill="#3167bb")
    for i, row in enumerate(rows):
        if i:
            c.line(44, y, 706, y)
        _row(c, y, *row)
        y += row[-1]
    if hidden:
        c.text(375, y + 28, f"还有 {hidden} 项未显示", anchor="mm", color="#607086")
    if data.get("footer"):
        c.line(44, h - 76, 706, h - 76, color="#dfe5ed")
        c.text(375, h - 40, data["footer"], anchor="mm", size=16, color="#68778b", max_width=662)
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
    description="经典白卡：双行条目、右侧语义标签，长标签自动分行。",
    version="1.0.1", is_default=True, sample_data=SAMPLE, draw=draw,
)
