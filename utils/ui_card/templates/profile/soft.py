from utils.ui_card.canvas import Canvas
from utils.ui_card.registry import TemplateSpec


def draw(data: dict) -> Canvas:
    badges = data.get("badges", [])
    metrics = data.get("metrics", [])
    fields = data.get("fields", [])
    y = 156 + 44 * ((len(badges) + 2) // 3)
    h = max(240, y + (136 if metrics else 0) + 52 * len(fields) + (80 if data.get("footer") else 40))
    c = Canvas(height=h)
    c.rounded_rect(0, 0, 749, h - 1, radius=28, fill="#ffffff", outline="#dfe5ed")
    if not c.image(data.get("avatar"), 44, 40, 96, 96, radius=48):
        c.rounded_rect(44, 40, 96, 96, radius=48, fill="#eee8ff")
        c.text(92, 88, data["title"].strip()[0], anchor="mm", bold=True, size=36, color="#6841bc")
    c.text(164, 70 if data.get("subtitle") else 88, data["title"], anchor="lm",
           size=34, bold=True, max_width=542)
    if data.get("subtitle"):
        c.text(164, 110, data["subtitle"], size=18, anchor="lm", color="#637083", max_width=542)
    tones = {"accent": "#6841bc", "success": "#107452", "warn": "#995508",
             "danger": "#ba313b", "info": "#235baf"}
    for i, badge in enumerate(badges):
        if i % 3 == 0:
            x = 44
        top = 156 + i // 3 * 44
        width = min(210, c.measure_text(badge["text"], size=17)[0] + 26)
        c.rounded_rect(x, top, width, 32, radius=16, fill="#f3f5fa")
        c.text(x + 13, top + 16, badge["text"], size=17, anchor="lm", max_width=width - 24,
               color=tones.get(badge.get("kind"), "#637083"))
        x += width + 12
    if metrics:
        c.rounded_rect(44, y + 8, 662, 112, radius=20, fill="#f6f7fb")
        step = 662 // len(metrics)
        for i, metric in enumerate(metrics):
            x = 44 + i * step
            if i:
                c.line(x, y + 36, x, y + 92, color="#dce2ed")
            unit = metric.get("unit", "")
            space = min(48, c.measure_text(unit, size=17)[0] + 8) if unit else 0
            w, _ = c.text(x + 20, y + 48, str(metric["value"]), size=31, bold=True,
                          color=tones.get(metric.get("tone"), "#223148"), anchor="lm",
                          max_width=step - 40 - space)
            if unit:
                c.text(x + 28 + w, y + 52, unit, size=17, anchor="lm", max_width=40, color="#637083")
            c.text(x + 20, y + 88, metric["label"], size=17, anchor="lm",
                   max_width=step - 40, color="#637083")
        y += 136
    for field in fields:
        c.text(44, y + 26, field["label"], size=19, anchor="lm", color="#637083", max_width=210)
        c.text(706, y + 26, str(field["value"]), size=21, anchor="rm", max_width=428)
        y += 52
    if data.get("footer"):
        c.line(44, y + 12, 706, y + 12)
        c.text(44, y + 44, data["footer"], anchor="lm", size=16, color="#637083", max_width=662)
    return c


TEMPLATE = TemplateSpec(
    purpose="profile", name="soft", display_name="柔彩名片", version="1.0.0",
    description="圆形头像与身份标签，重点指标并列展示。", is_default=True, draw=draw,
    sample_data={
        "title": "林间拾光", "subtitle": "山野摄影社 · 群成员", "avatar": None,
        "badges": [{"text": "管理员", "kind": "accent"}, {"text": "今日已签到", "kind": "success"}],
        "metrics": [{"label": "好感度", "value": 128, "tone": "accent"},
                    {"label": "累计签到", "value": 22, "unit": "次", "tone": "success"}],
        "fields": [{"label": "群昵称", "value": "小林"}, {"label": "最近签到", "value": "12 月 27 日"}],
        "footer": "山野摄影社 · 成员资料",
    },
)
