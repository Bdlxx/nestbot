"""Transport 抽象（P0）。

《主程序改造计划书》§10 P0 的目标是把"消息从哪来、往哪发"从 `main.py` 里抽出来，
让主程序只做组装（transport + 插件链 + 信号处理）。

**P0 不改变线上行为**：

- 入站：transport 把原始协议事件变成 OneBot v11 形状的 dict 交给 `on_event`；
- 出站：仍然由 `utils.api` 负责（NapCat 实例直接写 WS，官方实例装的是 `OneBotWsShim`）。
  P3 才把 `utils.api.send_message` 内部换成 `delivery/planner`，所以这里先不接管发送。

插件契约（`handle(event: dict) -> bool`）与 `utils.*` 一律不动。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Optional

EventHandler = Callable[[dict], None]


@dataclass(frozen=True)
class Capabilities:
    """一个 transport 能提供哪些内容形态（P3 投递器按这个做能力路由）。

    只写"平台能力"，不含账号在线、配额、错误率这类运行时健康信息。
    """

    text: bool = True
    image: bool = False
    sticker: bool = False
    voice: bool = False
    video: bool = False
    file: bool = False
    forward: bool = False
    card_tuwen: bool = False
    markdown: bool = False
    keyboard: bool = False
    ark_send: bool = False
    at_all: bool = False
    quote: bool = False
    recall_other: bool = False
    member_list: bool = False
    like: bool = False

    def supports(self, feature: str) -> bool:
        """未知/未实现的能力一律按"不支持"处理（投递器会走降级）。"""
        return bool(getattr(self, feature, False))


class Transport:
    """transport 最小接口：生命周期 + 入站回调 + 能力描述。

    子类实现 `start/stop` 与 `capabilities`；`online` 由子类在连接状态变化时维护
    （或覆盖为只读属性，直接反映底层对象）。
    """

    name = "base"

    def __init__(self, on_event: Optional[EventHandler] = None) -> None:
        self.on_event = on_event or (lambda _event: None)
        self._online = False

    # ---- 生命周期 ----
    def start(self) -> None:  # pragma: no cover - 抽象方法
        raise NotImplementedError

    def stop(self) -> None:
        self._online = False

    # ---- 状态 / 能力 ----
    @property
    def online(self) -> bool:
        return bool(self._online)

    def capabilities(self) -> Capabilities:
        return Capabilities()

    def health(self) -> dict:
        """给 `--status` / 面板用的简单健康信息（P2 再补主源/去重统计）。"""
        return {"transport": self.name, "online": self.online}

    # ---- 出站兜底（P0：仍复用 utils.api）----
    def send(self, event: dict, message):
        """与 `utils.api.send_message` 同签名；P3 换成投递器后由 transport 真正负责。"""
        from utils.api import send_message

        return send_message(event, message)
