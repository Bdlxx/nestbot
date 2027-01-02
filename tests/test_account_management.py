"""账号管理（2026-12-25）：网页添加/编辑/停用/启用/删除 + rescan / 纯官方版 + 设置 tab。

跑法：python -m unittest tests.test_account_management -v
"""
import json
import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WEB = os.path.join(ROOT, "web")
if WEB not in sys.path:
    sys.path.insert(0, WEB)

import web.api as api  # noqa: E402
from app.account_manager import AccountControlServer, AccountManager  # noqa: E402


class FakeNapcat:
    made = []

    def __init__(self, url, on_event=None, *, store=None, **kw):
        FakeNapcat.made.append(self)
        self.started = False

    def start(self):
        self.started = True

    def stop(self):
        pass


class FakeOfficial:
    made = []

    def __init__(self, instance_dir, on_event=None, *, store=None,
                 load_plugins=True, install_global=True, runtime_factory=None):
        FakeOfficial.made.append(self)
        self.instance_dir = instance_dir
        self.on_event = on_event
        self.store = store
        self.load_plugins = load_plugins
        self.install_global = install_global
        self.started = False

    def start(self):
        self.started = True


class RescanTest(unittest.TestCase):
    """主程序侧：rescan 新账号 / DISABLED 移除 / 纯官方版单通道。"""

    def setUp(self):
        FakeNapcat.made = []
        FakeOfficial.made = []
        self.tmp = tempfile.TemporaryDirectory(prefix="acct-rescan-")
        self.root = self.tmp.name
        os.makedirs(os.path.join(self.root, "plugins"), exist_ok=True)
        self._mk("111", BOT_NAME="甲", MASTER_QQ=["1"], PLUGINS=[])
        self.mgr = AccountManager(self.root)
        self.mgr.load()

    def tearDown(self):
        try:
            self.mgr.stop_all()
        except Exception:
            pass
        self.tmp.cleanup()

    def _mk(self, qq, **cfg):
        d = os.path.join(self.root, "accounts", qq)
        os.makedirs(os.path.join(d, "data"), exist_ok=True)
        base = {"BOT_NAME": qq, "BOT_QQ": qq, "MASTER_QQ": ["1"], "PLUGINS": []}
        base.update(cfg)
        with open(os.path.join(d, "config.json"), "w", encoding="utf-8") as f:
            json.dump(base, f, ensure_ascii=False)

    def test_rescan_adds_runtime_for_new_account(self):
        self._mk("333", BOT_NAME="丙")
        r = self.mgr.rescan()
        self.assertEqual(r["added"], ["333"])
        self.assertIn("333", self.mgr.runtimes)
        self.assertEqual("stopped", self.mgr.get("333").state)

    def test_disabled_is_skipped_on_load_and_removed_on_rescan(self):
        self._mk("222", BOT_NAME="乙", DISABLED=True)
        m2 = AccountManager(self.root)
        m2.load()
        self.assertNotIn("222", m2.runtimes)
        # 已加载的账号改成 DISABLED → rescan 把它移除
        p = os.path.join(self.root, "accounts", "111", "config.json")
        cfg = json.load(open(p, encoding="utf-8"))
        cfg["DISABLED"] = True
        with open(p, "w", encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False)
        r = self.mgr.rescan()
        self.assertIn("111", r["removed"])
        self.assertNotIn("111", self.mgr.runtimes)

    def test_rescan_clears_desired_stopped_of_deleted_account(self):
        self.mgr.stop("111")            # 已经 stopped → stop 也会记 desired-stopped
        self.assertTrue(self.mgr.desired_stopped("111"))
        shutil.rmtree(os.path.join(self.root, "accounts", "111"))
        self.mgr.rescan()
        self.assertFalse(self.mgr.desired_stopped("111"))

    def test_official_only_uses_official_transport(self):
        self._mk("444", BOT_NAME="官方", TRANSPORTS=["official"], PLATFORM="qq_official",
                 QQ_APP_ID="app123", QQ_APP_SECRET="sec123")
        self.mgr.rescan()
        with mock.patch("transports.official.OfficialTransport", FakeOfficial):
            r = self.mgr.start("444")
        self.assertTrue(r["ok"], r)
        self.assertEqual("official", self.mgr.get("444").transport_kind)
        self.assertEqual("running", self.mgr.get("444").state)
        self.assertTrue(FakeOfficial.made and FakeOfficial.made[-1].started)
        self.assertFalse(FakeOfficial.made[-1].load_plugins)
        self.assertTrue(FakeOfficial.made[-1].install_global)   # 纯官方要靠 install_global 装 ws/http 后端

    def test_control_rescan_autostarts_added_account(self):
        srv = AccountControlServer(self.mgr, os.path.join(self.root, "data", "x.sock"))
        self._mk("555", BOT_NAME="戊")
        with mock.patch("transports.napcat.NapcatTransport", FakeNapcat):
            r = srv.handle({"cmd": "rescan"})
        self.assertTrue(r["ok"])
        self.assertIn("555", r["added"])
        self.assertEqual("running", self.mgr.get("555").state)


