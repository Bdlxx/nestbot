"""面板安全基线（2026-12-04，对应审查 S0-6 / S0-7 / S2-2 / S2-3 / S2-4 / S2-1）。

覆盖：
- 口令：PBKDF2 哈希/校验；旧格式（明文、MD5）仍能登录但会当场升级并从配置里清掉；
- secret_key：缺失/过短时 `_require_secret_key()` 返回 False（启动入口据此拒绝起）；
- `/api/bots`：未登录不回 `dir` / `screen`；
- 静态路由：`/api.py`、`__pycache__`、`.json` 一律 404；
- CSRF：同源精确匹配，`bdlxx.com.evil.tld` 不再放行；
- 设置接口：admin 会话不能改主人列表 / AppSecret。

跑法：python -m unittest tests.test_panel_security -v
"""

import os
import sys
import time
import unittest

_WEB = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "web")
if _WEB not in sys.path:
    sys.path.insert(0, _WEB)

import passwords as pw                       # noqa: E402
import api as panel_api                      # noqa: E402


class PasswordHashTest(unittest.TestCase):
    def test_roundtrip(self):
        h = pw.hash_password("s3cret")
        self.assertTrue(h.startswith("pbkdf2_sha256$"))
        self.assertTrue(pw.is_current(h))
        self.assertTrue(pw.verify_password("s3cret", h))
        self.assertFalse(pw.verify_password("s3cret ", h))
        self.assertFalse(pw.verify_password("", h))

    def test_same_password_different_salt(self):
        self.assertNotEqual(pw.hash_password("x"), pw.hash_password("x"))

    def test_legacy_match(self):
        import hashlib

        self.assertEqual("plain", pw.legacy_match("abc", "abc"))
        self.assertEqual("md5", pw.legacy_match("abc", hashlib.md5(b"abc").hexdigest()))
        self.assertEqual("", pw.legacy_match("abc", "nope"))
        self.assertEqual("", pw.legacy_match("", ""))
        self.assertFalse(pw.is_current("abc"))
        self.assertFalse(pw.verify_password("abc", "abc"))   # 旧格式不走 verify_password


class VerifyUpgradeTest(unittest.TestCase):
    """登录命中旧格式 → 立刻换成 PBKDF2（不锁死用户，也不留明文）。"""

    def setUp(self):
        self._orig_passwords = panel_api.PASSWORDS
        self._orig_save = panel_api._save_auth_config
        self._orig_load = panel_api.load_auth_config
        self.saved = []
        config = {"passwords": {}, "secret_key": "x" * 40}
        panel_api.load_auth_config = lambda: {
            "passwords": dict(config["passwords"]), "secret_key": "x" * 40}
        panel_api._save_auth_config = lambda d: (self.saved.append(dict(d)), True)[1]
        self._config = config

    def tearDown(self):
        panel_api.PASSWORDS = self._orig_passwords
        panel_api._save_auth_config = self._orig_save
        panel_api.load_auth_config = self._orig_load

    def test_plain_login_upgrades(self):
        panel_api.PASSWORDS = {"hunter2": "依星"}
        self._config["passwords"] = {"hunter2": "依星"}
        ok, name = panel_api._verify_password("hunter2")
        self.assertTrue(ok)
        self.assertEqual("依星", name)
        self.assertTrue(self.saved, "升级后应写回配置")
        new_pw = self.saved[0]["passwords"]
        self.assertNotIn("hunter2", new_pw, "明文条目必须被清掉")
        (only_key,) = new_pw.keys()
        self.assertTrue(pw.is_current(only_key))
        self.assertEqual("依星", new_pw[only_key])

    def test_md5_login_upgrades(self):
        import hashlib

        md5 = hashlib.md5(b"pw123").hexdigest()
        panel_api.PASSWORDS = {md5: "羽笙"}
        self._config["passwords"] = {md5: "羽笙"}
        self.assertTrue(panel_api._verify_password("pw123")[0])
        self.assertNotIn(md5, self.saved[0]["passwords"])

    def test_new_format_login_does_not_rewrite(self):
        h = pw.hash_password("fresh")
        panel_api.PASSWORDS = {h: "凛紫"}
        self.assertTrue(panel_api._verify_password("fresh")[0])
        self.assertEqual([], self.saved, "新格式不该触发写盘")

    def test_wrong_password(self):
        panel_api.PASSWORDS = {pw.hash_password("right"): "依星"}
        self.assertEqual((False, None), panel_api._verify_password("wrong"))


class SecretKeyTest(unittest.TestCase):
    def setUp(self):
        self._missing = panel_api._SECRET_KEY_MISSING
        self._key = panel_api._SECRET_KEY

    def tearDown(self):
        panel_api._SECRET_KEY_MISSING = self._missing
        panel_api._SECRET_KEY = self._key

    def test_missing_refuses(self):
        panel_api._SECRET_KEY_MISSING = True
        panel_api._SECRET_KEY = ""
        self.assertFalse(panel_api._require_secret_key())

    def test_short_refuses(self):
        panel_api._SECRET_KEY_MISSING = False
        panel_api._SECRET_KEY = "short"
        self.assertFalse(panel_api._require_secret_key())

    def test_ok(self):
        panel_api._SECRET_KEY_MISSING = False
        panel_api._SECRET_KEY = "z" * 48
        self.assertTrue(panel_api._require_secret_key())


