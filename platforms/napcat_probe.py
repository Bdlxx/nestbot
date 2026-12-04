# -*- coding: utf-8 -*-
"""用同机 NapCat 实例当"眼睛"，给官方机器人找 QQ 群号。

为什么需要
----------
QQ 官方机器人的群事件只有 `group_openid`，没有 QQ 群号；而老插件的世界（分群开关、
签到、结婚、面板群卡片）全是 QQ 群号，所以必须绑一次（旧做法：/绑定群号 <群号> 手输）。

关键发现（2026-11-24 实测）
--------------------------
官方机器人在 QQ 群里**也有 QQ 号**（本机是 4016403846，昵称「依星」），并且同机的
NapCat 实例（依星/羽笙/凛紫）能看到：
  · 群成员列表 → 官方机器人在哪些群（`get_group_member_info`）
  · 群消息历史 → 群里刚说过什么（`get_group_msg_history`）

于是可以让这些机器人"顺手"帮忙对号：先缩到候选群，再用内容/一次性校验码唯一定位。

本模块**只读**：只 POST get_status / get_group_list / get_group_member_info /
get_group_msg_history，不发消息、不改数据；发送和绑定由 `autobind.AutoBinder` 做。

⚠️ 访问凭据：直接读各实例 `config.json` 的 NAPCAT_HTTP / ACCESS_TOKEN（与掉线监控同一套
做法），不在别处另存一份。
"""

import json
import os
import time
from concurrent.futures import ThreadPoolExecutor

import requests

# 这些 action 都属于"看一眼"，参数很少；给一个偏短的超时，别把自动绑定卡死
DEFAULT_TIMEOUT = 6.0


def load_instances(base_dir, timeout=DEFAULT_TIMEOUT):
    """扫描 <base>/<实例>/config.json，返回可用 NapCat 实例（跳过官方机器人自己）。"""
    out = []
    try:
        names = sorted(os.listdir(base_dir))
    except Exception:
        return out
    for name in names:
        inst_dir = os.path.join(base_dir, name)
        conf = os.path.join(inst_dir, "config.json")
        if not os.path.isfile(conf):
            continue
        try:
            with open(conf, encoding="utf-8") as f:
                cfg = json.load(f) or {}
        except Exception:
            continue
        if str(cfg.get("PLATFORM") or "").strip() == "qq_official":
            continue                      # 官方实例自己不是"眼睛"
        http = str(cfg.get("NAPCAT_HTTP") or "").rstrip("/")
        if not http:
            continue
        out.append({
            "dir": inst_dir,
            "qq": str(cfg.get("BOT_QQ") or name),
            "name": str(cfg.get("BOT_NAME") or name),
            "http": http,
            "token": str(cfg.get("ACCESS_TOKEN") or ""),
            "timeout": float(timeout),
        })
    return out


def _post(inst, action, params=None, timeout=None):
    url = inst["http"] + "/" + action
    q = {"access_token": inst["token"]} if inst.get("token") else {}
    resp = requests.post(url, params=q, json=(params or {}),
                         timeout=timeout or inst.get("timeout") or DEFAULT_TIMEOUT)
    try:
        return resp.json()
    except Exception:
        return {}


def online(inst):
    """账号在线（接口不通/异常一律按离线，和面板/掉线监控口径一致）。"""
    try:
        j = _post(inst, "get_status", {})
        return bool((j.get("data") or {}).get("online"))
    except Exception:
        return False


def group_list(inst):
    """该实例的群列表：[{group_id, name}]（失败返回空列表）。"""
    try:
        j = _post(inst, "get_group_list", {})
    except Exception:
        return []
    out = []
    for g in (j.get("data") or []):
        gid = str(g.get("group_id") or "").strip()
        if gid:
            out.append({"group_id": gid, "name": str(g.get("group_name") or "")})
    return out


def has_member(inst, group_id, user_id):
    """user_id（QQ 号）在不在这个群里。"""
    try:
        j = _post(inst, "get_group_member_info",
                  {"group_id": int(group_id), "user_id": int(user_id), "no_cache": True})
    except Exception:
        return False
    return j.get("status") == "ok" and bool(j.get("data"))


def recent_messages(inst, group_id, count=15):
    """最近 count 条消息：[{text, time, user_id, nick}]。"""
    try:
        j = _post(inst, "get_group_msg_history",
                  {"group_id": int(group_id), "count": int(count)})
    except Exception:
        return []
    out = []
    for m in ((j.get("data") or {}).get("messages") or []):
        text = "".join((s.get("data") or {}).get("text", "")
                       for s in (m.get("message") or []) if s.get("type") == "text")
        sender = m.get("sender") or {}
        out.append({
            "text": text,
            "time": int(m.get("time") or 0),
            "user_id": str(sender.get("user_id") or ""),
            "nick": str(sender.get("card") or sender.get("nickname") or ""),
        })
    return out


