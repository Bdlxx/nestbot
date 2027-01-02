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

import queue
import threading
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
                 official_full_ttl: int = 1800,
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
        # 消息库回查的后台线程（见 _match_identity_local）：收线程上只做内存匹配
        self._ident_q: "queue.Queue[tuple]" = queue.Queue(maxsize=200)
        self._ident_worker: Optional[threading.Thread] = None
        self._ident_worker_lock = threading.Lock()
        # 未绑定时官方 uid=openid、NapCat uid=QQ，dedupe_key 不同、cid 不会合并；
        # 用「同会话 + 同文本 + 时间接近」在本地消息流里配对，不询问其他账号。
        self._local_index: dict[tuple, list[tuple]] = {}
        # 官方群消息权限：收到过全量消息（GROUP_MESSAGE_CREATE）才算 authorized；
        # 只收到 @ 消息（GROUP_AT_MESSAGE_CREATE）的群，官方不能当主源。
        # 2026-12-04：`_official_full` 原来是只增不减的集合 —— 群主收回「获取全部群消息」
        # 权限后，官方仍被当成主源，NapCat 侧事件是 shadow，该群大部分消息被丢弃。
        # 改成带 TTL 的时间戳表：超过 official_full_ttl（默认 30 分钟）没再收到全量消息就失效。
        self._official_full: dict[str, float] = {}
        self.official_full_ttl = float(official_full_ttl)
        self._official_at_only: set[str] = set()
        self._seen = {"napcat": set(), "official": set()}
        self.now = now
        self.log = log
        self._stats = {"events": 0, "primary": 0, "shadow": 0, "deduped": 0,
                       "dispatched": 0, "handled": 0, "errors": 0}
        # 2027-01-02 审查 #4：NapCat WS 线程与官方 worker 线程会同时 submit/observe_identity。
        # 下面这些可变状态（_stats/_seen/_official_*/_local_index/_cid_uids/_ident_seen）
        # 统一由 _lock 保护；插件 handler 与 on_identity 回调**不在锁内**调用，避免慢回调
        # 卡住另一条收线程，也避免回调重入死锁。deduper / lease 自带锁。
        self._lock = threading.RLock()

    # ---- 健康 ----
    def set_health(self, transport: str, *, online: Optional[bool] = None,
                   authorized: Optional[bool] = None) -> None:
        self.lease.set_health(transport, online=online, authorized=authorized)

    # ---- 入站 ----
    def _stat_inc(self, key: str, n: int = 1) -> None:
        with self._lock:
            self._stats[key] = self._stats.get(key, 0) + n

    def submit(self, transport: str, event) -> dict:
        self._stat_inc("events")
        if not isinstance(event, dict):
            self._stat_inc("errors")
            return {"dispatched": False, "reason": "not-dict"}
        try:
            ce = canonicalize(transport, event, self_ids=self.self_ids)
        except Exception as e:
            self._stat_inc("errors")
            self.log(f"[分发] 规范化失败 {transport}: {type(e).__name__}: {e}")
            return {"dispatched": False, "reason": "canonical-error"}

        sid = ce.get("sid")
        with self._lock:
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
                self._stat_inc("errors")
                self.log(f"[分发] 落库失败: {type(e).__name__}: {e}")

        # 双源身份配对：优先用「同 cid 的两个 observation」，未绑定时再用
        # 「同会话 + 同文本 + 时间接近」配对（不调用其他账号/校验码）。
        try:
            if (self.on_identity is not None and ce.get("kind") == "chat"
                    and ce.get("direction") == "in" and ce.get("uid")):
                with self._lock:
                    per = self._cid_uids.setdefault(cid, {})
                    per[str(transport)] = str(ce.get("uid"))
                    if len(self._cid_uids) > 2000:
                        self._cid_uids = {k: v for k, v in list(self._cid_uids.items())[-1000:]}
                for pair, pair_sid in self._match_identity_local(ce, event, transport, sid):
                    self._notify_identity(pair, pair_sid)
        except Exception as e:
            self.log(f"[分发] 身份配对失败: {type(e).__name__}: {e}")

        if role == "shadow":
            self._stat_inc("shadow")
            return {"role": role, "cid": cid, "dispatched": False}
        self._stat_inc("primary")
        if not should_dispatch:
            self._stat_inc("deduped")
            return {"role": role, "cid": cid, "dispatched": False, "deduped": True}

        self._stat_inc("dispatched")
        event2 = project(ce, role="primary", cid=cid)
        handled = False
        for handler in self.handlers:
            try:
                handled = bool(handler(event2))
            except Exception as e:
                self._stat_inc("errors")
                self.log(f"[分发] 插件异常: {type(e).__name__}: {e}")
                continue
            if handled:
                self._stat_inc("handled")
                break
        return {"role": role, "cid": cid, "dispatched": True, "handled": handled}

    def _notify_identity(self, pair, sid) -> None:
        """锁外调用 on_identity（写绑定可能落盘/开连接，不能在 Dispatcher 锁内）。"""
        try:
            self.on_identity(pair[0], pair[1], sid)
        except Exception as e:
            self.log(f"[分发] 身份绑定回调失败: {type(e).__name__}: {e}")

    def observe_identity(self, transport: str, event) -> bool:
        """只把一条消息送进「本地双源身份配对」索引。

        绑定校验门会在进插件链之前拦下未绑定 openid 的官方消息；这些消息进不了
        ``submit``，原有的内容配对就永远看不到官方侧。调用方（双接入
        ``DualHost``）在官方 runtime 的绑定门之前调用本方法：只 canonicalize +
        本地内容配对，不落库、不计数、不投影给插件，保持未绑定消息的拦截语义。
        返回 True 表示本次调用完成了一组配对（不代表写绑定一定成功）。
        """
        if self.on_identity is None or not isinstance(event, dict):
            return False
        try:
            ce = canonicalize(transport, event, self_ids=self.self_ids)
        except Exception as e:
            self.log(f"[分发] 身份配对规范化失败 {transport}: {type(e).__name__}: {e}")
            return False
        if ce.get("kind") != "chat" or ce.get("direction") != "in" or not ce.get("uid"):
            return False
        with self._lock:
            before = len(self._ident_seen)
        try:
            pairs = self._match_identity_local(ce, event, transport, ce.get("sid"))
        except Exception as e:
            self.log(f"[分发] 本地身份配对观察失败: {type(e).__name__}: {e}")
            pairs = []
        for pair, pair_sid in pairs:
            self._notify_identity(pair, pair_sid)
        return bool(pairs)

    # ---- 主源判定（灰度策略）----
    def _match_identity_local(self, ce: dict, event: dict, transport: str,
                              sid: Optional[str]) -> list:
        """在实例自己的消息流里配对 openid ↔ QQ；返回 [(pair, sid)]（由调用方在锁外通知）。

        2026-12-04：原来是"先 `store.flush(0.2)` 再开 sqlite 连接查库"，而这段跑在
        **收线程**上、对每条聊天消息都执行一遍 —— dual 实例里等于每条消息一次线程创建
        + 最多 200ms 等待 + 一次查询。现在拆成两层：
        - 内存索引（同会话 + 同文本 + 5 秒）：同步，绝大多数情况直接命中；
        - 消息库回查（10 秒窗口，覆盖重启/乱序等边角）：丢给后台线程，不占收线程。
        2027-01-02：索引/已配对集合在 self._lock 内读写；on_identity 不在锁内调用。
        """
        if self.on_identity is None:
            return []
        text = str(ce.get("text_norm") or "")
        if len(text) < 2:
            return []
        sender = event.get("sender") or {}
        name = str(sender.get("card") or sender.get("nickname") or "")
        now = float(ce.get("ts") or self.now())
        sid_s = str(sid or "")
        uid = str(ce.get("uid") or "")

        with self._lock:
            matched = self._match_in_memory(now, sid_s, text, transport, uid)
            if not matched:
                self._queue_identity_lookup(transport, sid_s, text, now, uid)
            key = (sid_s, text)
            rows = self._local_index.setdefault(key, [])
            rows[:] = [r for r in rows if now - r[0] <= 30]
            rows.append((now, str(transport), uid, name))
            if len(self._local_index) > 2000:
                self._local_index = dict(list(self._local_index.items())[-1000:])
        return [(pair, sid_s) for pair in matched]

    def _match_in_memory(self, now: float, sid: str, text: str, transport: str,
                         uid: str) -> list:
        """内存索引匹配（调用方已持 self._lock）：返回新配对 [(openid, qq)]。"""
        out = []
        rows = self._local_index.get((sid, text)) or []
        for ts, tr, prev_uid, _nm in rows:
            if tr == transport:
                continue
            if abs(now - ts) > 5:
                continue
            # 不要求昵称一致：官方是 QQ 昵称、NapCat 可能是群名片，常对不上；
            # 用「同会话 + 同文本 + 5 秒内」已经足够严格。
            if tr == "official":
                off, nc = prev_uid, uid
            else:
                off, nc = uid, prev_uid
            if not (str(off).startswith("openid:") and str(nc).startswith("qq:")):
                continue
            pair = (str(off), str(nc))
            if pair in self._ident_seen:
                continue
            self._ident_seen.add(pair)
            out.append(pair)
        return out

    def _queue_identity_lookup(self, transport: str, sid: str, text: str,
                               now: float, uid: str) -> None:
        if self.store is None or not hasattr(self.store, "find_peer_uid"):
            return
        try:
            self._ident_q.put_nowait((str(transport), str(sid), text, float(now), str(uid)))
        except queue.Full:
            return          # 配对是"锦上添花"，队列满了就丢，绝不阻塞消息
        self._ensure_identity_worker()

    def _ensure_identity_worker(self) -> None:
        if self._ident_worker is not None:
            return
        with self._ident_worker_lock:
            if self._ident_worker is not None:
                return
            t = threading.Thread(target=self._identity_worker, name="ident-lookup", daemon=True)
            self._ident_worker = t
            t.start()

    def _identity_worker(self) -> None:
        while True:
            item = self._ident_q.get()
            if item is None:
                return
            try:
                self._lookup_from_store(*item)
            except Exception as e:
                self.log(f"[分发] 消息库身份配对失败: {type(e).__name__}: {e}")

    def _lookup_from_store(self, transport: str, sid: str, text: str,
                           now: float, uid: str) -> None:
        """后台线程里做的事：等写库落盘 → 按「时间 + 文本」找回另一条通道的事件。"""
        if self.on_identity is None or self.store is None:
            return
        self.store.flush(timeout=0.2)
        peer = self.store.find_peer_uid(transport, sid, text, int(now), window=10)
        if not (str(peer).startswith("openid:") or str(peer).startswith("qq:")):
            return
        if transport == "official":
            off, nc = uid, peer
        else:
            off, nc = peer, uid
        if not (str(off).startswith("openid:") and str(nc).startswith("qq:")):
            return
        pair = (str(off), str(nc))
        with self._lock:
            if pair in self._ident_seen:
                return
            self._ident_seen.add(pair)
        self._notify_identity(pair, sid)

    def close(self) -> None:
        """停掉后台身份配对线程（组装器退出时调用；daemon 线程不调也会随进程结束）。"""
        if self._ident_worker is None:
            return
        try:
            self._ident_q.put_nowait(None)
        except Exception:
            pass

    def _note_official_capability(self, transport: str, sid, event: dict) -> None:
        if transport != "official" or not sid:
            return
        meta = event.get("_qq_official") or {}
        if not meta:
            return
        if bool(meta.get("full_message")):
            self._official_full[str(sid)] = float(self.now())
            self._official_at_only.discard(str(sid))
            if len(self._official_full) > 500:
                self._prune_official_full()
        elif str(meta.get("event") or "") == "GROUP_AT_MESSAGE_CREATE":
            # 官方只收到 @ 消息：该群未授权全量，NapCat 才是主源
            self._official_at_only.add(str(sid))

    def _prune_official_full(self) -> None:
        now = float(self.now())
        ttl = self.official_full_ttl
        for sid in [s for s, ts in self._official_full.items() if now - ts > ttl]:
            self._official_full.pop(sid, None)

    def _full_is_fresh(self, sid) -> bool:
        """这个群最近的「全量消息」授权是否还在有效期内。"""
        ts = self._official_full.get(str(sid))
        if ts is None:
            return False
        return (float(self.now()) - float(ts)) <= self.official_full_ttl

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
        if str(sid) in self._official_at_only and not self._full_is_fresh(sid):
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
        with self._lock:
            out = dict(self._stats)
        out.update(self.deduper.stats())
        out["order"] = list(self.lease.order)
        out["lease_ttl"] = self.lease.ttl
        return out
