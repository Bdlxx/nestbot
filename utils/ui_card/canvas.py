# -*- coding: utf-8 -*-
"""UI 图片卡片的底层绘图原语（PIL 直绘，不启浏览器）。

这是 docs/UI_CARD_TEMPLATE_SPEC.md §5 约定的 ``Canvas`` v1 实现；模板只能用这里的
方法，不能自己 from PIL import。坐标原点在左上角，单位 px。
"""
from __future__ import annotations

import io
import math
import os
import threading
from pathlib import Path

from PIL import Image, ImageChops, ImageDraw, ImageFont, ImageOps

_HERE = os.path.dirname(os.path.abspath(__file__))


def _find_font_dir():
    p = _HERE
    for _ in range(5):
        cand = os.path.join(p, "assets", "fonts")
        if os.path.isdir(cand):
            return cand
        nxt = os.path.dirname(p)
        if nxt == p:
            break
        p = nxt
    return os.path.join(p, "assets", "fonts")


_FONT_DIR = _find_font_dir()
_FONT_FILES = {
    False: os.path.join(_FONT_DIR, "HanaSC-Regular.ttf"),
    True: os.path.join(_FONT_DIR, "HanaSC-Bold.ttf"),
}

# 线程局部字体缓存：单进程多账号/插件后台线程并发渲染时不共用 mutable font 对象。
_TLS = threading.local()


def _font(size, bold=False):
    size = max(1, int(size))
    cache = getattr(_TLS, "fonts", None)
    if cache is None:
        cache = {}
        _TLS.fonts = cache
    key = (size, bool(bold))
    f = cache.get(key)
    if f is None:
        try:
            f = ImageFont.truetype(_FONT_FILES[bool(bold)], size)
        except Exception:
            try:
                f = ImageFont.load_default(size=size)   # Pillow >= 10.1
            except Exception:
                f = ImageFont.load_default()
        cache[key] = f
    return f


def _px(v):
    return int(round(float(v)))


