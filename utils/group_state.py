"""群成员状态：普通机器人(NapCat) / 官方机器人分别"在不在某个群"。

以前每次要用都去请求 `get_group_list`（视频解析判断"官方单通道"时尤其频繁）。
改成**事件/定时同步时写状态**，用的时候只读文件：

- NapCat：连接成功时 + 每 5 分钟同步一次群列表（全量覆盖）
- 官方：`GROUP_ADD_ROBOT` / `GROUP_DEL_ROBOT` 事件里更新（加群/退群）
- 面板：直接读 `<实例>/data/group_membership.json` 显示徽标

文件格式：
{
  "updated": 1796...,
  "napcat":   {"315471269": {"in": true, "name": "测试群", "ts": 1796...}},
  "official": {"315471269": {"in": true, "ts": 1796...}}
}
"""

from __future__ import annotations

import json
import os
import threading
import time

_INSTANCE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PATH = os.path.join(_INSTANCE, "data", "group_membership.json")
_lock = threading.Lock()


def _read() -> dict:
    try:
        with open(PATH, encoding="utf-8") as f:
            d = json.load(f) or {}
    except Exception:
        d = {}
    d.setdefault("napcat", {})
    d.setdefault("official", {})
    return d


def _write(d: dict) -> None:
    try:
        os.makedirs(os.path.dirname(PATH), exist_ok=True)
        tmp = PATH + ".tmp"
        d["updated"] = int(time.time())
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(d, f, ensure_ascii=False)
        os.replace(tmp, PATH)
        try:
            os.chmod(PATH, 0o644)
        except Exception:
            pass
    except Exception:
        pass


def set_napcat_snapshot(groups: dict) -> None:
    """全量覆盖 NapCat 侧群状态：{gid: name}"""
    now = int(time.time())
    with _lock:
        d = _read()
        d["napcat"] = {str(k): {"in": True, "name": str(v or ""), "ts": now}
                       for k, v in (groups or {}).items()}
        _write(d)


def set_napcat(gid: str, in_group: bool, name: str = "") -> None:
    gid = str(gid or "")
    if not gid:
        return
    with _lock:
        d = _read()
        rec = d["napcat"].get(gid) or {}
        rec.update({"in": bool(in_group), "ts": int(time.time())})
        if name:
            rec["name"] = str(name)
        d["napcat"][gid] = rec
        _write(d)


def set_official(gid: str, in_group: bool) -> None:
    """官方侧：加群/退群事件更新（gid 是 QQ 群号；未绑定时会是 group_openid）"""
    gid = str(gid or "")
    if not gid:
        return
    with _lock:
        d = _read()
        if in_group:
            d["official"][gid] = {"in": True, "ts": int(time.time())}
        else:
            rec = d["official"].get(gid) or {}
            rec.update({"in": False, "ts": int(time.time())})
            d["official"][gid] = rec
        _write(d)


def napcat_ids() -> set:
    with _lock:
        d = _read()
    return {k for k, v in d["napcat"].items() if (v or {}).get("in")}


def official_ids() -> set:
    with _lock:
        d = _read()
    return {k for k, v in d["official"].items() if (v or {}).get("in")}


def napcat_in_group(gid: str, max_age: int = 900) -> bool:
    """NapCat 在不在这个群；状态太旧就返回 None（调用方自己决定要不要刷新）"""
    gid = str(gid or "")
    with _lock:
        d = _read()
    rec = (d["napcat"].get(gid) or {})
    if not rec:
        return None
    if max_age and time.time() - float(rec.get("ts") or 0) > max_age:
        return None
    return bool(rec.get("in"))


_BIND_CACHE = {"ts": 0.0, "ids": set()}


