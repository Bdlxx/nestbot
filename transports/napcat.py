"""NapCat（OneBot v11 WebSocket）transport。

从 `main.py` 原样抽出，只负责 I/O：

- 建连 / 断线重连（`run_forever(reconnect=5)`）
- 把 `utils.ws.ws` 维护成当前连接（老插件与 `utils.api` 都依赖这个全局）
- 区分"事件"与"API 回执"：回执交给 `utils.api.handle_ws_echo`（撤回等回调靠它拿 message_id）
- 事件通过 `on_event` 交给主程序，**不在这里跑插件链**

发送在 P0 仍由 `utils.api` 直接写 `utils.ws.ws`；`request()` 是 P3 出站边界的入口。
"""

from __future__ import annotations

import json
import threading
import time
import traceback
from typing import Callable, Optional

import websocket

import utils.ws
from transports.base import Capabilities, Transport


class NapcatTransport(Transport):
    name = "napcat"

    def __init__(self, url: str, on_event=None, *,
                 reconnect_sec: int = 5,
                 app_factory: Optional[Callable[..., object]] = None,
                 store: Optional[object] = None,
                 log: Callable[[str], None] = print) -> None:
        super().__init__(on_event)
        self.url = url
        # 语义（2026-12-04 起）：<=0 = 不重连（单次连接，测试/回退用）；
        # >0 = 启用重连，具体的 1→2→4→…→30 退避由 _run_loop 自己管
        self.reconnect_sec = reconnect_sec
        self._app_factory = app_factory or websocket.WebSocketApp
        self._log = log
        self._app = None
        self.ws = None
        self._thread: Optional[threading.Thread] = None
        # 重连/健康（2026-12-04）：外层自己管退避，health() 暴露给面板/排错
        self._stop_evt = threading.Event()
        self._reconnects = 0
        self._last_rx_at = 0.0
        # P1：本地消息库（None = 不镜像；见 core/store.py）
        self.store = store
        self._ws_proxy = None

    # ---- 生命周期 ----
    def start(self) -> None:
        self._stop_evt.clear()
        try:
            import utils.api as _api
            _api.set_capability_provider(lambda event=None: self.capabilities())
        except Exception:
            pass
        self._app = self._app_factory(
            self.url,
            on_open=self._on_open,
            on_message=self._on_message,
            on_error=self._on_error,
            on_close=self._on_close,
        )
        self._thread = threading.Thread(
            target=self._run_loop,
            name="napcat-ws",
            daemon=True,
        )
        self._thread.start()

    def _run_loop(self) -> None:
        """外层重连循环：1→2→4→…→30 秒退避。

        `WebSocketApp.run_forever(reconnect=N)` 是**固定间隔**，没法退避；协议端重启
        （CLAUDE.md 铁律里就有）时固定 5 秒会刷日志、也可能被对端限流。
        `reconnect_sec<=0` 表示不重连（单次连接，测试/回退用）。
        """
        backoff = 1
        while not self._stop_evt.is_set():
            app = self._app
            if app is None:
                break
            try:
                app.run_forever()
            except Exception as e:
                self._log(f"WS 运行异常: {type(e).__name__}: {e}")
            if self._stop_evt.is_set() or self.reconnect_sec <= 0:
                break
            self._reconnects += 1
            self._log(f"{backoff}s 后重连（第 {self._reconnects} 次）…")
            if self._stop_evt.wait(backoff):
                break
            backoff = self.next_backoff(backoff)

    @staticmethod
    def next_backoff(current: int, cap: int = 30) -> int:
        """退避序列：1 → 2 → 4 → 8 → 16 → 30 → 30 …"""
        return min(max(1, int(current)) * 2, int(cap))

    def stop(self) -> None:
        self._stop_evt.set()
        app, self._app = self._app, None
        ws, self.ws = self.ws, None
        proxy, self._ws_proxy = self._ws_proxy, None
        if app is not None:
            try:
                app.close()
            except Exception:
                pass
        self._online = False
        # 只清自己那条连接：P2 起同一进程可能还有别的 transport
        cur = utils.ws.get_ws()
        if cur is not None and (cur is ws or cur is proxy):
            utils.ws.set_ws(None)
        try:
            import utils.api as _api
            _api.set_capability_provider(None)
        except Exception:
            pass

    def capabilities(self) -> Capabilities:
        # NapCat / OneBot v11：除 markdown / 结构化 ark 外基本都能发
        return Capabilities(
            text=True, image=True, sticker=True, voice=True, video=True, file=True,
            forward=True, card_tuwen=True, markdown=False, keyboard=False, ark_send=False,
            at_all=True, quote=True, recall_other=True, member_list=True, like=True,
        )

    def health(self) -> dict:
        return {"transport": self.name, "online": self.online,
                "reconnects": int(self._reconnects),
                "last_rx_at": int(self._last_rx_at)}

    # ---- WS 回调 ----
    def _on_open(self, ws) -> None:
        self.ws = ws
        self._online = True
        self._last_rx_at = time.time()
        self._ws_proxy = self.store.wrap_ws(ws, self.name) if self.store is not None else ws
        utils.ws.set_ws(self._ws_proxy)
        self._log("WebSocket 连接成功，等待事件...")
        # 群成员状态：连上就先同步一次，之后每 5 分钟一次（写 data/group_membership.json）
        if not getattr(self, "_group_state_started", False):
            self._group_state_started = True
            threading.Thread(target=self._group_state_loop,
                             name="napcat-group-state", daemon=True).start()

    def _group_state_loop(self) -> None:
        while True:
            try:
                self._refresh_group_state()
            except Exception as e:
                self._log(f"群成员状态刷新失败: {type(e).__name__}: {e}")
            time.sleep(300)

    def _refresh_group_state(self) -> None:
        """拉一次 NapCat 群列表，全量覆盖"普通机器人在哪些群"。"""
        import requests
        from utils.config import get_config
        base = str(get_config("NAPCAT_HTTP", "http://127.0.0.1:3000")).rstrip("/")
        token = get_config("ACCESS_TOKEN", "")
        r = requests.post(f"{base}/get_group_list",
                          params={"access_token": token} if token else {}, json={}, timeout=10)
        d = r.json() if r.status_code == 200 else {}
        if d.get("status") != "ok":
            return
        groups = {str(g.get("group_id")): g.get("group_name") or ""
                  for g in (d.get("data") or []) if g.get("group_id")}
        from utils.group_state import set_napcat_snapshot
        set_napcat_snapshot(groups)

    def _on_close(self, ws, close_status_code=None, close_msg=None) -> None:
        self._online = False
        self._log("连接已关闭")
        # 只清自己那条连接：P2 起同一进程可能还有别的 transport
        cur = utils.ws.get_ws()
        if cur is not None and (cur is ws or cur is self._ws_proxy):
            utils.ws.set_ws(None)
        self._ws_proxy = None

    def _on_error(self, ws, error) -> None:
        self._online = False
        self._log(f"连接错误: {error}")

    def _on_message(self, ws, message) -> None:
        self._last_rx_at = time.time()
        try:
            event = json.loads(message)
        except Exception as e:
            self._log(f"收到无法解析的 WS 消息: {type(e).__name__}: {e}")
            return
        if not isinstance(event, dict):
            self._log(f"收到非对象 WS 消息: {type(event).__name__}")
            return
        if "echo" in event:
            self._handle_api_response(event)
            return
        # P1：先镜像入库（只写不读；store 内部兜住所有异常，不会挡消息）
        if self.store is not None:
            try:
                self.store.record_inbound(self.name, event)
            except Exception:
                pass
        try:
            self.on_event(event)
        except Exception as e:
            # 主程序通常自己兜了异常；这里再兜一层，避免一条坏消息打断 WS 循环
            self._log(f"处理事件出错: {type(e).__name__}: {e}")
            traceback.print_exc()

    @staticmethod
    def _handle_api_response(event: dict) -> None:
        """API 回执：先分发 echo 回调（撤回/取 message_id），失败的再打一行日志。"""
        try:
            from utils.api import handle_ws_echo

            handle_ws_echo(event)
        except Exception:
            pass
        status = event.get("status")
        retcode = event.get("retcode")
        if status != "ok" or retcode != 0:
            msg = str(event.get("message", ""))[:80]
            print(f"[API响应] status={status}, retcode={retcode}, msg={msg}")

    # ---- 出站入口（P3 起由投递器使用）----
    def request(self, action: str, params: Optional[dict] = None,
                echo: Optional[str] = None) -> bool:
        """向 NapCat 发一个 OneBot 动作；返回是否已写入连接。

        P0 阶段 `utils.api` 仍直接写 `utils.ws.ws`，这里只提供统一入口给后续阶段用。
        """
        ws = self.ws or utils.ws.get_ws()
        if ws is None:
            print("WebSocket 未连接，无法发送")
            return False
        payload = {"action": action, "params": params or {}}
        if echo is not None:
            payload["echo"] = echo
        try:
            ws.send(json.dumps(payload, ensure_ascii=False))
        except Exception as e:
            self._log(f"发送 {action} 失败: {type(e).__name__}: {e}")
            return False
        return True
