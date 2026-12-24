# -*- coding: utf-8 -*-
"""群状态卡片（PIL 直绘，不用浏览器）。

设计目标：像正经 App 的「设置」页 —— 白卡片 + 柔和底色 + 左侧圆点 + 右侧胶囊徽章，
不再是一行行裸文字。尺寸 **750×1000（竖屏 4:3）**，2 倍图便于 QQ 里看清。

配色取自面板设计令牌（与 Web 面板观感一致）：
  背景 #eef1f7 · 卡片 #fff · 主文 #1f2937 · 次文 #94a3b8
  开 #16a34a/#e9f8f0 · 关 #94a3b8/#f2f4f8 · 伪人 #7c3aed/#f3ecff
字体：assets/fonts/HanaSC-{Regular,Bold}.ttf（鸿蒙黑体子集）
"""
import os
import time

from PIL import Image, ImageDraw, ImageFont

_BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))   # 代码根（assets 字体在这里）
_CACHE = {}


def _data_dir():
    from utils.paths import data_dir
    return data_dir()


W, H = 750, 1000          # 竖屏 4:3（高:宽 = 4:3）
M = 40                    # 卡片外边距
PAD = 44                  # 卡片内边距


def _font_dirs():
    out = [os.path.join(_BASE, "assets", "fonts")]
    p = _BASE
    for _ in range(4):
        p = os.path.dirname(p)
        if not p or p == "/":
            break
        out.append(os.path.join(p, "assets", "fonts"))
    return [d for d in out if os.path.isdir(d)]


_FONT_DIR = (_font_dirs() or [os.path.join(_BASE, "assets", "fonts")])[0]


def _font(bold=False, size=18):
    key = (bold, size)
    if key in _CACHE:
        return _CACHE[key]
    path = os.path.join(_FONT_DIR, "HanaSC-Bold.ttf" if bold else "HanaSC-Regular.ttf")
    try:
        f = ImageFont.truetype(path, size)
    except Exception:
        f = ImageFont.load_default()
    _CACHE[key] = f
    return f


def _avatar(path, size, radius):
    """把群头像裁成圆角方块（取不到就返回 None，由调用方画兜底）"""
    try:
        im = Image.open(path).convert("RGBA").resize((size, size), Image.LANCZOS)
    except Exception:
        return None
    mask = Image.new("L", (size, size), 0)
    ImageDraw.Draw(mask).rounded_rectangle([0, 0, size, size], radius=radius, fill=255)
    out = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    out.paste(im, (0, 0), mask)
    return out


def _switch(d, right, cy, on, on_color="#22c55e", w=76, h=40):
    """右侧开关样式：药丸轨道 + 右侧/左侧白色圆钮"""
    x1, y1 = right - w, cy - h / 2
    d.rounded_rectangle([x1, y1, right, y1 + h], radius=h / 2,
                        fill=on_color if on else "#d3dbe6")
    kr = h / 2 - 4
    kx = (right - kr - 4) if on else (x1 + kr + 4)
    d.ellipse([kx - kr, cy - kr, kx + kr, cy + kr], fill="#ffffff",
              outline=None if on else "#c3cddb", width=1)


def render_status(title, subtitle, rows, out_path=None, footer=None, avatar=None):
    """rows: [{"name": 名称, "on": bool, "kind": "on|off|mode", "indent": bool, "label": 可选小字}]"""
    img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)

    # 卡片直接铺满画布、四角透明 —— 不会出现外圈浅色边
    d.rounded_rectangle([0, 0, W - 1, H - 1], radius=28, fill="#ffffff",
                        outline="#e6ebf3", width=2)

    # ===== 顶部：群头像 + 群名 + 群号（与面板群卡片同一套布局）=====
    av_size, av_x, av_y = 96, PAD, PAD + 6
    box = _avatar(avatar, av_size, 26) if avatar else None
    if box is not None:
        img.paste(box, (av_x, av_y), box)
    else:
        d.rounded_rectangle([av_x, av_y, av_x + av_size, av_y + av_size], radius=26, fill="#eef2f9")
        d.text((av_x + av_size / 2, av_y + av_size / 2), (title or "群")[:1],
               font=_font(True, 40), fill="#9fb0c4", anchor="mm")

    tx = av_x + av_size + 22
    d.text((tx, av_y + 18), title, font=_font(True, 32), fill="#1b2432")
    d.text((tx, av_y + 66), subtitle, font=_font(False, 17), fill="#5d6b7c")

    d.line([PAD, av_y + av_size + 22, W - PAD, av_y + av_size + 22], fill="#eef1f6", width=2)

    # 行区：左侧中文名，右侧开关
    top, bottom = av_y + av_size + 44, H - 92
    n = max(1, len(rows))
    row_h = (bottom - top) / n
    font_name, font_sub = _font(False, 22), _font(False, 19)
    for i, row in enumerate(rows):
        name = row.get("name") or ""
        on = bool(row.get("on"))
        kind = row.get("kind") or ("on" if on else "off")
        indent = bool(row.get("indent"))
        label = row.get("label") or ""
        cy = top + row_h * i + row_h / 2
        x = PAD + (34 if indent else 0)
        d.text((x, cy), name, font=(font_sub if indent else font_name),
               fill="#5b6b7e" if indent else "#243244", anchor="lm")
        color = "#8b5cf6" if kind == "mode" else "#22c55e"
        if label:
            lw = d.textlength(label, font=_font(False, 15))
            d.text((W - M - PAD - 92 - lw, cy), label, font=_font(False, 15),
                   fill="#8b5cf6" if kind == "mode" else "#8b97a6", anchor="lm")
        _switch(d, W - PAD, cy, on, color)
        if i < n - 1:
            d.line([PAD, cy + row_h / 2, W - PAD, cy + row_h / 2], fill="#f4f6fa", width=1)

    d.text((W / 2, H - 46), footer or "", font=_font(False, 15), fill="#8b97a6", anchor="mm")

    if out_path is None:
        out_dir = os.path.join(_data_dir(), "status_img")
        os.makedirs(out_dir, exist_ok=True)
        out_path = os.path.join(out_dir, f"status_{int(time.time() * 1000)}.png")
    img.save(out_path, "PNG")
    return out_path


