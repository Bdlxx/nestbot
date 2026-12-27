# -*- coding: utf-8 -*-
"""status 的 classic 模板：沿用旧 utils.status_card 的白卡版式。

- 只有 rows：复刻旧 ``render_status``（群插件开关行 + 药丸开关）。
- 只有 sections：复刻旧 ``render_instance_status``（在线状态块 + 三通道胶囊）。
- 两者都有：旧的两种卡本来不会混在一张里；这里用同套颜色做一个简化的
  自动高度混合版（先 rows 再 sections），保证字段都能看到、不越界。
"""
from utils.ui_card.canvas import Canvas
from utils.ui_card.registry import TemplateSpec

W, H = 750, 1000
PAD = 44
M = 40
STATE_TXT = {"on": "在线", "off": "离线", "unknown": "未知"}


def _switch(c, right, cy, on, color):
    x1 = right - 76
    y1 = cy - 20
    c.rounded_rect(x1, y1, 76, 40, radius=20, fill=color if on else "#d3dbe6")
    kr = 16
    kx = (right - kr - 8) if on else (x1 + kr + 8)
    c.rounded_rect(kx - kr, cy - kr, 32, 32, radius=kr, fill="#ffffff")


def _header(c, title, subtitle, avatar, *, av_size=96, av_y=PAD + 6):
    av_x = PAD
    if not c.image(avatar, av_x, av_y, av_size, av_size, radius=26):
        c.rounded_rect(av_x, av_y, av_size, av_size, radius=26, fill="#eef2f9")
        c.text(av_x + av_size / 2, av_y + av_size / 2, (title or "群")[:1],
               anchor="mm", size=40, bold=True, color="#9fb0c4")
    tx = av_x + av_size + 22
    c.text(tx, av_y + 18, title or "", size=32, bold=True, color="#1b2432",
           max_width=W - PAD - tx)
    c.text(tx, av_y + 66, subtitle or "", size=17, color="#5d6b7c",
           max_width=W - PAD - tx)
    ly = av_y + av_size + 22
    c.line(PAD, ly, W - PAD, ly, color="#eef1f6", width=2)
    return av_y + av_size + 44