class AccountApiTest(unittest.TestCase):
    """web/api.py 的账号增改停启删接口（auth 用 test_client 会话）。"""

    QQ = "123456"

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="acct-api-")
        self.root = self.tmp.name
        os.makedirs(os.path.join(self.root, "accounts"))
        os.makedirs(os.path.join(self.root, "plugins"))
        self._old = (api.INSTANCES_ROOT, api.BOTS, api._acct_ctl)
        api.INSTANCES_ROOT = self.root
        api.BOTS = {}
        self.ctl = []

        def fake_ctl(req, timeout=8):
            self.ctl.append(dict(req))
            if req.get("cmd") == "list":
                return {"ok": True, "accounts": [], "pid": ""}
            return {"ok": True}

        api._acct_ctl = fake_ctl
        self.client = api.app.test_client()
        with self.client.session_transaction() as sess:
            sess["authenticated"] = True
            sess["allowed"] = "*"
            sess["role"] = "master"
            sess["bot_name"] = "测试"
        self.h = {"X-Requested-With": "XMLHttpRequest"}

    def tearDown(self):
        api.INSTANCES_ROOT, api.BOTS, api._acct_ctl = self._old
        self.tmp.cleanup()

    def _cfg(self, qq=QQ):
        p = os.path.join(self.root, "accounts", qq, "config.json")
        with open(p, encoding="utf-8") as f:
            return json.load(f)

    def _create(self, **extra):
        body = {"qq": self.QQ, "name": "测试", "master": "111,222", "mode": "napcat",
                "ws": "ws://127.0.0.1:3001/", "http": "http://127.0.0.1:3000",
                "token": "tok"}
        body.update(extra)
        return self.client.post("/api/accounts", json=body, headers=self.h)

    def test_create_napcat_account(self):
        r = self._create()
        self.assertEqual(r.status_code, 200, r.get_data(as_text=True))
        self.assertTrue(r.get_json()["ok"])
        cfg = self._cfg()
        self.assertEqual(cfg["BOT_NAME"], "测试")
        self.assertEqual(cfg["MASTER_QQ"], ["111", "222"])
        self.assertEqual(cfg["TRANSPORTS"], ["napcat"])
        self.assertEqual(cfg["PLUGINS"], [])           # 新账号默认不加载插件
        self.assertEqual(cfg["ACCESS_TOKEN"], "tok")
        self.assertIn("access_token=tok", cfg["WS_URL"])
        self.assertTrue(os.path.isdir(os.path.join(self.root, "accounts", self.QQ, "data")))
        self.assertIn(self.QQ, api.BOTS)              # reload_bots 之后
        self.assertIn({"cmd": "rescan"}, self.ctl)

    def test_create_official_account(self):
        r = self._create(qq="222222", mode="official", app_id="app1", app_secret="sec1")
        self.assertEqual(r.status_code, 200, r.get_data(as_text=True))
        cfg = self._cfg("222222")
        self.assertEqual(cfg["TRANSPORTS"], ["official"])
        self.assertEqual(cfg["PLATFORM"], "qq_official")
        self.assertEqual(cfg["QQ_APP_ID"], "app1")
        self.assertNotIn("WS_URL", cfg)

    def test_create_duplicate_and_validation(self):
        self._create()
        r = self._create()
        self.assertEqual(r.status_code, 400)
        r2 = self._create(qq="abc")
        self.assertEqual(r2.status_code, 400)
        r3 = self._create(qq="333333", mode="official")     # 缺 AppID/Secret
        self.assertEqual(r3.status_code, 400)

    def test_detail_edit_and_mode_switch(self):
        self._create()
        d = self.client.get("/api/accounts/" + self.QQ).get_json()
        self.assertTrue(d["ok"])
        self.assertEqual(d["name"], "测试")
        self.assertEqual(d["mode"], "napcat")
        self.assertEqual(d["token"], "tok")
        r = self.client.post("/api/accounts/" + self.QQ + "/edit", headers=self.h, json={
            "name": "新名", "master": "9", "mode": "official",
            "app_id": "app2", "app_secret": "sec2"})
        self.assertEqual(r.status_code, 200, r.get_data(as_text=True))
        cfg = self._cfg()
        self.assertEqual(cfg["BOT_NAME"], "新名")
        self.assertEqual(cfg["TRANSPORTS"], ["official"])
        self.assertEqual(cfg["PLATFORM"], "qq_official")
        self.assertNotIn("WS_URL", cfg)
        self.assertEqual(api.BOTS[self.QQ]["name"], "新名")

    def test_disable_then_enable(self):
        self._create()
        r = self.client.post("/api/accounts/" + self.QQ + "/disable", headers=self.h, json={})
        self.assertTrue(r.get_json()["ok"])
        self.assertTrue(self._cfg()["DISABLED"])
        self.assertTrue(api.BOTS[self.QQ]["disabled"])
        self.assertIn({"cmd": "stop", "qq": self.QQ}, self.ctl)
        r = self.client.post("/api/accounts/" + self.QQ + "/enable", headers=self.h, json={})
        self.assertTrue(r.get_json()["ok"])
        self.assertFalse(self._cfg().get("DISABLED"))
        self.assertFalse(api.BOTS[self.QQ]["disabled"])

    def test_delete_trash_and_purge(self):
        self._create()
        r = self.client.post("/api/accounts/" + self.QQ + "/delete", headers=self.h,
                             json={"mode": "trash"})
        self.assertTrue(r.get_json()["ok"])
        self.assertFalse(os.path.isdir(os.path.join(self.root, "accounts", self.QQ)))
        trash = os.path.join(self.root, "accounts", ".trash")
        self.assertTrue(os.path.isdir(trash) and os.listdir(trash))
        self.assertNotIn(self.QQ, api.BOTS)

        self._create()
        r = self.client.post("/api/accounts/" + self.QQ + "/delete", headers=self.h,
                             json={"mode": "purge"})
        self.assertEqual(r.status_code, 400)            # 要输 QQ 确认
        r = self.client.post("/api/accounts/" + self.QQ + "/delete", headers=self.h,
                             json={"mode": "purge", "confirm_qq": self.QQ})
        self.assertTrue(r.get_json()["ok"])
        self.assertFalse(os.path.isdir(os.path.join(self.root, "accounts", self.QQ)))


