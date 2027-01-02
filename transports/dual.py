"""双接入组装器（P2+P3）：一个进程同时跑 NapCat + QQ 官方。

目标形态（用户 2026-11-25 定）：**官方依星与普通依星合并成一个实例，沿用普通依星
（`740979632`）的 data**。本模块只做装配，不改插件/契约：

    NapCat WS ─┐
               ├─→ Dispatcher（主源/去重/落库）─→ 依星插件链（handle_event）
    官方 WS  ──┘

出站通过 `DeliveryRouter`（P3）按段选 transport；不再依赖 `utils.ws.ws` 单例。
"""

from __future__ import annotations

import json
import threading
import time
from typing import Callable

import utils.api
from core.dispatch import Dispatcher
from delivery.router import DeliveryRouter
from transports.napcat import NapcatTransport
from transports.official import OfficialTransport


class DualHost:
    def __init__(self, instance_dir: str, on_event: Callable[[dict], object], *,
                 store, get_config: Callable, log: Callable[[str], None] = print) -> None:
        self.dir = instance_dir
        self.store = store
        self.log = log
        self._get = get_config
        self._running = False
        self._stop = threading.Event()

        self_ids = set()
        for key in ("BOT_QQ", "QQ_AUTOBIND_SELF_QQ"):
            v = str(get_config(key, "") or "").strip()
            if v:
                self_ids.add(v)
        primary = get_config("PRIMARY", {}) or {}
        if not isinstance(primary, dict):
            primary = {}
        groups = get_config("PRIMARY_GROUPS", []) or []
        if isinstance(groups, (str, int)):
            groups = [groups]
        self.dispatcher = Dispatcher(
            [on_event], order=("napcat", "official"),
            lease_ttl=int(primary.get("lease_ttl") or 120),
            store=store, self_ids=self_ids, official_groups=groups,
            on_identity=self._bind_identity, log=log)

        self.napcat = NapcatTransport(
            str(get_config("WS_URL", "ws://127.0.0.1:3001/")), self._on_napcat,
            store=None, log=log)
        self.official = OfficialTransport(
            instance_dir, on_event=self._on_official, store=None,
            load_plugins=False, install_global=False)
        self.official.runtime.store = store
        self.official.runtime.identity_observer = self._observe_identity
        delivery = get_config("DELIVERY", {}) or {}
        if not isinstance(delivery, dict):
            delivery = {}
        self.router = DeliveryRouter(
            {"official": self._send_official, "napcat": self._send_napcat},
            {"official": self.official.capabilities(), "napcat": self.napcat.capabilities()},
            order=("official", "napcat"),
            allow_degrade=bool(delivery.get("allow_degrade", True)),
            gap_sec=float(delivery.get("gap_sec", 1.0)),
            store=store, log=log)

    # ---- 生命周期 ----
    def start(self) -> bool:
        self.napcat.start()
        if not self._start_official():
            for obj in (self.official, self.napcat):
                try:
                    obj.stop()
                except Exception:
                    pass
            return False
        self._running = True
        try:
            utils.api.set_capability_provider(self._capabilities_for)
        except Exception as e:
            self.log(f"[双接入] 安装能力提供者失败: {type(e).__name__}: {e}")
        self._refresh_health()
        bot_id = getattr(self.official.runtime.shim, "bot_id", "")
        if bot_id:
            self.dispatcher.self_ids.add(str(bot_id))
        try:
            self.router.set_uploader(self._upload_official)
            self.router.set_prefer(self._prefer_transport)
            utils.api.set_prefer_handler(self._prefer_transport)
            utils.api.set_bound_handler(self._official_bound)
            utils.api.set_image_uploader(
                lambda data: self.official.runtime.upload_markdown_image(data))
            utils.api.set_send_router(self.router)
            utils.api.set_delete_handler(self.delete_message)
            # dual 的 http_get 分流（2026-12-04）：官方 transport 不再抢全局后端，
            # 这里装一个按参数形态分流的后端，否则 NapCat 侧查询能力全丢。
            utils.api.set_http_backend(self._http_route)
        except Exception as e:
            self.log(f"[双接入] 安装投递器失败（utils/api.py 未同步？）：{type(e).__name__}: {e}")
            for obj in (self.official, self.napcat):
                try:
                    obj.stop()
                except Exception:
                    pass
            return False
        threading.Thread(target=self._health_loop, name="dual-health", daemon=True).start()
        self.log("[双接入] 已启动：NapCat + QQ 官方（主源见 PRIMARY_GROUPS）")
        return True

    def stop(self) -> None:
        self._running = False
        self._stop.set()
        try:
            self.dispatcher.close()      # 停后台身份配对线程
        except Exception:
            pass
        try:
            utils.api.set_send_router(None)
            utils.api.set_delete_handler(None)
            utils.api.set_http_backend(None)
            utils.api.set_capability_provider(None)
        except Exception:
            pass
        try:
            self.official.stop()
        except Exception:
            pass
        try:
            self.napcat.stop()
        except Exception:
            pass

    def _start_official(self) -> bool:
        """启动官方接入；失败（含 `SystemExit`）只当"启动失败"，不拖垮整个进程。

        2026-12-04：官方 runtime 在凭据为空白字符串时原来 `raise SystemExit`，
        它是 BaseException，原来那层 `except Exception` 接不住 → dual 进程（含
        NapCat 侧）直接退出，而注释承诺的是回落。现在异常改成
        `MissingCredentials`，这里再把 `SystemExit` 一起兜住，双保险。
        """
        try:
            self.official.start()
            return True
        except (Exception, SystemExit) as e:
            self.log(f"[双接入] 官方接入启动失败，回落到 NapCat-only：{type(e).__name__}: {e}")
            return False

    def _refresh_health(self) -> None:
        try:
            self.dispatcher.set_health("napcat", online=bool(self.napcat.online))
            self.dispatcher.set_health("official", online=bool(self.official.online))
        except Exception:
            pass

    def _health_loop(self) -> None:
        while not self._stop.wait(10):
            self._refresh_health()

    # ---- 入站 ----
    def _on_napcat(self, event: dict) -> None:
        # 2026-12-23：官方「真 @」提醒被普通 bot 看到 → at 段是 QQ 号 → 自动绑 openid↔QQ
        try:
            _rt = getattr(self.official, "runtime", None)
            _obs = getattr(_rt, "observe_napcat_event", None)
            if _obs is not None:
                _obs(event)
        except Exception as e:
            self.log(f"[双接入] 真@提醒绑定识别失败: {type(e).__name__}: {e}")
        self.dispatcher.submit("napcat", event)

    def _on_official(self, event: dict) -> None:
        self.dispatcher.submit("official", event)

    def _observe_identity(self, event: dict) -> bool:
        """官方绑定门只放行「身份观察」：只做本地 openid↔QQ 内容配对，不进插件链。"""
        try:
            return bool(self.dispatcher.observe_identity("official", event))
        except Exception as e:
            self.log(f"[双接入] 本地身份配对失败: {type(e).__name__}: {e}")
            return False

    # ---- 出站 ----
    def _send_napcat(self, event: dict, segs: list, on_ok=None) -> bool:
        mt = event.get("message_type")
        group_id = event.get("group_id")
        user_id = event.get("user_id")
        echo = f"dual_nap_{time.time_ns()}"
        utils.api.register_echo(echo, self._echo_route_cb("napcat", on_ok))
        if len(segs) == 1 and segs[0].get("type") == "forward":
            data = segs[0].get("data") or {}
            if mt == "group":
                action, params = "send_group_forward_msg", {"group_id": group_id}
            elif mt == "private":
                action, params = "send_private_forward_msg", {"user_id": user_id}
            else:
                return False
            params["messages"] = data.get("messages") or []
            if data.get("news"):
                params["news"] = data["news"]
        else:
            if mt == "group":
                action, params = "send_group_msg", {"group_id": group_id, "message": segs}
            elif mt == "private":
                action, params = "send_private_msg", {"user_id": user_id, "message": segs}
            else:
                return False
        return self.napcat.request(action, params, echo=echo)

    def _echo_route_cb(self, transport: str, on_ok=None):
        """发送回执：记下 message_id 属于哪条 transport（撤回要按这个路由），再转给插件回调。"""
        def cb(resp):
            try:
                mid = (resp.get("data") or {}).get("message_id")
            except Exception:
                mid = None
            if mid not in (None, ""):
                utils.api.remember_sent(mid, transport)
            if on_ok is not None:
                try:
                    on_ok(resp)
                except Exception as e:
                    self.log(f"[双接入] on_ok 回调异常: {type(e).__name__}: {e}")
            return None
        return cb

    def _bind_identity(self, official_uid: str, napcat_uid: str, sid: str) -> None:
        """双源消息配对后自动绑定 openid→QQ（只读本实例消息库，不与其他账号交互）。"""
        try:
            runtime = self.official.runtime
            bind_identity = getattr(runtime, "bind_identity", None)
            if bind_identity is None:
                return
            openid = str(official_uid).split(":", 1)[-1]
            qq = str(napcat_uid).split(":", 1)[-1]
            bind_identity(openid, qq, sid=sid)
        except Exception as e:
            self.log(f"[双接入] 身份自动绑定失败: {type(e).__name__}: {e}")

    def _official_bound(self, event: dict) -> bool:
        try:
            gid = self._group_id_from_event(event)
            if not gid:
                return False
            return bool(self.official.runtime.bindings.group_openid(gid))
        except Exception:
            return False

    @staticmethod
    def _group_id_from_event(event: dict) -> str:
        """群号：优先 _canonical.sid，缺失时回退 OneBot 的 group_id（P1-6）。"""
        sid = str(((event or {}).get("_canonical") or {}).get("sid") or "")
        if sid.startswith("qq:"):
            return sid.split(":", 1)[-1]
        gid = str((event or {}).get("group_id") or "")
        return gid if gid.isdigit() else ""

    def _prefer_transport(self, event: dict) -> str:
        """官方在这个会话里可用（已绑定群/在线）就优先官方发，即使入站是 NapCat 触发的。"""
        try:
            gid = self._group_id_from_event(event)
            if not gid:
                return ""
            runtime = self.official.runtime
            if not self.official.online:
                return ""
            # 官方发来的事件：可用被动回复，不需要「主动发送内容」权限
            if str((event.get("_canonical") or {}).get("transport") or "") == "official":
                return "official"
            # 三态铁律（2027-01-02 审查）：NapCat 触发的事件只有在「官方机器人确实在这个群」
            # 时才优先官方。NapCat-only 群（官方不在群）直接返回 ""，按事件来源通道走，
            # 否则能力会被误报成 markdown、投递先走官方再失败回落，白白多一次失败与降级。
            in_group = False
            try:
                from utils.group_state import official_in_group
                in_group = bool(official_in_group(gid))
            except Exception:
                in_group = False
            if not in_group:
                try:
                    in_group = bool(runtime.bindings.group_openid(gid))
                except Exception:
                    in_group = False
            if not in_group:
                return ""
            # 官方在群就优先官方：有被动上下文走被动，没有才由 shim 用主动权限；
            # 官方发送失败再由投递器回退 NapCat（用户要求：正常触发也用官方回复）。
            return "official"
        except Exception:
            return ""

    def _capabilities_for(self, event=None):
        """当前事件走哪条通道，就报哪条通道的能力（P1-7）。

        双接入且官方在线/绑定 → official（markdown=True）；
        否则 NapCat 能力（markdown=False）。插件用 ``utils.api.capabilities(event)``
        即可，不用再管 has_send_router / 双接入 / 纯官方。
        """
        try:
            if self.official.online and self._prefer_transport(event or {}) == "official":
                return self.official.capabilities()
            return self.napcat.capabilities()
        except Exception:
            return self.napcat.capabilities()

    def _http_route(self, action: str, params: dict):
        """dual 的 `http_get` 分流：数字 ID（QQ / 群号）走 NapCat，openid 走官方。

        背景：官方与 NapCat 同进程时 `utils.api.http_get` 只能有一个后端。
        全给官方 → NapCat 侧能力消失（点赞恒失败、群成员列表空、群名退化成群号）；
        全给 NapCat → 查不到 openid 会话（官方独有群）的信息。
        所以按参数形态分流，另一边返回 None 时再回退一次。
        """
        params = dict(params or {})
        numeric = any(str(v).isdigit() and len(str(v)) >= 5 for v in params.values())
        order = ("napcat", "official") if numeric else ("official", "napcat")
        fallback = None
        for name in order:
            try:
                if name == "napcat":
                    res = utils.api.http_get_napcat(action, dict(params))
                else:
                    shim = getattr(self.official.runtime, "shim", None)
                    res = shim.http_api(action, dict(params)) if shim is not None else None
            except Exception as e:
                self.log(f"[双接入] http_get 分流 {name} 异常: {type(e).__name__}: {e}")
                res = None
            if res is None:
                continue
            if isinstance(res, dict) and res.get("status") == "ok":
                return res
            if fallback is None:
                fallback = res
        return fallback

    def _upload_official(self, event: dict, path: str) -> str:
        """把本地封面图传到官方素材库，供 markdown 卡片内嵌（qqbot-media://）。"""
        shim = getattr(self.official.runtime, "shim", None)
        if shim is None:
            return ""
        mt = "group" if event.get("group_id") else "private"
        target = str(event.get("group_id") or event.get("user_id") or "")
        if not target:
            return ""
        return shim.upload_media(mt, target, path)

    def delete_message(self, message_id, transport: str) -> bool:
        """按 message_id 的来源通道撤回（官方 2 分钟内 / NapCat 按配置）。"""
        mid = str(message_id)
        if transport == "official":
            shim = getattr(self.official.runtime, "shim", None)
            if shim is None:
                return False
            try:
                return bool(shim.send(json.dumps({
                    "action": "delete_msg",
                    "params": {"message_id": mid},
                    "echo": f"dual_del_{time.time_ns()}",
                }, ensure_ascii=False)))
            except Exception as e:
                self.log(f"[双接入] 官方撤回失败: {type(e).__name__}: {e}")
                return False
        return self.napcat.request("delete_msg", {"message_id": mid},
                                   echo=f"dual_del_{time.time_ns()}")

    def _send_official(self, event: dict, segs: list, on_ok=None) -> bool:
        shim = getattr(self.official.runtime, "shim", None)
        if shim is None:
            return False
        mt = event.get("message_type")
        if mt == "group":
            action, params = "send_group_msg", {"group_id": event.get("group_id")}
        elif mt == "private":
            action, params = "send_private_msg", {"user_id": event.get("user_id")}
        else:
            return False
        params["message"] = segs
        echo = f"dual_off_{time.time_ns()}"
        utils.api.register_echo(echo, self._echo_route_cb("official", on_ok))
        try:
            return bool(shim.send(json.dumps({"action": action, "params": params,
                                              "echo": echo}, ensure_ascii=False)))
        except Exception as e:
            self.log(f"[双接入] 官方发送失败: {type(e).__name__}: {e}")
            return False