def _draw_rows(data, H=H):
    c = Canvas(width=W, height=H)
    c.rounded_rect(0, 0, W - 1, H - 1, radius=28, fill="#ffffff",
                   outline="#e6ebf3", outline_width=2)
    top = _header(c, data.get("title"), data.get("subtitle"), data.get("avatar"))
    bottom = H - 92
    rows = list(data.get("rows") or [])
    # 旧版把行等分；行太多时字号会叠。至少留 44px 一行，多余的截断并给汇总。
    fit = max(1, int((bottom - top) // 44))
    hidden = 0
    if len(rows) > fit:
        hidden = len(rows) - (fit - 1) if fit > 1 else len(rows)
        rows = rows[: fit - 1] if fit > 1 else []

    slots = len(rows) + (1 if hidden else 0)
    row_h = (bottom - top) / max(1, slots)
    for i, row in enumerate(rows):
        cy = top + row_h * i + row_h / 2
        name = str(row.get("name") or "")
        on = bool(row.get("on"))
        kind = row.get("kind") or ("on" if on else "off")
        indent = bool(row.get("indent"))
        label = str(row.get("label") or "")
        x = PAD + (34 if indent else 0)
        name_size = 19 if indent else 22
        label_w = 0
        if label:
            label_w = c.measure_text(label, size=15)[0] + 14
            c.text(W - M - PAD - 92 - label_w + 14, cy, label, anchor="lm",
                   size=15, color="#8b5cf6" if kind == "mode" else "#8b97a6",
                   max_width=label_w)
        avail = W - M - PAD - 92 - (label_w + 8 if label else 0) - x
        c.text(x, cy, name, anchor="lm", size=name_size,
               color="#5b6b7e" if indent else "#243244",
               max_width=max(30, avail))
        color = "#8b5cf6" if kind == "mode" else "#22c55e"
        _switch(c, W - PAD, cy, on, color)
        if i < slots - 1:
            c.line(PAD, cy + row_h / 2, W - PAD, cy + row_h / 2,
                   color="#f4f6fa", width=1)
    if hidden:
        cy = top + row_h * (len(rows) + 0.5)
        c.text(W / 2, cy, f"… 还有 {hidden} 项未显示", anchor="mm", size=17,
               color="#94a3b8")
    c.text(W / 2, H - 46, data.get("footer") or "", anchor="mm", size=15,
           color="#8b97a6", max_width=W - 2 * PAD)
    return c


def _draw_sections(data, H=H):
    c = Canvas(width=W, height=H)
    c.rounded_rect(0, 0, W - 1, H - 1, radius=28, fill="#ffffff",
                   outline="#e6ebf3", outline_width=2)
    title = data.get("title") or "实例在线状态"
    av_size, av_x, av_y = 78, PAD, PAD + 4
    if not c.image(data.get("avatar"), av_x, av_y, av_size, av_size, radius=22):
        c.rounded_rect(av_x, av_y, av_size, av_size, radius=22, fill="#eef2f9")
        c.text(av_x + av_size / 2, av_y + av_size / 2, title[:1], anchor="mm",
               size=36, bold=True, color="#9fb0c4")
    tx = av_x + av_size + 20
    c.text(tx, av_y + 4, title, size=30, bold=True, color="#1b2432",
           max_width=W - PAD - tx)
    c.text(tx, av_y + 46, data.get("subtitle") or "", size=16,
           color="#5d6b7c", max_width=W - PAD - tx)
    top = av_y + av_size + 20
    c.line(PAD, top, W - PAD, top, color="#eef1f6", width=2)

    footer_y = H - 46
    warn = data.get("warn") or ""
    bottom = footer_y - (44 if warn else 18)
    sections = list(data.get("sections") or [])
    # 旧版 bh 最少 150；太多块会画出底边。这里截断 + 汇总。
    max_blocks = max(1, int((bottom - top - 4) // 150))
    hidden = 0
    if len(sections) > max_blocks:
        hidden = len(sections) - (max_blocks - 1) if max_blocks > 1 else len(sections)
        sections = sections[: max_blocks - 1] if max_blocks > 1 else []
    slots = len(sections) + (1 if hidden else 0)
    bh = max(150.0, (bottom - top - 4) / max(1, slots))
    for i, b in enumerate(sections):
        y = top + 4 + i * bh + min(50.0, max(0.0, (bh - 150.0) / 2.0))
        c.text(PAD + 2, y + 6, b.get("name") or "", size=26, bold=True,
               color="#1b2432", max_width=W - 2 * PAD - 180)
        c.text(PAD + 2, y + 42, b.get("sub") or "", size=15, color="#8b97a6",
               max_width=W - 2 * PAD - 180)
        oc = {"on": "#22c55e", "off": "#ef4444", "unknown": "#94a3b8"}.get(
            b.get("overall"), "#94a3b8")
        lbl = b.get("state_label") or ""
        wl = (c.measure_text(lbl, size=15)[0] + 28) if lbl else 0
        if wl:
            c.rounded_rect(W - PAD - wl, y + 10, wl, 30, radius=15, fill=oc)
            c.text(W - PAD - wl / 2, y + 25, lbl, anchor="mm", size=15,
                   color="#ffffff", max_width=wl - 8)
        chips = b.get("chips") or []
        gap = 10
        cw = (W - 2 * PAD - gap * (max(1, len(chips)) - 1)) / max(1, len(chips))
        for j, ch in enumerate(chips):
            cx = PAD + j * (cw + gap)
            cy = y + 78
            st = ch.get("state")
            bg, fg = {"on": ("#e9f8f0", "#15803d"),
                      "off": ("#fdecec", "#b91c1c")}.get(
                st, ("#f2f4f8", "#64748b"))
            c.rounded_rect(cx, cy, cw, 40, radius=12, fill=bg)
            txt = f"{ch.get('label')} {STATE_TXT.get(st, '未知')}"
            c.text(cx + cw / 2, cy + 20, txt, anchor="mm", size=18, color=fg,
                   max_width=cw - 8)
        note = b.get("note") or ""
        if note:
            c.text(PAD + 2, y + 124, note, size=15, color="#b45309",
                   max_width=W - 2 * PAD)
        if i < slots - 1:
            ly = top + 4 + (i + 1) * bh - 4
            c.line(PAD, ly, W - PAD, ly, color="#f1f4f9", width=1)
    if hidden:
        c.text(W / 2, bottom - 20, f"… 还有 {hidden} 个实例未显示", anchor="mm",
               size=17, color="#94a3b8")
    if warn:
        c.text(W / 2, footer_y - 28, warn, anchor="mm", size=15,
               color="#b45309", max_width=W - 2 * PAD)
    c.text(W / 2, footer_y, data.get("footer") or "", anchor="mm", size=15,
           color="#8b97a6", max_width=W - 2 * PAD)
    return c


def _draw_mixed(data):
    """旧的两种卡不会同屏；这里给一个自动高度的简版，保证两边的信息都可见。"""
    rows = list(data.get("rows") or [])
    sections = list(data.get("sections") or [])
    row_h, sec_h = 62, 140
    h = max(1000, 190 + row_h * len(rows) + 24 + sec_h * len(sections) + 96)
    c = Canvas(width=W, height=h)
    c.rounded_rect(0, 0, W - 1, h - 1, radius=28, fill="#ffffff",
                   outline="#e6ebf3", outline_width=2)
    top = _header(c, data.get("title"), data.get("subtitle"), data.get("avatar"))
    y = top
    for i, row in enumerate(rows):
        cy = y + row_h / 2
        name = str(row.get("name") or "")
        on = bool(row.get("on"))
        kind = row.get("kind") or ("on" if on else "off")
        label = str(row.get("label") or "")
        if label:
            lw = c.measure_text(label, size=15)[0] + 14
            c.text(W - M - PAD - 92 - lw + 14, cy, label, anchor="lm", size=15,
                   color="#8b5cf6" if kind == "mode" else "#8b97a6",
                   max_width=lw)
        c.text(PAD + (34 if row.get("indent") else 0), cy, name, anchor="lm",
               size=19 if row.get("indent") else 22,
               color="#5b6b7e" if row.get("indent") else "#243244",
               max_width=W - 2 * PAD - 240)
        _switch(c, W - PAD, cy, on, "#8b5cf6" if kind == "mode" else "#22c55e")
        c.line(PAD, y + row_h, W - PAD, y + row_h, color="#f4f6fa", width=1)
        y += row_h
    y += 24
    for sec in sections:
        c.text(PAD + 2, y + 6, sec.get("name") or "", size=24, bold=True,
               color="#1b2432", max_width=W - 2 * PAD - 180)
        c.text(PAD + 2, y + 40, sec.get("sub") or "", size=15,
               color="#8b97a6", max_width=W - 2 * PAD - 180)
        oc = {"on": "#22c55e", "off": "#ef4444", "unknown": "#94a3b8"}.get(
            sec.get("overall"), "#94a3b8")
        lbl = sec.get("state_label") or ""
        wl = (c.measure_text(lbl, size=15)[0] + 28) if lbl else 0
        if wl:
            c.rounded_rect(W - PAD - wl, y + 8, wl, 30, radius=15, fill=oc)
            c.text(W - PAD - wl / 2, y + 23, lbl, anchor="mm", size=15,
                   color="#ffffff", max_width=wl - 8)
        chips = sec.get("chips") or []
        if chips:
            gap = 8
            cw = (W - 2 * PAD - gap * (len(chips) - 1)) / len(chips)
            for j, ch in enumerate(chips):
                st = ch.get("state")
                bg, fg = {"on": ("#e9f8f0", "#15803d"),
                          "off": ("#fdecec", "#b91c1c")}.get(
                    st, ("#f2f4f8", "#64748b"))
                cx = PAD + j * (cw + gap)
                c.rounded_rect(cx, y + 68, cw, 34, radius=10, fill=bg)
                c.text(cx + cw / 2, y + 85,
                       f"{ch.get('label')} {STATE_TXT.get(st, '未知')}",
                       anchor="mm", size=16, color=fg, max_width=cw - 8)
        if sec.get("note"):
            c.text(PAD + 2, y + 110, sec.get("note"), size=14,
                   color="#b45309", max_width=W - 2 * PAD)
        y += sec_h
    c.line(44, h - 72, W - 44, h - 72, color="#eef1f6", width=2)
    c.text(W / 2, h - 42, data.get("footer") or "", anchor="mm", size=15,
           color="#8b97a6", max_width=W - 2 * PAD)
    return c


def draw(data: dict) -> Canvas:
    rows = data.get("rows") or []
    sections = data.get("sections") or []
    if rows and sections:
        return _draw_mixed(data)
    if sections:
        return _draw_sections(data)
    return _draw_rows(data)


SAMPLE = {
    "title": "依星交流群",
    "subtitle": "群号 315471269 · 2026-12-27 10:00",
    "avatar": None,
    "rows": [
        {"name": "词库", "on": True, "kind": "on"},
        {"name": "AI 对话", "on": True, "kind": "mode", "label": "伪人"},
        {"name": "视频解析", "on": True, "kind": "on"},
        {"name": "点歌", "on": True, "kind": "on"},
        {"name": "B 站推送", "on": True, "kind": "on"},
        {"name": "JM 下载", "on": False, "kind": "on"},
        {"name": "结婚", "on": False, "kind": "on"},
    ],
    "sections": [],
    "warn": "",
    "footer": "依星 · 自动生成",
}

TEMPLATE = TemplateSpec(
    purpose="status", name="classic",
    display_name="经典状态卡",
    description="旧版白卡：开关行 / 在线状态块，保持原有观感。",
    version="1.0.0", is_default=True, sample_data=SAMPLE, draw=draw,
)