def _bound_group_ids() -> set:
    """官方已绑定的群号（qq_bindings.json，60 秒缓存）——官方的权威"在群"来源。"""
    now = time.time()
    if _BIND_CACHE["ts"] and now - _BIND_CACHE["ts"] < 60:
        return _BIND_CACHE["ids"]
    ids = set()
    try:
        import json as _json
        inst = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        with open(os.path.join(inst, "data", "qq_bindings.json"), encoding="utf-8") as f:
            d = _json.load(f) or {}
        for _oid, g in (d.get("groups") or {}).items():
            gid = str((g or {}).get("group_id") or "")
            if gid:
                ids.add(gid)
    except Exception:
        pass
    _BIND_CACHE["ts"] = now
    _BIND_CACHE["ids"] = ids
    return ids


def official_in_group(gid: str) -> bool:
    """官方机器人是否在群里（绑定表为准 + 加群/退群事件合并）。"""
    gid = str(gid or "")
    if not gid:
        return False
    if gid in _bound_group_ids():
        return True
    with _lock:
        d = _read()
    for k, v in d["official"].items():
        if str(k) == gid and (v or {}).get("in"):
            return True
    return False


def group_channel_state(gid: str) -> str:
    """群的通道状态（三类）：
    - "dual"          官方 + 普通机器人都在
    - "official_only" 只有官方
    - "napcat_only"   只有普通机器人
    - "none"          都不在 / 未知
    """
    gid = str(gid or "")
    n = gid in napcat_ids()
    o = official_in_group(gid)
    if n and o:
        return "dual"
    if o:
        return "official_only"
    if n:
        return "napcat_only"
    return "none"


_CHANNEL_MODE_CACHE = {"ts": 0.0, "cfg": {}}


def _channel_mode_cfg() -> dict:
    """实例 config 里的通道管控：CHANNEL_MODE（全局默认）+ GROUP_CHANNEL_MODE（按群覆盖）。"""
    now = time.time()
    cache = _CHANNEL_MODE_CACHE
    if cache["ts"] and now - cache["ts"] < 30:
        return cache["cfg"]
    cfg = {}
    try:
        import json as _json
        inst = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        with open(os.path.join(inst, "config.json"), encoding="utf-8") as f:
            d = _json.load(f) or {}
        cfg["global"] = str(d.get("CHANNEL_MODE") or "auto").strip().lower()
        cfg["groups"] = {str(k): str(v).strip().lower()
                         for k, v in (d.get("GROUP_CHANNEL_MODE") or {}).items()}
    except Exception:
        cfg = {"global": "auto", "groups": {}}
    cache["ts"] = now
    cache["cfg"] = cfg
    return cfg


def allowed_transports(gid: str) -> list[str]:
    """该群当前允许出站的通道列表（按配置的管控模式 + 在群状态）。

    模式：auto（默认，谁在谁发）/ official_only / napcat_only / dual（协同）。
    返回 ["official", "napcat"] 之类的子集；空列表 = 该群没有任何可用通道。
    """
    gid = str(gid or "")
    cfg = _channel_mode_cfg()
    mode = cfg["groups"].get(gid, cfg["global"])
    state = group_channel_state(gid)
    if mode == "official_only":
        # 2026-12-04 修：原写法 `"official" in ("dual", "official_only")` 是拿通道名去比状态名，
        # 恒为 False，导致 official_only 模式返回空列表 → 投递器 order 为空 → 该群出站全部静默丢弃。
        return ["official"] if state in ("dual", "official_only") else []
    if mode == "napcat_only":
        return ["napcat"] if state in ("dual", "napcat_only") else []
    if mode == "dual":
        # 协同：两者都在才同时允许；只有一边就退回那一边
        if state == "dual":
            return ["official", "napcat"]
        if state == "official_only":
            return ["official"]
        if state == "napcat_only":
            return ["napcat"]
        return []
    # auto：谁在谁发
    if state == "dual":
        return ["official", "napcat"]
    if state == "official_only":
        return ["official"]
    if state == "napcat_only":
        return ["napcat"]
    return []