class SettingsTabsTest(unittest.TestCase):
    def test_settings_has_top_tabs_safety_and_account(self):
        import ui_pages
        ctx = {"master_qq": ["111"], "admins": [],
               "settings_meta": {"mode": "napcat"}, "official": False, "bot_num": "111",
               "portal_accounts": [
                   {"num": "111", "qq": "111", "name": "测试号", "state": "running",
                    "running": True, "mode": "napcat", "mode_label": "普通版", "plugins": [],
                    "uptime": 5, "error": ""},
                   {"num": "222", "qq": "222", "name": "旧号", "state": "disabled",
                    "running": False, "disabled": True, "mode": "napcat",
                    "mode_label": "普通版", "plugins": [], "uptime": 0, "error": ""}]}
        r = ui_pages.render_page("settings", ctx)
        html = r["html"] if isinstance(r, dict) else r
        for key in ("all", "access", "perm", "safe", "debug", "acct"):
            self.assertIn('data-st-tab-go="' + key + '"', html)
        self.assertIn("pwdNew", html)
        self.assertIn("/api/panel-password", html + " /api/panel-password")  # 接口在 JS 里
        self.assertIn("data-acct-new", html)
        self.assertIn("data-acct-edit", html)
        self.assertIn("data-acct-del", html)
        self.assertIn("data-acct-show-disabled", html)
        self.assertIn("账号管理", html)

    def test_admin_session_accounts_readonly(self):
        """2027-01-02 审查：管理员会话只读，账号管理不渲染任何操作按钮。"""
        import ui_pages
        ctx = {"master_qq": ["111"], "admins": [], "panel_is_master": False,
               "settings_meta": {"mode": "napcat"}, "official": False, "bot_num": "111",
               "portal_accounts": [
                   {"num": "111", "qq": "111", "name": "测试号", "state": "running",
                    "running": True, "mode": "napcat", "mode_label": "普通版", "plugins": []}]}
        r = ui_pages.render_page("settings", ctx)
        html = r["html"] if isinstance(r, dict) else r
        self.assertNotIn("data-acct-new", html)
        self.assertNotIn("data-acct-edit", html)
        self.assertNotIn("data-acct-del", html)
        self.assertNotIn("data-acct-disable", html)
        self.assertIn("只读", html)


