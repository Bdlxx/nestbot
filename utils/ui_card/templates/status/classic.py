"""经典状态卡：开关、实例和混合视图共用页眉、告警与高度预算。"""
from utils.ui_card.canvas import Canvas
from utils.ui_card.registry import TemplateSpec


def _state(value):
    if value == "on":
        return "在线", "#11734e", "#e3f7ed"
    if value == "off":
        return "离线", "#b22e40", "#ffebee"
    return "未知", "#59697e", "#eff2f6"


def _header(c, data, rows, sections):
    title = data["title"]
    if not c.image(data.get("avatar"), 44, 40, 84, 84, radius=22):
        c.rounded_rect(44, 40, 84, 84, radius=22, fill="#eaf2ff")
        c.text(86, 82, (title.strip() or "群")[0], anchor="mm", size=36, bold=True, color="#3167bb")
    sub = data.get("subtitle")
    c.text(152, 62 if sub else 82, title, anchor="lm", size=32, bold=True, max_width=396)
    if sub:
        c.text(152, 106, sub, anchor="lm", size=17, color="#607086", max_width=554)
    if rows:
        count = sum(row["on"] for row in rows)
        summary = f"已开启 {count}/{len(rows)}"
    else:
        count = sum(s.get("overall") == "on" for s in sections)
        summary = f"在线 {count}/{len(sections)}"
    c.text(706, 62 if sub else 82, summary, anchor="rm", size=18, bold=True,
           color="#52657e", max_width=142)
    c.line(44, 156, 706, 156, color="#dfe5ed", width=2)
    c.rect(44, 155, 56, 4, fill="#3167bb")


