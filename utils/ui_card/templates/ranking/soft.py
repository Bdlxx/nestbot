from utils.ui_card.canvas import Canvas
from utils.ui_card.registry import TemplateSpec


def draw(data: dict) -> Canvas:
    rows = data["entries"]
    y = 116 if data.get("subtitle") else 96
    h = max(240, y + 84 * len(rows) + (80 if data.get("footer") else 40))
    c = Canvas(height=h)
    c.rounded_rect(0, 0, 749, h - 1, radius=28, fill="#ffffff", outline="#dfe5ed")
    c.text(44, 56, data["title"], size=34, bold=True, anchor="lm", max_width=662)
    if data.get("subtitle"):
        c.text(44, 92, data["subtitle"], size=18, anchor="lm", color="#637083", max_width=662)
    for row in rows:
        rank = row["rank"]
        focus = row.get("highlight")
        ink = "#6841bc" if focus else "#223148"
        if focus:
            c.rounded_rect(40, y + 4, 670, 76, radius=16, fill="#f3efff")
        mid = y + 42
        if rank <= 3:
            c.rounded_rect(52, mid - 20, 44, 40, radius=12, fill="#fff0ce")
        c.text(84, mid, str(rank), size=21, bold=True, anchor="rm", max_width=40,
               color="#97520a" if rank <= 3 else "#637083")
        if not c.image(row.get("avatar"), 116, mid - 25, 50, 50, radius=25):
            c.rounded_rect(116, mid - 25, 50, 50, radius=25, fill="#edf2fa")
            c.text(141, mid, row["name"].strip()[0], size=21, anchor="mm", color="#43587b")
        sub = row.get("subtitle")
        c.text(184, mid - 12 if sub else mid, row["name"], size=23, bold=True,
               color=ink, anchor="lm", max_width=296)
        if sub:
            c.text(184, mid + 16, sub, size=16, color="#637083", anchor="lm", max_width=296)
        unit = row.get("unit")
        space = min(52, c.measure_text(unit, size=17)[0]) + 8 if unit else 0
        if unit:
            c.text(690, mid, unit, size=17, color="#637083", anchor="rm", max_width=52)
        c.text(690 - space, mid, str(row["value"]), size=25, bold=True,
               color=ink, anchor="rm", max_width=196 - space)
        y += 84
    if data.get("footer"):
        c.line(44, y + 12, 706, y + 12)
        c.text(44, y + 44, data["footer"], anchor="lm", size=16, color="#637083", max_width=662)
    return c


TEMPLATE = TemplateSpec(
    purpose="ranking", name="soft", display_name="柔彩排行", version="1.0.0",
    description="前三名用琥珀色标记，重点成员用浅紫色整行突出。", is_default=True, draw=draw,
    sample_data={
        "title": "签到排行榜", "subtitle": "十二月 · 截至 12 月 27 日",
        "entries": [
            {"rank": i, "name": name, "value": score, "unit": "次", "avatar": None,
             "highlight": i == 4, "subtitle": "我的排名" if i == 4 else ""}
            for i, (name, score) in enumerate([
                ("云杉", 27), ("小满", 26), ("南风过境", 24),
                ("林间拾光", 22), ("一杯加冰的乌龙茶", 19), ("阿远", 17),
            ], 1)
        ], "footer": "本月累计签到次数",
    },
)
