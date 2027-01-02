# -*- coding: utf-8 -*-
"""2027-01-02 审查收尾：插件配置接口对非主人会话隐藏密钥；保存时按原值还原，不误清空。

覆盖：persona 模型/运营商 API Key（object_list.password）、顶层 password 字段、
json 字段里的密钥键、JSON 原文页签保存、以及 /api/bot/<n>/settings 本身不回显密钥。
"""
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WEB = os.path.join(ROOT, "web")
if WEB not in sys.path:
    sys.path.insert(0, WEB)

import web.api as api  # noqa: E402

SCHEMA = {
    "api_key": {"type": "password", "label": "接口密钥", "path": "settings.api_key"},
    "models": {
        "type": "object_list", "label": "模型", "path": "models",
        "item_fields": {
            "id": {"type": "text", "label": "id", "hidden": True},
            "name": {"type": "text", "label": "名称"},
            "url": {"type": "text", "label": "地址"},
            "key": {"type": "password", "label": "API 密钥"},
        },
    },
    "extra": {"type": "json", "label": "附加", "path": "extra"},
}

DEMO_PLUGIN = (
    '"""demo plugin for secret masking tests"""\n'
    '__plugin_name_cn__ = "演示插件"\n'
    '__plugin_name_en__ = "demo"\n'
    '__plugin_version__ = "1.0.0"\n'
    '__plugin_desc__ = "demo"\n'
    '__plugin_author__ = "test"\n'
    '__supported_modes__ = ["napcat"]\n'
    '__required_capabilities__ = []\n'
    "__config_schema__ = " + repr(SCHEMA) + "\n"
    "def handle(event):\n"
    "    return False\n"
)

SECRET_A = "demo-real-api-key-1"
SECRET_B = "demo-real-model-key-2"
SECRET_C = "demo-real-json-token-3"
SECRET_D = "demo-real-app-secret-4"
SECRET_E = "demo-real-napcat-token-5"


class PluginConfigSecretMaskingTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="secret-mask-")
        self.root = self.tmp.name
        os.makedirs(os.path.join(self.root, "plugins"))
        adir = os.path.join(self.root, "accounts", "123456")
        os.makedirs(os.path.join(adir, "data"))
        with open(os.path.join(self.root, "plugins", "demo.py"), "w", encoding="utf-8") as f:
            f.write(DEMO_PLUGIN)
        with open(os.path.join(adir, "config.json"), "w", encoding="utf-8") as f:
            json.dump({"BOT_NAME": "测试", "BOT_QQ": "123456", "MASTER_QQ": ["111"],
                       "ADMIN_QQ": ["222"], "TRANSPORTS": ["napcat"],
                       "ACCESS_TOKEN": SECRET_E, "QQ_APP_SECRET": SECRET_D,
                       "QQ_APP_ID": "app-1"}, f, ensure_ascii=False)
        self.cfg_path = os.path.join(adir, "data", "demo_config.json")
        self.cfg = {
            "settings": {"api_key": SECRET_A},
            "models": [{"id": "m1", "name": "主模型", "url": "https://a.example/v1", "key": SECRET_B}],
            "extra": {"token": SECRET_C, "other": 1},
        }
        with open(self.cfg_path, "w", encoding="utf-8") as f:
            json.dump(self.cfg, f, ensure_ascii=False)
        # 模型测试接口按实例的 persona_config.json 找已保存的模型（服务端查密钥，不回显）
        with open(os.path.join(adir, "data", "persona_config.json"), "w",
                  encoding="utf-8") as f:
            json.dump({"models": [{"id": "m1", "name": "主模型", "key": SECRET_B,
                                   "url": "https://a.example/v1", "protocol": "openai"}]},
                      f, ensure_ascii=False)
        self._old = (api.INSTANCES_ROOT, api.BOTS, api._acct_ctl, api._notify_bot_reload)
        api.INSTANCES_ROOT = self.root
        api.BOTS = {"1": {"name": "测试", "qq": "123456", "dir": adir,
                          "screen": "bot_123456", "master": "111",
                          "platform": "onebot_v11"}}
        api._acct_ctl = lambda req, timeout=8: {"ok": True, "accounts": []}
        api._notify_bot_reload = lambda qq: None
        self.h = {"X-Requested-With": "XMLHttpRequest"}

    def tearDown(self):
        (api.INSTANCES_ROOT, api.BOTS, api._acct_ctl, api._notify_bot_reload) = self._old
        self.tmp.cleanup()

    def _client(self, role):
        c = api.app.test_client()
        with c.session_transaction() as s:
            s["authenticated"] = True
            s["allowed"] = "*"
            s["role"] = role
            s["bot_name"] = "测试"
        return c

    def _schema(self, role):
        r = self._client(role).get("/api/bot/1/plugins/demo/schema", headers=self.h)
        self.assertEqual(r.status_code, 200)
        return r.get_json()["data"]

    def _disk(self):
        with open(self.cfg_path, encoding="utf-8") as f:
            return json.load(f)

    def test_admin_schema_payload_masks_every_secret(self):
        d = self._schema("admin")
        s = json.dumps(d, ensure_ascii=False)
        for sec in (SECRET_A, SECRET_B, SECRET_C):
            self.assertNotIn(sec, s, "管理员会话泄露了密钥")
        self.assertTrue(d.get("masked"))
        by_name = {f["name"]: f for f in d["fields"]}
        self.assertEqual(by_name["api_key"]["value"], api._SECRET_MASK)
        self.assertEqual(by_name["models"]["value"][0]["key"], api._SECRET_MASK)
        self.assertEqual(by_name["models"]["value"][0]["name"], "主模型")
        self.assertEqual(by_name["extra"]["value"]["token"], api._SECRET_MASK)
        self.assertEqual(by_name["extra"]["value"]["other"], 1)
        # values / flat 这两个旁路也必须已掩码
        self.assertEqual(d["values"]["models"][0]["key"], api._SECRET_MASK)
        flat = d["flat"]
        secret_flat = [k for k, v in flat.items() if v in (SECRET_A, SECRET_B, SECRET_C)]
        self.assertEqual(secret_flat, [])

    def test_master_schema_payload_can_see_real_values(self):
        d = self._schema("master")
        s = json.dumps(d, ensure_ascii=False)
        for sec in (SECRET_A, SECRET_B, SECRET_C):
            self.assertIn(sec, s)
        self.assertFalse(d.get("masked"))

    def test_admin_save_keeps_masked_secrets(self):
        c = self._client("admin")
        cfg = {
            "api_key": api._SECRET_MASK,
            "models": [{"id": "m1", "name": "改名了", "url": "https://a.example/v1",
                        "key": api._SECRET_MASK}],
            "extra": {"token": api._SECRET_MASK, "other": 2},
        }
        r = c.post("/api/bot/1/config", json={"plugin": "demo", "cfg": cfg, "raw": False},
                   headers=self.h)
        self.assertTrue(r.get_json()["ok"], r.get_data(as_text=True))
        disk = self._disk()
        self.assertEqual(disk["settings"]["api_key"], SECRET_A)
        self.assertEqual(disk["models"][0]["key"], SECRET_B)
        self.assertEqual(disk["models"][0]["name"], "改名了")
        self.assertEqual(disk["extra"]["token"], SECRET_C)
        self.assertEqual(disk["extra"]["other"], 2)

    def test_admin_can_set_a_new_secret_explicitly(self):
        c = self._client("admin")
        cfg = {
            "api_key": "demo-new-api-key-9",
            "models": [{"id": "m1", "name": "主模型", "url": "https://a.example/v1",
                        "key": "demo-new-model-key-9"}],
            "extra": {"token": api._SECRET_MASK, "other": 1},
        }
        r = c.post("/api/bot/1/config", json={"plugin": "demo", "cfg": cfg, "raw": False},
                   headers=self.h)
        self.assertTrue(r.get_json()["ok"], r.get_data(as_text=True))
        disk = self._disk()
        self.assertEqual(disk["settings"]["api_key"], "demo-new-api-key-9")
        self.assertEqual(disk["models"][0]["key"], "demo-new-model-key-9")
        self.assertEqual(disk["extra"]["token"], SECRET_C)      # 没改的 json 密钥仍保留

    def test_admin_save_raw_json_keeps_secrets(self):
        c = self._client("admin")
        raw_cfg = {
            "settings": {"api_key": api._SECRET_MASK},
            "models": [{"id": "m1", "name": "主模型", "url": "https://a.example/v1",
                        "key": api._SECRET_MASK}],
            "extra": {"token": api._SECRET_MASK, "other": 3},
        }
        r = c.post("/api/bot/1/config", json={"plugin": "demo", "cfg": raw_cfg, "raw": True},
                   headers=self.h)
        self.assertTrue(r.get_json()["ok"], r.get_data(as_text=True))
        disk = self._disk()
        self.assertEqual(disk["settings"]["api_key"], SECRET_A)
        self.assertEqual(disk["models"][0]["key"], SECRET_B)
        self.assertEqual(disk["extra"]["token"], SECRET_C)
        self.assertEqual(disk["extra"]["other"], 3)

    def test_bot_settings_endpoint_never_returns_secrets(self):
        for role in ("admin", "master"):
            r = self._client(role).get("/api/bot/1/settings", headers=self.h)
            s = json.dumps(r.get_json(), ensure_ascii=False)
            self.assertNotIn(SECRET_D, s)
            self.assertNotIn(SECRET_E, s)
            d = r.get_json()["data"]
            self.assertTrue(d["official"]["has_secret"])
            self.assertNotIn("app_secret", d["official"])

    def test_model_test_falls_back_to_stored_key_for_admin(self):
        c = self._client("admin")
        seen = {}

        def fake_safe(endpoint):
            seen["endpoint"] = endpoint
            return False, "stub-unsafe"

        with mock.patch.object(api, "_url_is_safe_outbound", side_effect=fake_safe):
            r = c.post("/api/bot/1/model-test",
                       json={"name": "主模型", "model": "m", "url": "", "key": ""},
                       headers=self.h)
        body = r.get_json()
        self.assertFalse(body["ok"])
        err = (body.get("data") or {}).get("error") or body.get("error") or ""
        self.assertNotIn("没填 API 密钥", err)
        self.assertNotIn("没填「调用地址」", err)
        self.assertIn("地址不安全", err)
        self.assertIn("a.example", seen.get("endpoint", ""))


if __name__ == "__main__":
    unittest.main()