def _row(c, mid, row):
    child = row.get("indent")
    mode = row.get("kind") == "mode"
    on = row["on"]
    x = 80 if child else 44
    if child:
        c.line(54, mid - 10, 54, mid, color="#b8c5d6", width=2)
        c.line(54, mid, 66, mid, color="#b8c5d6", width=2)
    label = row.get("label")
    right = 616
    if label:
        width = min(220, c.measure_text(label, size=17)[0] + 24)
        c.rounded_rect(right - width, mid - 16, width, 32, radius=9,
                       fill="#f3ecff" if mode else "#eff2f6")
        c.text(right - width / 2, mid, label, anchor="mm", size=17, max_width=width - 20,
               color="#6841bc" if mode else "#59697e")
        right -= width + 20
    command = row.get("command")
    available = right - x
    reserve = min(available // 2, c.measure_text(f"({command})", size=17)[0] + 18) if command else 0
    width, _ = c.text(x, mid, row["name"], size=20 if child else 23, anchor="lm",
                      max_width=available - reserve, color="#586a80" if child or not on else "#1b293d")
    if command:
        c.text(x + width + 16, mid, f"({command})", size=17, anchor="lm",
               color="#8290a3", max_width=available - width - 16)
    active = "#7951ce" if mode else "#159764"
    c.rounded_rect(640, mid - 18, 66, 36, radius=18, fill=active if on else "#bec9d6")
    c.rounded_rect(674 if on else 644, mid - 14, 28, 28, radius=14, fill="#ffffff")


def _section_layout(sec, expanded):
    chips = sec.get("chips", [])
    cols = 1 if expanded else min(3, max(1, len(chips)))
    step = 100 if expanded else 56
    # Keep a bounded section even when a producer supplies hundreds of channels.
    shown = min(len(chips), 6 if expanded else 12)
    head = (140 if expanded else 104) if sec.get("sub") else (112 if expanded else 80)
    height = head + step * ((shown + cols - 1) // cols)
    if shown < len(chips):
        height += 40
    if sec.get("note"):
        height += 40
    return height + 16, head, cols, step, shown


def _section(c, y, sec, layout):
    _, head, cols, step, shown = layout
    expanded = step == 100
    mid = y + (56 if expanded else 40)
    state, fg, bg = _state(sec.get("overall"))
    label = sec.get("state_label") or state
    width = min(224, c.measure_text(label, size=17, bold=True)[0] + 32)
    c.rounded_rect(706 - width, mid - 18, width, 36, radius=18, fill=bg)
    c.text(706 - width / 2, mid, label, anchor="mm", size=17, bold=True,
           max_width=width - 28, color=fg)
    c.text(44, mid, sec["name"], size=28 if expanded else 25, bold=True,
           anchor="lm", max_width=642 - width)
    if sec.get("sub"):
        c.text(44, mid + 36, sec["sub"], anchor="lm", size=17, color="#607086", max_width=662)
    y += head
    chips = sec.get("chips", [])
    w = (662 - 12 * (cols - 1)) // cols
    for i, chip in enumerate(chips[:shown]):
        x = 44 + i % cols * (w + 12)
        cy = y + i // cols * step + step // 2
        state, fg, bg = _state(chip.get("state"))
        if expanded:
            c.line(44, cy - step // 2, 706, cy - step // 2)
            c.text(44, cy, chip["label"], size=22, anchor="lm", max_width=510)
            c.rounded_rect(622, cy - 19, 84, 38, radius=10, fill=bg)
            c.text(664, cy, state, size=18, anchor="mm", color=fg, bold=True)
        else:
            c.rounded_rect(x, cy - 22, w, 44, radius=10, fill=bg)
            c.text(x + 14, cy, chip["label"], size=17, anchor="lm", max_width=w - 84, color=fg)
            c.text(x + w - 14, cy, state, size=17, anchor="rm", color=fg, bold=True)
    y += step * ((shown + cols - 1) // cols)
    if shown < len(chips):
        c.text(44, y + 20, f"还有 {len(chips) - shown} 个通道未显示", anchor="lm", size=16, color="#607086")
        y += 40
    if sec.get("note"):
        c.text(44, y + 20, sec["note"], anchor="lm", size=17, color="#99540b", max_width=662)


def draw(data: dict) -> Canvas:
    rows = data.get("rows", [])
    sections = data.get("sections", [])
    warn, footer = data.get("warn"), data.get("footer")
    y = 156
    tail = (80 if warn else 0) + (76 if footer else 28)
    budget = 4096 - y - tail
    row_h = 76 if len(rows) <= 10 else 64
    expanded = not rows and len(sections) == 1
    # In mixed mode reserve at least one section and space for an overflow count.
    first = _section_layout(sections[0], expanded)[0] if sections else 0
    n = min(len(rows), (budget - first) // row_h)
    if n < len(rows):
        n = (budget - first - 56) // row_h
    used = n * row_h
    layouts = []
    for i, sec in enumerate(sections):
        layout = _section_layout(sec, expanded)
        reserve = 56 if n < len(rows) or i + 1 < len(sections) else 0
        if used + layout[0] + reserve > budget:
            break
        layouts.append(layout)
        used += layout[0]
    hidden = len(rows) - n + len(sections) - len(layouts)
    h = max(1000 if sections and not rows else 240, y + used + (56 if hidden else 0) + tail)
    c = Canvas(width=750, height=h)
    c.rounded_rect(0, 0, 749, h - 1, radius=28, fill="#ffffff", outline="#dfe5ed", outline_width=2)
    _header(c, data, rows, sections)
    for i, row in enumerate(rows[:n]):
        if i:
            c.line(44, y, 706, y)
        _row(c, y + row_h // 2, row)
        y += row_h
    for i, layout in enumerate(layouts):
        if i or n:
            c.line(44, y, 706, y, color="#dfe5ed", width=2)
        _section(c, y, sections[i], layout)
        y += layout[0]
    if hidden:
        c.text(375, y + 28, f"还有 {hidden} 项未显示", anchor="mm", color="#607086")
        y += 56
    if warn:
        c.rounded_rect(44, y + 12, 662, 56, radius=10, fill="#fff3df")
        c.text(60, y + 40, warn, anchor="lm", size=17, color="#99540b", max_width=630)
    if footer:
        c.line(44, h - 76, 706, h - 76, color="#dfe5ed")
        c.text(375, h - 40, footer, anchor="mm", size=16, color="#68778b", max_width=662)
    return c


SAMPLE = {
    "title": "依星交流群",
    "subtitle": "群号 315471269 · 2026-12-27 10:00",
    "avatar": None,
    "rows": [
        {"name": "词库", "on": True, "kind": "on", "command": "开启/关闭词库"},
        {"name": "AI 对话", "on": True, "kind": "mode", "label": "伪人", "command": "开启/关闭AI对话"},
        {"name": "视频解析", "on": True, "kind": "on", "command": "开启/关闭视频解析"},
        {"name": "点歌", "on": True, "kind": "on", "command": "开启/关闭点歌"},
        {"name": "B 站推送", "on": True, "kind": "on", "command": "开启/关闭B站推送"},
        {"name": "JM 下载", "on": False, "kind": "on", "command": "开启/关闭jm下载"},
        {"name": "结婚", "on": False, "kind": "on", "command": "开启/关闭结婚"},
    ],
    "sections": [],
    "warn": "",
    "footer": "依星 · 自动生成",
}

TEMPLATE = TemplateSpec(
    purpose="status", name="classic",
    display_name="经典状态卡",
    description="经典白卡：开关统计、实例通道与告警，支持混合展示。",
    version="1.0.1", is_default=True, sample_data=SAMPLE, draw=draw,
)
