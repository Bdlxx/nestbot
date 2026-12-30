"""QQ 开放平台官方机器人 transport（适配层 + 进程入口）。

协议实现仍在 `platforms/qq_official.py`（token / 网关 WS / 心跳 / Resume / 发送 /
上传 / 撤回 / 事件转 OneBot v11），本模块把它装成统一的 `Transport`：

- `start/stop/online/capabilities/health` —— 与 NapCat transport 同一接口；
- `main()` —— 官方实例的进程装配（信号处理等），`qqbot/main.py` 调它；
- `on_event` —— 给 P2 预留：主程序统一驱动插件链时，
  runtime 只负责收事件/维护连接，不再自己跑插件。

P0 **不改变官方实例行为**：`qqbot/main.py` 仍走 `main()`，插件链仍由 runtime 自己跑。
"""

from __future__ import annotations

import os
import signal
import time
from typing import Callable, Optional

from transports.base import Capabilities, Transport


class OfficialTransport(Transport):
    name = "official"

    def __init__(self, instance_dir: str, on_event: Optional[Callable[[dict], None]] = None,
                 *, store=None, load_plugins: bool = True, install_global: bool = True,
                 runtime_factory=None) -> None:
        super().__init__(on_event)
        self.instance_dir = os.path.abspath(instance_dir)
        if runtime_factory is None:
            # 惰性导入：NapCat 实例里没有 platforms/，导入本模块不应该失败
            from platforms.qq_official import QQOfficialRuntime as runtime_factory
        self._runtime = runtime_factory(self.instance_dir)
        # P2：主程序接管插件链时，runtime 只往这个回调送事件
        if on_event is not None:
            self._runtime.on_event = on_event
        # P1：本地消息库（None = 不镜像）
        if store is not None:
            self._runtime.store = store
        # P2/P3：双接入时由组装器统一分发/发送
        self._runtime.load_plugins = load_plugins
        self._runtime.install_global = install_global

    @property
    def runtime(self):
        return self._runtime

    def start(self) -> None:
        self._runtime.start()
        self._online = bool(getattr(self._runtime, "_online", False))
        try:
            import utils.api as _api
            _api.set_capability_provider(lambda event=None: self.capabilities())
        except Exception:
            pass

    def stop(self) -> None:
        try:
            self._runtime.stop()
        finally:
            self._online = False
            try:
                import utils.api as _api
                _api.set_capability_provider(None)
            except Exception:
                pass

    @property
    def online(self) -> bool:
        return bool(getattr(self._runtime, "_online", False))

    def capabilities(self) -> Capabilities:
        # 官方：文本 / 图片 / 语音 / 视频 / 文件 / 图文卡片 / markdown / 按钮；
        # 无合并转发、无点赞、无成员列表、撤回他人限 2 分钟、@全体受限。
        return Capabilities(
            text=True, image=True, sticker=False, voice=True, video=True, file=True,
            forward=False, card_tuwen=True, markdown=True, keyboard=True, ark_send=False,
            at_all=False, quote=True, recall_other=False, member_list=False, like=False,
        )

    def health(self) -> dict:
        cfg = getattr(self._runtime, "official", None)
        return {
            "transport": self.name,
            "online": self.online,
            "app_id": getattr(cfg, "app_id", ""),
            "bot_id": getattr(self._runtime.shim, "bot_id", "") if self._runtime.shim else "",
        }


def main(instance_dir: Optional[str] = None) -> None:
    """官方机器人实例的进程入口（原 `platforms/qq_official.py::main`）。"""
    from platforms.qq_official import _log

    instance_dir = instance_dir or os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

    # P1：本地消息库（只写不读；config.json 的 STORE.enabled=false 可旁路）
    store = None
    try:
        from core.store import MessageStore
        store = MessageStore.from_instance(instance_dir)
        if store is not None and not store.start():
            store = None
    except Exception as e:
        _log(f"消息库初始化失败，已旁路（不影响消息处理）：{type(e).__name__}: {e}")
        store = None

    transport = OfficialTransport(instance_dir, store=store)
    runtime = transport.runtime
    try:
        transport.start()
    except Exception as e:
        # 凭据缺失（MissingCredentials）在官方独占实例里是"配置错误、起不来"，
        # 打印可读提示后按失败退出；dual 那边捕获同一个异常后回落 NapCat-only。
        _log(f"官方接入启动失败：{type(e).__name__}: {e}")
        if store is not None:
            store.close()
        raise SystemExit(1)

    def _reload(_signum, _frame):
        reloaded = []
        import importlib

        for handler in runtime.plugins:
            mod = getattr(handler, "__module__", "")
            try:
                m = importlib.import_module(mod)
                fn = getattr(m, "reload_config", None)
                if callable(fn):
                    fn()
                    reloaded.append(mod.rsplit(".", 1)[-1])
            except Exception as e:
                _log(f"重载 {mod} 配置失败: {e}")
        _log(f"配置重载：{reloaded}")

    def _term(_signum, _frame):
        _log("收到退出信号，正在关闭…")
        transport.stop()
        if store is not None:
            store.close()
        raise SystemExit(0)

    try:
        if hasattr(signal, "SIGUSR1"):
            signal.signal(signal.SIGUSR1, _reload)
        signal.signal(signal.SIGTERM, _term)
        signal.signal(signal.SIGINT, _term)
    except Exception:
        pass

    _log(f"实例目录：{instance_dir}")
    _log(f"AppID：{runtime.official.app_id or '（未配置）'} · "
         f"平台：QQ 官方机器人 · 插件：{len(runtime.plugins)} 个")
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        transport.stop()
        if store is not None:
            store.close()
