# -*- coding: utf-8 -*-
"""UI 卡片模板注册表：扫描 utils/ui_card/templates/<purpose>/<name>.py。

每个模板模块暴露 ``TEMPLATE: TemplateSpec`` 与 ``draw(data) -> Canvas``。
registry 只在首次需要时加载；加载失败 / 元数据不合法 / sample_data 非法 的模板
会被跳过并打印原因（不会让一个坏模板拖垮整个机器人）。
"""
from __future__ import annotations

import importlib.util
import os
import re
import sys
import threading
from dataclasses import dataclass
from typing import Callable

from .canvas import Canvas
from .purposes import PURPOSES, validate

_NAME_RE = re.compile(r"^[a-z][a-z0-9_]{1,23}$")
_VERSION_RE = re.compile(r"^\d+\.\d+\.\d+$")
_TEMPLATE_ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "templates")


@dataclass(frozen=True)
class TemplateSpec:
    purpose: str
    name: str
    display_name: str
    description: str
    version: str
    draw: Callable[[dict], Canvas]
    sample_data: dict
    is_default: bool = False


_LOCK = threading.RLock()
_LOADED = False
_TEMPLATES = {}          # (purpose, name) -> TemplateSpec
_DEFAULTS = {}           # purpose -> name
_LOAD_ERRORS = []


def _meta_error(spec, purpose_dir, stem, path):
    if not isinstance(spec, TemplateSpec):
        return "TEMPLATE 不是 TemplateSpec 实例"
    if spec.purpose != purpose_dir:
        return f"purpose {spec.purpose!r} 与目录 {purpose_dir!r} 不一致"
    if spec.name != stem:
        return f"name {spec.name!r} 与文件名 {stem!r} 不一致"
    if spec.purpose not in PURPOSES:
        return f"未知 purpose {spec.purpose!r}"
    if not _NAME_RE.fullmatch(str(spec.name or "")):
        return f"name 不合规: {spec.name!r}"
    if not isinstance(spec.display_name, str) or not (2 <= len(spec.display_name) <= 16):
        return "display_name 长度必须是 2-16"
    if not isinstance(spec.description, str) or not (1 <= len(spec.description) <= 80):
        return "description 长度必须是 1-80"
    if not isinstance(spec.version, str) or not _VERSION_RE.fullmatch(spec.version):
        return f"version 不合规: {spec.version!r}"
    if not callable(spec.draw):
        return "draw 不可调用"
    if not isinstance(spec.sample_data, dict):
        return "sample_data 必须是 dict"
    if not isinstance(spec.is_default, bool):
        return "is_default 必须是 bool"
    try:
        validate(spec.purpose, spec.sample_data)
    except Exception as e:
        return f"sample_data 校验失败: {type(e).__name__}: {e}"
    return ""


def _load_one(purpose_dir, fn, path):
    stem = fn[:-3]
    modname = f"utils.ui_card._loaded_templates.{purpose_dir}.{stem}"
    spec = importlib.util.spec_from_file_location(modname, path)
    if spec is None or spec.loader is None:
        raise ImportError("cannot create module spec")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[modname] = mod
    try:
        spec.loader.exec_module(mod)
    except Exception:
        sys.modules.pop(modname, None)
        raise
    tmpl = getattr(mod, "TEMPLATE", None)
    err = _meta_error(tmpl, purpose_dir, stem, path)
    if err:
        raise ValueError(err)
    return tmpl


def _load_all():
    global _LOADED
    with _LOCK:
        if _LOADED:
            return
        _LOADED = True
        if not os.path.isdir(_TEMPLATE_ROOT):
            return
        for purpose_dir in sorted(os.listdir(_TEMPLATE_ROOT)):
            pdir = os.path.join(_TEMPLATE_ROOT, purpose_dir)
            if not os.path.isdir(pdir) or purpose_dir.startswith("_"):
                continue
            if purpose_dir not in PURPOSES:
                _LOAD_ERRORS.append(f"目录不是已登记 purpose: {purpose_dir}")
                continue
            if not os.path.isfile(os.path.join(pdir, "__init__.py")):
                continue
            for fn in sorted(os.listdir(pdir)):
                if not fn.endswith(".py") or fn == "__init__.py":
                    continue
                path = os.path.join(pdir, fn)
                try:
                    tmpl = _load_one(purpose_dir, fn, path)
                except Exception as e:
                    msg = f"{purpose_dir}/{fn} 加载失败: {type(e).__name__}: {e}"
                    _LOAD_ERRORS.append(msg)
                    print(f"[ui_card] {msg}")
                    continue
                key = (tmpl.purpose, tmpl.name)
                if key in _TEMPLATES:
                    msg = f"重复模板: {tmpl.purpose}/{tmpl.name}"
                    _LOAD_ERRORS.append(msg)
                    print(f"[ui_card] {msg}")
                    continue
                if tmpl.is_default:
                    if tmpl.purpose in _DEFAULTS:
                        msg = (f"purpose {tmpl.purpose} 有多个默认模板: "
                               f"{_DEFAULTS[tmpl.purpose]} / {tmpl.name}")
                        _LOAD_ERRORS.append(msg)
                        print(f"[ui_card] {msg}")
                        continue
                    _DEFAULTS[tmpl.purpose] = tmpl.name
                _TEMPLATES[key] = tmpl
        _finalize_defaults()


def _finalize_defaults():
    """有模板的 purpose 必须有且只有一个 is_default=True（spec §8）。

    2027-01-02 审查：原来「有模板但没有默认」会静默取字典序第一个并 print「暂用」，
    把硬约束降成了自动兜底；现在按 spec 视为非法：拒绝该 purpose 下的模板并记入 load_errors。
    """
    for purpose in sorted({p for (p, _n) in _TEMPLATES}):
        if purpose in _DEFAULTS:
            continue
        for key in [k for k in _TEMPLATES if k[0] == purpose]:
            _TEMPLATES.pop(key, None)
        msg = (f"purpose {purpose} 缺少 is_default=True 的模板，"
               f"已拒绝加载它的全部模板（见 UI_CARD_TEMPLATE_SPEC §8）")
        _LOAD_ERRORS.append(msg)
        print(f"[ui_card] {msg}")


def all_templates(purpose=None):
    _load_all()
    vals = list(_TEMPLATES.values())
    if purpose is not None:
        vals = [t for t in vals if t.purpose == purpose]
    return sorted(vals, key=lambda t: (list(PURPOSES).index(t.purpose)
                                       if t.purpose in PURPOSES else 99, t.name))


def get_template(purpose, name):
    _load_all()
    return _TEMPLATES.get((purpose, name))


def default_template(purpose):
    _load_all()
    name = _DEFAULTS.get(purpose)
    if not name:
        return None
    return _TEMPLATES.get((purpose, name))


def load_errors():
    _load_all()
    return list(_LOAD_ERRORS)


def template_dict(t):
    """给 list_templates / 面板用的纯数据摘要。"""
    return {
        "purpose": t.purpose,
        "name": t.name,
        "display_name": t.display_name,
        "description": t.description,
        "version": t.version,
        "is_default": bool(t.is_default or _DEFAULTS.get(t.purpose) == t.name),
        "sample_data": t.sample_data,
    }
