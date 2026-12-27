from utils.ui_card.canvas import Canvas
from utils.ui_card.registry import TemplateSpec


def draw(data: dict) -> Canvas:
    tone = data["tone"]
    ink, tint = {
        "warn": ("#995508", "#fff1d6"), "error": ("#b52c40", "#ffebee"),
        "success": ("#107452", "#dff7ed"), "info": ("#235baf", "#e7f0ff"),
    }[tone]
    items = data.get("items", [])
    body = data.get("body")
    y = 144
    body_h = 0
    if body:
        _, measured = Canvas(height=240).measure_text(body, size=20, max_width=622)
        body_h = min(108, max(27, measured)) + 32
    h = max(240, y + (body_h + 16 if body else 0) + 48 * len(items) + (80 if data.get("footer") else 40))
    c = Canvas(height=h)
    c.rounded_rect(0, 0, 749, h - 1, radius=28, fill="#ffffff", outline="#dfe5ed")
    c.rounded_rect(44, 40, 80, 80, radius=40, fill=tint)
    if tone == "success":
        c.line(65, 79, 79, 93, color=ink, width=6)
        c.line(77, 93, 103, 66, color=ink, width=6)
    elif tone == "error":
        c.line(69, 65, 99, 95, color=ink, width=6)
        c.line(99, 65, 69, 95, color=ink, width=6)
    else:
        c.text(84, 78, "!" if tone == "warn" else "i", anchor="mm", size=44, bold=True, color=ink)
    c.text(148, 62 if data.get("subtitle") else 80, data["title"], size=34,
           anchor="lm", bold=True, max_width=558)
    if data.get("subtitle"):
        c.text(148, 102, data["subtitle"], anchor="lm", size=18, color="#637083", max_width=558)
    if body:
        c.rounded_rect(44, y, 662, body_h, radius=16, fill=tint)
        c.text(64, y + 16, body, size=20, max_width=622, max_lines=4, color=ink)
        y += body_h + 16
    for i, item in enumerate(items, 1):
        c.text(44, y + 24, f"{i:02}", anchor="lm", size=18, color=ink, bold=True)
        c.text(92, y + 24, item, anchor="lm", size=20, max_width=614)
        y += 48
    if data.get("footer"):
        c.line(44, y + 12, 706, y + 12)
        c.text(44, y + 44, data["footer"], anchor="lm", size=16, color="#637083", max_width=662)
    return c


TEMPLATE = TemplateSpec(
    purpose="notice", name="soft", display_name="柔彩通知", version="1.0.0",
    description="状态图章搭配同色摘要和编号要点。", is_default=True, draw=draw,
    sample_data={
        "tone": "warn", "title": "视频暂时无法解析", "subtitle": "视频解析 · 12 月 27 日 10:00",
        "body": "视频平台暂时限制了访问，未能获取播放地址。\n本次请求已停止，不会重复发送。",
        "items": ["确认原视频仍然公开可见。", "稍后重新发送视频链接。"],
        "footer": "依星 · 任务通知",
    },
)
