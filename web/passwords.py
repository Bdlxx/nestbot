"""面板口令哈希（2026-12-04）。

原来 `web/api.py::_verify_password` 是「明文 或 MD5」直接比对：`/etc/mybot-panel/config.json`
一旦泄露就等于全量口令泄露，而且 MD5 对现代 GPU 等于没有。

现在用标准库的 PBKDF2-HMAC-SHA256（每口令独立盐）：
    存储格式 `pbkdf2_sha256$<iterations>$<salt_hex>$<hash_hex>`
不引 bcrypt/argon2 是因为本仓刻意只依赖 websocket-client / requests / flask，
不为一个哈希多一个二进制扩展依赖（部署机是裸 python3 + venv）。

兼容策略（不锁死人）：
- 校验时若命中**旧格式**（明文或 MD5），调用方负责立即改写成新格式并落盘；
- 这样"泄露即可用"的窗口从"永久"缩到"改密/登录之前"，且不需要用户记新密码。
"""

from __future__ import annotations

import hashlib
import hmac
import secrets

ALGO = "pbkdf2_sha256"
ITERATIONS = 200_000
SALT_BYTES = 16


def hash_password(password: str, *, iterations: int = ITERATIONS,
                  salt: bytes | None = None) -> str:
    """生成 `pbkdf2_sha256$iter$salt$hash`；salt 省略时随机。"""
    pwd = str(password or "")
    salt = salt or secrets.token_bytes(SALT_BYTES)
    dk = hashlib.pbkdf2_hmac("sha256", pwd.encode("utf-8"), salt, int(iterations))
    return f"{ALGO}${int(iterations)}${salt.hex()}${dk.hex()}"


def is_current(stored: str) -> bool:
    """存储值是不是当前格式（新格式才走 verify_password）。"""
    return isinstance(stored, str) and stored.startswith(ALGO + "$")


def verify_password(password: str, stored: str) -> bool:
    """校验当前格式口令；格式不对一律 False（旧格式由调用方单独判定）。"""
    if not is_current(stored):
        return False
    try:
        _algo, it, salt_hex, hash_hex = str(stored).split("$", 3)
        dk = hashlib.pbkdf2_hmac("sha256", str(password or "").encode("utf-8"),
                                 bytes.fromhex(salt_hex), int(it))
        return hmac.compare_digest(dk.hex(), hash_hex)
    except Exception:
        return False


def legacy_match(password: str, stored_key: str) -> str:
    """旧格式匹配：返回 ""（不匹配）/ "plain" / "md5"。

    仅供登录时**迁移用**：命中后调用方必须立刻把该条目换成 `hash_password()` 结果。
    """
    pwd = str(password or "")
    key = str(stored_key or "")
    if not key:
        return ""
    if hmac.compare_digest(key, pwd):
        return "plain"
    if hmac.compare_digest(key, hashlib.md5(pwd.encode("utf-8")).hexdigest()):
        return "md5"
    return ""