_STATE_TXT = {"on": "在线", "off": "离线", "unknown": "未知"}


def render_instance_status(model, out_path=None):
    """实例在线状态卡片（750×1000）—— 与 render_status 同一套白卡风格。

    model: utils.instance_status.build_card_model() 的返回：
      {title, subtitle, warn, footer,
       blocks:[{name, sub, overall: on|off|unknown, state_label,
                chips:[{label, state}], note}]}
    """
    img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle([0, 0, W - 1, H - 1], radius=28, fill="#ffffff",
                        outline="#e6ebf3", width=2)

    title = model.get("title") or "实例在线状态"
    av_size, av_x, av_y = 78, PAD, PAD + 4
    d.rounded_rectangle([av_x, av_y, av_x + av_size, av_y + av_size], radius=22, fill="#eef2f9")
    d.text((av_x + av_size / 2, av_y + av_size / 2), title[:1],
           font=_font(True, 36), fill="#9fb0c4", anchor="mm")
    tx = av_x + av_size + 20
    d.text((tx, av_y + 4), title, font=_font(True, 30), fill="#1b2432")
    d.text((tx, av_y + 46), model.get("subtitle") or "", font=_font(False, 16), fill="#5d6b7c")

    top = av_y + av_size + 20
    d.line([PAD, top, W - PAD, top], fill="#eef1f6", width=2)

    footer_y = H - 46
    warn = model.get("warn") or ""
    bottom = footer_y - (44 if warn else 18)
    blocks = model.get("blocks") or []
    n = max(1, len(blocks))
    bh = max(150.0, (bottom - top - 4) / n)
    for i, b in enumerate(blocks):
        y = top + 4 + i * bh + min(50.0, max(0.0, (bh - 150.0) / 2.0))
        d.text((PAD + 2, y + 6), b.get("name") or "", font=_font(True, 26), fill="#1b2432")
        d.text((PAD + 2, y + 42), b.get("sub") or "", font=_font(False, 15), fill="#8b97a6")
        # 整体状态胶囊（右上）
        oc = {"on": "#22c55e", "off": "#ef4444", "unknown": "#94a3b8"}.get(
            b.get("overall"), "#94a3b8")
        lbl = b.get("state_label") or ""
        wl = int(d.textlength(lbl, font=_font(False, 15))) + 28
        d.rounded_rectangle([W - PAD - wl, y + 10, W - PAD, y + 40], radius=15, fill=oc)
        d.text((W - PAD - wl / 2, y + 25), lbl, font=_font(False, 15),
               fill="#ffffff", anchor="mm")
        # 三通道小胶囊
        chips = b.get("chips") or []
        gap = 10
        cw = (W - 2 * PAD - gap * (max(1, len(chips)) - 1)) / max(1, len(chips))
        for j, c in enumerate(chips):
            cx = PAD + j * (cw + gap)
            cy = y + 78
            ch = 40
            st = c.get("state")
            bg, fg = {"on": ("#e9f8f0", "#15803d"), "off": ("#fdecec", "#b91c1c")}.get(
                st, ("#f2f4f8", "#64748b"))
            d.rounded_rectangle([cx, cy, cx + cw, cy + ch], radius=12, fill=bg)
            txt = f"{c.get('label')} {_STATE_TXT.get(st, '未知')}"
            d.text((cx + cw / 2, cy + ch / 2), txt, font=_font(False, 18),
                   fill=fg, anchor="mm")
        note = b.get("note") or ""
        if note:
            d.text((PAD + 2, y + 124), note, font=_font(False, 15), fill="#b45309")
        if i < n - 1:
            ly = top + 4 + (i + 1) * bh - 4
            d.line([PAD, ly, W - PAD, ly], fill="#f1f4f9", width=1)

    if warn:
        d.text((W / 2, footer_y - 28), warn, font=_font(False, 15), fill="#b45309", anchor="mm")
    d.text((W / 2, footer_y), model.get("footer") or "", font=_font(False, 15),
           fill="#8b97a6", anchor="mm")

    if out_path is None:
        out_dir = os.path.join(_data_dir(), "status_img")
        os.makedirs(out_dir, exist_ok=True)
        out_path = os.path.join(out_dir, f"instances_{int(time.time() * 1000)}.png")
    img.save(out_path, "PNG")
    return out_path
