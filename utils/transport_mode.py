# -*- coding: utf-8 -*-
"""transport 模式判定的唯一实现（2027-01-02 审查）。

原来 `main.py` / `app/event_pipeline.py` / `app/account_manager.py` 各写一份
dual / official / napcat 判定，而且已经分叉（event_pipeline 把 mode=="official" 也算官方，
main.py 只看 `_qq_official`）。后续改模式判定只改这里。
"""
from __future__ import annotations


def detect_mode(cfg_get):
    """按配置返回 'dual' | 'official' | 'napcat'。cfg_get(key, default) 取配置。"""
    try:
        trs = cfg_get("TRANSPORTS", ["napcat"])
    except Exception:
        trs = ["napcat"]
    if isinstance(trs, str):
        trs = [trs]
    trs = [str(t) for t in (trs or [])]
    if "official" in trs and "napcat" in trs:
        return "dual"
    try:
        platform = str(cfg_get("PLATFORM", "") or "").strip()
    except Exception:
        platform = ""
    if platform == "qq_official" or ("official" in trs and "napcat" not in trs):
        return "official"
    return "napcat"


def record_transport(event, mode=""):
    """这条事件来自哪条通道：official / napcat。

    统一后的口径（两边一致）：事件带 `_qq_official` 标记，或当前实例是纯官方模式
    （mode == "official"），都算官方事件；其余按 NapCat。
    """
    if (event or {}).get("_qq_official") or str(mode or "") == "official":
        return "official"
    return "napcat"
