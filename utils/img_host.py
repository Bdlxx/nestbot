"""自建图床 API 客户端（无官方素材配额、无 90 天过期）。

凭据只在服务器 `/etc/mybot-panel/img_host.json`（0600），不进仓库：
    {"token": "<Bearer Key>", "api_base": "https://api.bdlxx.com",
     "public_base": "https://img.bdlxx.com"}
上传：POST <api_base>/v1/img/upload（Authorization: Bearer <key>，multipart file）
列表：GET  <api_base>/v1/img/list
删除：POST <api_base>/v1/img/delete?key=<sha256.ext>
直链：<public_base>/<sha256>.<ext>（公开读，无页面）
"""

from __future__ import annotations

import hashlib
import json
import os
import requests

CONFIG_PATH = "/etc/mybot-panel/img_host.json"
DEFAULT_API_BASE = "https://api.bdlxx.com"
DEFAULT_PUBLIC_BASE = "https://img.bdlxx.com"


def load_img_host_config(path: str = CONFIG_PATH) -> dict:
    """读取图床 Bearer Key；缺文件/缺 token 返回空 dict（调用方据此回落）。"""
    token = os.environ.get("BDLXX_IMG_TOKEN", "").strip()
    cfg = {}
    try:
        with open(path, "r", encoding="utf-8") as f:
            loaded = json.load(f) or {}
        if isinstance(loaded, dict):
            cfg = loaded
    except Exception:
        pass
    token = token or str(cfg.get("token") or "").strip()
    if not token:
        return {}
    return {
        "token": token,
        "api_base": str(cfg.get("api_base") or DEFAULT_API_BASE).strip().rstrip("/"),
        "public_base": str(cfg.get("public_base") or DEFAULT_PUBLIC_BASE).strip().rstrip("/"),
    }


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


def img_host_put(data: bytes, *, config: dict | None = None,
                 path: str = CONFIG_PATH, timeout: int = 20) -> str:
    """上传图片，成功返回可直接用于 markdown 的公网直链。"""
    cfg = config or load_img_host_config(path)
    if not cfg:
        raise RuntimeError("自建图床未配置 Bearer Key")
    key = img_host_key(data)
    resp = requests.post(
        f"{cfg['api_base']}/v1/img/upload",
        headers={"Authorization": f"Bearer {cfg['token']}"},
        files={"file": (key, bytes(data), _mime(key.rsplit(".", 1)[-1]))},
        timeout=timeout,
    )
    if resp.status_code >= 400:
        raise RuntimeError(f"图床上传 HTTP {resp.status_code}: {(resp.text or '')[:160]}")
    try:
        body = resp.json()
    except ValueError:
        body = None
    if isinstance(body, dict):
        code = body.get("code")
        if code not in (None, 0, 200, "0", "200"):
            raise RuntimeError(f"图床上传失败 code={code}: {body.get('msg') or body.get('error') or body}")
        url = str(body.get("url") or body.get("public_url") or "")
        if url.startswith("http"):
            return url
        if body.get("key"):
            key = str(body["key"])
    return f"{cfg['public_base']}/{key}"


def img_host_list(*, config: dict | None = None, path: str = CONFIG_PATH) -> dict:
    cfg = config or load_img_host_config(path)
    if not cfg:
        raise RuntimeError("自建图床未配置 Bearer Key")
    resp = requests.get(f"{cfg['api_base']}/v1/img/list",
                        headers={"Authorization": f"Bearer {cfg['token']}"}, timeout=15)
    resp.raise_for_status()
    return resp.json()


def img_host_delete(key: str, *, config: dict | None = None, path: str = CONFIG_PATH) -> dict:
    cfg = config or load_img_host_config(path)
    if not cfg:
        raise RuntimeError("自建图床未配置 Bearer Key")
    resp = requests.post(f"{cfg['api_base']}/v1/img/delete",
                         params={"key": key},
                         headers={"Authorization": f"Bearer {cfg['token']}"}, timeout=15)
    resp.raise_for_status()
    return resp.json()