class StaticRouteTest(unittest.TestCase):
    def test_source_files_blocked(self):
        for bad in ("api.py", "config_schema.py", "passwords.py",
                    "__pycache__/api.cpython-312.pyc", "panel/../../api.py",
                    "x.json", "README.md", "run.sh"):
            self.assertFalse(panel_api._static_allowed(bad), bad)

    def test_assets_allowed(self):
        for ok in ("index.html", "panel/panel.js", "panel/panel.css",
                   "panel/covers/avatar_1.jpg", "favicon.ico"):
            self.assertTrue(panel_api._static_allowed(ok), ok)

    def test_client_404_for_source(self):
        client = panel_api.app.test_client()
        self.assertEqual(404, client.get("/api.py").status_code)
        self.assertEqual(404, client.get("/passwords.py").status_code)


class CsrfOriginTest(unittest.TestCase):
    def _ok(self, origin=None, referer=None, host="bot.bdlxx.com"):
        headers = {"Host": host}
        if origin:
            headers["Origin"] = origin
        if referer:
            headers["Referer"] = referer
        with panel_api.app.test_request_context("/", headers=headers):
            return panel_api._same_origin_ok()

    def test_same_origin_allowed(self):
        self.assertTrue(self._ok(origin="https://bot.bdlxx.com"))
        self.assertTrue(self._ok(referer="https://bot.bdlxx.com/panel/?x=1#h"))

    def test_suffix_attack_blocked(self):
        self.assertFalse(self._ok(origin="https://bdlxx.com.evil.tld"))
        self.assertFalse(self._ok(origin="https://evil-bdlxx.com"))
        self.assertFalse(self._ok(origin="https://bot.bdlxx.com.evil.tld"))

    def test_no_headers_blocked(self):
        self.assertFalse(self._ok())

    def test_configured_extra_origin_allowed(self):
        old = panel_api.auth_config
        panel_api.auth_config = dict(old or {})
        panel_api.auth_config["allowed_origins"] = ["https://panel.example.com"]
        try:
            self.assertTrue(self._ok(origin="https://panel.example.com"))
        finally:
            panel_api.auth_config = old


class BotsEndpointTest(unittest.TestCase):
    def setUp(self):
        self._bots = panel_api.BOTS
        self._proc = panel_api._bot_proc
        panel_api.BOTS = {"740979632": {
            "name": "依星", "qq": "740979632", "dir": "/root/botnest/740979632",
            "screen": "bot_740979632", "platform": "onebot_v11"}}
        panel_api._bot_proc = lambda _b: (True, "123", 10)
        self.client = panel_api.app.test_client()

    def tearDown(self):
        panel_api.BOTS = self._bots
        panel_api._bot_proc = self._proc

    def test_anonymous_gets_no_paths(self):
        data = self.client.get("/api/bots").get_json()
        item = data["bots"][0]
        self.assertNotIn("dir", item)
        self.assertNotIn("screen", item)
        self.assertIn("name", item)
        self.assertIn("running", item)

    def test_logged_in_keeps_paths(self):
        with self.client.session_transaction() as s:
            s["authenticated"] = True
            s["exp"] = time.time() + 600
            s["role"] = "master"
            s["allowed"] = "*"
        item = self.client.get("/api/bots").get_json()["bots"][0]
        self.assertIn("dir", item)


class SettingsRoleTest(unittest.TestCase):
    def setUp(self):
        self._bots = panel_api.BOTS
        panel_api.BOTS = {"740979632": {
            "name": "依星", "qq": "740979632", "dir": "/nonexistent",
            "screen": "bot_740979632", "platform": "onebot_v11"}}

    def tearDown(self):
        panel_api.BOTS = self._bots

    def _post(self, payload, role):
        with panel_api.app.test_request_context(
                "/api/bot/740979632/settings", method="POST", json=payload):
            panel_api.session["authenticated"] = True
            panel_api.session["exp"] = time.time() + 600
            panel_api.session["role"] = role
            panel_api.session["allowed"] = "*"
            return panel_api.bot_settings.__wrapped__("740979632")

    def test_admin_cannot_change_master(self):
        rv = self._post({"master": ["740979632"]}, role="admin")
        self.assertEqual(403, rv[1] if isinstance(rv, tuple) else 200)
        body = rv[0].get_json() if isinstance(rv, tuple) else rv.get_json()
        self.assertFalse(body["ok"])

    def test_admin_cannot_change_secret(self):
        rv = self._post({"official_secret": "x" * 20}, role="admin")
        self.assertEqual(403, rv[1])

    def test_admin_can_change_admins(self):
        rv = self._post({"admins": ["123456"]}, role="admin")
        status = rv[1] if isinstance(rv, tuple) else 200
        self.assertNotEqual(403, status)


if __name__ == "__main__":
    unittest.main()
