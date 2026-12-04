"""P2 分发器：主源过滤 + 双源合并 + 投影给插件链。

数据流（计划书 §3）：
    transport → canonical → 主源判定(lease) → 去重(merge) → store 落库 → 插件链

- **只有主源事件**会进插件链；非主源事件记 `role=shadow` 的 observation（落库、不触发、不回复）。
- 同一逻辑消息两端都到时，`Deduper` 用 `dedupe_key` 合并成同一个 `cid`：
  一条 message + 两条 observation；插件只跑一次（"AI 只回一次"）。
- 插件看到的仍是 OneBot v11 dict（`project()` 只增不删，额外挂 `_canonical`）。

P2 尚未接入线上：承载进程/数据归属待拍板；本模块先由测试与未来的组装器使用。
"""

from __future__ import annotations

import time
from typing import Callable, Iterable, Optional

from core.canonical import canonicalize, project
from core.dedupe import Deduper, PrimaryLease


class Dispatcher:
    def __init__(self, handlers: Iterable[Callable[[dict], bool]], *,
                 order: Iterable[str] = ("official", "napcat"), lease_ttl: int = 120,
                 store=None, self_ids: Iterable[str] = (),
                 official_groups: Iterable[str] = (), now=time.time,
                 on_identity: Optional[Callable[[str, str, str], None]] = None,
                 log: Callable[[str], None] = print) -> None:
        self.handlers = list(handlers)
        self.lease = PrimaryLease(order, ttl=lease_ttl, now=now)
        self.deduper = Deduper(now=now)
        self.store = store
        self.self_ids = {str(x) for x in self_ids if str(x)}
        # 明确指定"官方为主源"的群（灰度用）；值可以是群号或 qq:<群号>
        self.official_groups = {str(x) for x in official_groups if str(x)}
        # 双源同一 cid 的 uid（官方 openid ↔ NapCat QQ）：只在实例自己的消息库里配对，
        # 不调用其他账号/校验码（用户 2026-11-25 明确要求）。
        self.on_identity = on_identity
        self._cid_uids: dict[str, dict[str, str]] = {}
        self._ident_seen: set[tuple[str, str]] = set()
        # 未绑定时官方 uid=openid、NapCat uid=QQ，dedupe_key 不同、cid 不会合并；
        # 用「同会话 + 同文本 + 时间接近」在本地消息流里配对，不询问其他账号。
        self._local_index: dict[tuple, list[tuple]] = {}
        # 官方群消息权限：收到过全量消息（GROUP_MESSAGE_CREATE）才算 authorized；
        # 只收到 @ 消息（GROUP_AT_MESSAGE_CREATE）的群，官方不能当主源。
        self._official_full: set[str] = set()
        self._official_at_only: set[str] = set()
        self._seen = {"napcat": set(), "official": set()}
        self.now = now
        self.log = log
        self._stats = {"events": 0, "primary": 0, "shadow": 0, "deduped": 0,
                       "dispatched": 0, "handled": 0, "errors": 0}

    # ---- 健康 ----
    def set_health(self, transport: str, *, online: Optional[bool] = None,
                   authorized: Optional[bool] = None) -> None:
        self.lease.set_health(transport, online=online, authorized=authorized)

    # ---- 入站 ----
    def submit(self, transport: str, event) -> dict:
        self._stats["events"] += 1
        if not isinstance(event, dict):
            self._stats["errors"] += 1
            return {"dispatched": False, "reason": "not-dict"}
        try:
            ce = canonicalize(transport, event, self_ids=self.self_ids)
        except Exception as e:
            self._stats["errors"] += 1
            self.log(f"[分发] 规范化失败 {transport}: {type(e).__name__}: {e}")
            return {"dispatched": False, "reason": "canonical-error"}

        sid = ce.get("sid")
        self._note_official_capability(transport, sid, event)
        primary = self._primary_for(transport, sid)
        if sid:
            self._seen.setdefault(transport, set()).add(sid)
        role = "primary" if transport == primary else "shadow"

        cid, should_dispatch = self.deduper.resolve(
            ce.get("dedupe_key"), role=role, window=ce.get("dedupe_window"))
        if self.store is not None:
            try:
                self.store.merge_canonical(ce, role=role, cid=cid, primary_transport=primary)
            except Exception as e:
                self._stats["errors"] += 1
                self.log(f"[分发] 落库失败: {type(e).__name__}: {e}")

        # 双源身份配对：优先用「同 cid 的两个 observation」，未绑定时再用
        # 「同会话 + 同文本 + 时间接近」配对（不调用其他账号/校验码）。
        try:
            if (self.on_identity is not None and ce.get("kind") == "chat"
                    and ce.get("direction") == "in" and ce.get("uid")):
                per = self._cid_uids.setdefault(cid, {})
                per[str(transport)] = str(ce.get("uid"))
                self._match_identity_local(ce, event, transport, sid)
                if len(self._cid_uids) > 2000:
                    self._cid_uids = {k: v for k, v in list(self._cid_uids.items())[-1000:]}
        except Exception as e:
            self.log(f"[分发] 身份配对失败: {type(e).__name__}: {e}")

        if role == "shadow":
            self._stats["shadow"] += 1
            return {"role": role, "cid": cid, "dispatched": False}
        self._stats["primary"] += 1
        if not should_dispatch:
            self._stats["deduped"] += 1
            return {"role": role, "cid": cid, "dispatched": False, "deduped": True}

        self._stats["dispatched"] += 1
        event2 = project(ce, role="primary", cid=cid)
        handled = False
        for handler in self.handlers:
            try:
                handled = bool(handler(event2))
            except Exception as e:
                self._stats["errors"] += 1
                self.log(f"[分发] 插件异常: {type(e).__name__}: {e}")
                continue
            if handled:
                self._stats["handled"] += 1
                break
        return {"role": role, "cid": cid, "dispatched": True, "handled": handled}

    # ---- 主源判定（灰度策略）----
    def _match_identity_local(self, ce: dict, event: dict, transport: str,
                              sid: Optional[str]) -> None:
        """在实例自己的消息流里配对 openid ↔ QQ（文本相同、同会话、5 秒内）。"""
        if self.on_identity is None:
            return
        text = str(ce.get("text_norm") or "")
        if len(text) < 2:
            return
        sender = event.get("sender") or {}
        name = str(sender.get("card") or sender.get("nickname") or "")
        now = float(ce.get("ts") or self.now())
        # 先查本地消息库：按「发送时间 + 内容」匹配另一条通道的事件（官方先到/NapCat 后到都能配）
        try:
            if self.store is not None and hasattr(self.store, "find_peer_uid"):
                self.store.flush(timeout=0.2)
                peer = self.store.find_peer_uid(str(transport), str(sid or ""),
                                                text, int(now), window=10)
                if peer.startswith("openid:") or peer.startswith("qq:"):
                    if str(transport) == "official":
                        off, nc = ce.get("uid"), peer
                    else:
                        off, nc = peer, ce.get("uid")
                    if str(off).startswith("openid:") and str(nc).startswith("qq:"):
                        pair = (str(off), str(nc))
                        if pair not in self._ident_seen:
                            self._ident_seen.add(pair)
                            self.on_identity(pair[0], pair[1], str(sid or ""))
                            return
        except Exception as e:
            self.log(f"[分发] 消息库身份配对失败: {type(e).__name__}: {e}")
        key = (str(sid or ""), text)
        rows = self._local_index.setdefault(key, [])
        rows[:] = [r for r in rows if now - r[0] <= 30]
        for ts, tr, uid, nm in rows:
            if tr == transport:
                continue
            if abs(now - ts) > 5:
                continue
            # 不要求昵称一致：官方是 QQ 昵称、NapCat 可能是群名片，常对不上；
            # 用「同会话 + 同文本 + 5 秒内」已经足够严格。
            if tr == "official":
                off, nc = uid, ce.get("uid")
            else:
                off, nc = ce.get("uid"), uid
            if not (str(off).startswith("openid:") and str(nc).startswith("qq:")):
                continue
            pair = (str(off), str(nc))
            if pair in self._ident_seen:
                continue
            self._ident_seen.add(pair)
            self.on_identity(pair[0], pair[1], str(sid or ""))
            break
        rows.append((now, str(transport), str(ce.get("uid") or ""), name))
        if len(self._local_index) > 2000:
            self._local_index = dict(list(self._local_index.items())[-1000:])

    def _note_official_capability(self, transport: str, sid, event: dict) -> None:
        if transport != "official" or not sid:
            return
        meta = event.get("_qq_official") or {}
        if not meta:
            return
        if bool(meta.get("full_message")):
            self._official_full.add(str(sid))
            self._official_at_only.discard(str(sid))
        elif str(meta.get("event") or "") == "GROUP_AT_MESSAGE_CREATE":
            # 官方只收到 @ 消息：该群未授权全量，NapCat 才是主源
            self._official_at_only.add(str(sid))

    def _primary_for(self, transport: str, sid) -> str:
        """按灰度策略选主源。

        - `official_groups` 里的群：官方在线就是官方（本阶段只放测试群）；
        - 官方先出现、且这个群还没见过 NapCat（官方独有群）：官方主源；
        - 其余：NapCat 主源（保持现状，避免把官方独有群判成 shadow 后无人处理）；
        - 官方离线时一律 NapCat。
        """
        off_ok = self.lease.healthy("official")
        nap_ok = self.lease.healthy("napcat")
        sids = {sid, str(sid or "").split(":", 1)[-1]}
        # 官方在本群只收到 @ 消息（未授权全量）→ 官方永远不当主源
        if str(sid) in self._official_at_only and str(sid) not in self._official_full:
            return "napcat" if nap_ok else "official"
        if sids & self.official_groups and off_ok:
            return "official"
        # 这个群已经明确见过官方（双在场或官方独有）→ 官方主源
        if sid in self._seen.get("official", set()) and off_ok:
            return "official"
        if transport == "official" and sid not in self._seen.get("napcat", set()) and off_ok:
            return "official"
        if nap_ok:
            return "napcat"
        if off_ok:
            return "official"
        return self.lease.primary_for(sid) if sid else transport

    # ---- 状态 ----
    def stats(self) -> dict:
        out = dict(self._stats)
        out.update(self.deduper.stats())
        out["order"] = list(self.lease.order)
        out["lease_ttl"] = self.lease.ttl
        return out