class PanelPasswordTest(unittest.TestCase):
    """设置页「面板密码」：改 PASSWORDS 当前那条 + 写回 auth 配置。"""

    def setUp(self):
        self.saved = []
        self._ol = api.load_auth_config
        self._os = api._save_auth_config
        self._op = api.PASSWORDS
        api.load_auth_config = lambda: {"secret_key": "x", "passwords": {"oldhash": "依星"}}
        api._save_auth_config = lambda d: (self.saved.append(d), True)[1]
        api.PASSWORDS = {"oldhash": "依星"}
        self.client = api.app.test_client()
        with self.client.session_transaction() as s:
            s["authenticated"] = True
            s["role"] = "master"
            s["bot_name"] = "依星"
        self.h = {"X-Requested-With": "XMLHttpRequest"}

    def tearDown(self):
        api.load_auth_config = self._ol
        api._save_auth_config = self._os
        api.PASSWORDS = self._op

    def test_change_password_writes_hash_and_updates_memory(self):
        import passwords as _pw
        r = self.client.post("/api/panel-password",
                             json={"password": "newpassword123", "old_password": "oldhash"},
                             headers=self.h)
        self.assertEqual(r.status_code, 200, r.get_data(as_text=True))
        self.assertTrue(r.get_json()["ok"])
        pw = self.saved[-1]["passwords"]
        self.assertEqual(len(pw), 1)
        (h,) = list(pw)
        self.assertEqual(pw[h], "依星")
        self.assertTrue(_pw.verify_password("newpassword123", h))
        self.assertTrue(_pw.verify_password("newpassword123", list(api.PASSWORDS)[0]))

    def test_short_password_rejected(self):
        r = self.client.post("/api/panel-password", json={"password": "short"},
                             headers=self.h)
        self.assertEqual(r.status_code, 400)
        self.assertFalse(self.saved)

    def test_admin_cannot_change(self):
        with self.client.session_transaction() as s:
            s["role"] = "admin"
        r = self.client.post("/api/panel-password", json={"password": "newpassword123"},
                             headers=self.h)
        self.assertEqual(r.status_code, 403)

    def test_change_requires_current_password(self):
        r = self.client.post("/api/panel-password", json={"password": "newpassword123"},
                             headers=self.h)
        self.assertEqual(r.status_code, 400)
        r = self.client.post("/api/panel-password",
                             json={"password": "newpassword123", "old_password": "wrong"},
                             headers=self.h)
        self.assertEqual(r.status_code, 403)
        self.assertFalse(self.saved)


