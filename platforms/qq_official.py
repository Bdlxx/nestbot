"""QQ 开放平台「QQ 机器人」接入层（不使用 NapCat）

为什么要单独一层
----------------
老框架（`main.py` + `utils.*`）的契约是 OneBot v11：WS 收事件、`utils.api.ws_send`
发消息、`utils.api.http_get` 查群/赞。QQ 开放平台官方机器人完全不是这条协议：

- 鉴权：`POST /app/getAppAccessToken {appId, clientSecret}` → `access_token`（2 小时）
- 传输：`GET /gateway` 拿 `wss://.../websocket/`，op10 Hello → op2 Identify → 心跳 op1
- 事件：`GROUP_AT_MESSAGE_CREATE`（群里 @ 机器人）/ `GROUP_MESSAGE_CREATE`（群全量模式，
  需群设置里开「获取群内全部消息」）/ `C2C_MESSAGE_CREATE`（私聊）
- 发消息：`POST /v2/groups/{group_openid}/messages`
  `POST /v2/users/{openid}/messages`，被动回复要带事件里的 `msg_id` + 递增 `msg_seq`
- 用户标识是 **openid**，不是 QQ 号；群标识是 `group_openid`，不是群号
- 富媒体：先 `POST /v2/groups/{group_openid}/files`（file_data=base64，≤5MB）拿
  `file_info`，再以 `msg_type=7` 发出去；群/私聊都不支持一次文本+多图混排

所以本模块做三件事：
1. 官方协议客户端（token / 网关 / 心跳 / 重连 resume / 发送 / 上传 / 撤回）；
2. 把官方事件**转成 OneBot v11 形状的 dict**，让词库、AI 对话等老插件零改动运行；
3. 装一个 `utils.ws.ws` 的替身，把插件发出的 OneBot 动作翻译成官方 HTTP 调用。

平台限制（不是 bug，写在这里免得下次再查）：
- 群里默认只有 **@ 机器人** 的消息会推过来；群设置里把「机器人可获取的群聊消息范围」改成
  「获取群内全部消息」后，平台会推 `GROUP_MESSAGE_CREATE`（本模块也支持，见 `_dispatch`）
- 被动回复：每个 `msg_id` 60 分钟内最多 5 次（机器人是群管理员时 50 次）
- 不支持点赞、群成员列表、撤回超过 2 分钟的消息、合并转发、一次多图
- 语音只收 silk/mp3/wav；图片 png/jpg
"""

from __future__ import annotations

import base64
import contextvars
import itertools
import hashlib
from io import BytesIO
import json
import os
import queue
import re
import secrets
import socket
import threading
import time
import traceback
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Callable, Optional

import requests

from .bindings import BindingStore

# ---------------------------------------------------------------------------
# 常量
# ---------------------------------------------------------------------------

# 群聊 + 单聊事件（GROUP_AT_MESSAGE_CREATE / C2C_MESSAGE_CREATE 等）
INTENT_GROUP_AND_C2C = 1 << 25
INTENT_INTERACTION = 1 << 26      # 互动事件（按钮回调）；需机器人有该权限，未授权时 Identify 会失败

# 获取 access_token（官方文档写 api.bot.qq.com，老 SDK/现存机器人普遍用 bots.qq.com，
# 两个都试，谁能用用谁）
TOKEN_URLS = (
    "https://bots.qq.com/app/getAppAccessToken",
    "https://api.bot.qq.com/app/getAppAccessToken",
)

# REST 根（文档新域名 + 老域名，按顺序探测成功即固定）
API_BASES = (
    "https://api.sgroup.qq.com",
    "https://api.bot.qq.com",
)

TEXT_LIMIT = 1500          # 官方单条文本上限比这个小，先按 1500 切
IMAGE_SOFT_LIMIT = 4_500_000   # file_data 是 base64（+33%），5MB 二进制要留余量
DEDUP_TTL = 600            # 同一 msg_id 重复推送的去重窗口


def _log(msg: str) -> None:
    print(f"[QQ官方] {msg}", flush=True)


# ---------------------------------------------------------------------------
# 配置
# ---------------------------------------------------------------------------

@dataclass
class OfficialConfig:
    app_id: str = ""
    app_secret: str = ""
    sandbox: bool = False
    api_base: str = ""
    token_url: str = ""
    intents: int = INTENT_GROUP_AND_C2C
    text_limit: int = TEXT_LIMIT
    reply_max: int = 5           # 同一个 msg_id 最多被动回复几次
    passive_reply: bool = True   # 关掉就全部走主动消息（需要权限，一般不关）
    require_binding: bool = True # 未绑定 QQ/群号的用户/群先提醒并暂停使用
    bind_remind_sec: int = 300   # 同一会话重复提醒的间隔
    group_aliases: dict = field(default_factory=dict)

    @classmethod
    def from_dict(cls, cfg: dict) -> "OfficialConfig":
        def _i(k, default):
            try:
                return int(cfg.get(k) if cfg.get(k) is not None else default)
            except Exception:
                return default

        aliases = cfg.get("QQ_GROUP_ALIASES") or {}
        if not isinstance(aliases, dict):
            aliases = {}
        return cls(
            app_id=str(cfg.get("QQ_APP_ID") or "").strip(),
            app_secret=str(cfg.get("QQ_APP_SECRET") or "").strip(),
            sandbox=bool(cfg.get("QQ_SANDBOX", False)),
            api_base=str(cfg.get("QQ_API_BASE") or "").strip().rstrip("/"),
            token_url=str(cfg.get("QQ_TOKEN_URL") or "").strip(),
            intents=_i("QQ_INTENTS", INTENT_GROUP_AND_C2C),
            text_limit=_i("QQ_TEXT_LIMIT", TEXT_LIMIT),
            reply_max=_i("QQ_REPLY_MAX", 5),
            passive_reply=bool(cfg.get("QQ_PASSIVE_REPLY", True)),
            require_binding=bool(cfg.get("QQ_REQUIRE_BINDING", True)),
            bind_remind_sec=_i("QQ_BIND_REMIND_SEC", 300),
            group_aliases={str(k): str(v) for k, v in aliases.items()},
        )

    def missing(self) -> list[str]:
        out = []
        if not self.app_id:
            out.append("QQ_APP_ID")
        if not self.app_secret:
            out.append("QQ_APP_SECRET")
        return out


# ---------------------------------------------------------------------------
# access_token
# ---------------------------------------------------------------------------

class QqApiError(RuntimeError):
    """官方接口/网关层面的错误。"""

    def __init__(self, message: str, *, code: Any = None, status: int = 0, raw: Any = None):
        super().__init__(message)
        self.code = code
        self.status = status
        self.raw = raw


class MissingCredentials(QqApiError):
    """实例配置里缺 QQ 官方凭据（AppID / AppSecret）。

    2026-12-04：原来是 `raise SystemExit` —— 它属于 BaseException，dual 的两层
    `except Exception` 都接不住，凭据写成空字符串时整个进程（连 NapCat）直接退出，
    而代码注释承诺的是"官方启动失败，回落 NapCat-only"。
    改成普通异常后：官方独占实例由 `transports/official.py::main` 转成退出码，
    dual 由 `DualHost` 捕获后回落。
    """


class TokenProvider:
    """access_token 缓存 + 提前 60 秒刷新（规范要求）。线程安全。"""

    def __init__(self, config: OfficialConfig):
        self._cfg = config
        self._lock = threading.Lock()
        # 刷新锁：只有拿它的人才做网络请求；`_lock` 只在读写内存字段时短暂持有。
        # 2026-12-04 之前是"整个刷新过程都持 `_lock`"，token 过期时所有 request()
        # （发送/撤回/上传/网关重连，连已经拿到有效 token 的读路径）一起排队，最长 30 秒。
        self._refresh_lock = threading.Lock()
        self._token = ""
        self._expire_at = 0.0
        self._refreshed_at = 0.0      # 上次成功刷新的时间（401 风暴去重，见 get）

    def get(self, *, force: bool = False) -> str:
        # 记下"我是什么时候开始要 token 的"：等锁期间若有人刷新成功，且刷新时间晚于
        # 这一刻，说明它已经替我等过了，直接复用（401 风暴里 N 个线程只发一次请求）。
        t0 = time.time()
        with self._lock:
            if self._token and not force and time.time() < self._expire_at - 60:
                return self._token
        with self._refresh_lock:
            with self._lock:
                if self._token and self._refreshed_at >= t0:
                    return self._token
                if self._token and not force and time.time() < self._expire_at - 60:
                    return self._token
            token, expire_at = self._fetch()
            with self._lock:
                self._token, self._expire_at = token, expire_at
                self._refreshed_at = time.time()
                return self._token

    def _fetch(self) -> tuple[str, float]:
        """真正去换 token（**不持 `_lock`**）。返回 (token, 过期时间)。"""
        now = time.time()
        urls = [self._cfg.token_url] if self._cfg.token_url else list(TOKEN_URLS)
        last_err: Optional[Exception] = None
        for url in urls:
            try:
                r = requests.post(
                    url,
                    json={"appId": self._cfg.app_id, "clientSecret": self._cfg.app_secret},
                    timeout=15,
                )
                try:
                    data = r.json()
                except Exception:
                    data = {}
                if isinstance(data, dict) and data.get("access_token"):
                    ttl = int(data.get("expires_in") or 7200)
                    _log(f"已获取 access_token（{ttl}s 有效）")
                    return str(data["access_token"]), now + max(300, ttl)
                code = (data or {}).get("code")
                msg = (data or {}).get("message") or f"HTTP {r.status_code}"
                last_err = QqApiError(f"获取 access_token 失败: {code} {msg}", code=code,
                                      status=r.status_code, raw=data)
                _log(str(last_err))
            except Exception as e:  # 网络错误换下一个地址
                last_err = e
                _log(f"获取 access_token 异常（{url}）: {type(e).__name__}: {e}")
        raise last_err or QqApiError("获取 access_token 失败（没有可用地址）")


# ---------------------------------------------------------------------------
# REST 客户端
# ---------------------------------------------------------------------------

class QQOpenApi:
    """官方 OpenAPI 的最小封装（同步 requests，跑在工作线程里）。"""

    def __init__(self, config: OfficialConfig, token: TokenProvider):
        self._cfg = config
        self._token = token
        self.app_id = config.app_id
        self._bases = [config.api_base] if config.api_base else []
        if not self._bases:
            self._bases = (["https://sandbox.api.sgroup.qq.com"] if config.sandbox else []) \
                          + list(API_BASES)
        self._lock = threading.Lock()

    # ---- 底层 ----
    def token(self) -> str:
        return self._token.get()

    def request(self, method: str, path: str, payload: Optional[dict] = None,
                *, timeout: int = 25, _retry_auth: bool = True) -> dict:
        token = self._token.get()
        headers = {
            "Authorization": f"QQBot {token}",
            "Content-Type": "application/json",
            "User-Agent": "NestBot-QQOfficial/1.0",
        }
        last_err: Optional[Exception] = None
        bases = list(self._bases)
        for base in bases:
            url = base + path
            try:
                resp = requests.request(method, url, headers=headers, json=payload, timeout=timeout)
            except Exception as e:
                last_err = QqApiError(f"{method} {path} 请求异常: {type(e).__name__}: {e}")
                continue
            try:
                data = resp.json() if resp.text else {}
            except Exception:
                data = {}
            # 401：token 可能被轮换 → 强制刷新后重试一次
            if resp.status_code == 401 and _retry_auth:
                self._token.get(force=True)
                return self.request(method, path, payload, timeout=timeout, _retry_auth=False)
            code = (data or {}).get("code") if isinstance(data, dict) else None
            if resp.status_code >= 400 or (code not in (None, 0, "0")):
                err = QqApiError(
                    f"{method} {path} 失败: HTTP {resp.status_code} code={code} "
                    f"{(data or {}).get('message', '') if isinstance(data, dict) else data}",
                    code=code, status=resp.status_code, raw=data)
                # 域名不可达/404 时才换下一个 base；业务错误直接抛（换域名也一样）
                if resp.status_code == 404 and base != bases[-1]:
                    last_err = err
                    continue
                raise err
            return data if isinstance(data, dict) else {"data": data}
        raise last_err or QqApiError(f"{method} {path} 失败（没有可用 API 地址）")

    # ---- Markdown 素材（90 天滑动有效）----
    def upload_markdown_image(self, data: bytes, filename: str = "cover.jpg",
                              content_type: str = "image/jpeg") -> str:
        """上传 Markdown 图片素材，返回 qqbot-media://image/v1/<token>。"""
        import hashlib as _h
        data = bytes(data or b"")
        if not data:
            raise QqApiError("上传素材为空")
        md5 = _h.md5(data).hexdigest()
        sha1 = _h.sha1(data).hexdigest()
        prep = self.request("POST", "/v2/media-images/prepare", {
            "file_name": filename,
            "file_size": len(data),
            "content_type": content_type,
            "md5": md5,
            "sha1": sha1,
        })
        upload_id = str((prep or {}).get("upload_id") or "")
        url = str((prep or {}).get("presigned_url") or "")
        if not upload_id or not url:
            raise QqApiError(f"素材 prepare 返回异常: {prep}")
        resp = requests.put(url, data=data, headers={"Content-Type": content_type}, timeout=30)
        if resp.status_code >= 400:
            raise QqApiError(f"素材 PUT 失败: HTTP {resp.status_code}")
        etag = str(resp.headers.get("ETag") or "").strip('"') or md5
        done = self.request("POST", "/v2/media-images/complete", {
            "upload_id": upload_id, "md5": etag})
        ref = str((done or {}).get("url") or "")
        if not ref.startswith("qqbot-media://"):
            raise QqApiError(f"素材 complete 未返回引用: {done}")
        return ref

    # ---- 网关 ----
    def gateway(self) -> str:
        data = self.request("GET", "/gateway")
        url = str((data or {}).get("url") or "")
        if not url:
            raise QqApiError(f"/gateway 没返回 url: {data}")
        if not url.endswith("/"):
            url += "/"
        return url

    # ---- 发送 ----
    def _msg_body(self, msg_type: int, *, content: str = "", media: str = "",
                  keyboard: Optional[dict] = None, card: Optional[dict] = None,
                  msg_id: str = "", event_id: str = "", msg_seq: int = 1) -> dict:
        body: dict[str, Any] = {"msg_type": msg_type, "msg_seq": int(msg_seq)}
        if content:
            # msg_type=2 的 markdown 走独立字段（不是 content）；发错字段官方报
            # 40034011 无效 markdown content
            if int(msg_type) == 2:
                body["markdown"] = {"content": content}
            else:
                body["content"] = content
        if media:
            body["media"] = {"file_info": media}
        if keyboard:
            body["keyboard"] = keyboard
        if card:
            body["card"] = card
        if msg_id:
            body["msg_id"] = msg_id
        if event_id:
            body["event_id"] = event_id
        return body

    def reply_interaction(self, interaction_id: str, code: int = 0) -> dict:
        """回应按钮互动事件：PUT /interactions/{id}（5 秒内、每个 id 只能回一次）。

        不回应的话客户端会一直 loading 到超时。回应体里只有 code，回复内容要另发消息。
        """
        iid = str(interaction_id or "").strip()
        if not iid:
            raise QqApiError("缺少 interaction_id")
        return self.request("PUT", f"/interactions/{iid}", {"code": int(code)})

    def send_group_text(self, group_openid: str, content: str, **ids) -> dict:
        body = self._msg_body(0, content=content, **ids)
        return self.request("POST", f"/v2/groups/{group_openid}/messages", body)

    def send_c2c_text(self, openid: str, content: str, **ids) -> dict:
        body = self._msg_body(0, content=content, **ids)
        return self.request("POST", f"/v2/users/{openid}/messages", body)

    def send_group_media(self, group_openid: str, file_info: str, **ids) -> dict:
        body = self._msg_body(7, media=file_info, **ids)
        return self.request("POST", f"/v2/groups/{group_openid}/messages", body)

    def send_c2c_media(self, openid: str, file_info: str, **ids) -> dict:
        body = self._msg_body(7, media=file_info, **ids)
        return self.request("POST", f"/v2/users/{openid}/messages", body)

    # ---- 原生 markdown（msg_type=2，可挂内联按钮 keyboard）与图文卡片（msg_type=8） ----
    def send_group_markdown(self, group_openid: str, content: str, *,
                            keyboard: Optional[dict] = None, **ids) -> dict:
        body = self._msg_body(2, content=content, keyboard=keyboard, **ids)
        return self.request("POST", f"/v2/groups/{group_openid}/messages", body)

    def send_c2c_markdown(self, openid: str, content: str, *,
                          keyboard: Optional[dict] = None, **ids) -> dict:
        body = self._msg_body(2, content=content, keyboard=keyboard, **ids)
        return self.request("POST", f"/v2/users/{openid}/messages", body)

    def send_group_card(self, group_openid: str, card: dict, **ids) -> dict:
        body = self._msg_body(8, card=card, **ids)
        return self.request("POST", f"/v2/groups/{group_openid}/messages", body)

    def send_c2c_card(self, openid: str, card: dict, **ids) -> dict:
        body = self._msg_body(8, card=card, **ids)
        return self.request("POST", f"/v2/users/{openid}/messages", body)

    # ---- 富媒体 ----
    def upload(self, target: str, target_id: str, data: Optional[bytes] = None,
               *, url: str = "", file_type: int = 1, file_name: str = "image.png") -> str:
        """上传图片/语音/视频，返回 file_info。

        优先用 URL（平台自己下载转存，不受 5MB 基线上限影响）；
        本地/内存数据走 file_data（base64，≤5MB）。
        """
        payload: dict[str, Any] = {"file_type": int(file_type), "srv_send_msg": False}
        if url:
            payload["url"] = url
        else:
            if not data:
                raise QqApiError("上传富媒体缺少 url / file_data")
            payload["file_name"] = file_name
            payload["file_data"] = base64.b64encode(data).decode("ascii")
        path = f"/v2/{'groups' if target == 'group' else 'users'}/{target_id}/files"
        out = self.request("POST", path, payload, timeout=60)
        info = str((out or {}).get("file_info") or "")
        if not info:
            raise QqApiError(f"上传富媒体没返回 file_info: {out}")
        return info

    # ---- 撤回 ----
    def recall(self, target: str, target_id: str, message_id: str) -> dict:
        base = "groups" if target == "group" else "users"
        return self.request("DELETE", f"/v2/{base}/{target_id}/messages/{message_id}")