class Canvas:
    """RGBA 画布：整卡透明底，模板自己画圆角白底/背景。"""

    def __init__(self, width: int = 750, height: int = 1000):
        width, height = int(width), int(height)
        if width <= 0 or height <= 0:
            raise ValueError("Canvas 尺寸必须为正数")
        self.width = width
        self.height = height
        self._img = Image.new("RGBA", (width, height), (0, 0, 0, 0))
        self._draw = ImageDraw.Draw(self._img)

    # ------------------------------------------------------------------ 形状
    def rounded_rect(self, x, y, w, h, *, radius=0, fill=None,
                     outline=None, outline_width=1):
        x0, y0 = _px(x), _px(y)
        x1, y1 = x0 + _px(w), y0 + _px(h)
        if x1 <= x0 or y1 <= y0:
            return
        # 与 docs/ui_card_mockups/p1/preview.py 的桩一致：x/w 语义是
        # (左上 x, 右边界)；所以 W=750 的整卡背景传 w=749。
        self._draw.rounded_rectangle(
            (x0, y0, x1, y1), radius=_px(radius), fill=fill,
            outline=outline, width=max(1, _px(outline_width)) if outline else 1)

    def rect(self, x, y, w, h, *, fill=None):
        x0, y0 = _px(x), _px(y)
        x1, y1 = x0 + _px(w) - 1, y0 + _px(h) - 1
        if x1 >= x0 and y1 >= y0 and fill is not None:
            self._draw.rectangle((x0, y0, x1, y1), fill=fill)

    def line(self, x1, y1, x2, y2, *, color="#eef1f6", width=1):
        self._draw.line((_px(x1), _px(y1), _px(x2), _px(y2)),
                        fill=color, width=max(1, _px(width)))

    # ------------------------------------------------------------------ 文字
    def _wrap_lines(self, text, face, max_width):
        text = str(text)
        if max_width is None:
            return text.split("\n")
        out = []
        for para in text.split("\n"):
            if para == "":
                out.append("")
                continue
            rest = para
            while rest:
                lo, hi = 0, len(rest)
                while lo < hi:
                    mid = (lo + hi + 1) // 2
                    if face.getlength(rest[:mid]) <= max_width:
                        lo = mid
                    else:
                        hi = mid - 1
                if lo <= 0:
                    lo = 1     # 一个字符都放不下也至少前进，避免死循环
                out.append(rest[:lo])
                rest = rest[lo:]
        return out

    def _layout(self, text, size, bold, max_width, max_lines, ellipsis="…"):
        face = _font(size, bold)
        lines = self._wrap_lines(text, face, max_width)
        truncated = False
        if max_lines is not None and len(lines) > int(max_lines):
            lines = lines[: int(max_lines)]
            truncated = True
        if truncated and lines:
            last = lines[-1]
            if max_width is not None:
                while last and face.getlength(last + ellipsis) > max_width:
                    last = last[:-1]
            lines[-1] = last + ellipsis
        return face, lines

    def measure_text(self, text, *, size=18, bold=False, max_width=None):
        """返回 (宽, 高)；按 size*1.35 行高、给定 max_width 换行后的总高度。"""
        face, lines = self._layout(text, size, bold, max_width, None)
        step = max(1, round(int(size) * 1.35))
        widths = [face.getlength(s) for s in lines] or [0]
        return int(round(max(widths))), step * len(lines)

    def text(self, x, y, text, *, size=18, bold=False, color="#1b2432",
             anchor="la", max_width=None, max_lines=1, line_height=1.35,
             ellipsis="…"):
        face, lines = self._layout(text, size, bold, max_width, max_lines, ellipsis)
        step = max(1, round(int(size) * float(line_height)))
        widest = 0
        for i, s in enumerate(lines):
            pos = (float(x), float(y) + i * step)
            self._draw.text(pos, s, font=face, fill=color, anchor=anchor)
            widest = max(widest, face.getlength(s))
        return int(round(widest)), step * len(lines)

    def pill(self, x, y, text, *, size=14, fg="#64748b", bg="#f1f5f9",
             pad_x=11, height=28):
        face = _font(size, False)
        tw = int(round(face.getlength(str(text))))
        w = tw + 2 * _px(pad_x)
        h = _px(height)
        self._draw.rounded_rectangle(
            (_px(x), _px(y), _px(x) + w - 1, _px(y) + h - 1), radius=h // 2, fill=bg)
        self._draw.text((_px(x) + _px(pad_x), _px(y) + h / 2), str(text),
                        font=face, fill=fg, anchor="lm")
        return w, h

    # ------------------------------------------------------------------ 图片
    def image(self, source, x, y, w, h, *, radius=0, mode="cover") -> bool:
        """source 本地路径(str/Path) / bytes / PIL Image / None。失败返回 False。"""
        if source is None:
            return False
        w, h = _px(w), _px(h)
        if w <= 0 or h <= 0:
            return False
        try:
            if isinstance(source, Image.Image):
                im = source
            elif isinstance(source, (bytes, bytearray)):
                im = Image.open(io.BytesIO(source))
            else:
                im = Image.open(str(source))
            with im:
                im.load()
                tile = im.convert("RGBA")
                if mode == "contain":
                    fitted = ImageOps.contain(tile, (w, h), Image.LANCZOS)
                    box = Image.new("RGBA", (w, h), (0, 0, 0, 0))
                    box.paste(fitted, ((w - fitted.width) // 2, (h - fitted.height) // 2),
                              fitted)
                    tile = box
                else:
                    tile = ImageOps.fit(tile, (w, h), Image.LANCZOS)
                if radius:
                    mask = Image.new("L", (w, h), 0)
                    ImageDraw.Draw(mask).rounded_rectangle(
                        (0, 0, w - 1, h - 1), radius=_px(radius), fill=255)
                    tile.putalpha(ImageChops.multiply(tile.getchannel("A"), mask))
            self._img.alpha_composite(tile, (_px(x), _px(y)))
            return True
        except Exception:
            return False

    # ------------------------------------------------------------------ 输出
    def save_png(self, out_path=None) -> bytes:
        buf = io.BytesIO()
        self._img.save(buf, "PNG")
        data = buf.getvalue()
        if out_path is not None:
            p = Path(out_path)
            if p.parent and not p.parent.exists():
                p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(data)
        return data

    # 只读给测试/诊断；模板不能依赖它。
    @property
    def pil_image(self):
        return self._img.copy()
