# -*- coding: utf-8 -*-
"""对外请求的安全护栏（P1-3 / P1-10 / P2-9 共用）。

要点：
- 只允许 http/https，域名解析出的**所有**地址都必须是公网地址；
- 解析后直接连选定的 IP（防 DNS 重绑定），HTTPS 仍按原域名做 SNI 与证书校验；
- 不跟随重定向（3xx 原样返回，由调用方按失败处理）；
- 可选流式大小上限与 Content-Type 白名单。

不用于 NapCat / 内网服务调用；那些走原来的 utils.api.http_get。
"""
from __future__ import annotations

import http.client
import ipaddress
import json
import socket
import ssl
from dataclasses import dataclass
from urllib.parse import urlsplit


class UnsafeURLError(ValueError):
    """目标地址未通过公网校验。"""


class ResponseTooLarge(Exception):
    """响应超过 max_bytes。"""


@dataclass
class SafeResponse:
    status_code: int
    headers: dict
    body: bytes
    truncated: bool = False

    @property
    def text(self) -> str:
        return self.body.decode("utf-8", "replace")

    def json(self):
        return json.loads(self.body.decode("utf-8", "replace"))


def _norm_addr(ip):
    addr = ipaddress.ip_address(str(ip).split("%", 1)[0])
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped:
        addr = addr.ipv4_mapped
    return addr


def is_public_ip(ip) -> bool:
    try:
        addr = _norm_addr(ip)
    except Exception:
        return False
    return bool(getattr(addr, "is_global", False)
                and not (addr.is_private or addr.is_loopback or addr.is_link_local
                         or addr.is_reserved or addr.is_multicast or addr.is_unspecified))


def resolve_public(url: str):
    """返回 (urlsplit 结果, [已验证的公网 IP, ...])；不安全则抛 UnsafeURLError。"""
    try:
        u = urlsplit(str(url or "").strip())
    except Exception:
        raise UnsafeURLError("地址无法解析")
    if u.scheme not in ("http", "https"):
        raise UnsafeURLError("只允许 http/https")
    if u.username or u.password:
        raise UnsafeURLError("地址不能包含用户名或密码")
    host = u.hostname or ""
    if not host:
        raise UnsafeURLError("缺少主机名")
    try:
        port = u.port or (443 if u.scheme == "https" else 80)
    except ValueError:
        raise UnsafeURLError("端口无效")
    try:
        infos = socket.getaddrinfo(host, port, proto=socket.IPPROTO_TCP)
    except Exception:
        raise UnsafeURLError(f"域名解析失败：{host}")
    ips = []
    for info in infos or []:
        ip = str(info[4][0])
        if not is_public_ip(ip):
            raise UnsafeURLError(f"目标是内网/回环地址：{ip}")
        if ip not in ips:
            ips.append(ip)
    if not ips:
        raise UnsafeURLError(f"域名解析为空：{host}")
    return u, ips


def validate_url(url: str):
    """兼容旧调用：返回 (ok, 原因)。"""
    try:
        resolve_public(url)
        return True, ""
    except UnsafeURLError as e:
        return False, str(e)


class _PinnedHTTPConnection(http.client.HTTPConnection):
    def __init__(self, host, port, pinned_ip, timeout=None):
        super().__init__(host, port, timeout=timeout)
        self._pinned_ip = pinned_ip

    def connect(self):
        self.sock = socket.create_connection((self._pinned_ip, self.port), self.timeout)


class _PinnedHTTPSConnection(http.client.HTTPSConnection):
    def __init__(self, host, port, pinned_ip, timeout=None):
        ctx = ssl.create_default_context()
        super().__init__(host, port, timeout=timeout, context=ctx)
        self._pinned_ip = pinned_ip

    def connect(self):
        raw = socket.create_connection((self._pinned_ip, self.port), self.timeout)
        # 证书与 SNI 都按原域名校验；连接本身固定到已验证的公网 IP
        self.sock = self._context.wrap_socket(raw, server_hostname=self.host)


def _open_connection(u, ip, timeout):
    if u.scheme == "https":
        return _PinnedHTTPSConnection(u.hostname, u.port or 443, ip, timeout=timeout)
    return _PinnedHTTPConnection(u.hostname, u.port or 80, ip, timeout=timeout)


def request(method, url, *, headers=None, body=None, timeout=20, max_bytes=2_000_000):
    """安全地发一次 HTTP 请求；不跟重定向。"""
    u, ips = resolve_public(url)
    if isinstance(timeout, (tuple, list)):
        connect_timeout, read_timeout = float(timeout[0]), float(timeout[-1])
    else:
        connect_timeout = read_timeout = float(timeout)
    path = u.path or "/"
    if u.query:
        path += "?" + u.query
    conn = _open_connection(u, ips[0], connect_timeout)
    try:
        conn.connect()
        try:
            if conn.sock is not None:
                conn.sock.settimeout(read_timeout)
        except Exception:
            pass
        hdrs = dict(headers or {})
        conn.request(method, path, body=body, headers=hdrs)
        resp = conn.getresponse()
        raw = resp.read(max_bytes + 1)
        truncated = len(raw) > max_bytes
        raw = raw[:max_bytes]
        return SafeResponse(status_code=resp.status, headers=dict(resp.getheaders()),
                            body=raw, truncated=truncated)
    finally:
        try:
            conn.close()
        except Exception:
            pass


def request_limited(method, url, *, headers=None, body=None, timeout=20,
                    max_bytes=2_000_000, max_redirects=0):
    """带大小上限的安全请求；max_redirects 仅为兼容签名，始终保持 0（不跟跳转）。"""
    return request(method, url, headers=headers, body=body, timeout=timeout,
                   max_bytes=max_bytes)


def post_json(url, payload, *, headers=None, timeout=(10, 40), max_bytes=2_000_000):
    hdrs = dict(headers or {})
    hdrs.setdefault("Content-Type", "application/json")
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    return request("POST", url, headers=hdrs, body=body, timeout=timeout,
                   max_bytes=max_bytes)


def get_bytes(url, *, headers=None, timeout=20, max_bytes=2_000_000):
    """安全下载：返回 (body, content_type)。非 2xx 抛 RuntimeError。"""
    r = request("GET", url, headers=headers, timeout=timeout, max_bytes=max_bytes)
    if not (200 <= r.status_code < 300):
        raise RuntimeError(f"HTTP {r.status_code}")
    if r.truncated:
        raise ResponseTooLarge(f"响应超过 {max_bytes} 字节")
    ct = ""
    for k, v in (r.headers or {}).items():
        if str(k).lower() == "content-type":
            ct = str(v)
            break
    return r.body, ct


def fetch_bytes(url, *, headers=None, timeout=20, max_bytes=2_000_000,
                allowed_types=None):
    """安全下载并校验 Content-Type 白名单（P1-10）。"""
    body, ct = get_bytes(url, headers=headers, timeout=timeout, max_bytes=max_bytes)
    if allowed_types:
        main = str(ct or "").split(";", 1)[0].strip().lower()
        allowed = {str(x).lower() for x in allowed_types}
        # 允许 image/* 通配写法
        wildcards = {a.split("/", 1)[0] for a in allowed if a.endswith("/*")}
        ok = main in allowed or ("/" in main and main.split("/", 1)[0] in wildcards)
        if not ok:
            raise ValueError(f"不支持的 Content-Type: {ct or '空'}")
    return body, ct
