"""Offline drawing checks only. No bot imports, registration or configuration."""
from copy import deepcopy
from functools import lru_cache
from io import BytesIO
import json
from pathlib import Path
import runpy
from types import SimpleNamespace
from unittest.mock import patch

from PIL import Image, ImageDraw, ImageFont, ImageOps

HERE = Path(__file__).resolve().parent
FONTS = HERE.parents[2] / "assets/fonts"


@lru_cache(None)
def font(size, bold):
    weight = "Bold" if bold else "Regular"
    return ImageFont.truetype(str(FONTS / f"HanaSC-{weight}.ttf"), size)


class PreviewCanvas:
    def __init__(self, width=750, height=1000):
        self.width, self.height = width, height
        self.img = Image.new("RGBA", (width, height))
        self.pen = ImageDraw.Draw(self.img)

    def rounded_rect(self, x, y, w, h, **style):
        assert 0 <= x < x + w <= self.width and 0 <= y < y + h <= self.height
        self.pen.rounded_rectangle((x, y, x + w, y + h), **style)

    def line(self, x, y, end_x, end_y, color="#eef1f6", width=1):
        self.pen.line((x, y, end_x, end_y), fill=color, width=width)

    def measure_text(self, text, size=18, bold=False, max_width=None):
        if max_width:
            return self.text(0, 0, text, size=size, bold=bold, max_width=max_width,
                             max_lines=len(text) + 1, measure_only=True)
        return round(font(size, bold).getlength(text.replace("\n", " "))), size

    def text(self, x, y, text, size=18, bold=False, color="#1b2432", anchor="la",
             max_width=None, max_lines=1, measure_only=False):
        face = font(size, bold)
        step = round(size * 1.35)
        widest = 0
        for index in range(max_lines):
            line, sep, rest = text.partition("\n")
            if max_width:
                lo, hi = 0, len(line)
                while lo < hi:
                    mid = (lo + hi + 1) // 2
                    if face.getlength(line[:mid]) <= max_width:
                        lo = mid
                    else:
                        hi = mid - 1
                if lo < len(line):
                    rest, line = text[lo:], line[:lo]
                if (rest or sep) and index == max_lines - 1:
                    while line and face.getlength(line + "…") > max_width:
                        line = line[:-1]
                    line += "…"
            pos = (x, y + index * step)
            left, top, right, bottom = self.pen.textbbox(pos, line, font=face, anchor=anchor)
            if not measure_only:
                assert 0 <= left <= right <= self.width and 0 <= top <= bottom <= self.height
                self.pen.text(pos, line, font=face, fill=color, anchor=anchor)
            widest = max(widest, round(face.getlength(line)))
            if not rest:
                break
            text = rest
        return widest, step * (index + 1)

    def image(self, source, x, y, w, h, radius=0):
        if source is None:
            return False
        try:
            with Image.open(BytesIO(source) if isinstance(source, bytes) else source) as im:
                tile = ImageOps.fit(im.convert("RGBA"), (w, h))
        except (OSError, ValueError):
            return False
        mask = Image.new("L", (w, h))
        ImageDraw.Draw(mask).rounded_rectangle((0, 0, w - 1, h - 1), radius, fill=255)
        self.img.paste(tile, (x, y), mask)
        return True


def landscape():
    """Local fixture for the cover path, separate from JSON sample data."""
    im = Image.new("RGB", (1324, 744))
    pen = ImageDraw.Draw(im)
    for y in range(744):
        t = min(1, y / 420)
        pen.line((0, y, 1324, y), fill=(int(115 + 140*t), int(160 + 55*t), int(195 - 33*t)))
    pen.ellipse((818, 144, 1018, 344), fill="#fff1ca")
    for color, ridge in [
        ("#c99389", [290, 248, 321, 300, 382, 354, 310, 352, 340, 405, 316, 285, 334, 298, 250]),
        ("#936e7c", [340, 290, 366, 405, 393, 441, 430, 475, 415, 438, 397, 382, 315, 291, 332]),
        ("#585873", [320, 364, 388, 442, 465, 510, 489, 542, 526, 568, 496, 455, 420, 388, 362]),
        ("#263e58", [420, 489, 508, 556, 590, 618, 652, 630, 608, 582, 554, 525, 493, 469, 412]),
    ]:
        pen.polygon([(0, 744), *[(i * 96, y) for i, y in enumerate(ridge)], (1344, 744)], fill=color)
    buf = BytesIO()
    im.save(buf, "PNG")
    return buf.getvalue()


def check(spec, data, filename=None):
    original = deepcopy(data)
    im = spec.draw(data).img
    assert data == original and im.width == 750 and 240 <= im.height <= 4096
    assert im.getpixel((0, 0))[3] == 0 and im.getpixel((375, 120))[3] == 255
    assert spec.draw(data).img.tobytes() == im.tobytes() and data == original
    if filename:
        im.save(HERE / filename)
        with Image.open(HERE / filename) as png:
            png.verify()
    return im


def main():
    modules = {"utils.ui_card.canvas": SimpleNamespace(Canvas=PreviewCanvas),
               "utils.ui_card.registry": SimpleNamespace(TemplateSpec=SimpleNamespace)}
    long = "很长的中文 Mixed Text 0123456789 " * 20
    photo = landscape()
    tags = [{"text": long, "kind": k} for k in ("muted", "success", "warn", "info", "accent", "muted")]
    pair = {"label": long, "value": 0}
    for purpose in ("content", "profile", "ranking", "notice"):
        with patch.dict("sys.modules", modules):
            spec = runpy.run_path(str(HERE / purpose / "soft.py"))["TEMPLATE"]
        assert spec.purpose == purpose and spec.name == "soft" and spec.is_default
        sample = json.loads(json.dumps(spec.sample_data))
        check(spec, sample, purpose + ".png")
        base = {"title": long, "subtitle": long, "footer": long}
        if purpose == "content":
            check(spec, {"title": "动态"})
            check(spec, dict(sample, cover=photo), "content_cover.png")
            for n in (0, 1, 6):
                check(spec, dict(base, cover=b"bad", cover_badge=long, images=[photo]*n,
                                 tags=tags, body=long, author={"name": long, "avatar": photo}))
        elif purpose == "profile":
            check(spec, {"title": "林"})
            for n in (0, 1, 4):
                check(spec, dict(base, badges=tags, fields=[pair]*8, avatar=str(HERE / "missing.png"),
                                 metrics=[dict(pair, unit=long, value=long)]*n))
        elif purpose == "ranking":
            for n in (1, 10, 30):
                check(spec, dict(base, entries=[{"rank": i, "name": long, "subtitle": long,
                                                 "value": long if i % 2 else 0.5, "unit": long}
                                                for i in range(1, n + 1)]))
        else:
            icons = set()
            for tone in ("info", "success", "warn", "error"):
                im = check(spec, {"title": "通知", "tone": tone})
                icons.add(im.crop((44, 40, 124, 120)).tobytes())
                check(spec, dict(base, tone=tone, body="第一行\n\n第三行\n" + long, items=[long]*12))
            assert len(icons) == 4
        print(purpose, "OK")


if __name__ == "__main__":
    main()