class Probe:
    """跨实例的只读观察器（群列表/成员/消息历史都并行查，别串行等）。"""

    def __init__(self, base_dir, timeout=DEFAULT_TIMEOUT, workers=8):
        self.base_dir = base_dir
        self.timeout = timeout
        self.workers = max(1, int(workers))

    # ---------------- 基础 ----------------
    def instances(self):
        return [i for i in load_instances(self.base_dir, self.timeout) if i]

    def candidates(self, official_qq):
        """官方机器人所在的群（QQ 群号去重）：[{group_id, name, inst_name, bot_qq}]。

        官方机器人可能同时在多个群 → 返回多条，交给 AutoBinder 消歧。
        """
        official_qq = str(official_qq or "").strip()
        if not official_qq.isdigit():
            return []
        insts = self.instances()
        if not insts:
            return []
        with ThreadPoolExecutor(max_workers=self.workers) as ex:
            pairs = list(ex.map(lambda i: (i, group_list(i)), insts))
        jobs = [(inst, g) for inst, groups in pairs for g in groups]
        if not jobs:
            return []

        def _probe(item):
            inst, g = item
            return inst, g, has_member(inst, g["group_id"], official_qq)

        found = {}
        with ThreadPoolExecutor(max_workers=self.workers) as ex:
            for inst, g, ok in ex.map(_probe, jobs):
                if ok and g["group_id"] not in found:
                    found[g["group_id"]] = {
                        "group_id": g["group_id"],
                        "name": g["name"],
                        "inst_name": inst["name"],
                        "bot_qq": inst["qq"],
                    }
        return list(found.values())

    def find_text(self, text, candidates=None, *, within_sec=600, count=15,
                  now=None, exact=False):
        """在候选群（candidates=None 时＝所有群）最近消息里找这段文字。

        返回按群号去重的匹配：[{group_id, name, inst_name, bot_qq, msg_text, msg_time}]。
        `exact=True` 要求整条消息相等；默认是"包含"。
        """
        needle = (text or "").strip()
        if not needle:
            return []
        now = time.time() if now is None else now
        groups = list(candidates or [])
        if not groups:
            # 没有候选（取不到官方 QQ 号，或候选为空）→ 退化为扫全部群
            for inst, g in self._all_groups():
                groups.append({"group_id": g["group_id"], "name": g["name"],
                               "inst_name": inst["name"], "bot_qq": inst["qq"]})
        if not groups:
            return []

        insts = {i["qq"]: i for i in self.instances()}
        # 候选里可能有已下线的实例 → 跳过它，但别把整次查询作废
        jobs = [(insts[g["bot_qq"]], g) for g in groups if g.get("bot_qq") in insts]
        if not jobs:
            return []

        def _scan(item):
            inst, g = item
            msgs = recent_messages(inst, g["group_id"], count)
            for m in reversed(msgs):       # 从新往旧找
                tx = (m.get("text") or "").strip()
                if not tx:
                    continue
                hit = (tx == needle) if exact else (needle in tx)
                if not hit:
                    continue
                if within_sec and m.get("time") and now - int(m["time"]) > within_sec:
                    continue
                return {"group_id": g["group_id"], "name": g.get("name") or "",
                        "inst_name": inst["name"], "bot_qq": inst["qq"],
                        "msg_text": tx[:80], "msg_time": int(m.get("time") or 0)}
            return None

        out, seen = [], set()
        with ThreadPoolExecutor(max_workers=self.workers) as ex:
            for hit in ex.map(_scan, jobs):
                if hit and hit["group_id"] not in seen:
                    seen.add(hit["group_id"])
                    out.append(hit)
        return out

    def find_message(self, group_id, text, *, within_sec=120, count=30, now=None):
        """在**指定 QQ 群**里找这段文字，返回带发送者 QQ 号的匹配（用户识别用）。

        跨实例并行查同一群（谁在线谁答）；按 (QQ号, 时间, 文本) 去重。
        """
        needle = (text or "").strip()
        if not needle:
            return []
        now = time.time() if now is None else now
        insts = self.instances()
        if not insts:
            return []

        def _scan(inst):
            for m in reversed(recent_messages(inst, group_id, count)):
                tx = (m.get("text") or "").strip()
                if not tx or needle not in tx:
                    continue
                if within_sec and m.get("time") and now - int(m["time"]) > within_sec:
                    continue
                return {"group_id": str(group_id), "user_id": str(m.get("user_id") or ""),
                        "nick": m.get("nick") or "", "msg_text": tx[:80],
                        "msg_time": int(m.get("time") or 0)}
            return None

        out, seen = [], set()
        with ThreadPoolExecutor(max_workers=self.workers) as ex:
            for hit in ex.map(_scan, insts):
                if not hit or not hit["user_id"]:
                    continue
                key = (hit["user_id"], hit["msg_time"], hit["msg_text"])
                if key in seen:
                    continue
                seen.add(key)
                out.append(hit)
        return out

    def _all_groups(self):
        insts = self.instances()
        if not insts:
            return []
        with ThreadPoolExecutor(max_workers=self.workers) as ex:
            pairs = list(ex.map(lambda i: (i, group_list(i)), insts))
        return [(inst, g) for inst, groups in pairs for g in groups]