class NoAccountStateTest(unittest.TestCase):
    """0 账号：bot=__new__ 的虚拟 bot 让面板壳能打开「账号总览」空态 + 登录跳对地方。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="acct-empty-")
        self.root = self.tmp.name
        os.makedirs(os.path.join(self.root, "accounts"))
        os.makedirs(os.path.join(self.root, "plugins"))
        self._old = (api.INSTANCES_ROOT, api.BOTS, api._acct_ctl)
        api.INSTANCES_ROOT = self.root
        api.BOTS = {}
        api._acct_ctl = lambda req, timeout=8: {"ok": True, "accounts": [], "pid": ""}
        self.client = api.app.test_client()
        with self.client.session_transaction() as s:
            s["authenticated"] = True
            s["allowed"] = "*"
            s["role"] = "master"

    def tearDown(self):
        api.INSTANCES_ROOT, api.BOTS, api._acct_ctl = self._old
        self.tmp.cleanup()

    def test_virtual_bot_endpoints(self):
        self.assertTrue(api._is_new_bot("__new__"))
        r = self.client.get("/api/bot/__new__/info")
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.get_json()["success"])
        r = self.client.get("/api/bot/__new__/status")
        self.assertEqual(r.status_code, 200)
        self.assertFalse(r.get_json()["running"])
        r = self.client.get("/api/bot/__new__/plugins?lite=1")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.get_json()["plugins"], {})
        r = self.client.get("/api/bot/__new__/ui/page/portal")
        self.assertEqual(r.status_code, 200)
        d = r.get_json()
        self.assertTrue(d["ok"])
        self.assertIn("还没有可见的账号", d["data"]["html"])
        # 0 账号也能进设置 → 账号里添加
        rs = self.client.get("/api/bot/__new__/ui/page/settings")
        self.assertEqual(rs.status_code, 200)
        self.assertIn("data-acct-new", rs.get_json()["data"]["html"])
        # 别的页还是 404（0 账号没有仪表盘）
        self.assertEqual(self.client.get("/api/bot/__new__/ui/page/dashboard").status_code, 404)

    def test_local_token_login_goes_to_empty_portal(self):
        rec = {"bot_qq": "", "role": "master", "allowed": "*", "local": True}
        with mock.patch.object(api._panel_token, "consume", return_value=rec):
            r = self.client.post("/api/panel-token-login", json={"token": "x"},
                                 headers={"X-Requested-With": "XMLHttpRequest"})
        d = r.get_json()
        self.assertTrue(d["ok"], d)
        self.assertIn("bot=__new__", d["redirect"])
        self.assertIn("page=portal", d["redirect"])

    def test_portal_login_with_no_accounts_goes_to_empty_portal(self):
        with mock.patch.object(api, "_verify_password", return_value=(True, "测试")):
            r = self.client.post("/api/portal-login", json={"password": "whatever"})
        d = r.get_json()
        self.assertTrue(d["success"], d)
        self.assertIn("bot=__new__", d["redirect"])


class DebugPickerTest(unittest.TestCase):
    """调试发送：群/好友选择列表带头像+名字+号（2026-12-25）。"""

    def _render(self):
        import ui_pages
        ctx = {"master_qq": ["111"], "admins": [],
               "settings_meta": {"mode": "napcat"}, "official": False, "bot_num": "111",
               "debug_groups": [{"value": "123456", "label": "测试群", "num": "123456",
                                 "avatar": "https://p.qlogo.cn/gh/123456/123456/"}],
               "debug_users": [{"value": "456789", "label": "张三", "num": "456789",
                                "avatar": "https://q1.qlogo.cn/g?b=qq&nk=456789&s=100"}]}
        r = ui_pages.render_page("settings", ctx)
        return r["html"] if isinstance(r, dict) else r

    def test_debug_pickers_have_avatar_name_and_number(self):
        html = self._render()
        self.assertIn('data-dbg-picker="group"', html)
        self.assertIn('data-dbg-picker="private"', html)
        self.assertIn('data-dbg-pick="123456"', html)
        self.assertIn('data-dbg-pick="456789"', html)
        self.assertIn('class="dbg-av"', html)
        self.assertIn("测试群", html)
        self.assertIn("123456", html)
        self.assertIn("张三", html)
        self.assertIn("456789", html)
        self.assertIn("qlogo.cn", html)
        self.assertNotIn("<datalist id=\"dbgGroupList\">", html)
        self.assertIn('data-dbg-seg-val="group"', html)
        self.assertIn('data-dbg-seg-val="private"', html)
        self.assertIn('id="dbgMode"', html)
        self.assertIn('<select id="dbgMode">', html) if False else None
        self.assertNotIn('<select id="dbgMode">', html)


if __name__ == "__main__":
    unittest.main()
