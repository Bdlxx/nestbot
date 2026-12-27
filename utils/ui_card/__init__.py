# -*- coding: utf-8 -*-
"""主程序的 UI 图片卡片渲染系统（purpose + templates）。

公开 API（见 docs/UI_CARD_TEMPLATE_SPEC.md）::

    render(purpose, data, *, template=None) -> bytes
    send_card(event, purpose, data, *, template=None, fallback_text=None) -> bool
    validate(purpose, data) -> None                  # 失败 ValueError
    list_purposes() -> list[str]
    list_templates(purpose=None) -> list[dict]
    get_template(purpose, name) -> TemplateSpec | None

模板在 ``utils/ui_card/templates/<purpose>/<name>.py``，由 registry 自动扫描。
本模块不依赖插件、web 或 transports（只用 utils.api.send_message 发送）。
"""
from __future__ import annotations

import base64

from .canvas import Canvas
from .purposes import PURPOSES, validate
from .registry import (
    TemplateSpec,
    all_templates,
    default_template,
    get_template,
    template_dict,
)

__all__ = [
    "Canvas", "TemplateSpec", "render", "send_card", "validate",
    "list_purposes", "list_templates", "get_template",
]


def list_purposes() -> list:
    return list(PURPOSES)


def list_templates(purpose=None) -> list:
    """模板摘要的纯数据列表（给设置页/预览页用）；可按 purpose 过滤。"""
    return [template_dict(t) for t in all_templates(purpose)]


def _resolve_template(purpose, template_name):
    if template_name:
        t = get_template(purpose, str(template_name))
        if t is None:
            raise ValueError(f"purpose {purpose!r} 没有模板 {template_name!r}")
        return t
    # 单次 template= 缺省 → 实例 config 的 UI_CARD_TEMPLATES[purpose] → 该用途默认模板
    try:
        from utils.config import get_config
        mapping = get_config("UI_CARD_TEMPLATES", {}) or {}
    except Exception:
        mapping = {}
    name = ""
    if isinstance(mapping, dict):
        v = mapping.get(purpose)
        if isinstance(v, str):
            name = v.strip()
    if name:
        t = get_template(purpose, name)
        if t is not None:
            return t
        print(f"[ui_card] UI_CARD_TEMPLATES[{purpose!r}]={name!r} 不存在，改用默认模板")
    t = default_template(purpose)
    if t is None:
        raise ValueError(
            f"purpose {purpose!r} 没有可用模板（未配置 UI_CARD_TEMPLATES，"
            f"也没有 is_default 模板）")
    return t


def render(purpose: str, data: dict, *, template: str | None = None) -> bytes:
    """校验数据 → 按用途/模板画图 → 返回 PNG bytes（不落盘）。"""
    validate(purpose, data)
    spec = _resolve_template(purpose, template)
    canvas = spec.draw(data)
    if not isinstance(canvas, Canvas):
        raise TypeError(
            f"模板 {spec.purpose}/{spec.name} 的 draw() 必须返回 Canvas，"
            f"实际是 {type(canvas).__name__}")
    if canvas.width != 750:
        raise ValueError(
            f"模板 {spec.purpose}/{spec.name} 宽度必须为 750，实际 {canvas.width}")
    if not (240 <= canvas.height <= 4096):
        raise ValueError(
            f"模板 {spec.purpose}/{spec.name} 高度 {canvas.height} 越界（240–4096）")
    return canvas.save_png()


def send_card(event, purpose: str, data: dict, *, template: str | None = None,
              fallback_text: str | None = None) -> bool:
    """渲染并作为图片消息发出去；渲染/发送失败时有 fallback_text 就发它。

    返回 True 表示图片段已交给 send_message 且没有被它拒绝（legacy WS 没有
    送达回执，send_message 返回 None 也按成功处理）；False 表示走了降级或失败。
    """
    from utils.api import send_message

    ok = False
    try:
        png = render(purpose, data, template=template)
        seg = [{"type": "image",
                "data": {"file": "base64://" + base64.b64encode(png).decode("ascii")}}]
        ret = send_message(event, seg)
        ok = True if ret is None else bool(ret)
    except Exception as e:
        print(f"[ui_card] 渲染/发送卡片失败: {type(e).__name__}: {e}")
        ok = False
    if not ok:
        if fallback_text:
            try:
                send_message(event, str(fallback_text))
            except Exception as e:
                print(f"[ui_card] 降级文本发送失败: {type(e).__name__}: {e}")
        return False
    return True