# ---------------------------------------------------------------------------
# 被动回复上下文（msg_id + msg_seq）
# ---------------------------------------------------------------------------

class ReplyBook:
    """按「群/私聊」记住最近一条待回复消息，分配递增 msg_seq。

    为什么不用 thread-local：pseudo_persona 在自己的 worker 线程里发消息，
    thread-local 会丢上下文；官方平台又要求被动回复必须带 msg_id。
    """

    def __init__(self, ttl: int = 3600, max_seq: int = 5):
        self._lock = threading.Lock()
        self._data: dict[tuple, dict] = {}
        self._ttl = ttl
        self._max_seq = max_seq
        self._dirty = False      # seq 变了但还没落盘（重启后要接着用，见 snapshot）

    @property
    def max_seq(self) -> int:
        return self._max_seq

    def begin(self, key: tuple, msg_id: str = "", event_id: str = "",
              seq: int = 0) -> None:
        """开一段新的被动回复上下文。

        `seq` 是**已用过的** msg_seq（重启恢复时从群记录里带回来）：官方按
        `(msg_id, msg_seq)` 去重，重启后从 0 重排会让新回复被判成重复而静默丢弃。
        """
        with self._lock:
            self._data[key] = {"msg_id": msg_id, "event_id": event_id,
                               "seq": int(seq or 0), "ts": time.time()}

    def next(self, key: tuple) -> dict:
        """拿下一个被动回复参数；没有上下文时返回 {}（→ 主动消息）。"""
        with self._lock:
            cur = self._data.get(key)
            if not cur:
                return {}
            if time.time() - cur["ts"] > self._ttl:
                self._data.pop(key, None)
                return {}
            cur["seq"] += 1
            self._dirty = True
            if cur["seq"] > self._max_seq:
                # 同一个 msg_id 回复次数用完了，后面的只能走主动消息
                return {"exhausted": True, "msg_id": "", "event_id": "", "msg_seq": 1}
            return {"msg_id": cur.get("msg_id") or "",
                    "event_id": cur.get("event_id") or "",
                    "msg_seq": cur["seq"]}

    def snapshot(self) -> dict:
        """{{("group", gid): 已用到的 seq}}：给运行时装进 qqbot_groups.json。"""
        with self._lock:
            return {k: int(v.get("seq") or 0) for k, v in self._data.items()}

    def take_dirty(self) -> bool:
        """取走"有未落盘变更"标志（避免每 15 秒都写盘）。"""
        with self._lock:
            d = self._dirty
            self._dirty = False
            return d

    def key_for(self, message_type: str, group_id: str = "", user_id: str = "") -> tuple:
        return ("group", str(group_id)) if message_type == "group" else ("user", str(user_id))

    def prune(self) -> None:
        now = time.time()
        with self._lock:
            for k, v in list(self._data.items()):
                if now - v["ts"] > self._ttl:
                    self._data.pop(k, None)


# ---------------------------------------------------------------------------
# OneBot 动作 → 官方 HTTP（utils.ws.ws 的替身）
# ---------------------------------------------------------------------------

def _as_segments(message: Any) -> list[dict]:
    """把 str / dict / list 统一成消息段列表（独立于 nestbot，双接入时实例里可以没有它）。"""
    if message is None:
        return []
    if isinstance(message, str):
        return [{"type": "text", "data": {"text": message}}]
    if isinstance(message, dict):
        return [dict(message)]
    if isinstance(message, (list, tuple)):
        return [dict(m) if isinstance(m, dict) else {"type": "text", "data": {"text": str(m)}}
                for m in message]
    return [{"type": "text", "data": {"text": str(message)}}]


def _seg_text(segments: Any) -> str:
    """消息段 → 纯文本（合并转发摘要等场景用；不依赖 nestbot）。"""
    if isinstance(segments, str):
        return segments
    parts = []
    for seg in segments or []:
        if not isinstance(seg, dict):
            parts.append(str(seg))
            continue
        t = seg.get("type")
        data = seg.get("data") or {}
        if t == "text":
            parts.append(str(data.get("text") or ""))
        elif t == "at":
            parts.append(f"@{data.get('name') or data.get('qq') or ''}")
        elif t == "image":
            parts.append("[图片]")
        elif t == "record":
            parts.append("[语音]")
        elif t == "video":
            parts.append("[视频]")
        elif t == "file":
            parts.append("[文件]")
        elif t == "face":
            parts.append("[表情]")
    return "".join(parts)


def _split_text(text: str, limit: int) -> list[str]:
    text = str(text or "")
    if not text:
        return []
    if len(text) <= limit:
        return [text]
    out: list[str] = []
    rest = text
    while rest:
        if len(rest) <= limit:
            out.append(rest)
            break
        cut = rest.rfind("\n", 0, limit)
        if cut < limit // 2:
            cut = rest.rfind(" ", 0, limit)
        if cut < limit // 2:
            cut = limit
        out.append(rest[:cut])
        rest = rest[cut:].lstrip("\n")
    return out


def _file_bytes(seg: dict) -> tuple[Optional[bytes], str, str]:
    """消息段里的图片/语音 → (二进制, 文件名, 可下载 URL)。"""
    from urllib.parse import urlparse

    data = seg.get("data") or {}
    raw = str(data.get("file") or data.get("path") or data.get("url") or "")
    url = str(data.get("url") or "")
    if raw.startswith("file://"):      # file:///app/cache/images/x.mp4
        raw = raw[len("file://"):]

    # 词库等老插件把图片缓存写成 NapCat 容器路径（/app/cache/images/x.jpg）；
    # 官方平台没有容器，按 NAPCAT_CACHE_HOST 映射回宿主机路径再读。
    if raw.startswith("/app/cache/images/"):
        try:
            from utils.config import get_config
            base = str(get_config("NAPCAT_CACHE_HOST", "") or "").strip()
            if base:
                raw = os.path.join(base, raw[len("/app/cache/images/"):])
        except Exception:
            pass

    def _name(u: str) -> str:
        try:
            base = os.path.basename(urlparse(u).path)
        except Exception:
            base = ""
        return base or "image.png"

    if raw.startswith("base64://"):
        try:
            return base64.b64decode(raw[len("base64://"):]), "image.png", url
        except Exception:
            return None, "image.png", url
    if raw.startswith("http://") or raw.startswith("https://"):
        return None, _name(raw), raw
    if raw:
        try:
            with open(os.path.expanduser(raw), "rb") as f:
                return f.read(), os.path.basename(raw) or "image.png", url
        except Exception:
            return None, os.path.basename(raw) or "image.png", url
    if url:
        return None, _name(url), url
    return None, "image.png", url


class OneBotWsShim:
    """假装是 NapCat 的 WebSocket：插件 `utils.api.ws_send` 怎么写，这里就怎么收。"""

    def __init__(self, api: QQOpenApi, book: ReplyBook, *, log=_log,
                 group_aliases: Optional[dict] = None,
                 bindings: Optional[BindingStore] = None,
                 msg_cache: Optional[dict] = None):
        self.api = api
        self.book = book
        self._log = log
        self._group_aliases = group_aliases or {}
        self.bindings = bindings
        self.msg_cache = msg_cache if msg_cache is not None else {}
        self._sent: dict[str, tuple[str, str]] = {}
        self._lock = threading.Lock()
        self.online = False
        self.bot_name = ""
        self.bot_id = ""
        self.active_ok = None
        self.on_error = None
        self.on_ok = None

    # ---- utils.api 只要求 .send(str) ----
    def send(self, raw: str) -> bool:
        try:
            req = json.loads(raw)
        except Exception as e:
            self._log(f"WS shim 收到非法 JSON: {e}")
            return False
        action = str(req.get("action") or "")
        params = req.get("params") or {}
        echo = req.get("echo")
        try:
            data = self._handle(action, dict(params))
            if self.on_ok is not None:
                try:
                    self.on_ok(action, dict(params), data)
                except Exception:
                    pass
            self._notify(echo, True, data)
            return True
        except Exception as e:
            self._log(f"动作 {action} 失败: {type(e).__name__}: {e}")
            try:
                if self.on_error is not None:
                    self.on_error(action, dict(params), str(e))
            except Exception:
                pass
            self._notify(echo, False, {}, str(e))
            return False

    def close(self) -> None:
        pass

    # ---- 内部 ----
    def _notify(self, echo, ok: bool, data: dict, err: str = "") -> None:
        if not echo:
            return
        try:
            from utils.api import handle_ws_echo
            handle_ws_echo({
                "echo": echo,
                "status": "ok" if ok else "failed",
                "retcode": 0 if ok else -1,
                "data": data or {},
                "message": err,
            })
        except Exception:
            pass

    def _handle(self, action: str, params: dict) -> dict:
        if action in ("send_group_msg", "send_private_msg"):
            mt = "group" if action == "send_group_msg" else "private"
            target_id = str(params.get("group_id") if mt == "group" else params.get("user_id"))
            return self.send_segments(mt, target_id, params.get("message"))
        if action in ("send_group_forward_msg", "send_private_forward_msg"):
            mt = "group" if action == "send_group_forward_msg" else "private"
            target_id = str(params.get("group_id") if mt == "group" else params.get("user_id"))
            text = _forward_text(params.get("messages") or [])
            return self.send_segments(mt, target_id,
                                      [{"type": "text", "data": {"text": text}}])
        if action == "delete_msg":
            mid = str(params.get("message_id") or "")
            with self._lock:
                target = self._sent.pop(mid, None)
            if not target:
                raise QqApiError(f"不知道消息 {mid} 属于哪个群/用户，官方接口撤回需要目标 openid")
            self.api.recall(target[0], target[1], mid)
            return {"message_id": mid}
        raise QqApiError(f"QQ 官方机器人不支持动作 {action}")

    def _remember_sent(self, mid: str, key: tuple) -> None:
        """记下 message_id → (group/user, openid)，撤回时要用。

        2026-12-04：原来是裸 `self._sent[mid] = key`，只增不减 —— 每条发出的消息留一条，
        长跑几个月就是几十万条（内存与撤回查找一起变慢）。现在按插入顺序滚动淘汰。
        """
        mid = str(mid or "")
        if not mid:
            return
        with self._lock:
            self._sent[mid] = key
            while len(self._sent) > 2000:
                self._sent.pop(next(iter(self._sent)), None)

    def upload_media(self, message_type: str, target_id: str, path: str,
                     file_type: int = 1) -> str:
        """本地文件 → 官方素材库，返回 file_info（qqbot-media://…）。"""
        target_id = self.resolve_target(
            "group" if message_type == "group" else "private", target_id)
        with open(path, "rb") as f:
            data = f.read()
        target = "group" if message_type == "group" else "user"
        info = self.api.upload(target, target_id, data=data, file_type=int(file_type),
                               file_name=os.path.basename(path) or "image.png")
        # markdown 内嵌图要 qqbot-media:// 前缀；直接塞 file_info 会被官方改写成 https:
        return f"qqbot-media://{info}"

    def resolve_target(self, message_type: str, target_id: str) -> str:
        """QQ号/群号 → openid（没绑定就原样返回，兼容直接填 openid 的调试）。"""
        target_id = str(target_id or "").strip()
        if not target_id or not self.bindings:
            return target_id
        if message_type == "group":
            if self.bindings.get_group(target_id):
                return target_id
            oid = self.bindings.group_openid(target_id)
            return oid or target_id
        if self.bindings.get_user(target_id):
            return target_id
        oid = self.bindings.user_openid(target_id)
        return oid or target_id

    def reply_interaction(self, interaction_id: str, code: int = 0) -> dict:
        """转发到 QQ 开放平台的互动事件响应接口（按钮回调 ack）。"""
        api = getattr(self, "api", None)
        if api is None:
            raise QqApiError("官方 API 未就绪")
        return api.reply_interaction(interaction_id, code)

    def send_segments(self, message_type: str, target_id: str, segments: Any) -> dict:
        """把 OneBot 消息段按官方能力拆成若干条消息发出去。"""
        if not target_id:
            raise QqApiError("缺少目标（group_id / user_id）")
        segs = _as_segments(segments)
        target_id = self.resolve_target(message_type, target_id)
        key = ("group", target_id) if message_type == "group" else ("user", target_id)
        first_id = ""
        for part in _parts_from_segments(segs):
            kind = part["kind"]
            text = part.get("text") or ""
            if kind == "text":
                for chunk in _split_text(text, self._limit):
                    resp = self._send_text(message_type, target_id, key, chunk)
                    first_id = first_id or str((resp or {}).get("id") or "")
            elif kind in ("image", "record", "video", "file"):
                resp = self._send_media(message_type, target_id, key, part)
                first_id = first_id or str((resp or {}).get("id") or "")
            elif kind == "markdown":
                resp = self._send_markdown(message_type, target_id, key, part)
                first_id = first_id or str((resp or {}).get("id") or "")
            elif kind == "card":
                resp = self._send_card(message_type, target_id, key, part)
                first_id = first_id or str((resp or {}).get("id") or "")
        return {"message_id": first_id, "message_type": message_type}

    @property
    def _limit(self) -> int:
        return getattr(self, "text_limit", TEXT_LIMIT)

    def _ids(self, key: tuple) -> dict:
        if not self.passive_reply:
            return {}
        got = self.book.next(key)
        if got.get("exhausted"):
            self._log("同一 msg_id 的被动回复次数已用完，改用主动消息（可能被频控/无权限）")
            return {}
        return {k: got[k] for k in ("msg_id", "event_id", "msg_seq") if got.get(k)}

    passive_reply = True
    text_limit = TEXT_LIMIT

    def _send_text(self, mt: str, target_id: str, key: tuple, text: str) -> dict:
        ids = self._ids(key)
        if mt == "group":
            resp = self.api.send_group_text(target_id, text, **ids)
        else:
            resp = self.api.send_c2c_text(target_id, text, **ids)
        mid = str((resp or {}).get("id") or "")
        if mid:
            self._remember_sent(mid, key)
        return resp

    def _send_markdown(self, mt: str, target_id: str, key: tuple, part: dict) -> dict:
        ids = self._ids(key)
        content = part.get("content") or ""
        keyboard = part.get("keyboard")
        # 带按钮的卡片改用主动消息：被动回复里的 inline keyboard 在部分客户端
        # 会被渲染成普通链接/直接吞掉（实测点「在线观看」打开链接而不是发指令）。
        if keyboard:
            # 带按钮的卡片：有被动回复上下文就优先被动回复；没有（主动推送，如 B站推送）
            # 只能主动发、按钮照带。之前这里在"无主动权限"时把按钮摘掉 → 卡片发出但没按钮
            # （2026-12-02 957918829：群在 qq_active_denied 里，按钮被静默丢弃）。
            # 真无主动权限时 send 会 40034105，由 _on_send_error 记 denial，投递器换 NapCat。
            if not ids:
                ids = {}          # 主动消息（含按钮）
        if mt == "group":
            resp = self.api.send_group_markdown(target_id, content, keyboard=keyboard, **ids)
        else:
            resp = self.api.send_c2c_markdown(target_id, content, keyboard=keyboard, **ids)
        mid = str((resp or {}).get("id") or "")
        if mid:
            self._remember_sent(mid, key)
        return resp

    def _send_card(self, mt: str, target_id: str, key: tuple, part: dict) -> dict:
        ids = self._ids(key)
        card = part.get("card") or {}
        if mt == "group":
            resp = self.api.send_group_card(target_id, card, **ids)
        else:
            resp = self.api.send_c2c_card(target_id, card, **ids)
        mid = str((resp or {}).get("id") or "")
        if mid:
            self._remember_sent(mid, key)
        return resp

    def _send_media(self, mt: str, target_id: str, key: tuple, part: dict) -> dict:
        ftype = {"image": 1, "video": 2, "record": 3, "file": 4}.get(part["kind"], 1)
        fname = part.get("filename") or ("image.png" if ftype == 1 else
                                         ("video.mp4" if ftype == 2 else
                                          ("voice.silk" if ftype == 3 else "file.bin")))
        data = part.get("data") or b""
        url = part.get("url") or ""
        file_info = self.api.upload(mt, target_id, data if not url else None,
                                    url=url, file_type=ftype, file_name=fname)
        ids = self._ids(key)
        if mt == "group":
            resp = self.api.send_group_media(target_id, file_info, **ids)
        else:
            resp = self.api.send_c2c_media(target_id, file_info, **ids)
        mid = str((resp or {}).get("id") or "")
        if mid:
            self._remember_sent(mid, key)
        return resp

    # ---- 给 utils.api.http_get 的兜底实现 ----
    def http_api(self, action: str, params: Optional[dict] = None) -> Optional[dict]:
        p = params or {}
        if action == "get_msg":
            # 官方平台没有 NapCat 的 get_msg；用进站消息缓存还原被引用的正文/原图
            key = str(p.get("message_id") or "")
            d = (self.msg_cache or {}).get(key)
            if d:
                return {"status": "ok", "retcode": 0, "data": dict(d)}
            return {"status": "failed", "retcode": -1, "data": {}}
        if action == "get_login_info":
            return {"status": "ok", "retcode": 0,
                    "data": {"user_id": self.bot_id or self.api.app_id,
                             "nickname": self.bot_name}}
        if action == "get_status":
            return {"status": "ok", "retcode": 0,
                    "data": {"online": bool(self.online), "good": bool(self.online)}}
        if action == "get_group_list":
            rows = []
            if self.bindings:
                for g in self.bindings.summary()["groups"]:
                    if g.get("bound"):
                        rows.append({"group_id": int(g["group_id"]),
                                     "group_name": g.get("name") or f"群 {g['group_id']}"})
            if not rows:
                gids = set(self._group_aliases)
                try:
                    import utils.plugin_toggle as _pt
                    try:
                        from utils.paths import data_dir as _pd_data_dir
                        _dd = _pd_data_dir()
                    except Exception:
                        _dd = os.path.join(os.getcwd(), "data")
                    tg = _pt.get_toggles_matrix(_dd, [])
                    gids.update(str(g) for g in (tg.get("groups") or []))
                except Exception:
                    pass
                rows = [{"group_id": int(g) if str(g).isdigit() else g,
                         "group_name": self._group_aliases.get(g, g)} for g in sorted(gids)]
            return {"status": "ok", "retcode": 0, "data": rows}
        if action == "get_group_member_list":
            gid = str(p.get("group_id") or "")
            oid = self.bindings.group_openid(gid) if self.bindings else ""
            if oid:
                return {"status": "ok", "retcode": 0,
                        "data": self.bindings.members(oid)}
            # 官方没有这个接口；没绑定时返回空列表，让插件回退到 UID 显示
            return {"status": "ok", "retcode": 0, "data": []}
        if action == "get_group_info":
            gid = str(p.get("group_id") or "")
            if self.bindings:
                oid = gid if self.bindings.get_group(gid) else self.bindings.group_openid(gid)
                g = self.bindings.get_group(oid) if oid else None
                if g and g.get("group_id"):
                    return {"status": "ok", "retcode": 0,
                            "data": {"group_id": int(g["group_id"]),
                                     "group_name": g.get("name") or f"群 {g['group_id']}"}}
            if gid in self._group_aliases:
                return {"status": "ok", "retcode": 0,
                        "data": {"group_id": int(gid) if gid.isdigit() else gid,
                                 "group_name": self._group_aliases[gid]}}
            return None
        if action == "get_stranger_info":
            uid = str(p.get("user_id") or "")
            if self.bindings:
                oid = uid if self.bindings.get_user(uid) else self.bindings.user_openid(uid)
                u = self.bindings.get_user(oid) if oid else None
                if u:
                    return {"status": "ok", "retcode": 0,
                            "data": {"user_id": int(u["qq"]), "nickname": u.get("nickname") or ""}}
            return None
        if action == "send_like":
            return {"status": "failed", "retcode": -1, "message": "QQ 官方机器人不支持点赞"}
        return None


