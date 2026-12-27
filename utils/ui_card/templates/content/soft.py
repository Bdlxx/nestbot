from utils.ui_card.canvas import Canvas
from utils.ui_card.registry import TemplateSpec


def _photo(c, source, x, y, w, h):
    if not c.image(source, x, y, w, h, radius=14):
        c.rounded_rect(x, y, w, h, radius=14, fill="#eef2f8")
        c.text(x + w / 2, y + h / 2, "暂无图片", anchor="mm", size=16, color="#637083")


def draw(data: dict) -> Canvas:
    cover = data.get("cover") is not None
    badge = data.get("cover_badge")
    tags = data.get("tags", [])
    author = data.get("author")
    images = data.get("images", [])
    y = 40
    h = (y + (396 if cover else 0) + 52 + (32 if data.get("subtitle") else 0)
         + 44 * ((len(tags) + 2) // 3) + (84 if author else 0)
         + (108 if data.get("body") else 0) + 144 * ((len(images) + 2) // 3)
         + (80 if data.get("footer") else 40))
    h = max(240, h)
    c = Canvas(height=h)
    c.rounded_rect(0, 0, 749, h - 1, radius=28, fill="#ffffff", outline="#dfe5ed")
    if cover:
        _photo(c, data["cover"], 44, y, 662, 372)
        y += 396
    reserve = 0
    if badge:
        width = min(192, c.measure_text(badge, size=17)[0] + 28)
        x, top = (690 - width, y - 74) if cover else (706 - width, y + 6)
        c.rounded_rect(x, top, width, 34, radius=10, fill="#223148")
        c.text(x + 14, top + 17, badge, anchor="lm", size=17, color="#ffffff", max_width=width - 26)
        if not cover:
            reserve = width + 16
    c.text(44, y + 22, data["title"], anchor="lm", size=34, bold=True, max_width=662 - reserve)
    y += 52
    if data.get("subtitle"):
        c.text(44, y + 10, data["subtitle"], anchor="lm", size=18, color="#637083", max_width=662)
        y += 32
    colors = {"accent": "#6841bc", "success": "#107452", "info": "#235baf", "warn": "#995508"}
    for i, tag in enumerate(tags):
        if i % 3 == 0:
            x = 44
        width = min(210, c.measure_text(tag["text"], size=17)[0] + 26)
        c.rounded_rect(x, y + 6, width, 32, radius=16, fill="#f3f5fa")
        c.text(x + 13, y + 22, tag["text"], size=17, anchor="lm", max_width=width - 24,
               color=colors.get(tag.get("kind"), "#637083"))
        x += width + 12
        if i % 3 == 2 or i == len(tags) - 1:
            y += 44
    if author:
        if not c.image(author.get("avatar"), 44, y + 14, 56, 56, radius=28):
            c.rounded_rect(44, y + 14, 56, 56, radius=28, fill="#eee8ff")
            c.text(72, y + 42, author["name"].strip()[0], anchor="mm", size=23, color="#6841bc")
        sub = author.get("subtitle")
        c.text(116, y + (28 if sub else 42), author["name"], anchor="lm", size=21,
               bold=True, max_width=590)
        if sub:
            c.text(116, y + 56, sub, anchor="lm", size=16, color="#637083", max_width=590)
        y += 84
    if data.get("body"):
        c.text(44, y + 8, data["body"], size=21, max_width=662, max_lines=3, color="#36465c")
        y += 108
    for i, source in enumerate(images):
        _photo(c, source, 44 + i % 3 * 224, y + 8, 214, 128)
        if i % 3 == 2 or i == len(images) - 1:
            y += 144
    if data.get("footer"):
        c.line(44, y + 12, 706, y + 12)
        c.text(44, y + 44, data["footer"], size=16, anchor="lm", color="#637083", max_width=662)
    return c


TEMPLATE = TemplateSpec(
    purpose="content", name="soft", display_name="柔彩图文", version="1.0.0",
    description="宽幅封面与作者署名，支持纯文字和多图摘要。", is_default=True, draw=draw,
    sample_data={
        "title": "清晨六点，山谷里的第一束光", "subtitle": "哔哩哔哩 · 12 月 27 日 09:30",
        "author": {"name": "林间拾光", "subtitle": "摄影创作者", "avatar": None},
        "cover": None, "cover_badge": "02:31", "images": [],
        "tags": [{"text": "自然风光", "kind": "info"}, {"text": "延时摄影", "kind": "accent"}],
        "body": "在山脊等了两个小时，云海终于露出一道缝。把从蓝调到日出的四十分钟，收进这段延时里。",
        "footer": "山野摄影社 · 每日精选",
    },
)
