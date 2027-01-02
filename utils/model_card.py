# -*- coding: utf-8 -*-
"""旧入口兼容层：模型列表卡片。

2026-12-27 起真正的绘制在 ``utils.ui_card`` 的 ``list`` purpose + ``classic``
模板。这里保留旧签名和「返回 PNG 路径」的约定；新代码请直接用 ui_card。
"""
import os
import time

import utils.status_card as _sc
from utils import ui_card

_TAG_KIND = {
    "当前": "success",
    "识图": "info",
    "纯文本": "muted",
    "已关闭": "warn",
}


def _tag(t):
    if isinstance(t, dict):
        return {"text": str(t.get("text") or ""),
                "kind": t.get("kind") or "muted"}
    text = str(t or "")
    return {"text": text, "kind": _TAG_KIND.get(text, "muted")}


def render_model_list(rows, subtitle="", footer=None, out_path=None):
    """rows: [{"name","model","tags":[...],"cur":bool,"on":bool}]（旧签名）"""
    items = []
    for r in rows or []:
        items.append({
            "title": str(r.get("name") or r.get("title") or ""),
            "subtitle": str(r.get("model") or r.get("subtitle") or ""),
            "tags": [_tag(t) for t in (r.get("tags") or [])],
            "muted": not bool(r.get("on", True)),
        })
    data = {
        "title": "模型列表",
        "subtitle": subtitle or "",
        "items": items,
        "footer": footer or "",
    }
    png = ui_card.render("list", data)
    if out_path is None:
        out_dir = os.path.join(_sc._data_dir(), "status_img")
        os.makedirs(out_dir, exist_ok=True)
        _sc._prune_old(out_dir)
        out_path = os.path.join(out_dir, f"models_{int(time.time() * 1000)}.png")
    parent = os.path.dirname(os.path.abspath(out_path))
    if parent:
        os.makedirs(parent, exist_ok=True)
    with open(out_path, "wb") as f:
        f.write(png)
    return out_path