class ControlServer:
    """面板调试通道（本机 Unix socket，仅官方机器人实例用）。

    为什么不用 HTTP 端口：实例不需要对公网/局域网多开一个口，面板和 bot 在同一台机器，
    Unix socket + 0600 权限最简单；NapCat 实例本来就有 HTTP API，不需要这条通道。

    协议：一行 JSON 请求 → 一行 JSON 响应
      {"action":"send","mode":"group|private","target":"...","text":"..."}
      {"action":"delete","message_id":"..."}   # 撤回（走主程序的路由/官方 recall）
      {"action":"status"}
    """

    def __init__(self, path: str, shim: OneBotWsShim,
                 status: Optional[Callable[[], dict]] = None,
                 log: Callable[[str], None] = _log):
        self.path = path
        self.shim = shim
        self.status = status or (lambda: {})
        self._log = log
        self.on_error = None
        self.on_ok = None
        self._sock: Optional[socket.socket] = None
        self._thread: Optional[threading.Thread] = None
        self._stop = threading.Event()

    def start(self) -> None:
        if not hasattr(socket, "AF_UNIX"):
            self._log("本平台不支持 AF_UNIX（Windows），调试通道禁用（不影响收发消息）")
            return
        try:
            os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
            try:
                os.unlink(self.path)
            except FileNotFoundError:
                pass
            s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            s.bind(self.path)
            os.chmod(self.path, 0o600)
            s.listen(8)
            s.settimeout(1.0)
            self._sock = s
            self._thread = threading.Thread(target=self._run, name="qq-control", daemon=True)
            self._thread.start()
            self._log(f"调试通道就绪：{self.path}")
        except Exception as e:
            self._log(f"调试通道启动失败（不影响收发消息）：{type(e).__name__}: {e}")

    def stop(self) -> None:
        self._stop.set()
        try:
            if self._sock:
                self._sock.close()
        except Exception:
            pass
        try:
            os.unlink(self.path)
        except Exception:
            pass

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                conn, _ = self._sock.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            try:
                self._serve(conn)
            except Exception as e:
                self._log(f"调试通道请求异常: {type(e).__name__}: {e}")
            finally:
                try:
                    conn.close()
                except Exception:
                    pass

    def _serve(self, conn) -> None:
        conn.settimeout(30)
        buf = b""
        while b"\n" not in buf and len(buf) < 65536:
            chunk = conn.recv(4096)
            if not chunk:
                break
            buf += chunk
        raw = buf.decode("utf-8", "replace").strip()
        try:
            req = json.loads(raw or "{}")
        except Exception as e:
            resp = {"ok": False, "error": f"请求不是合法 JSON: {e}"}
        else:
            resp = self._handle(req)
        conn.sendall((json.dumps(resp, ensure_ascii=False) + "\n").encode("utf-8"))

    def _handle(self, req: dict) -> dict:
        mode = ""
        target = ""
        try:
            action = str(req.get("action") or "send")
            if action == "status":
                base = {"ok": True}
                base.update(self.status() or {})
                return base
            if action == "delete":
                mid = str(req.get("message_id") or "")
                if not mid:
                    raise ValueError("缺少 message_id")
                from utils.api import remember_sent, ws_delete_msg
                remember_sent(mid, "official")
                ok = bool(ws_delete_msg(mid))
                self._log(f"面板调试撤回 {mid}: {'成功' if ok else '失败'}")
                return {"ok": ok, "message_id": mid}
            if action != "send":
                raise ValueError(f"未知 action: {action}")
            mode = str(req.get("mode") or req.get("message_type") or "").strip()
            target = str(req.get("target") or "").strip()
            text = str(req.get("text") or "")
            if mode not in ("group", "private"):
                raise ValueError("mode 只能是 group / private")
            if not target:
                raise ValueError("缺少 target（群 group_openid / 用户 openid）")
            if not text.strip() and not req.get("segments"):
                raise ValueError("内容不能为空")
            # segments：面板/命令行测试用（能发 markdown 卡片、按钮），text 仍是默认路径
            res = self.shim.send_segments(mode, target, req.get("segments") or text)
            mid = str((res or {}).get("message_id") or "")
            self._log(f"面板调试发送 {mode} -> {target} 成功"
                      f"（message_id={mid or '无'}，内容 {len(text)} 字）")
            return {"ok": True, "mode": mode, "target": target, "message_id": mid}
        except Exception as e:
            self._log(f"面板调试发送 {mode or '?'} -> {target or '?'} 失败: {type(e).__name__}: {e}")
            return {"ok": False, "error": f"{type(e).__name__}: {e}"}


def _host_path(seg: dict) -> str:
    """消息段里的本地文件 → 宿主机绝对路径（/app/cache/images 映射回 NAPCAT_CACHE_HOST）"""
    data = (seg or {}).get("data") or {}
    raw = str(data.get("file") or data.get("path") or data.get("url") or "")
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
    if raw.startswith(("http://", "https://", "base64://")):
        return ""
    return raw


def _media_public_url(host_path: str) -> str:
    """本地视频/文件 → 公网 URL，供官方用 `url` 上传（QQ 自己去 CDN 拉，避免 base64 慢）。

    只有位于 parser_cache 缓存目录里的文件才给 URL（该目录由 nginx 暴露到
    cdn.bdlxx.com/media/）；其它路径返回空串，调用方仍走 base64 上传。
    """
    hp = str(host_path or "")
    if "/parser_cache/" not in hp:
        return ""
    name = os.path.basename(hp)
    if not name or not os.path.isfile(hp):
        return ""
    try:
        from urllib.parse import quote
        name = quote(name)
    except Exception:
        pass
    try:
        from utils.config import get_config
        base = str(get_config("MEDIA_PUBLIC_BASE", "") or "https://cdn.bdlxx.com/media").rstrip("/")
    except Exception:
        base = "https://cdn.bdlxx.com/media"
    return f"{base}/{name}"


def _parts_from_segments(segs: list[dict]) -> list[dict]:
    """连续文本合并；图片/语音/视频各自单独一条（官方不支持图文混排）。"""
    parts: list[dict] = []
    buf: list[str] = []

    def flush():
        if buf:
            parts.append({"kind": "text", "text": "".join(buf)})
            buf.clear()

    for seg in segs:
        t = str(seg.get("type") or "")
        data = seg.get("data") or {}
        if t == "text":
            buf.append(str(data.get("text") or ""))
        elif t == "at":
            # 官方群聊里 @ 用内容语法；这里退化成纯文本，避免插件拼出的 @ 段丢掉
            buf.append(f"@{data.get('name') or data.get('qq') or ''}")
        elif t in ("video", "file"):
            flush()
            # 大媒体：能暴露成公网 URL 就让官方自己拉（url 上传，实测 5 秒 vs base64 121 秒超时）
            hp = _host_path(seg)
            url = _media_public_url(hp)
            if url:
                parts.append({"kind": t, "data": None,
                              "filename": os.path.basename(hp) or ("video.mp4" if t == "video" else "file.bin"),
                              "url": url})
            else:
                payload, fname, url = _file_bytes(seg)
                parts.append({"kind": t, "data": payload, "filename": fname, "url": url})
        elif t in ("image", "record"):
            flush()
            payload, fname, url = _file_bytes(seg)
            if t == "record" and payload:
                # 语音要带对扩展名：官方 file_type=3 按 file_name 校验 silk/mp3/wav
                if payload[:3] == b"ID3" or payload[:2] == b"\xff\xfb":
                    fname = "voice.mp3"
                elif payload[:4] == b"RIFF":
                    fname = "voice.wav"
                else:
                    fname = "voice.silk"
            parts.append({"kind": t, "data": payload, "filename": fname, "url": url})
        elif t == "face":
            buf.append("")   # 官方无 QQ 表情，直接丢
        elif t == "markdown":
            flush()
            parts.append({"kind": "markdown",
                          "content": str(data.get("content") or data.get("markdown") or ""),
                          "keyboard": data.get("keyboard")})
        elif t in ("card", "json"):
            flush()
            card = data.get("card") if isinstance(data.get("card"), dict) else data
            parts.append({"kind": "card", "card": card})
        else:
            # reply / forward / json 等：官方没有等价物，记日志后跳过
            _log(f"跳过官方平台不支持的消息段: {t}")
    flush()
    return [p for p in parts if p["kind"] != "text" or (p.get("text") or "").strip()]


def _forward_text(nodes: list) -> str:
    lines = ["【合并转发】"]
    for n in nodes:
        nd = n.get("data") or {}
        name = nd.get("name") or ""
        content = nd.get("content") or []
        lines.append(f"{name}：{_seg_text(content)}")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# 官方事件 → OneBot v11 dict
# ---------------------------------------------------------------------------

def _parse_ts(value: Any) -> int:
    if isinstance(value, (int, float)):
        return int(value)
    try:
        return int(datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp())
    except Exception:
        return int(time.time())


def _attachments_to_segments(d: dict) -> list[dict]:
    segs: list[dict] = []
    for att in d.get("attachments") or []:
        if not isinstance(att, dict):
            continue
        url = str(att.get("url") or "")
        ctype = str(att.get("content_type") or "")
        fname = str(att.get("filename") or "")
        if ctype.startswith("image/") or ctype == "image":
            segs.append({"type": "image", "data": {"file": url, "url": url, "filename": fname}})
        elif ctype == "voice":
            segs.append({"type": "record", "data": {"file": url, "url": url}})
        elif ctype.startswith("video/"):
            segs.append({"type": "video", "data": {"file": url, "url": url}})
        else:
            segs.append({"type": "file", "data": {"file": url, "url": url, "name": fname}})
    return segs


def _scene_ext(d: dict) -> dict:
    """message_scene.ext（["msg_idx=...", "ref_msg_idx=..."]）→ dict。"""
    out = {}
    for item in ((d.get("message_scene") or {}).get("ext") or []):
        if isinstance(item, str) and "=" in item:
            k, _, v = item.partition("=")
            if k:
                out[k.strip()] = v.strip()
    return out


