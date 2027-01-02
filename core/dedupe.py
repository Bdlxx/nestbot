"""P2 双源去重 + 主源租约（纯内存，可单测）。

- `PrimaryLease`：按 `PRIMARY.order`（默认 official → napcat）与健康状态选主源；
  按会话（sid）记租约，超过 `lease_ttl` 或健康检查失败自动降级。
  官方只有在"在线 + 已授权"时才能当主源（未授权群按 NapCat 主源，见计划书 §6.4）。
- `Deduper`：把同一逻辑消息在两端的到达合并成同一个 `cid`；只有"主源事件"会被标记为
  已分发（`dispatched`），shadow 事件只登记 cid 不参与分发。这样：
  * 两端都到 → 一条 message + 两条 observation（primary/shadow），插件只跑一次；
  * 官方掉线切回 NapCat 后，同一条消息的迟到副本仍按 cid 命中，不重复回复。
"""

from __future__ import annotations

import threading
import time
import uuid
from typing import Iterable, Optional

DEFAULT_ORDER = ("official", "napcat")


class PrimaryLease:
    def __init__(self, order: Iterable[str] = DEFAULT_ORDER, *, ttl: int = 120,
                 now=time.time) -> None:
        self.order = [str(x) for x in order] or list(DEFAULT_ORDER)
        self.ttl = int(ttl)
        self.now = now
        self._health: dict[str, dict] = {}
        self._lease: dict[Optional[str], tuple[str, float]] = {}
        self._lock = threading.RLock()

    # ---- 健康 ----
    def set_health(self, transport: str, *, online: Optional[bool] = None,
                   authorized: Optional[bool] = None) -> None:
        with self._lock:
            h = self._health.setdefault(str(transport), {"online": False, "authorized": True})
            if online is not None:
                h["online"] = bool(online)
            if authorized is not None:
                h["authorized"] = bool(authorized)

    def healthy(self, transport: str) -> bool:
        with self._lock:
            h = self._health.get(str(transport))
            if h is None:
                return True      # 还没有健康信息时按可用处理（默认 official 为主源）
            if not h.get("online"):
                return False
            # 官方未授权（群主没开权限）时不能当主源
            if transport == "official" and h.get("authorized") is False:
                return False
            return True

    # ---- 租约 ----
    def primary_for(self, sid: Optional[str]) -> str:
        now = self.now()
        with self._lock:
            cur = self._lease.get(sid)
            if cur is not None:
                transport, at = cur
                if now - at <= self.ttl and self.healthy(transport):
                    return transport
                self._lease.pop(sid, None)
            for transport in self.order:
                if self.healthy(transport):
                    self._lease[sid] = (transport, now)
                    return transport
            # 都不健康：保留上一个（离线期间仍由它兜底记录），没有就按 order[0]
            return cur[0] if cur is not None else self.order[0]

    def current(self, sid: Optional[str]) -> Optional[str]:
        with self._lock:
            cur = self._lease.get(sid)
        return cur[0] if cur else None

    def force(self, sid: Optional[str], transport: str) -> None:
        with self._lock:
            self._lease[sid] = (str(transport), self.now())


class Deduper:
    """按 `dedupe_key` 合并；记录哪些 key 已被主源分发过（防迟到副本重复触发）。"""

    def __init__(self, *, now=time.time, ttl: float = 60.0) -> None:
        self.now = now
        self.ttl = float(ttl)
        self._cid: dict[str, tuple[str, float]] = {}
        self._dispatched: dict[str, float] = {}
        self._lock = threading.RLock()
        self.merged = 0        # 命中已有 key（两端合并）
        self.duplicates = 0    # 主源重复分发被拦下

    def _prune(self, now: float) -> None:
        if len(self._cid) < 2000 and len(self._dispatched) < 2000:
            return
        cut = now - self.ttl
        self._cid = {k: v for k, v in self._cid.items() if v[1] >= cut}
        self._dispatched = {k: v for k, v in self._dispatched.items() if v >= cut}

    def resolve(self, key: Optional[str], *, role: str,
                window: Optional[float] = None) -> tuple[str, bool]:
        """返回 (cid, should_dispatch)。`role=shadow` 只合并 cid，不消耗分发权。

        `window` 是"两端到达时间差"的容忍窗口（文本 3s / 媒体 2s）；不传则用 ttl。
        **按到达时间滑动判断**，不用时间片，避免跨片边界把同一条消息拆成两条。
        """
        now = self.now()
        if not key:
            return uuid.uuid4().hex, role == "primary"
        win = float(window) if window is not None else self.ttl
        with self._lock:
            self._prune(now)
            hit = self._cid.get(key)
            if hit is not None and now - hit[1] <= win:
                cid = hit[0]
                self.merged += 1
            else:
                cid = uuid.uuid4().hex
            self._cid[key] = (cid, now)

            if role != "primary":
                return cid, False
            at = self._dispatched.get(key)
            if at is not None and now - at <= win:
                self.duplicates += 1
                return cid, False
            self._dispatched[key] = now
            return cid, True

    def stats(self) -> dict:
        return {"merged": self.merged, "duplicates": self.duplicates,
                "keys": len(self._cid)}
