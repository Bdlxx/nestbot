"""投递器：按 planner 的计划逐段发送。

P3 核心。设计：
- 发送函数由组装器注入：`{transport: fn(event, segments, on_ok) -> bool}`，
  这样同一份 router 既能驱动 NapCat WS，也能驱动官方 shim；
- 每段先渲染（`render_napcat` / `render_official`），发送失败按 order 换手；
- 跨 transport 的段默认间隔 1 秒（计划书 §7.5）；
- 可选 `store`：按段写 `sends`，审计"哪段谁发的"。
"""

from __future__ import annotations

import threading
import time
from typing import Callable, Iterable, Optional

from delivery import render_napcat, render_official
from delivery.planner import normalize, plan
from transports.base import Capabilities

Sender = Callable[[dict, list, Optional[Callable]], bool]


class DeliveryRouter:
    def __init__(self, senders: dict[str, Sender], capabilities: dict[str, Capabilities],
                 *, order: Iterable[str] = ("official", "napcat"),
                 allow_degrade: bool = True, gap_sec: float = 1.0,
                 store=None, log: Callable[[str], None] = print) -> None:
        self.senders = {str(k): v for k, v in (senders or {}).items()}
        self.capabilities = dict(capabilities or {})
        self.order = [str(t) for t in order]
        self.allow_degrade = bool(allow_degrade)
        self.gap_sec = float(gap_sec)
        self.store = store
        self.log = log
        self._uploader = None
        self._prefer = None
        self._stats = {"messages": 0, "parts": 0, "sent": 0, "failed": 0,
                       "degraded": 0, "fallbacks": 0, "by_transport": {}}

    # ---- 对外 ----
    def set_prefer(self, fn) -> None:
        """fn(event) -> transport：双接入时优先用哪条通道发（如官方在群则官方发）。"""
        self._prefer = fn

    def set_uploader(self, fn) -> None:
        """fn(event, path) -> qqbot-media:// 引用（官方素材上传用）。"""
        self._uploader = fn

    def upload(self, event: dict, path: str) -> str:
        if self._uploader is None:
            return ""
        return self._uploader(event, path) or ""

    def send(self, event: dict, message, on_ok: Optional[Callable] = None,
             echo=None) -> bool:
        self._stats["messages"] += 1
        segs = normalize(message)
        if not segs:
            return False
        # 优先用事件自己的 transport（插件回复通常走收到事件的那条通道），
        # 其次是配置的 order；硬需求仍由 planner 强制走非官方 transport。
        origin = ""
        try:
            origin = str((event.get("_canonical") or {}).get("transport") or "")
        except Exception:
            origin = ""
        preferred = ""
        if self._prefer is not None:
            try:
                preferred = str(self._prefer(event) or "")
            except Exception:
                preferred = ""
        # 通道管控：CHANNEL_MODE / GROUP_CHANNEL_MODE 可限制某个群只能由官方/普通机器人操作
        allowed = None
        gid = ""
        try:
            gid = str(event.get("group_id") or "") if event.get("message_type") == "group" else ""
        except Exception:
            gid = ""
        if gid:
            try:
                from utils.group_state import allowed_transports as _allowed
                allowed = set(_allowed(gid))
            except Exception:
                allowed = None
        order = []
        for t in ([preferred] if preferred else []) + \
                 ([origin] if origin else []) + list(self.order):
            if t in self.senders and t not in order and (allowed is None or t in allowed):
                order.append(t)
        caps = {t: self.capabilities.get(t, Capabilities()) for t in order}
        # 群里有没有普通机器人：有的话视频/文件优先走 NapCat（官方上传很慢且会超时）
        napcat_in_group = None
        try:
            gid = str(event.get("group_id") or "") if event.get("message_type") == "group" else ""
            if gid:
                from utils.group_state import napcat_in_group as _nig
                napcat_in_group = _nig(gid)      # True/False/None(未知)
        except Exception:
            napcat_in_group = None
        parts = plan(segs, caps, order=order, allow_degrade=self.allow_degrade,
                     napcat_in_group=napcat_in_group)
        if not parts:
            return False
        # 2027-01-02 审查：跨 transport 的 gap 等待原来直接 time.sleep 在收线程里，
        # 1 秒的间隔会卡住整条 WS 收循环。现在把「需要等待间隔」的那部分挪到后台线程：
        # - 不需要间隔（gap_sec<=0，或所有段同一 transport）→ 保持原来的同步行为；
        # - 第一个跨 transport 的边界起，剩余段按原顺序由后台线程逐段发（仍按 gap 等待）。
        split = len(parts)
        if self.gap_sec > 0:
            for _i in range(1, len(parts)):
                if parts[_i].transport != parts[_i - 1].transport:
                    split = _i
                    break
        sync_parts, rest_parts = parts[:split], parts[split:]
        any_ok = False
        prev_transport = None
        for part in sync_parts:
            self._stats["parts"] += 1
            if part.degrade:
                self._stats["degraded"] += 1
            ok = self._send_part(event, part, on_ok if not any_ok else None,
                                  _order=order)
            if ok:
                any_ok = True
            prev_transport = part.transport
        if rest_parts:
            def _bg():
                nonlocal any_ok
                cur_prev = prev_transport
                for part in rest_parts:
                    if cur_prev is not None and part.transport != cur_prev and self.gap_sec > 0:
                        time.sleep(self.gap_sec)
                    cur_prev = part.transport
                    self._stats["parts"] += 1
                    if part.degrade:
                        self._stats["degraded"] += 1
                    ok = self._send_part(event, part, on_ok if not any_ok else None,
                                          _order=order)
                    if ok:
                        any_ok = True
            threading.Thread(target=_bg, daemon=True, name="delivery-gap").start()
        return any_ok

    def forward(self, event: dict, nodes: list, news=None) -> bool:
        seg = {"type": "forward", "data": {"messages": nodes or [], "news": news}}
        return self.send(event, [seg])

    def stats(self) -> dict:
        return dict(self._stats)

    # ---- 内部 ----
    def _render(self, transport: str, part) -> list:
        renderer = render_official if transport == "official" else render_napcat
        return renderer.to_onebot(part.segments, degrade=part.degrade)

    def _send_part(self, event: dict, part, on_ok: Optional[Callable],
                  _order=None) -> bool:
        candidates = [part.transport] + [t for t in (_order if _order is not None else self.order)
                                         if t != part.transport and t in self.senders]
        for idx, transport in enumerate(candidates):
            sender = self.senders.get(transport)
            if sender is None:
                continue
            segs = self._render(transport, part)
            if not segs:
                continue
            out_id = self._audit_start(event, transport, segs)
            ok = False
            err = ""
            t0 = time.time()
            try:
                ok = bool(sender(event, segs, on_ok))
            except Exception as e:
                err = f"{type(e).__name__}: {e}"
                self.log(f"[投递] {transport} 发送失败: {err}")
                ok = False
            dt = time.time() - t0
            # 日志里要能看到"发送了、走哪条通道、多大、花了多久" —— 排查慢的最直接依据
            kinds = ",".join(str(x.get("type")) for x in segs if isinstance(x, dict))
            self.log(f"[投递] {transport} 发送 {len(segs)} 段（{kinds}）{self._size_hint(segs)}"
                     f" 耗时 {dt:.1f}s → {'成功' if ok else '失败'}")
            if self.store is not None:
                try:
                    self.store.finish_outbound(out_id, ok, err)
                except Exception:
                    pass
            if ok:
                self._stats["sent"] += 1
                self._stats["by_transport"][transport] = \
                    self._stats["by_transport"].get(transport, 0) + 1
                if idx > 0:
                    self._stats["fallbacks"] += 1
                return True
        self._stats["failed"] += 1
        return False

    @staticmethod
    def _size_hint(segs) -> str:
        """视频/文件段带上大小，方便判断慢是不是因为文件大"""
        import os
        total = 0
        for seg in segs or []:
            if not isinstance(seg, dict) or seg.get("type") not in ("video", "file", "record"):
                continue
            raw = str((seg.get("data") or {}).get("file") or "")
            if raw.startswith("file://"):
                raw = raw[len("file://"):]
            if raw.startswith("/app/cache/images/"):
                try:
                    from utils.config import get_config
                    base = str(get_config("NAPCAT_CACHE_HOST", "") or "").strip()
                    if base:
                        raw = os.path.join(base, raw[len("/app/cache/images/"):])
                except Exception:
                    pass
            try:
                if raw and os.path.isfile(raw):
                    total += os.path.getsize(raw)
            except Exception:
                pass
        return f" {total / 1048576:.1f}MB" if total else ""

    def _audit_start(self, event: dict, transport: str, segs: list) -> Optional[str]:
        if self.store is None:
            return None
        try:
            mt = event.get("message_type")
            if mt == "group":
                action, params = "send_group_msg", {"group_id": event.get("group_id")}
            else:
                action, params = "send_private_msg", {"user_id": event.get("user_id")}
            params["message"] = segs
            return self.store.record_outbound(transport, action, params)
        except Exception:
            return None