def event_to_onebot(t: str, d: dict, payload_id: str, *, self_id: str = "",
                    bot_name: str = "") -> Optional[dict]:
    """把官方 dispatch 事件转成 OneBot v11 形状；不认识的事件返回 None。"""
    if not isinstance(d, dict):
        return None
    if t in ("GROUP_AT_MESSAGE_CREATE", "GROUP_MESSAGE_CREATE"):
        author = d.get("author") or {}
        gid = str(d.get("group_openid") or "")
        uid = str(author.get("member_openid") or author.get("id") or "")
        content = str(d.get("content") or "")
        mentions = [m for m in (d.get("mentions") or []) if isinstance(m, dict)]
        scene = _scene_ext(d)
        ref_idx = str(scene.get("ref_msg_idx") or "")
        msg_idx = str(scene.get("msg_idx") or "")
        is_full = t == "GROUP_MESSAGE_CREATE"
        # @ 事件天然就是 @ 了机器人；全量模式要看 mentions 里的 is_you
        at_bot = True
        if is_full:
            at_bot = any(bool(m.get("is_you")) for m in mentions)
            # 全量模式的 content 把 @ 写成 <@openid> / <@all>，清掉再给指令匹配
            content = re.sub(r"<@[^>]+>", "", content).strip()
        # @ 事件不带 @自己 的段；补一个合成 at，让 pseudo_persona 的 is_at_me 照常工作。
        # 全量模式里没 @ 机器人时不补合成 at：普通模式不会因此触发 AI；
        # 伪人模式仍会按「随机接话/被回复/续接」自己的规则决定要不要接。
        segments = []
        if ref_idx:
            # 引用消息：官方事件只给 ref_msg_idx，正文/图片要在本地缓存里查（http_get("get_msg")）
            segments.append({"type": "reply", "data": {"id": ref_idx}})
        if at_bot and self_id:
            segments.append({"type": "at", "data": {"qq": str(self_id),
                                                     "name": bot_name or ""}})
        if content:
            segments.append({"type": "text", "data": {"text": content}})
        for m in mentions:
            segments.append({"type": "at", "data": {
                "qq": str(m.get("member_openid") or m.get("id") or ""),
                "name": m.get("member_nickname") or m.get("username") or ""}})
        segments += _attachments_to_segments(d)
        return {
            "post_type": "message",
            "message_type": "group",
            "sub_type": "normal",
            "self_id": str(self_id or ""),
            "group_id": gid,
            "user_id": uid,
            "message_id": str(d.get("id") or payload_id or ""),
            "time": _parse_ts(d.get("timestamp")),
            "raw_message": content,
            "message": segments,
            "font": 0,
            "sender": {
                "user_id": uid,
                "nickname": str(author.get("username") or ""),
                "card": str(author.get("member_nickname") or author.get("username") or ""),
                "role": str(author.get("member_role") or "member"),
            },
            "group_name": "",
            "bot_name": bot_name,
            "_qq_official": {
                "event": t,
                "event_id": str(payload_id or ""),
                "msg_id": str(d.get("id") or ""),
                "group_openid": gid,
                "user_openid": uid,
                "is_at_bot": bool(at_bot),
                "full_message": bool(is_full),
                "msg_idx": msg_idx,
                "ref_msg_idx": ref_idx,
            },
        }
    if t == "C2C_MESSAGE_CREATE":
        author = d.get("author") or {}
        uid = str(author.get("user_openid") or author.get("id") or "")
        content = str(d.get("content") or "")
        segments = [{"type": "text", "data": {"text": content}}] if content else []
        segments += _attachments_to_segments(d)
        return {
            "post_type": "message",
            "message_type": "private",
            "sub_type": "friend",
            "self_id": str(self_id or ""),
            "group_id": "",
            "user_id": uid,
            "message_id": str(d.get("id") or payload_id or ""),
            "time": _parse_ts(d.get("timestamp")),
            "raw_message": content,
            "message": segments,
            "font": 0,
            "sender": {
                "user_id": uid,
                "nickname": str(author.get("username") or ""),
                "card": "",
                "role": "member",
            },
            "bot_name": bot_name,
            "_qq_official": {
                "event": t,
                "event_id": str(payload_id or ""),
                "msg_id": str(d.get("id") or ""),
                "group_openid": "",
                "user_openid": uid,
            },
        }
    return None


# ---------------------------------------------------------------------------
# WebSocket 网关
# ---------------------------------------------------------------------------

class QQGatewayClient:
    """官方 WebSocket 网关：Hello → Identify/Resume → 心跳 → Dispatch。

    收事件不在这里处理：丢进 runtime 的队列，避免 AI 回复（可能 60 秒）把心跳线程
    卡住导致网关断开。
    """

    def __init__(self, api: QQOpenApi, cfg: OfficialConfig,
                 on_dispatch: Callable[[str, dict, str], None],
                 on_status: Callable[[bool, str], None],
                 log: Callable[[str], None] = _log,
                 on_interaction: Optional[Callable[[dict], None]] = None):
        self.api = api
        self.cfg = cfg
        self.on_dispatch = on_dispatch
        self.on_status = on_status
        # 按钮回调的"快速 ack"钩子：在网关线程里立刻响应，不排到事件 worker 后面
        # （官方要求 5 秒内 ack，worker 正忙着回 AI 消息时必然超时）。
        self.on_interaction = on_interaction
        self._log = log
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._session_id = ""
        self._last_seq: Optional[int] = None
        self._bot_id = ""
        self._bot_name = ""
        self._ws = None

    # ---- 生命周期 ----
    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, name="qq-gateway", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        try:
            if self._ws is not None:
                self._ws.close()
        except Exception:
            pass
        if self._thread:
            self._thread.join(timeout=5)

    @property
    def online(self) -> bool:
        return bool(self._session_id) and not self._stop.is_set()

    @property
    def bot_id(self) -> str:
        return self._bot_id

    @property
    def bot_name(self) -> str:
        return self._bot_name

    # ---- 主循环 ----
    def _run(self) -> None:
        import websocket  # 延迟导入，便于离线单测

        backoff = 3
        while not self._stop.is_set():
            try:
                self._connect_once(websocket)
                backoff = 3
            except Exception as e:
                self._log(f"网关连接异常: {type(e).__name__}: {e}")
                self.on_status(False, f"{type(e).__name__}: {e}")
            if self._stop.is_set():
                break
            self._log(f"{backoff}s 后重连网关…")
            self._stop.wait(backoff)
            backoff = min(backoff * 2, 60)

    def _connect_once(self, websocket) -> None:
        url = self.api.gateway()
        self._log(f"连接网关 {url}")
        ws = websocket.create_connection(url, timeout=20, skip_utf8_validation=True)
        self._ws = ws
        try:
            ws.settimeout(20)
            raw = ws.recv()
            hello = json.loads(raw)
            if int(hello.get("op") or 0) != 10:
                raise QqApiError(f"网关没有返回 Hello: {str(raw)[:200]}")
            interval = max(15.0, float((hello.get("d") or {}).get("heartbeat_interval") or 45000) / 1000.0)
            token = self.api.token()
            if self._session_id and self._last_seq is not None:
                self._send(ws, {"op": 6, "d": {"token": f"QQBot {token}",
                                                "session_id": self._session_id,
                                                "seq": self._last_seq}})
                self._log(f"发送 Resume（seq={self._last_seq}）")
            else:
                self._send(ws, {"op": 2, "d": {
                    "token": f"QQBot {token}",
                    "intents": int(self.cfg.intents),
                    "shard": [0, 1],
                    "properties": {"$os": "linux", "$browser": "nestbot", "$device": "nestbot"},
                }})
                self._log(f"发送 Identify（intents={int(self.cfg.intents)}）")

            ws.settimeout(1.0)
            last_hb = time.time()
            last_rx = time.time()
            while not self._stop.is_set():
                if time.time() - last_hb >= interval:
                    self._send(ws, {"op": 1, "d": self._last_seq})
                    last_hb = time.time()
                try:
                    raw = ws.recv()
                except websocket.WebSocketTimeoutException:
                    # 半开连接（对端静默、TCP 没有 FIN/RST）时 recv 会一直超时：
                    # 光发心跳永远发现不了，于是"面板显示在线、实际零事件"。
                    # 超过两个心跳周期一个帧都没收到 → 主动断开走重连。
                    if self.silent_too_long(time.time(), last_rx, interval):
                        raise QqApiError(
                            "网关静默超时："
                            f"{int(time.time() - last_rx)}s 没收到任何帧"
                            f"（心跳间隔 {interval:.0f}s）")
                    continue
                except Exception as e:
                    raise QqApiError(f"网关接收异常: {type(e).__name__}: {e}")
                if not raw:
                    raise QqApiError("网关连接被关闭（空帧）")
                last_rx = time.time()
                try:
                    payload = json.loads(raw)
                except Exception:
                    self._log(f"忽略非 JSON 帧: {str(raw)[:120]}")
                    continue
                if self._handle_payload(ws, payload) == "reconnect":
                    self._log("服务端要求重连，保留 session 走 Resume")
                    return
        finally:
            self._ws = None
            try:
                ws.close()
            except Exception:
                pass
            self.on_status(False, "网关连接已断开")

    def _safe_ack(self, d: dict) -> None:
        """网关线程里的按钮 ack（丢进独立线程，失败只记日志）。"""
        try:
            if self.on_interaction is not None:
                self.on_interaction(d or {})
        except Exception as e:
            self._log(f"按钮回调快速 ack 异常: {type(e).__name__}: {e}")

    @staticmethod
    def silent_too_long(now: float, last_rx: float, interval: float) -> bool:
        """网关静默判定：超过两个心跳周期没有任何入站帧，就当作连接已死。

        官方网关在 NAT/中间设备丢包时会留半开连接：TCP 没有 FIN/RST，
        `recv` 一直超时、心跳一直能发出去，`online` 永远为真 —— 表现为
        "面板在线、消息不来"。这个纯函数给单测用，不要塞进循环里算。
        """
        try:
            limit = max(10.0, float(interval) * 2)
        except (TypeError, ValueError):
            limit = 90.0
        return (float(now) - float(last_rx)) > limit

    def _send(self, ws, payload: dict) -> None:
        ws.send(json.dumps(payload, ensure_ascii=False))

    def _handle_payload(self, ws, payload: dict) -> str:
        op = int(payload.get("op") or 0)
        t = str(payload.get("t") or "")
        if op == 0:
            seq = payload.get("s")
            if isinstance(seq, int):
                self._last_seq = seq
            d = payload.get("d") or {}
            if t == "READY":
                self._session_id = str(d.get("session_id") or "")
                user = d.get("user") or {}
                self._bot_id = str(user.get("id") or "")
                self._bot_name = str(user.get("username") or "")
                self._log(f"已上线：{self._bot_name}（id={self._bot_id}, session={self._session_id[:8]}…）")
                self.on_status(True, "")
            elif t == "RESUMED":
                self._log("Resume 成功，事件补发中")
                self.on_status(True, "")
            elif t:
                if t == "INTERACTION_CREATE" and self.on_interaction is not None:
                    # 单独起线程 ack：既不吃 worker 的排队，也不让一次 HTTP 卡住收帧循环
                    threading.Thread(target=self._safe_ack, args=(d,),
                                     name="qq-ack", daemon=True).start()
                self.on_dispatch(t, d, str(payload.get("id") or ""))
            return "ok"
        if op == 1:
            # 服务端主动要心跳
            self._send(ws, {"op": 1, "d": self._last_seq})
            return "ok"
        if op == 7:
            return "reconnect"
        if op == 9:
            self._log("会话失效（op9），下次改走 Identify")
            self._session_id = ""
            self._last_seq = None
            return "reconnect"
        if op in (10, 11):
            return "ok"
        self._log(f"未处理的 op={op}: {str(payload)[:200]}")
        return "ok"


# ---------------------------------------------------------------------------
# 运行时：插件链 + 发送桥
# ---------------------------------------------------------------------------

