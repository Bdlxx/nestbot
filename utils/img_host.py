"""自建图床 API 客户端（无官方素材配额、无 90 天过期）。

凭据与地址只在服务器 `/etc/mybot-panel/img_host.json`（0600），不进仓库：
    {"token": "<Bearer Key>", "api_base": "https://api.example.com",
     "public_base": "https://img.example.com"}
三个字段必须**显式同时配置**才会启用；不硬编码任何第三方域名，未配置时调用方回落官方素材库。

上传：POST <api_base>/v1/img/upload（Authorization: Bearer <key>，multipart file）
列表：GET  <api_base>/v1/img/list
删除：POST <api_base>/v1/img/delete?key=<sha256.ext>
直链：<public_base>/<sha256>.<ext>（公开读，无页面）；若上传响应 JSON 直接返回合法 https url，
则优先使用返回的 url（兼容旧服务端，public_base 可省略）。

安全约束（N-3）：
- api_base / public_base 必须是 https URL、无 userinfo、无 query/fragment、主机名合法；
  可选 allowed_hosts 白名单进一步限制主机；
- 异常只写 HTTP 状态码 / 结构化 code，不回显响应体原文（避免泄露敏感信息）。
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from urllib.parse import urlsplit

import requests

CONFIG_PATH = "/etc/mybot-panel/img_host.json"
# 默认留空：不硬编码作者域名，必须由部署方显式配置（N-3）
DEFAULT_API_BASE = ""
DEFAULT_PUBLIC_BASE = ""

_HOSTNAME_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9.-]*[A-Za-z0-9])?$")
_KEY_RE = re.compile(r"^[A-Za-z0-9._-]{1,128}$")


def _validate_base_url(value, label: str, allowed_hosts=None) -> str:
    """校验图床地址：https + 无 userinfo/query/fragment + 合理主机名。返回去尾斜杠的 URL。"""
    url = str(value or '').strip().rstrip('/')
    if not url:
        raise ValueError(f"图床 {label} 未配置")
    try:
        u = urlsplit(url)
    except ValueError as exc:
        raise ValueError(f"图床 {label} 地址不合法") from exc
    host = (u.hostname or '').strip().lower()
    if (u.scheme != 'https' or not host or u.username is not None or u.password is not None
            or u.query or u.fragment or '..' in host or '..' in u.path.split('/')
            or not _HOSTNAME_RE.fullmatch(host)):
        raise ValueError(f"图床 {label} 必须是无 userinfo/query/fragment 的 https URL")
    if allowed_hosts:
        allowed = {str(h).strip().lower() for h in allowed_hosts if str(h).strip()}
        if allowed and host not in allowed:
            raise ValueError(f"图床 {label} 主机不在白名单内")
    return url


def _valid_return_url(url: str, allowed_hosts=None) -> bool:
    """上传响应里返回的直链是否可以直接使用（https + 无 userinfo/query/fragment）。"""
    try:
        _validate_base_url(url, '直链', allowed_hosts)
        return True
    except ValueError:
        return False


def _prepare_config(cfg: dict | None, *, allowed_hosts=None, require_public_base: bool = False) -> dict | None:
    """校验调用方显式传入的 config；不合法返回 None（阻止 Bearer Key 发往任意地址）。"""
    if not isinstance(cfg, dict):
        return None
    token = str(cfg.get('token') or '').strip()
    if not token:
        return None
    try:
        api_base = _validate_base_url(cfg.get('api_base'), 'api_base', allowed_hosts)
        public_base_raw = str(cfg.get('public_base') or '').strip()
        public_base = (_validate_base_url(public_base_raw, 'public_base', allowed_hosts)
                       if public_base_raw else '')
    except ValueError:
        return None
    if require_public_base and not public_base:
        return None
    return {'token': token, 'api_base': api_base, 'public_base': public_base}


def _load_raw_cfg(path: str) -> dict:
    """从配置文件与环境变量读取原始字段，不填任何默认域名。"""
    token = os.environ.get("BDLXX_IMG_TOKEN", "").strip()
    cfg = {}
    try:
        with open(path, "r", encoding="utf-8") as f:
            loaded = json.load(f) or {}
        if isinstance(loaded, dict):
            cfg = loaded
    except Exception:
        pass
    token = token or str(cfg.get('token') or '').strip()
    return {'token': token, 'api_base': cfg.get('api_base'), 'public_base': cfg.get('public_base')}


def load_img_host_config(path: str = CONFIG_PATH, *, allowed_hosts=None) -> dict:
    """读取图床配置；必须显式同时提供 api_base、public_base、token 且 URL 合法，否则返回 {}。"""
    cfg = _load_raw_cfg(path)
    token = cfg['token']
    if not token:
        return {}
    # 不回落任何默认域名：api_base / public_base 必须在配置文件里显式给出
    if not str(cfg.get('api_base') or '').strip() or not str(cfg.get('public_base') or '').strip():
        return {}
    return _prepare_config(cfg, allowed_hosts=allowed_hosts, require_public_base=True) or {}


def _guess_ext(data: bytes) -> str:
    if data.startswith(b"\xff\xd8\xff"):
        return "jpg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return "gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    return "jpg"


def _mime(ext: str) -> str:
    return {"png": "image/png", "gif": "image/gif", "webp": "image/webp"}.get(ext, "image/jpeg")


def img_host_key(data: bytes) -> str:
    """内容寻址键：<sha256>.<ext>。"""
    payload = bytes(data or b"")
    if not payload:
        raise RuntimeError("图床上传内容为空")
    return hashlib.sha256(payload).hexdigest() + "." + _guess_ext(payload)


def _require_config(config: dict | None, path: str, allowed_hosts=None) -> dict:
    cfg = _prepare_config(config, allowed_hosts=allowed_hosts) if config is not None \
        else _prepare_config(_load_raw_cfg(path), allowed_hosts=allowed_hosts)
    if not cfg:
        raise RuntimeError("自建图床未配置或地址不合法（需显式提供 https api_base、token 及 public_base）")
    return cfg


def img_host_put(data: bytes, *, config: dict | None = None,
                 path: str = CONFIG_PATH, timeout: int = 20, allowed_hosts=None) -> str:
    """上传图片，成功返回可直接用于 markdown 的公网直链。"""
    cfg = _require_config(config, path, allowed_hosts=allowed_hosts)
    key = img_host_key(data)
    resp = requests.post(
        f"{cfg['api_base']}/v1/img/upload",
        headers={"Authorization": f"Bearer {cfg['token']}"},
        files={"file": (key, bytes(data), _mime(key.rsplit(".", 1)[-1]))},
        timeout=timeout,
    )
    if resp.status_code >= 400:
        # 不回显响应体原文（N-3）
        raise RuntimeError(f"图床上传 HTTP {resp.status_code}")
    try:
        body = resp.json()
    except ValueError:
        body = None
    if isinstance(body, dict):
        code = body.get("code")
        if code not in (None, 0, 200, "0", "200"):
            raise RuntimeError(f"图床上传失败 HTTP {resp.status_code} code={code}")
        url = str(body.get("url") or body.get("public_url") or "")
        if _valid_return_url(url, allowed_hosts):
            return url
        ret_key = str(body.get("key") or "")
        if _KEY_RE.fullmatch(ret_key):
            key = ret_key
    if cfg['public_base']:
        return f"{cfg['public_base']}/{key}"
    raise RuntimeError("自建图床响应缺少合法 https 直链且未配置 public_base")


def img_host_list(*, config: dict | None = None, path: str = CONFIG_PATH, allowed_hosts=None) -> dict:
    cfg = _require_config(config, path, allowed_hosts=allowed_hosts)
    resp = requests.get(f"{cfg['api_base']}/v1/img/list",
                        headers={"Authorization": f"Bearer {cfg['token']}"}, timeout=15)
    if resp.status_code >= 400:
        raise RuntimeError(f"图床列表 HTTP {resp.status_code}")
    return resp.json()


def img_host_delete(key: str, *, config: dict | None = None, path: str = CONFIG_PATH,
                    allowed_hosts=None) -> dict:
    cfg = _require_config(config, path, allowed_hosts=allowed_hosts)
    resp = requests.post(f"{cfg['api_base']}/v1/img/delete",
                         params={"key": key},
                         headers={"Authorization": f"Bearer {cfg['token']}"}, timeout=15)
    if resp.status_code >= 400:
        raise RuntimeError(f"图床删除 HTTP {resp.status_code}")
    return resp.json()
