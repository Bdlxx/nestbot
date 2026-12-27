# -*- coding: utf-8 -*-
"""旧入口兼容层：群状态卡 / 实例在线状态卡。

2026-12-27 起真正的绘制在 ``utils.ui_card`` 的 ``status`` purpose + ``classic``
模板（旧白卡版式）。这里保留原来的函数签名与 ``out_path`` 返回路径的约定，
旧调用方（group_status / instance_status）不需要改。

新代码请直接用 ``utils.ui_card.render/send_card``，不要再用这里的内部函数。
"""
import os
import time

from utils import ui_card

W, H = 750, 1000
PAD = 44


def _data_dir():
    from utils.paths import data_dir
    return data_dir()


def _write(png: bytes, prefix: str, out_path=None) -> str:
    if out_path is None:
        out_dir = os.path.join(_data_dir(), "status_img")
        os.makedirs(out_dir, exist_ok=True)
        out_path = os.path.join(out_dir, f"{prefix}_{int(time.time() * 1000)}.png")
    parent = os.path.dirname(os.path.abspath(out_path))
    if parent:
        os.makedirs(parent, exist_ok=True)
    with open(out_path, "wb") as f:
        f.write(png)
    return out_path


def render_status(title, subtitle, rows, out_path=None, footer=None, avatar=None):
    """rows: [{"name": 名称, "on": bool, "kind": "on|off|mode", "indent": bool, "label": 可选小字}]"""
    data = {
        "title": title or "群",
        "subtitle": subtitle or "",
        "rows": list(rows or []),
        "warn": "",
        "footer": footer or "",
        "avatar": avatar,
    }
    png = ui_card.render("status", data)
    return _write(png, "status", out_path)


def render_instance_status(model, out_path=None):
    """model: utils.instance_status.build_card_model() 的返回（blocks → sections）。"""
    model = model or {}
    data = {
        "title": model.get("title") or "实例在线状态",
        "subtitle": model.get("subtitle") or "",
        "warn": model.get("warn") or "",
        "footer": model.get("footer") or "",
        "sections": list(model.get("blocks") or []),
    }
    png = ui_card.render("status", data)
    return _write(png, "instances", out_path)