class QQOfficialRuntime:
    def __init__(self, instance_dir: str):
        self.dir = os.path.abspath(instance_dir)
        self._cfg: dict = {}
        self.official: OfficialConfig = OfficialConfig()
        self.api: Optional[QQOpenApi] = None
        self.book = ReplyBook()
        self.shim: Optional[OneBotShim] = None
        self.gateway: Optional[QQGatewayClient] = None
        self.plugins: list = []
        self.plugin_names: dict = {}
        self.plugin_modules: dict = {}
        self._queue: "queue.Queue[tuple]" = queue.Queue(maxsize=500)
        self._worker: Optional[threading.Thread] = None
        self._stop = threading.Event()
        self._online = False
        self._last_error = ""
        self._last_event_at = 0.0
        self._seen: dict[str, float] = {}
        self._started_at = time.time()
        self._control: Optional[ControlServer] = None
        # 见到过的群（group_openid → {name,last_seen}），供面板调试发送选目标
        self._known_groups: dict[str, dict] = {}
        self._groups_written_at = 0.0
        self.bindings = BindingStore(os.path.join(self.dir, "data", "qq_bindings.json"))
        self._remind_at: dict[tuple, float] = {}
        # 进站消息缓存：msg_idx / message_id → OneBot 形状的 get_msg data（引用消息取正文/原图）
        self._msg_cache: dict[str, dict] = {}
        # 群号自动绑定（2026-11-24）：用同机 NapCat 机器人当"眼睛"，见 platforms/autobind.py
        self._autobind = None
        # 发言人自动识别（openid → QQ号）的节流：{(group_openid, user_openid): ts}
        self._user_ident_at: dict[tuple, float] = {}
        # 按钮回调 ack 去重（{interaction_id: ts}，只留最近 500 条）：
        # 网关线程与事件 worker 两个入口都会尝试 ack，官方每个 id 只接受一次。
        self._acked: dict[str, float] = {}
        self._ack_lock = threading.Lock()
        # 主动消息权限（与「获取全部群消息」是两个独立权限）
        self._active_denied: set[str] = set()
        self._bind_codes: dict[tuple, tuple] = {}
        self._bind_remind_mid: dict[tuple, tuple] = {}
        self._active_allow = None
        # P2：主程序接管插件链后可设置外部处理器；None = 本 runtime 自己处理（现状）
        self.on_event: Optional[Callable[[dict], None]] = None
        # P2 双接入：仅做 openid↔QQ 本地内容配对（不进插件链），由 DualHost 装。
        self.identity_observer: Optional[Callable[[dict], object]] = None
        # P1：本地消息库（None = 不镜像；见 core/store.py）
        self.store = None
        # P2/P3：双接入组装器会把这两个开关关掉（插件链/发送出口都由主程序接管）
        self.load_plugins = True
        self.install_global = True

    # ---- 配置 ----
    def load_config(self) -> dict:
        try:
            with open(os.path.join(self.dir, "config.json"), encoding="utf-8") as f:
                self._cfg = json.load(f) or {}
        except Exception as e:
            _log(f"读取 config.json 失败: {e}")
            self._cfg = {}
        self.official = OfficialConfig.from_dict(self._cfg)
        return self._cfg

    def _write_status(self) -> None:
        data = {
            "platform": "qq_official",
            "online": bool(self._online),
            "bot_name": (self.shim.bot_name if self.shim else "") or self._cfg.get("BOT_NAME", ""),
            "bot_id": (self.shim.bot_id if self.shim else ""),
            "app_id": self.official.app_id,
            "session": bool(self.gateway and self.gateway._session_id),
            "started_at": int(self._started_at),
            "last_event_at": int(self._last_event_at),
            "error": self._last_error,
            "updated_at": int(time.time()),
        }
        path = os.path.join(self.dir, "data", "qqbot_status.json")
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            tmp = path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=1)
            os.replace(tmp, path)
        except Exception as e:
            _log(f"写状态文件失败: {e}")

    def _status_loop(self) -> None:
        while not self._stop.wait(15):
            self._write_status()
            self._persist_reply_seq()      # 被动回复的 msg_seq 兜底落盘（见 _persist_reply_seq）

    # ---- 启动 ----
    def start(self) -> None:
        # 单进程多账号：不能把整个进程的 cwd 永久切到某个实例目录（会影响其它账号/相对路径）
        _prev_cwd = os.getcwd()
        try:
            os.chdir(self.dir)
            self._start_impl()
        finally:
            try:
                os.chdir(_prev_cwd)
            except Exception:
                pass

    def _start_impl(self) -> None:
        self.load_config()
        missing = self.official.missing()
        if missing:
            raise MissingCredentials(
                "实例 config.json 缺少 QQ 官方机器人凭据：" + ", ".join(missing) +
                "\n请在 QQ 开放平台（q.qq.com）「开发设置」里复制 AppID / AppSecret，"
                "填进 " + os.path.join(self.dir, "config.json"))

        if getattr(self, "load_plugins", True):
            self._load_plugins()
        else:
            self.plugins, self.plugin_names, self.plugin_modules = [], {}, {}
        self._load_known_groups()
        token = TokenProvider(self.official)
        self.api = QQOpenApi(self.official, token)
        self.shim = OneBotWsShim(self.api, self.book,
                                 group_aliases=self.official.group_aliases,
                                 bindings=self.bindings,
                                 msg_cache=self._msg_cache)
        self.shim.on_error = self._on_send_error
        self.shim.on_ok = self._on_send_ok
        self.shim.active_ok = self._active_ok_target
        self._load_active_denied()
        self.shim.passive_reply = self.official.passive_reply
        self.shim.text_limit = self.official.text_limit
        self.book._max_seq = self.official.reply_max
        self._setup_autobind()

        # 老插件发消息走 utils.api.ws_send → 我们这里；http_get 也接过来。
        # 双接入时主程序装了 delivery router，会按 transport 直发，不需要占全局 ws。
        import utils.ws
        if getattr(self, "install_global", True):
            utils.ws.set_ws(self.store.wrap_ws(self.shim, "official")
                            if getattr(self, "store", None) is not None else self.shim)
            # 2026-12-04：set_http_backend 原来漏在这个开关外面 —— dual 实例
            # （install_global=False）也会被装上官方后端，于是 NapCat 侧的
            # send_like / get_group_member_list / get_group_info 全被官方语义接管：
            # 点赞恒失败、排行昵称丢失、日志群名退化成群号。
            # 现在只有"官方独占进程"才装；dual 的 http_get 由 DualHost 装分流后端。
            try:
                import utils.api as _api
                _api.set_http_backend(self.shim.http_api)
            except Exception as e:
                _log(f"安装 http_get 后端失败（部分查询会退回 NapCat 地址）: {e}")

        self.gateway = QQGatewayClient(
            self.api, self.official,
            on_dispatch=self._enqueue,
            on_status=self._on_status,
            on_interaction=self._ack_interaction_fast,
        )
        ctrl_path = str(self._cfg.get("QQ_CONTROL_SOCKET") or
                        os.path.join(self.dir, "data", "control.sock"))
        self._control = ControlServer(ctrl_path, self.shim, status=self._control_status)
        self._control.start()

        self._worker = threading.Thread(target=self._worker_loop, name="qq-events", daemon=True)
        self._worker.start()
        threading.Thread(target=self._status_loop, name="qq-status", daemon=True).start()
        self.gateway.start()
        self._write_status()

    def stop(self) -> None:
        self._stop.set()
        if self._control:
            self._control.stop()
        if self.gateway:
            self.gateway.stop()
        self._online = False
        self._last_error = "已停止"
        self._write_status()
        try:
            self._queue.put_nowait(("__stop__", {}, ""))
        except Exception:
            pass

    # ---- 插件 ----
    def _load_plugins(self) -> None:
        import importlib
        import pkgutil
        import plugins as plugin_pkg

        self.plugins = []
        self.plugin_names = {}
        for _finder, name, _ispkg in pkgutil.iter_modules(plugin_pkg.__path__):
            try:
                module = importlib.import_module(f"plugins.{name}")
            except Exception as e:
                _log(f"插件 {name} 导入失败: {type(e).__name__}: {e}")
                continue
            if hasattr(module, "handle"):
                self.plugins.append(module.handle)
                cn = getattr(module, "__plugin_name_cn__", None) or name
                self.plugin_names[module.handle] = cn
                self.plugin_modules[module.handle] = name
                _log(f"载入插件：{cn} v{getattr(module, '__plugin_version__', '?')}")

        # 官方平台只有 @ 消息进来，pseudo_persona 在 normal 模式下会接管每一条；
        # 默认字母序 p 在 w 前 → 词库/签到永远轮不到。允许实例用 PLUGIN_ORDER 指定优先级，
        # 命令类插件先跑（返回 False 的消息再交给 AI）。
        order = self._cfg.get("PLUGIN_ORDER") or []
        if isinstance(order, list) and order:
            rank = {str(n): i for i, n in enumerate(order)}
            self.plugins.sort(key=lambda h: rank.get(self.plugin_modules.get(h, ""), len(rank)))
            _log("插件顺序（PLUGIN_ORDER）：" +
                 " → ".join(self.plugin_modules.get(h, "?") for h in self.plugins))

    # ---- 事件队列 ----
    def _on_status(self, online: bool, error: str) -> None:
        self._online = online
        self._last_error = error if not online else ""
        if self.shim and self.gateway:
            self.shim.online = online
            self.shim.bot_id = self.gateway.bot_id or self.shim.bot_id
            self.shim.bot_name = self.gateway.bot_name or self.shim.bot_name
        self._write_status()

    def _groups_file(self) -> str:
        return os.path.join(self.dir, "data", "qqbot_groups.json")

    def _load_known_groups(self) -> None:
        try:
            with open(self._groups_file(), encoding="utf-8") as f:
                data = json.load(f) or {}
            if isinstance(data, dict):
                self._known_groups = {str(k): dict(v or {}) for k, v in data.items()
                                      if isinstance(v, dict)}
        except Exception:
            self._known_groups = {}
        # 重启不丢被动回复：最近 55 分钟内收到的群消息仍可当 msg_id 用（官方窗口 60 分钟）
        now = time.time()
        for gid, info in self._known_groups.items():
            ts = int(info.get("last_seen") or 0)
            mid = str(info.get("msg_id") or "")
            if mid and now - ts < 3300:
                seq = info.get("seq")
                if seq is None:
                    # 老文件没有 seq 字段：宁可这条改走主动消息，也不要把用过的
                    # msg_seq 再发一遍（官方按 (msg_id, msg_seq) 去重，会静默丢弃）
                    seq = self.book.max_seq
                self.book.begin(("group", gid), msg_id=mid,
                                event_id=str(info.get("event_id") or ""),
                                seq=int(seq or 0))

    def _remember_group(self, gid: str, msg_id: str = "", event_id: str = "") -> None:
        """记录最近见过的群（官方平台没有群列表接口，这是唯一的群来源）。

        同群 30 秒内只更新内存，避免每条消息都写盘；换群或超过 30 秒才落盘。
        """
        if not gid:
            return
        now = time.time()
        bg = self.bindings.get_group(gid) if getattr(self, "bindings", None) else None
        alias = str((bg or {}).get("name") or self.official.group_aliases.get(gid) or "")
        cur = self._known_groups.get(gid) or {}
        cur["last_seen"] = int(now)
        if alias:
            cur["name"] = alias
        if msg_id:
            cur["msg_id"] = msg_id
            cur["event_id"] = event_id
        self._known_groups[gid] = cur
        if now - self._groups_written_at < 30:
            return
        self._groups_written_at = now
        self._persist_reply_seq()
        self._write_known_groups()

    def _write_known_groups(self) -> None:
        """原子写 qqbot_groups.json（群记录 + msg_seq）。"""
        try:
            os.makedirs(os.path.join(self.dir, "data"), exist_ok=True)
            tmp = self._groups_file() + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(self._known_groups, f, ensure_ascii=False, indent=1)
            os.replace(tmp, self._groups_file())
        except Exception as e:
            _log(f"写群记录失败: {e}")

    def _persist_reply_seq(self) -> None:
        """把被动回复已用到的 msg_seq 写回群记录（官方按 (msg_id,msg_seq) 去重）。

        2026-12-04：重启后 `book.begin` 把 seq 重置为 0，`next()` 又从 1 开始，
        于是 60 分钟窗口内重启会**复用已经发过的 seq**，官方判重复后静默丢弃整条回复。
        现在每次分配 seq 都置 dirty，由 `_status_loop`（15 秒）和群记录写盘时带出去。
        """
        try:
            if not self.book.take_dirty():
                return
            changed = False
            for key, seq in self.book.snapshot().items():
                if not key or key[0] != "group":
                    continue
                rec = self._known_groups.get(str(key[1]))
                if rec is None:
                    continue
                if int(rec.get("seq") or 0) != int(seq or 0):
                    rec["seq"] = int(seq or 0)
                    changed = True
            if changed:
                self._write_known_groups()
        except Exception as e:
            _log(f"写回 msg_seq 失败（不影响发送）：{e}")

    def _control_status(self) -> dict:
        groups = set(self.official.group_aliases) | set(self._known_groups)
        try:
            import utils.plugin_toggle as _pt
            tg = _pt.get_toggles_matrix(os.path.join(self.dir, "data"), [])
            groups.update(str(g) for g in (tg.get("groups") or []))
        except Exception:
            pass
        return {
            "online": bool(self._online),
            "bot_name": (self.shim.bot_name if self.shim else "") or self._cfg.get("BOT_NAME", ""),
            "app_id": self.official.app_id,
            "groups": sorted(groups),
        }

    def _cache_message(self, event: dict) -> None:
        meta = event.get("_qq_official") or {}
        mid = str(event.get("message_id") or "")
        data = {
            "message_id": mid,
            "message": list(event.get("message") or []),
            "raw_message": str(event.get("raw_message") or ""),
            "sender": dict(event.get("sender") or {}),
            "user_id": event.get("user_id") or "",
            "group_id": event.get("group_id") or "",
            "time": event.get("time") or 0,
        }
        for key in (str(meta.get("msg_idx") or ""), mid):
            if key:
                self._msg_cache[key] = data
        # 只留最近约 300 条消息（每个消息两个键）
        while len(self._msg_cache) > 600:
            self._msg_cache.pop(next(iter(self._msg_cache)))

    def _enqueue(self, t: str, d: dict, payload_id: str) -> None:
        try:
            self._queue.put_nowait((t, d, payload_id))
        except queue.Full:
            _log(f"事件队列已满，丢弃事件 {t}（msg_id={d.get('id')}）")

    def _worker_loop(self) -> None:
        while not self._stop.is_set():
            item = self._queue.get()
            if item[0] == "__stop__":
                break
            t, d, payload_id = item
            try:
                self._dispatch(t, d, payload_id)
            except Exception as e:
                _log(f"处理事件 {t} 异常: {type(e).__name__}: {e}")
                traceback.print_exc()

    # ---- 分发 ----
    def _mark_official_group(self, group_openid: str, in_group: bool) -> None:
        """官方机器人在群状态：用 events 更新（不每次去问平台，平台也没有群列表接口）。"""
        gid = str(group_openid or "")
        if not gid:
            return
        gnum = ""
        try:
            g = self.bindings.get_group(gid)
            gnum = str((g or {}).get("group_id") or "")
        except Exception:
            gnum = ""
        try:
            from utils.group_state import set_official
            set_official(gnum or gid, in_group)
        except Exception:
            pass
        _log(f"官方机器人在群状态：{gnum or gid} → {'在群' if in_group else '退群'}")

    def _ack_once(self, iid: str) -> bool:
        """`interaction_id` 只 ack 一次（官方每个 id 只接受一次确认）。

        去重表只留最近 500 条，避免长跑膨胀；ack 失败会把它从表里删掉，
        让另一个入口（worker）还有一次重试机会。
        """
        iid = str(iid or "")
        if not iid:
            return False
        with self._ack_lock:
            if iid in self._acked:
                return False
            self._acked[iid] = time.time()
            while len(self._acked) > 500:
                self._acked.pop(next(iter(self._acked)))
        shim = getattr(self, "shim", None)
        if shim is None:
            return False
        try:
            shim.reply_interaction(iid, 0)
            return True
        except Exception as e:
            _log(f"按钮回调 ack 失败: {type(e).__name__}: {e}")
            with self._ack_lock:
                self._acked.pop(iid, None)
            return False

    def _ack_interaction_fast(self, d: dict) -> None:
        """网关线程收到 INTERACTION_CREATE 时立刻 ack（官方要求 5 秒内）。"""
        self._ack_once(str((d or {}).get("id") or ""))

    def _handle_interaction(self, d: dict) -> None:
        """按钮回调（INTERACTION_CREATE）：先 ack，再把 button_data 交给注册的处理器。

        视频「在线观看」按钮走的就是这条路：点按钮不再往群里发「看视频 xxx」指令，
        平台把 button_data 推给我们，我们 ack 之后照旧用 NapCat 发视频。

        2026-12-04：ack 已经提前到网关线程（`_ack_interaction_fast`）——原来排在这个
        worker 后面，worker 正忙着回 AI 消息时必然超过官方 5 秒窗口，按钮时好时坏。
        `_ack_once` 负责去重，两个入口谁先到谁发，后到的直接跳过。
        """
        iid = str(d.get("id") or "")
        resolved = ((d.get("data") or {}).get("resolved") or {})
        button_data = str(resolved.get("button_data") or "")
        group_openid = str(d.get("group_openid") or "")
        user_openid = str(d.get("group_member_openid") or d.get("user_openid") or "")
        gid = ""
        try:
            g = self.bindings.get_group(group_openid) if group_openid else None
            gid = str((g or {}).get("group_id") or "")
        except Exception:
            gid = ""
        _log(f"按钮回调：data={button_data!r} group={gid or group_openid} user={user_openid}")
        # 先回应，避免用户端一直转圈；回应失败不影响后续发送
        self._ack_once(iid)
        try:
            from utils.api import dispatch_interaction
            dispatch_interaction({"data": button_data, "interaction_id": iid,
                                  "group_id": gid, "group_openid": group_openid,
                                  "user_openid": user_openid, "raw": d})
        except Exception as e:
            _log(f"按钮回调处理异常: {type(e).__name__}: {e}")

    def _dispatch(self, t: str, d: dict, payload_id: str) -> None:
        if t == "INTERACTION_CREATE":
            self._handle_interaction(d or {})
            return
        if t == "GROUP_ADD_ROBOT":
            gid = str(d.get("group_openid") or "")
            op = str(d.get("op_member_openid") or "")
            if gid and op:
                self.bindings.set_owner(gid, op)
            if gid:
                self._remember_group(gid)
            self._mark_official_group(gid, True)
            _log(f"平台事件 {t}: 群 {gid}，操作人 openid {op}")
            return
        if t == "GROUP_DEL_ROBOT":
            self._mark_official_group(str(d.get("group_openid") or ""), False)
            _log(f"平台事件 {t}: {json.dumps(d, ensure_ascii=False)[:300]}")
            return
        if t in ("FRIEND_ADD", "FRIEND_DEL"):
            _log(f"平台事件 {t}: {json.dumps(d, ensure_ascii=False)[:300]}")
            return
        event = event_to_onebot(
            t, d, payload_id,
            self_id=(self.shim.bot_id if self.shim else ""),
            bot_name=(self.shim.bot_name if self.shim else ""),
        )
        if event is None:
            return
        self._cache_message(event)
        meta = event.get("_qq_official") or {}
        if meta.get("ref_msg_idx") and str(meta["ref_msg_idx"]) not in self._msg_cache:
            _log(f"引用消息未命中缓存: ref={meta['ref_msg_idx']}（可能是启动前/未开全量时的消息）")
        mid = str(event.get("message_id") or "")
        now = time.time()
        # 同一 msg_id 可能重复推送（官方明确要求按 msg_seq 去重）
        if mid and mid in self._seen and now - self._seen[mid] < DEDUP_TTL:
            _log(f"跳过重复推送 msg_id={mid}")
            return
        if mid:
            self._seen[mid] = now
            if len(self._seen) > 1000:
                cut = now - DEDUP_TTL
                self._seen = {k: v for k, v in self._seen.items() if v >= cut}

        self._last_event_at = now
        if event.get("message_type") == "group":
            self._remember_group(str(event.get("group_id") or ""),
                                 msg_id=mid,
                                 event_id=str(event.get("_qq_official", {}).get("event_id") or ""))
        key = self.book.key_for(event["message_type"],
                                group_id=event.get("group_id", ""),
                                user_id=event.get("user_id", ""))
        self.book.begin(key, msg_id=mid, event_id=str(event.get("_qq_official", {}).get("event_id") or ""))

        try:
            from utils.log import log_msg_event
            log_msg_event(event, "接收")
        except Exception:
            pass
        # P1：镜像入库（只写不读；异常不外抛）
        if getattr(self, "store", None) is not None:
            try:
                self.store.record_inbound("official", event)
            except Exception:
                pass
        if self.on_event is not None:
            # P2：事件交给主程序统一分发（本 runtime 不再自己跑插件链）。
            # 但官方特有的绑定流程（openid↔QQ/群号、未绑定提醒）要先走，
            # 否则合并到 NapCat 实例后这些用户会突然"没人认识"。
            raw = str(event.get("raw_message") or "").strip()
            # NapCat 的 raw_message 可能以 [CQ:at,qq=...] 开头（按钮/被动回复常见）
            raw = re.sub(r"^(?:\[CQ:at,[^\]]+\]\s*)+", "", raw).strip()
            raw = re.sub(r"^@\S+\s*", "", raw).strip()
            if raw.startswith("／"):
                raw = "/" + raw[1:]
            try:
                self._apply_binding(event)
            except Exception as e:
                _log(f"应用绑定失败: {type(e).__name__}: {e}")
            try:
                if self._handle_binding_command(event, raw):
                    return
                if raw in ("/我的ID", "/我的id", "/我的Id", "/whoami", "/Whoami"):
                    uoid, _goid = self._event_ids(event)
                    sender = event.get("sender") or {}
                    nick = str(sender.get("card") or sender.get("nickname") or "")
                    bound = (self.bindings.get_user(uoid) or {}).get("qq") or "（未绑定）"
                    text = f"昵称：{nick or '未知'}\nQQ号：{bound}\nID：{uoid}"
                    self._reply_text_recall(event, text, delay=15)
                    return
                # 双源本地配对：未绑定用户的事件过不了下面的绑定门，以前因此从未
                # 进过 Dispatcher 的内容配对（日志里「发言人改由本地双源消息配对」
                # 实际不生效）。在 gate 之前只喂身份观察，不进插件；配对成功就
                # 重新 _apply_binding 把这条事件换成 QQ 身份，gate 重查后放行原消息。
                try:
                    _uoid, _ = self._event_ids(event)
                    if (not (self.bindings.get_user(_uoid) or {}).get("qq")
                            and not self.bindings.auto_bind_disabled(_uoid)):
                        _eye = getattr(self, "identity_observer", None)
                        if _eye is not None and bool(_eye(event)):
                            self._apply_binding(event)
                except Exception as e:
                    _log(f"双源本地配对失败（继续走绑定提醒）: {type(e).__name__}: {e}")
                if self._binding_gate(event):
                    return
            except Exception as e:
                _log(f"绑定流程异常（继续分发）: {type(e).__name__}: {e}")
            self.on_event(event)
            return
        self._handle_event(event)

    # ---------------- 绑定 ----------------
    def _event_ids(self, event: dict) -> tuple[str, str]:
        meta = event.get("_qq_official") or {}
        uoid = str(meta.get("user_openid") or event.get("user_id") or "")
        goid = str(meta.get("group_openid") or "")
        return uoid, goid

    def _is_privileged(self, event: dict) -> bool:
        """主人/管理员：config 里写 openid 或绑定后的 QQ 号都认。"""
        uoid, _ = self._event_ids(event)
        ids = set()
        for key in ("MASTER_QQ", "ADMIN_QQ"):
            raw = self._cfg.get(key) or []
            if not isinstance(raw, (list, tuple, set)):
                raw = [raw]
            ids.update(str(x).strip() for x in raw if str(x).strip())
        if uoid in ids or str(event.get("user_id")) in ids:
            return True
        b = self.bindings.get_user(uoid)
        return bool(b and str(b.get("qq")) in ids)

    @staticmethod
    def _recall_on_ok(delay: int = 15):
        """返回一个 on_ok 回调：拿到 message_id 后 delay 秒撤回。"""
        def _on_ok(data):
            try:
                mid = (data or {}).get("message_id") or (data or {}).get("data", {}).get("message_id")
                if not mid:
                    return
                QQOfficialRuntime._schedule_recall(delay, mid)
            except Exception as e:
                _log(f"提醒自动撤回安排失败: {e}")
        return _on_ok

    @staticmethod
    def _schedule_recall(delay: int, mid) -> None:
        """延迟撤回；定时线程必须带创建时的账号上下文。

        ``threading.Timer`` 覆写了 ``run``，不会走 ``install_thread_context`` 对
        ``Thread.run`` 的包装；裸 Timer 线程会掉到 __default__ 的 api state，
        找不到 sent_routes → 日志只看到「WebSocket 未连接，无法撤回」。
        """
        ctx = contextvars.copy_context()
        timer = threading.Timer(max(1, int(delay)),
                                lambda: ctx.run(QQOfficialRuntime._safe_recall, mid))
        timer.daemon = True
        timer.start()

    def _reply_text_recall(self, event: dict, text: str, delay: int = 15) -> None:
        """发一条文本，并在 delay 秒后自动撤回（拿不到 message_id 就不撤回）。"""
        try:
            from utils.api import ws_send
            ws_send(event, text, on_ok=self._recall_on_ok(delay))
        except Exception as e:
            _log(f"我的ID 发送失败，回退普通文本: {e}")
            self._reply_text(event, text)

    @staticmethod
    def _safe_recall(mid) -> None:
        try:
            from utils.api import ws_delete_msg
            ws_delete_msg(mid)
        except Exception as e:
            _log(f"我的ID 自动撤回失败: {e}")

    def _reply_text(self, event: dict, text: str) -> None:
        from utils.api import send_message
        send_message(event, text)

    def _cmd_bind_chat(self, event: dict) -> bool:
        """在当前群发「/绑定群聊」：用普通机器人的同一条消息反查 QQ 群号并绑定。"""
        uoid, goid = self._event_ids(event)
        mt = event.get("message_type")
        if mt != "group" or not goid:
            self._reply_text(event, "请在要绑定的群里发送「/绑定群聊」。")
            return True
        cur = self.bindings.get_group(goid) or {}
        if cur.get("group_id"):
            self._reply_text(event, f"本群已绑定群号 {cur['group_id']}。")
            return True
        group_id = ""
        try:
            if getattr(self, "store", None) is not None:
                peer = self.store.find_event_by_text(
                    "napcat", "/绑定群聊", int(time.time()), window=15) or {}
                sid = str(peer.get("sid") or "")
                if sid.startswith("qq:"):
                    group_id = sid.split(":", 1)[-1]
                if not group_id:
                    ev = peer.get("payload") or {}
                    group_id = str(ev.get("group_id") or "")
        except Exception as e:
            _log(f"[绑定群聊] 反查群号失败: {type(e).__name__}: {e}")
        if not group_id or not group_id.isdigit():
            self._reply_text(event, "没找到当前群对应的 QQ 群号，请稍后再试或使用 /绑定群号。")
            return True
        # 权限：主人/管理员，或本群群主/管理员
        allowed = self._is_privileged(event)
        if not allowed:
            try:
                base = str(self._cfg.get("NAPCAT_HTTP") or "").rstrip("/")
                token = str(self._cfg.get("ACCESS_TOKEN") or "")
                if base:
                    params = {"group_id": group_id}
                    if token:
                        params["access_token"] = token
                    r = requests.get(base + "/get_group_member_list", params=params, timeout=6)
                    data = r.json() if r.text else {}
                    qq = str(event.get("user_id") or "")
                    for m in (data.get("data") or []):
                        if str(m.get("user_id") or "") == qq and \
                                str(m.get("role") or "") in ("owner", "admin"):
                            allowed = True
                            break
            except Exception as e:
                _log(f"[绑定群聊] 权限校验失败: {type(e).__name__}: {e}")
        if not allowed:
            self._reply_text(event, "只有主人、管理员或本群群主/管理员可以绑定本群。")
            return True
        ok, msg = self.bindings.bind_group(goid, group_id)
        if not ok:
            self._reply_text(event, f"绑定失败：{msg}")
            return True
        try:
            self._migrate_group_toggles(goid, group_id)
        except Exception:
            pass
        _log(f"[绑定群聊] {goid} → 群 {group_id}")
        self._reply_text(event, f"✅ 本群已绑定群号 {group_id}。")
        return True

    def _cmd_bind_verify(self, event: dict, code: str) -> bool:
        """按钮「绑定验证」：用验证码让普通机器人从群消息里认出 QQ 号并直接绑定。"""
        uoid, goid = self._event_ids(event)
        key = (goid, uoid)
        saved = self._bind_codes.get(key) or ("", 0)
        if not saved[0] or saved[0] != str(code) or saved[1] < time.time():
            self._reply_binding(
                event,
                "验证码无效或已过期，请重新发送消息获取新的绑定码。",
                need_user=True,
                message_text="验证码无效或已过期，请重新发送消息获取新的绑定码。")
            return True
        group_id = str(event.get("group_id") or "")
        text = f"绑定验证 {code}"
        qq = ""
        # 先在本地消息库按「发送时间 + 内容」找普通机器人收到的同一条消息
        try:
            if getattr(self, "store", None) is not None:
                for _ in range(6):
                    self.store.flush(timeout=0.2)
                    peer = self.store.find_peer_event(
                        "official", f"qq:{group_id}", text,
                        int(time.time()), window=20) or {}
                    uid = str(peer.get("uid") or "")
                    if uid.startswith("qq:"):
                        qq = uid.split(":", 1)[-1]
                        break
                    time.sleep(0.3)
        except Exception as e:
            _log(f"[绑定验证] 消息库查找失败: {type(e).__name__}: {e}")
        # 兜底：直接查普通机器人的群消息历史
        if not qq and group_id:
            try:
                base = str(self._cfg.get("NAPCAT_HTTP") or "").rstrip("/")
                token = str(self._cfg.get("ACCESS_TOKEN") or "")
                if base:
                    params = {"group_id": group_id, "count": 30}
                    if token:
                        params["access_token"] = token
                    r = requests.get(base + "/get_group_msg_history", params=params, timeout=8)
                    data = r.json() if r.text else {}
                    for m in (data.get("data") or {}).get("messages") or []:
                        body = str(m.get("raw_message") or "")
                        if code in body:
                            sid = str((m.get("sender") or {}).get("user_id") or "")
                            if sid.isdigit():
                                qq = sid
                                break
            except Exception as e:
                _log(f"[绑定验证] 查普通机器人历史失败: {type(e).__name__}: {e}")
        if not qq:
            self._reply_binding(
                event,
                "没找到验证码对应的 QQ 消息，请重新发送消息重试。",
                need_user=True,
                message_text="没找到验证码对应的 QQ 消息，请重新发送消息重试。")
            return True
        ok, msg = self.bindings.bind_user(uoid, qq, replace=True)   # 验证码证明身份
        if not ok:
            self._reply_text(event, f"绑定失败：{msg}")
            return True
        self.bindings.clear_auto_bind_off(uoid)
        try:
            self._migrate_user_data(uoid, qq)
        except Exception:
            pass
        self._bind_codes.pop(key, None)
        remand = self._bind_remind_mid.pop(key, ("", 0))
        until = float(remand[1] or 0)
        if remand[0]:
            try:
                self._safe_recall(remand[0])
            except Exception as e:
                _log(f"[绑定验证] 撤回提醒失败: {e}")
        delay = max(5, int(until - time.time())) if until else 60
        _log(f"[绑定验证] {uoid} → QQ {qq} 已直接绑定")
        self._reply_text_recall(event, "绑定成功", delay=delay)
        return True

    def _handle_binding_command(self, event: dict, raw: str) -> bool:
        m_verify = re.match(r"^/?绑定验证\s+([A-Za-z0-9]{4,10})$", str(raw or "").strip())
        if m_verify:
            return self._cmd_bind_verify(event, m_verify.group(1))
        if not raw.startswith("/"):
            return False
        text = raw[1:].strip()
        uoid, goid = self._event_ids(event)
        mt = event.get("message_type")

        if re.match(r"^绑定\s*群\s*聊$", text, re.I):
            return self._cmd_bind_chat(event)
        m = re.match(r"^绑定\s*群\s*号?\s*[:：]?\s*(\d{5,12})$", text, re.I)
        if m:
            if mt != "group" or not goid:
                self._reply_text(event, "请在要绑定的群里发送「/绑定群号 <QQ群号>」。")
                return True
            g = self.bindings.get_group(goid) or {}
            allowed = self._is_privileged(event) or (
                g.get("owner_openid") and str(g["owner_openid"]) == uoid)
            if not allowed:
                self._reply_text(event, "只有主人/管理员，或把机器人拉进群的人可以绑定本群群号。")
                return True
            ok, msg = self.bindings.bind_group(goid, m.group(1),
                                               name=str(self.official.group_aliases.get(goid) or ""))
            if ok:
                self._migrate_group_toggles(goid, m.group(1))
                self._remember_group(goid)
                self._reply_text(event, f"✅ {msg}。之后本群按 QQ 群号识别，可以正常使用了。")
            else:
                self._reply_text(event, "❌ " + msg)
            return True

        m = re.match(r"^绑定\s*qq\s*号?\s*[:：]?\s*(\d{5,12})$", text, re.I)
        if m:
            privileged_ids = set()
            for key in ("MASTER_QQ", "ADMIN_QQ"):
                raw_ids = self._cfg.get(key) or []
                if not isinstance(raw_ids, (list, tuple, set)):
                    raw_ids = [raw_ids]
                privileged_ids.update(str(x).strip() for x in raw_ids if str(x).strip())
            if m.group(1) in privileged_ids and not self._is_privileged(event):
                self._reply_text(event, "❌ 这个 QQ 号是主人/管理员，不能由其他人自行绑定。")
                return True
            ok, msg = self.bindings.bind_user(
                uoid, m.group(1),
                nickname=str((event.get("sender") or {}).get("card") or
                             (event.get("sender") or {}).get("nickname") or ""))
            if ok:
                self.bindings.clear_auto_bind_off(uoid)
                self._migrate_user_data(uoid, m.group(1))
                self._grant_privileged_qq(uoid, m.group(1))
                self._reply_text(event, f"✅ {msg}。之后会按这个 QQ 号识别你，可以正常使用了。")
            else:
                self._reply_text(event, "❌ " + msg)
            return True

        if re.match(r"^绑定\s*群\s*号?$", text, re.I):
            self._reply_text(event, "用法：/绑定群号 <QQ群号>（5~12 位数字，在群里发）")
            return True
        if re.match(r"^绑定\s*qq\s*号?$", text, re.I):
            self._reply_text(event, "用法：/绑定QQ <你的QQ号>（5~12 位数字）\n"
                                     "绑定后机器人按 QQ 号识别你（签到/结婚/头像等才正常）。")
            return True
        if text == "绑定":
            self._reply_text(event, "绑定命令：\n"
                                     "· /绑定QQ <你的QQ号>（私聊/群聊都行）\n"
                                     "· /绑定群号 <QQ群号>（在群里发，需主人/管理员或拉机器人进群的人）\n"
                                     "· /我的绑定（查看当前绑定）\n"
                                     "· /解绑QQ / /解绑群号（需要时）")
            return True

        if re.match(r"^解绑\s*qq\s*号?$", text, re.I):
            if self.bindings.unbind_user(uoid):
                self._reply_text(event, "✅ 已解绑你的 QQ 号，同时暂停自动绑定。"
                                         "要重新使用请发送「/绑定QQ <你的QQ号>」。")
            else:
                self._reply_text(event, "你还没有绑定 QQ 号。")
            return True
        if re.match(r"^解绑\s*群\s*号?$", text, re.I):
            if mt != "group" or not goid:
                self._reply_text(event, "请在群里发送「/解绑群号」。")
                return True
            g = self.bindings.get_group(goid) or {}
            allowed = self._is_privileged(event) or (
                g.get("owner_openid") and str(g["owner_openid"]) == uoid)
            if not allowed:
                self._reply_text(event, "只有主人/管理员，或把机器人拉进群的人可以解绑本群群号。")
            elif self.bindings.unbind_group(goid):
                self._reply_text(event, "✅ 已解绑本群群号；重新使用前需要再次发送「/绑定群号 <QQ群号>」。")
            else:
                self._reply_text(event, "本群还没有绑定群号。")
            return True

        if text in ("我的绑定", "查看绑定", "绑定信息"):
            b = self.bindings.get_user(uoid) or {}
            g = self.bindings.get_group(goid) if goid else {}
            lines = [f"你的 openid：{uoid}",
                     f"已绑定 QQ：{b.get('qq') or '（未绑定）'}"]
            if mt == "group":
                lines += [f"本群 openid：{goid}",
                          f"本群群号：{(g or {}).get('group_id') or '（未绑定）'}"]
            self._reply_text(event, "\n".join(lines))
            return True
        return False

    def _reply_binding(self, event: dict, text: str, *,
                       need_group: bool = False, need_user: bool = False,
                       message_text: str = "") -> None:
        """绑定提醒。

        need_user：官方 markdown 用 text-chain 语法 <qqbot-at-user id="openid" /> 发**真 @**
        （2026-12-23 实测：QQ 群里是真实 @；普通 bot 侧同一条消息的 at 段 = 真实 QQ 号）
        + 绑定码 → 普通 bot 收到后自动绑定 openid ↔ QQ（observe_napcat_event）。
        need_group：普通文本提醒（群号绑定不提供按钮）。
        """
        sender = event.get("sender") or {}
        nick = str(sender.get("card") or sender.get("nickname") or "").strip()
        if not need_user:
            prefix = f"@{nick}\n" if nick else ""
            self._reply_text(event, prefix + text)
            return
        text = message_text or "⚠️ 你还没有绑定 QQ 号。请发送「/绑定QQ <你的QQ号>」。"
        uoid, goid = self._event_ids(event)
        code = "".join(secrets.choice("ABCDEFGHJKLMNPQRSTUVWXYZ23456789")
                       for _ in range(6))
        key = (goid, uoid)
        self._bind_codes[key] = (code, time.time() + 300)
        if len(self._bind_codes) > 1000:
            now = time.time()
            self._bind_codes = {k: v for k, v in self._bind_codes.items()
                                if v[1] > now}
        # 真 @ + 绑定码：NapCat 看到这条消息的 at 段（真实 QQ 号）→ 按码对上 openid → 自动绑。
        content = f'<qqbot-at-user id="{uoid}" />\n{text}\n绑定码：{code}'
        try:
            from utils.api import ws_send

            def _on_ok(data):
                try:
                    mid = ((data or {}).get("message_id")
                           or (data or {}).get("data", {}).get("message_id"))
                    if not mid:
                        return
                    self._bind_remind_mid[key] = (str(mid), time.time() + 60)
                    self._schedule_recall(60, mid)
                except Exception as e:
                    _log(f"绑定提醒撤回安排失败: {e}")

            ws_send(event, [{"type": "markdown",
                             "data": {"content": content}}],
                    on_ok=_on_ok)
        except Exception as e:
            _log(f"绑定提醒（真@）发送失败，回退文本: {e}")
            plain = f"@{nick}\n{text}" if nick else text
            self._reply_text_recall(event, plain, delay=15)

    def _binding_gate(self, event: dict) -> bool:
        """未绑定 → 提醒并暂停处理（绑定命令/我的ID 在这之前已放行）。"""
        if not self.official.require_binding:
            return False
        uoid, goid = self._event_ids(event)
        mt = event.get("message_type")
        issues = []
        need_group = need_user = False
        suppressed = False          # 正在自动识别 → 本轮不发提醒（但照样拦住消息）
        if mt == "group":
            g = self.bindings.get_group(goid) or {}
            if not g.get("group_id"):
                if (self._autobind is not None
                        and bool(self._cfg.get("QQ_AUTOBIND", True))
                        and self._autobind.should_try(goid)):
                    # 后台去问同机的 NapCat 机器人（群成员/消息历史），不阻塞事件循环
                    self._autobind_async(event, goid)
                    issues.append("🔍 正在通过同机的其他机器人识别本群群号…"
                                  "（识别不到再发「/绑定群号 <QQ群号>」）")
                else:
                    issues.append("⚠️ 本群还没有绑定群号。请群主/管理员发送「/绑定群号 <QQ群号>」。")
                    need_group = True
        if not (self.bindings.get_user(uoid) or {}).get("qq"):
            # 群已绑定 + 同机有机器人 → 用"他刚说的这句"在 QQ 群里认出发言人
            auto_off = self.bindings.auto_bind_disabled(uoid)
            if (not auto_off and mt == "group" and goid
                    and (self.bindings.get_group(goid) or {}).get("group_id")
                    and self._identify_user_async(event, goid, uoid)):
                suppressed = True
            if auto_off:
                issues.append("⚠️ 你已解绑 QQ 号，自动绑定已暂停。"
                              "请发送「/绑定QQ <你的QQ号>」重新绑定。")
            else:
                issues.append("⚠️ 你还没有绑定 QQ 号。请发送「/绑定QQ <你的QQ号>」。")
            need_user = not auto_off
        if not issues:
            return False
        key = (goid or "", uoid)
        now = time.time()
        last = self._remind_at.get(key, 0)
        if now - last >= max(30, int(self.official.bind_remind_sec)):
            self._remind_at[key] = now
            if len(self._remind_at) > 1000:
                cut = now - 3600
                self._remind_at = {k: v for k, v in self._remind_at.items() if v >= cut}
            if not suppressed:
                self._reply_binding(event, "\n".join(issues) + "\n绑定后即可正常使用。",
                                    need_group=need_group, need_user=need_user)
        return True

    # ---------------- 群号自动绑定（2026-11-24）----------------
    def _setup_autobind(self) -> None:
        """启用「用同机 NapCat 机器人验证群号」；初始化失败只记日志，不影响手动绑定。"""
        if not bool(self._cfg.get("QQ_AUTOBIND", True)) and \
                not bool(self._cfg.get("QQ_AUTOBIND_USER", True)):
            _log("自动绑定探针已关闭（群号手动绑定；发言人改由本地双源消息配对）")
            return
        try:
            from platforms.autobind import AutoBinder
            from platforms.napcat_probe import Probe
            base = str(self._cfg.get("QQ_AUTOBIND_BASE") or "").strip() or \
                os.path.dirname(self.dir)
            self._autobind = AutoBinder(
                Probe(base, timeout=float(self._cfg.get("QQ_AUTOBIND_TIMEOUT") or 6)),
                str(self._cfg.get("QQ_AUTOBIND_SELF_QQ") or "").strip(),
                log=_log,
                window_sec=int(self._cfg.get("QQ_AUTOBIND_WINDOW_SEC") or 600),
                poll_timeout=int(self._cfg.get("QQ_AUTOBIND_POLL_SEC") or 45),
                throttle_sec=int(self._cfg.get("QQ_AUTOBIND_THROTTLE_SEC") or 600),
                max_tries=int(self._cfg.get("QQ_AUTOBIND_MAX_TRIES") or 3),
                user_window_sec=int(self._cfg.get("QQ_AUTOBIND_USER_WINDOW_SEC") or 120),
            )
            official_qq = str(self._cfg.get("QQ_AUTOBIND_SELF_QQ") or "").strip()
            _log(f"自动绑定群号已启用：观察实例目录 {base}，官方机器人 QQ "
                 f"{official_qq or '（未配置：将扫全部群）'}"
                 f"，发言人自动识别={'开' if bool(self._cfg.get('QQ_AUTOBIND_USER', True)) else '关'}")
        except Exception as e:
            self._autobind = None
            _log(f"自动绑定群号初始化失败（只能手动绑定）: {type(e).__name__}: {e}")

    def _autobind_async(self, event: dict, group_openid: str) -> None:
        """后台跑一次自动绑定：成功则写绑定表 + 群内回执；失败只记日志（交给手动绑定）。"""
        binder = self._autobind
        if not binder:
            return
        text = str(event.get("raw_message") or "").strip()

        def run():
            try:
                res = binder.try_bind(
                    group_openid=group_openid,
                    trigger_text=text,
                    send_token=lambda t: str(
                        (self.api.send_group_text(group_openid, t) or {}).get("id") or ""),
                    recall=lambda mid: self.api.recall("group", group_openid, mid),
                    bind=lambda gid, name: self.bindings.bind_group(group_openid, gid, name),
                )
            except Exception as e:
                _log(f"[自动绑定] 异常: {type(e).__name__}: {e}")
                traceback.print_exc()
                return
            try:
                binder.note_result(group_openid, bool(res.get("ok")))
            except Exception:
                pass
            if not res.get("ok"):
                _log(f"[自动绑定] 群 {group_openid} 未识别：{res.get('reason')}")
                return
            gid = str(res.get("group_id") or "")
            name = str(res.get("name") or "")
            try:
                self._migrate_group_toggles(group_openid, gid)
                self._remember_group(group_openid)
            except Exception as e:
                _log(f"[自动绑定] 迁移分群开关失败（不影响绑定）: {e}")
            how = res.get("method") or ""
            via = res.get("inst_name") or ""
            msg = (f"✅ 已自动绑定群号 {gid}" + (f"（{name}）" if name else "")
                   + f"\n方式：{how}" + (f"，由「{via}」看到" if via else ""))
            try:
                self.api.send_group_text(group_openid, msg)
            except Exception as e:
                _log(f"[自动绑定] 群内回执发送失败: {e}")
            _log(f"[自动绑定] 群 {group_openid} → {gid}（{name}）方式={how} 来自={via}")

        threading.Thread(target=run, name="qq-autobind", daemon=True).start()

    def _md_images_path(self) -> str:
        return os.path.join(self.dir, "data", "md_images.json")

    @staticmethod
    def _save_md_image_cache(path: str, cache: dict) -> None:
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            tmp = path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(cache, f, ensure_ascii=False)
            os.replace(tmp, path)
        except Exception as e:
            _log(f"保存素材缓存失败: {e}")

    def upload_markdown_image(self, data: bytes) -> str:
        """图片上传：优先自建图床（无官方 100 张配额/90 天过期），未配置或失败再回落官方素材。"""
        import hashlib as _h
        payload = bytes(data or b"")
        if not payload:
            raise QqApiError("上传素材为空")
        md5 = _h.md5(payload).hexdigest()
        path = self._md_images_path()
        cache, file_mtime = {}, time.time()
        try:
            file_mtime = os.path.getmtime(path)
            with open(path, encoding="utf-8") as f:
                loaded = json.load(f) or {}
            if isinstance(loaded, dict):
                cache = loaded
        except Exception:
            cache = {}
        now = time.time()
        changed = False
        # 旧格式是裸 ref 字符串：按缓存文件 mtime 计龄；新格式 {"ref","ts"} 按写入时间计龄。
        # 官方 qqbot-media:// 90 天滑动有效，过期条目清理掉并触发重新上传；
        # 自建图床条目（permanent/r2=True）无有效期，不按 90 天清理。
        for k, v in list(cache.items()):
            if isinstance(v, dict) and (v.get("permanent") or v.get("r2")):
                continue
            ts = float(v.get("ts")) if isinstance(v, dict) and v.get("ts") is not None else file_mtime
            if now - ts >= 90 * 86400:
                cache.pop(k, None)
                changed = True
        entry = cache.get(md5)
        ref = str((entry.get("ref") if isinstance(entry, dict) else entry) or "")
        if ref:
            if changed:
                self._save_md_image_cache(path, cache)
            return ref
        # ① 自建图床 api.bdlxx.com（sha256 内容寻址，无配额限制）
        try:
            from utils.img_host import img_host_put, load_img_host_config
            if load_img_host_config():
                ref = img_host_put(payload)
                if ref:
                    cache[md5] = {"ref": ref, "ts": now, "permanent": True}
                    self._save_md_image_cache(path, cache)
                    return ref
        except Exception as e:
            _log(f"[官方素材] 自建图床上传失败，回落官方素材: {type(e).__name__}: {e}")
        # ② 官方素材库（100 张配额，90 天滑动有效）
        try:
            ref = self.api.upload_markdown_image(payload)
        except QqApiError as e:
            msg = str(e)
            if "40035007" in msg or "quota exceeded" in msg.lower():
                _log("[QQ官方] ⚠ 素材配额已满（40035007 markdown image quota exceeded）："
                     "官方 100 张素材按 90 天滑动释放，到期后自动恢复；"
                     f"当前缓存 {len(cache)} 条，图片将退回调用方降级处理")
            raise
        cache[md5] = {"ref": ref, "ts": now}
        self._save_md_image_cache(path, cache)
        return ref

    def _active_denied_path(self) -> str:
        return os.path.join(self.dir, "data", "qq_active_denied.json")

    def _load_active_denied(self) -> None:
        try:
            with open(self._active_denied_path(), encoding="utf-8") as f:
                data = json.load(f) or []
            if isinstance(data, list):
                self._active_denied = {str(x) for x in data}
        except Exception:
            self._active_denied = set()

    def _save_active_denied(self) -> None:
        try:
            path = self._active_denied_path()
            os.makedirs(os.path.dirname(path), exist_ok=True)
            tmp = path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(sorted(self._active_denied), f, ensure_ascii=False)
            os.replace(tmp, path)
        except Exception as e:
            _log(f"保存主动消息权限状态失败: {e}")

    def _on_send_error(self, action: str, params: dict, err: str) -> None:
        """官方报「主动消息无权限」时，记住这个群，之后改走 NapCat。"""
        if not str(action).startswith("send_"):
            return
        msg = str(err or "")
        if "主动消息" not in msg and "40034105" not in msg:
            return
        gid = str(params.get("group_id") or params.get("user_id") or "")
        if not gid:
            return
        if gid not in self._active_denied:
            self._active_denied.add(gid)
            self._save_active_denied()
            _log(f"[QQ官方] 群 {gid} 无主动消息权限，后续改走普通机器人")

    def _on_send_ok(self, action: str, params: dict, data) -> None:
        """主动发送成功后，把该群从 qq_active_denied 里摘掉（黑名单自愈）。

        之前只加不清：一次 40034105 就永远记着，导致按钮被摘（2026-12-02 957918829）。
        成功后即解锁；下次真被拒再由 _on_send_error 记回来。
        """
        if not str(action).startswith("send_"):
            return
        try:
            gid = str((params or {}).get("group_id") or (params or {}).get("user_id") or "")
        except Exception:
            return
        if not gid or gid not in self._active_denied:
            return
        self._active_denied.discard(gid)
        self._save_active_denied()
        _log(f"[QQ官方] 群 {gid} 主动发送成功，已清除无权限记录")

    def _active_ok_target(self, target: str) -> bool:
        """把发送目标的 openid 换成群号后判断主动发送权限。"""
        try:
            t = str(target or "")
            g = self.bindings.get_group(t) or {}
            gid = str(g.get("group_id") or (t if t.isdigit() else ""))
            return self.active_send_ok(gid)
        except Exception:
            return True

    def active_send_ok(self, gid: str) -> bool:
        """官方是否能在该群主动发消息（与「获取全部群消息」是两个独立权限）。"""
        gid = str(gid or "")
        if not gid:
            return False
        if gid in self._active_denied:
            return False
        allow = self._cfg.get("QQ_ACTIVE_GROUPS") or []
        if isinstance(allow, (str, int)):
            allow = [allow]
        allow = {str(x) for x in allow if str(x).strip()}
        if allow:
            return gid in allow
        return True

    def bind_identity(self, openid: str, qq: str, sid: str = "") -> bool:
        """双源配对绑定的落库入口（Dispatcher 调用；不发起任何网络/其他账号操作）。"""
        openid = str(openid or "").strip()
        qq = str(qq or "").strip()
        if not openid or not qq:
            return False
        if self.bindings.auto_bind_disabled(openid):
            _log(f"[自动绑定] {openid} 已主动解绑，跳过双源配对")
            return False
        try:
            cur = self.bindings.get_user(openid)
        except Exception:
            cur = None
        if cur and str(cur.get("qq") or "") == qq:
            return False
        ok, msg = self.bindings.bind_user(openid, qq, replace=True)  # 双源内容配对证明身份
        if not ok:
            _log(f"[自动绑定] {openid} → QQ {qq} 绑定被拒：{msg}")
            return False
        try:
            self._migrate_user_data(openid, qq)
        except Exception as e:
            _log(f"[自动绑定] 迁移用户数据失败（不影响绑定）: {e}")
        _log(f"[自动绑定] 双源配对：{openid} → QQ {qq}（{sid or '?'}）")
        return True

    # ---- 官方「真 @」提醒 → 自动绑定（2026-12-23）----
    def observe_napcat_event(self, event: dict) -> None:
        """普通 bot（NapCat）收到的群消息里，有官方机器人发的「真 @」提醒 → 自动绑定。

        官方 markdown 的 <qqbot-at-user id="openid" /> 在 QQ 群里是真 @：
        普通 bot 侧同一条消息的 at 段里是真实 QQ 号（实测 2026-12-23）。
        提醒文本里带「绑定码」→ 对上 _bind_codes 的 (goid, uoid) → bind_user(openid, qq)。
        只认官方机器人自己发的消息（sender = QQ_AUTOBIND_SELF_QQ，如 4016403846）。
        """
        try:
            if str(event.get("message_type") or "") != "group":
                return
            official_qq = str(self._cfg.get("QQ_AUTOBIND_SELF_QQ") or "").strip()
            if not official_qq or str(event.get("user_id") or "") != official_qq:
                return
            segs = event.get("message") or []
            text = "".join(str((s.get("data") or {}).get("text") or "")
                           for s in segs
                           if isinstance(s, dict) and s.get("type") == "text")
            m = re.search(r"绑定码\s*[:：]\s*([A-Z0-9]{6})", text)
            if not m:
                return
            code = m.group(1)
            now = time.time()
            hit = None
            for k, (c, exp) in list(self._bind_codes.items()):
                if c == code and exp > now:
                    hit = k
                    break
            if not hit:
                return
            goid, uoid = hit
            gid = str((self.bindings.get_group(goid) or {}).get("group_id") or "")
            if not gid or gid != str(event.get("group_id") or ""):
                return
            if self.bindings.auto_bind_disabled(uoid):
                self._bind_codes.pop(hit, None)
                return
            ats = [str((s.get("data") or {}).get("qq") or "")
                   for s in segs
                   if isinstance(s, dict) and s.get("type") == "at"]
            qq = next((a for a in ats if a.isdigit()), "")
            if not qq:
                return
            ok, msg = self.bindings.bind_user(uoid, qq, replace=True)  # 官方真@的 at 段证明身份
            if not ok:
                _log(f"[自动绑定] 真@提醒 {uoid} → QQ {qq} 绑定被拒：{msg}")
                return
            try:
                self._migrate_user_data(uoid, qq)
            except Exception as e:
                _log(f"[自动绑定] 迁移用户数据失败（不影响绑定）: {e}")
            self._bind_codes.pop(hit, None)
            remand = self._bind_remind_mid.pop(hit, ("", 0))
            if remand[0]:
                try:
                    self._safe_recall(remand[0])
                except Exception:
                    pass
            _log(f"[自动绑定] 官方真@提醒：{uoid} → QQ {qq} 已自动绑定")
        except Exception as e:
            _log(f"[自动绑定] 真@提醒识别异常: {type(e).__name__}: {e}")

    def _identify_user_async(self, event: dict, group_openid: str, user_openid: str) -> bool:
        """用「他刚说的这句话」在 QQ 群里认出发言人的 QQ 号（静默绑定）。

        返回 True 表示"已发起识别"，调用方本轮**别发**未绑定提醒（但仍要拦住消息）。
        识别成功不往群里公布别人的 QQ 号，只写绑定表 + 日志；失败留给下次提醒。
        """
        binder = self._autobind
        if (not binder or not bool(self._cfg.get("QQ_AUTOBIND_USER", True))
                or self.bindings.auto_bind_disabled(user_openid)):
            return False
        text = str(event.get("raw_message") or "").strip()
        if len(text) < max(2, int(binder.min_len)):
            return False
        gid = str((self.bindings.get_group(group_openid) or {}).get("group_id") or "")
        if not gid:
            return False
        key = (group_openid, user_openid)
        now = time.time()
        if now - self._user_ident_at.get(key, 0.0) < 120:      # 同一人 2 分钟最多试一次
            return False
        self._user_ident_at[key] = now
        if len(self._user_ident_at) > 500:
            self._user_ident_at = {k: v for k, v in self._user_ident_at.items()
                                   if now - v < 3600}
        sender = event.get("sender") or {}
        nick = str(sender.get("nickname") or "")
        card = str(sender.get("card") or "")
        name = card or nick

        def run():
            try:
                res = binder.identify_user(gid, text, nick=nick, card=card)
            except Exception as e:
                _log(f"[自动绑定] 识别发言人异常: {type(e).__name__}: {e}")
                return
            if not res.get("ok"):
                _log(f"[自动绑定] 发言人 {user_openid} 未识别：{res.get('reason')}")
                return
            qq = str(res.get("qq") or "")
            if self.bindings.auto_bind_disabled(user_openid):
                return
            try:
                ok, msg = self.bindings.bind_user(user_openid, qq, nickname=name,
                                                   replace=True)  # 官方内容+昵称匹配证明身份
            except Exception as e:
                _log(f"[自动绑定] 写用户绑定失败: {type(e).__name__}: {e}")
                return
            if not ok:
                _log(f"[自动绑定] 发言人 {user_openid} → {qq} 绑定被拒：{msg}")
                return
            try:
                self._migrate_user_data(user_openid, qq)
            except Exception as e:
                _log(f"[自动绑定] 迁移用户数据失败（不影响绑定）: {e}")
            _log(f"[自动绑定] 发言人 {user_openid} → QQ {qq}（{name}）已按群消息自动绑定")

        threading.Thread(target=run, name="qq-ident-user", daemon=True).start()
        return True

    def _napcat_members(self, group_id: str) -> list:
        """用普通机器人的群成员列表做名字→QQ 匹配（官方只有 openid 时用）。"""
        gid = str(group_id or "")
        if not gid.isdigit():
            return []
        now = time.time()
        cache = getattr(self, "_members_cache", None)
        if cache is None:
            self._members_cache = {}
            cache = self._members_cache
        hit = cache.get(gid)
        if hit and now - hit[0] < 60:
            return hit[1]
        try:
            base = str(self._cfg.get("NAPCAT_HTTP") or "").rstrip("/")
            token = str(self._cfg.get("ACCESS_TOKEN") or "")
            if not base:
                return []
            params = {"group_id": gid}
            if token:
                params["access_token"] = token
            resp = requests.get(base + "/get_group_member_list", params=params, timeout=8)
            data = resp.json() if resp.text else {}
            members = data.get("data") or [] if data.get("status") == "ok" else []
            cache[gid] = (now, members)
            return members
        except Exception as e:
            _log(f"[绑定] 取群成员失败 {gid}: {type(e).__name__}: {e}")
            return []

    def _member_by_name(self, group_id: str, name: str) -> dict:
        name = str(name or "").strip()
        if not name:
            return {}
        hits = []
        for m in self._napcat_members(group_id):
            if str(m.get("card") or "").strip() == name or \
                    str(m.get("nickname") or "").strip() == name:
                hits.append(m)
        uniq = {str(m.get("user_id") or "") for m in hits if m.get("user_id")}
        return hits[0] if len(uniq) == 1 else {}

    def _apply_binding(self, event: dict) -> None:
        """事件里的 openid → QQ号/群号（发送桥会再反查回 openid）。"""
        meta = event.setdefault("_qq_official", {})
        mt = event.get("message_type")
        uoid, goid = self._event_ids(event)

        if mt == "group" and goid:
            g = self.bindings.get_group(goid) or {}
            if g.get("group_id"):
                event["group_id"] = str(g["group_id"])
                meta["group_openid"] = goid
                meta["bound_group_id"] = str(g["group_id"])

        sender = event.setdefault("sender", {})
        b = self.bindings.get_user(uoid) or {}
        if b.get("qq"):
            event["user_id"] = str(b["qq"])
            sender = event.setdefault("sender", {})
            sender["user_id"] = str(b["qq"])
            meta["user_openid"] = uoid
            meta["bound_qq"] = str(b["qq"])
            if mt == "group" and goid:
                self.bindings.touch_member(
                    goid, uoid, str(b["qq"]),
                    str(sender.get("card") or sender.get("nickname") or ""))
        # @ 段里的 openid 也映射成 QQ 号（插件按 QQ 号匹配群成员）
        peer_ats = []
        try:
            if getattr(self, "store", None) is not None:
                from core.canonical import text_norm_of
                gid = str(event.get("group_id") or "")
                peer = self.store.find_peer_event(
                    "official", f"qq:{gid}", text_norm_of(event.get("message") or []),
                    int(event.get("time") or time.time()), window=10) or {}
                for ps in ((peer.get("payload") or {}).get("message") or []):
                    if isinstance(ps, dict) and ps.get("type") == "at":
                        q = str((ps.get("data") or {}).get("qq") or "")
                        if q.isdigit() and q not in ("4016403846", "740979632"):
                            peer_ats.append(q)
        except Exception as e:
            _log(f"[绑定] 取普通机器人 @ 段失败: {type(e).__name__}: {e}")
        at_idx = 0
        for seg in event.get("message") or []:
            if not isinstance(seg, dict) or seg.get("type") != "at":
                continue
            data = seg.get("data") or {}
            v = str(data.get("qq") or data.get("user_id") or "")
            if not v or v.isdigit() or v == "all":
                continue
            ub = self.bindings.get_user(v) or {}
            qq = str(ub.get("qq") or "")
            if not qq and at_idx < len(peer_ats):
                qq = peer_ats[at_idx]
                at_idx += 1
            if qq:
                data["qq"] = qq
                seg["data"] = data

    def _migrate_group_toggles(self, goid: str, group_id: str) -> None:
        """群号绑定后，把分群开关/对话模式从 group_openid 迁到群号（插件按群号查）。"""
        path = os.path.join(self.dir, "data", "plugin_toggle.json")
        try:
            if not os.path.exists(path):
                raise FileNotFoundError(path)
            data = json.load(open(path, encoding="utf-8")) or {}
            if isinstance(data, dict) and goid in data:
                if str(group_id) not in data:
                    data[str(group_id)] = data.pop(goid)
                else:
                    data.pop(goid, None)
                tmp = path + ".tmp"
                with open(tmp, "w", encoding="utf-8") as f:
                    json.dump(data, f, ensure_ascii=False, indent=1)
                os.replace(tmp, path)
        except Exception as e:
            _log(f"迁移群开关失败: {e}")
        path = os.path.join(self.dir, "data", "persona_config.json")
        try:
            if not os.path.exists(path):
                raise FileNotFoundError(path)
            data = json.load(open(path, encoding="utf-8")) or {}
            modes = data.get("group_chat_modes") or {}
            if goid in modes:
                modes.setdefault(str(group_id), modes.pop(goid))
                data["group_chat_modes"] = modes
                tmp = path + ".tmp"
                with open(tmp, "w", encoding="utf-8") as f:
                    json.dump(data, f, ensure_ascii=False, indent=1)
                os.replace(tmp, path)
        except Exception as e:
            _log(f"迁移群对话模式失败: {e}")

    def _grant_privileged_qq(self, openid: str, qq: str) -> None:
        """主人/管理员绑定 QQ 后，把 QQ 追加进 MASTER_QQ/ADMIN_QQ。

        老插件（wordlib 的 is_master 用 get_master_qq、pseudo 的 is_admin 读 ADMIN_QQ）
        都是拿事件里的 user_id（现在是 QQ 号）去比列表；不加这一步，绑定后反而会失去权限。
        openid 保留在列表里，换绑/解绑都不会把权限弄丢。
        """
        qq = str(qq)
        changed = False
        cfg = dict(self._cfg or {})
        for key in ("MASTER_QQ", "ADMIN_QQ"):
            raw = cfg.get(key) or []
            if not isinstance(raw, list):
                raw = [raw]
            ids = [str(x).strip() for x in raw if str(x).strip()]
            if openid in ids and qq not in ids:
                ids.append(qq)
                cfg[key] = ids
                changed = True
        if not changed:
            return
        try:
            path = os.path.join(self.dir, "config.json")
            disk = json.load(open(path, encoding="utf-8")) or {}
            disk["MASTER_QQ"] = cfg.get("MASTER_QQ") or []
            disk["ADMIN_QQ"] = cfg.get("ADMIN_QQ") or []
            tmp = path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(disk, f, ensure_ascii=False, indent=2)
            os.replace(tmp, path)
            self._cfg = disk
        except Exception as e:
            _log(f"追加主人 QQ 失败（面板设置里手动加也可以）: {e}")

    def _migrate_user_data(self, openid: str, qq: str) -> None:
        """把以 openid 为键的旧数据迁到 QQ 号下（签到/点赞/昵称）。"""
        for name in ("sign_data.json", "praise_data.json", "user_data.json"):
            path = os.path.join(self.dir, "data", name)
            try:
                data = json.load(open(path, encoding="utf-8")) or {}
                if not isinstance(data, dict) or openid not in data:
                    continue
                if str(qq) not in data:
                    data[str(qq)] = data.pop(openid)
                else:
                    data.pop(openid, None)
                tmp = path + ".tmp"
                with open(tmp, "w", encoding="utf-8") as f:
                    json.dump(data, f, ensure_ascii=False, indent=1)
                os.replace(tmp, path)
            except Exception:
                pass

    # ---------------- 指令帮助 ----------------
    _HELP_CHUNKS = (
        "【绑定 / 基础】\n"
        "/绑定QQ <QQ号> — 绑定你的 QQ\n"
        "/绑定群号 <QQ群号> — 绑定本群（主人/管理员或拉机器人进群的人）\n"
        "/我的绑定 — 查看当前绑定\n"
        "/解绑QQ — 解除自己的 QQ 绑定\n"
        "/解绑群号 — 解除本群群号绑定\n"
        "/我的ID — 查看 openid 与绑定状态\n"
        "/#状态 — 本群插件开关状态图\n"
        "/#在线状态 — 所有实例在线状态（主人/管理员）\n"
        "/命令表 — 私聊主人查看命令表\n"
        "/指令 — 显示这份指令列表",
        "【词库】\n"
        "/签到\n"
        "/签到排行\n"
        "/跟我学 <关键词> 答 <回复>\n"
        "/添加模糊词条 <关键词> 答 <回复>\n"
        "/忘掉 <关键词或序号>\n"
        "/回忆一下 [关键词]\n"
        "/以后叫我 <昵称>\n"
        "/赞我\n"
        "/转码（对要转码的消息回复 /转码）\n"
        "/开启词库\n"
        "/关闭词库",
        "【AI 对话】\n"
        "/开启AI对话\n"
        "/关闭AI对话\n"
        "/开启伪人模式\n"
        "/关闭伪人模式\n"
        "/切换模式 <普通|伪人>\n"
        "/模型列表（/模型、/查看模型）\n"
        "/切换模型 <显示名>\n"
        "/当前模型（/用什么模型）\n"
        "/清除历史（/清空历史、/清空记忆）\n"
        "/清除所有历史（/清空所有历史、/清空所有记忆）",
    )

    def _send_command_help(self, event: dict) -> None:
        for i, chunk in enumerate(self._HELP_CHUNKS):
            self._reply_text(event, chunk)
            if i < len(self._HELP_CHUNKS) - 1:
                time.sleep(0.4)

    # ---------------- 事件入口 ----------------
    def _handle_event(self, event: dict) -> None:
        from utils.api import send_message  # 此时 utils.ws.ws 已是 shim

        raw = str(event.get("raw_message") or "").strip()
        if raw.startswith("／"):
            raw = "/" + raw[1:]
        mt = event.get("message_type")
        meta = event.get("_qq_official") or {}
        uoid, goid = self._event_ids(event)

        # 帮助 / 绑定 / 我的ID 永远放行（否则未绑定会锁死）
        if raw in ("/指令", "/帮助", "/命令"):
            self._send_command_help(event)
            return
        if self._handle_binding_command(event, raw):
            return
        if raw in ("/我的ID", "/我的id", "/我的Id", "/whoami", "/Whoami"):
            scope = f"群 openid：{goid}\n" if mt == "group" else ""
            self._reply_text(event, f"你的 openid：{uoid}\n{scope}"
                                     f"绑定：发送「/绑定QQ 你的QQ号」"
                                     + ("；本群绑定：发送「/绑定群号 群号」" if mt == "group" else ""))
            return

        if self._binding_gate(event):
            return
        self._apply_binding(event)

        # 群状态图（主程序内建，先于插件链；官方平台同样能发图）
        if mt == "group":
            try:
                from utils.group_status import try_handle as _try_status
                if _try_status(event):
                    return
            except Exception as e:
                _log(f"#状态 处理失败: {type(e).__name__}: {e}")

        # 实例在线状态（2026-12-24，读 online-watch 状态；群/私聊都行，仅主人/管理员）
        try:
            from utils.instance_status import try_handle as _try_inst_status
            if _try_inst_status(event):
                return
        except Exception as e:
            _log(f"#在线状态 处理失败: {type(e).__name__}: {e}")

        # 主人私聊「命令表」
        if mt == "private" and raw == "/命令表" and self._is_privileged(event):
            try:
                from utils.command_table import build_command_table
                table = build_command_table(bot_name=self._cfg.get("BOT_NAME", ""))
                for para in table.split("\n\n"):
                    if para.strip():
                        send_message(event, para.strip())
                        time.sleep(0.4)
                return
            except Exception as e:
                _log(f"命令表失败: {e}")

        handled = False
        for handler in self.plugins:
            pname = self.plugin_names.get(handler, "")
            from utils.log import set_current_plugin
            set_current_plugin(pname)
            try:
                handled = bool(handler(event))
            except Exception as e:
                _log(f"插件「{pname}」异常: {type(e).__name__}: {e}")
                traceback.print_exc()
            finally:
                set_current_plugin(None)
            if handled:
                if pname:
                    _log(f"处理 <- 插件「{pname}」")
                break
        if not handled:
            if raw.startswith("/"):
                self._reply_text(event, f"没有「{raw[:40]}」这个指令。发「/指令」查看全部指令。")
            # 全量模式下的普通群消息：接收日志已经打过，不再逐条喊「未处理」
            if not (meta.get("full_message") and not meta.get("is_at_bot")):
                _log(f"未处理消息：{raw[:60]}")


# ---------------------------------------------------------------------------
# 入口
# ---------------------------------------------------------------------------

def main(instance_dir: Optional[str] = None) -> None:
    """旧入口（P0 回退用，保留一个版本）。

    与 P0 之前逐字节一致，**不依赖 `transports/`**；官方实例的回退方式是
    `cp main_legacy.py main.py`（它 import 的仍是这个函数）。
    新入口见 `transports/official.py::main`。
    """
    instance_dir = instance_dir or os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    runtime = QQOfficialRuntime(instance_dir)
    runtime.start()

    import signal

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
        runtime.stop()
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
        runtime.stop()
