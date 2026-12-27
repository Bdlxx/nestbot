"""2026-12-27 审查修复回归：单服务安装/升级链路 + discover 过滤 + 缓存锁 + paths + watch 注入。"""
import importlib.util
import json
import os
import sys
import tempfile
import threading
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import web.api as api  # noqa: E402
from utils.account import load_accounts, use_account  # noqa: E402
import utils.config as ucfg  # noqa: E402
from utils import instance_status as inst_status  # noqa: E402


def _load_ow():
    p = os.path.join(ROOT, "脚本", "online_watch.py")
    spec = importlib.util.spec_from_file_location("nestbot_online_watch_review2", p)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


OW = _load_ow()


class DiscoverRegistryTest(unittest.TestCase):
    """web/api.py discover_instances：旧 registry 不能把删掉的账号加回来 / 不能盖住 accounts 实时 config。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="disc-r2-")
        self.root = self.tmp.name
        self.reg = os.path.join(self.root, "reg")
        os.makedirs(self.reg)

    def tearDown(self):
        self.tmp.cleanup()

    def _discover(self):
        with mock.patch.object(api, "BOTS", {}), \
                mock.patch.object(api, "INSTANCES_ROOT", self.root), \
                mock.patch.object(api, "INSTANCES_DIR", self.reg), \
                mock.patch.object(api, "LEGACY_INSTANCES_DIR", os.path.join(self.root, "none")):
            return api.discover_instances()

    def _write_registry(self, qq, project_dir, bot_name="旧名"):
        with open(os.path.join(self.reg, qq + ".sh"), "w", encoding="utf-8") as f:
            f.write('INST_QQ="%s"\nINST_PROJECT_DIR="%s"\nINST_BOT_NAME="%s"\n'
                    'INST_CONTAINER="napcat2"\n' % (qq, project_dir, bot_name))

    def _write_acct(self, qq, cfg):
        d = os.path.join(self.root, "accounts", qq)
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, "config.json"), "w", encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False)
        return d

    def test_deleted_account_not_resurrected_from_old_registry_dir(self):
        old_dir = os.path.join(self.root, "740979632")
        os.makedirs(old_dir)          # 迁移后留下的旧目录：没有 config.json
        self._write_registry("740979632", old_dir)
        bots = self._discover()
        self.assertNotIn("740979632", bots, "删掉 accounts/<QQ> 后不该被旧 registry 加回来")

    def test_registry_pointing_at_accounts_dir_does_not_shadow_live_config(self):
        d = self._write_acct("2551736206", {"BOT_NAME": "新名", "BOT_QQ": "2551736206",
                                             "TRANSPORTS": ["napcat"]})
        self._write_registry("2551736206", d, bot_name="旧名")
        bots = self._discover()
        b = bots.get("2551736206")
        self.assertIsNotNone(b, "registry 的 INST_PROJECT_DIR=accounts/<QQ> 不能占 seen_dirs 跳过 2.5 段")
        self.assertEqual("新名", b["name"])
        self.assertIn("disabled", b)
        self.assertFalse(b["disabled"])

    def test_disabled_flag_read_from_accounts_config(self):
        self._write_acct("333333", {"BOT_NAME": "禁用", "BOT_QQ": "333333", "DISABLED": True})
        bots = self._discover()
        self.assertTrue(bots["333333"]["disabled"])


class WatchInjectionTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="ow-r2-")
        base = self.tmp.name
        for qq in ("111111", "222222"):
            d = os.path.join(base, "accounts", qq)
            os.makedirs(d)
            with open(os.path.join(d, "config.json"), "w", encoding="utf-8") as f:
                json.dump({"BOT_NAME": qq}, f)
        self._saved = (OW.BASE_DIR, OW._acct_state, OW._allowed_qq, OW.log)
        OW.BASE_DIR = base
        OW._acct_state = None
        OW._allowed_qq = None
        OW.log = lambda *_a, **_k: None

    def tearDown(self):
        OW.BASE_DIR, OW._acct_state, OW._allowed_qq, OW.log = self._saved
        self.tmp.cleanup()

    def test_account_error_marks_framework_offline_without_systemd(self):
        OW._acct_state = lambda qq: "error"
        with mock.patch.object(OW, "_systemd_state", return_value="active") as ms:
            online, detail = OW.check_framework({"qq": "111111", "multi": True})
        self.assertFalse(online)
        self.assertIn("error", detail)
        ms.assert_not_called()

    def test_account_running_is_online(self):
        OW._acct_state = lambda qq: "running"
        with mock.patch.object(OW, "_systemd_state") as ms:
            online, detail = OW.check_framework({"qq": "111111", "multi": True})
        self.assertTrue(online)
        ms.assert_not_called()

    def test_allowed_whitelist_filters_discovery(self):
        OW._allowed_qq = {"111111"}
        found = {x["qq"] for x in OW.discover_instances(dict(OW.DEFAULT_CONFIG))}
        self.assertEqual({"111111"}, found)

    def test_alert_hint_mybot_all_for_multi(self):
        subject, body = OW.build_alert({"name": "依星", "qq": "740979632", "multi": True},
                                       ["framework"], {"framework": "账号 error"},
                                       {"framework": True})
        self.assertIn("journalctl -u mybot-all", body)
        self.assertNotIn("mybot-bot-", body)
        subject2, body2 = OW.build_alert({"name": "依星", "qq": "740979632"},
                                         ["framework"], {"framework": "x"}, {"framework": True})
        self.assertIn("mybot-bot-<QQ>.service", body2)


class ConfigCacheConcurrencyTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="cfg-race-")
        self.root = self.tmp.name
        for qq, name in (("910001", "甲"), ("910002", "乙"), ("910003", "丙")):
            d = os.path.join(self.root, "accounts", qq)
            os.makedirs(d)
            with open(os.path.join(d, "config.json"), "w", encoding="utf-8") as f:
                json.dump({"BOT_NAME": name, "MASTER_QQ": [qq]}, f, ensure_ascii=False)
        self.accts = {a.qq: a for a in load_accounts(self.root)}
        ucfg._CACHE["key"] = None

    def tearDown(self):
        ucfg._CACHE["key"] = None
        self.tmp.cleanup()

    def test_concurrent_reads_stay_account_isolated(self):
        errs = []

        def worker(qq, name):
            with use_account(self.accts[qq]):
                for _ in range(1500):
                    c = ucfg.load_config()
                    if c.get("BOT_NAME") != name or c.get("MASTER_QQ") != [qq]:
                        errs.append((qq, c.get("BOT_NAME"), c.get("MASTER_QQ")))
                        return

        ts = [threading.Thread(target=worker, args=(qq, name))
              for qq, name in (("910001", "甲"), ("910002", "乙"), ("910003", "丙"))]
        for t in ts:
            t.start()
        for t in ts:
            t.join(20)
        self.assertEqual([], errs, "config 缓存跨账号串了：%r" % (errs[:3],))


class InstanceStatusDiscoverTest(unittest.TestCase):
    def test_disabled_and_stopped_skipped(self):
        tmp = tempfile.TemporaryDirectory(prefix="inststat-r2-")
        self.addCleanup(tmp.cleanup)
        home = tmp.name

        def mk(qq, cfg):
            d = os.path.join(home, "accounts", qq)
            os.makedirs(d, exist_ok=True)
            with open(os.path.join(d, "config.json"), "w", encoding="utf-8") as f:
                json.dump(cfg, f, ensure_ascii=False)

        mk("111", {"BOT_QQ": "111", "BOT_NAME": "甲"})
        mk("222", {"BOT_QQ": "222", "BOT_NAME": "禁", "DISABLED": True})
        mk("333", {"BOT_QQ": "333", "BOT_NAME": "停"})
        d = os.path.join(home, "data")
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, "account_state.json"), "w", encoding="utf-8") as f:
            json.dump({"stopped": ["333"]}, f)
        found = {x["qq"] for x in inst_status._discover(home)}
        self.assertIn("111", found)
        self.assertNotIn("222", found, "DISABLED 不该出现在 #在线状态")
        self.assertNotIn("333", found, "用户主动 stopped 不该出现在 #在线状态")


class SingleServiceInstallTest(unittest.TestCase):
    def _read(self, *parts):
        with open(os.path.join(ROOT, *parts), encoding="utf-8") as f:
            return f.read()

    def test_install_multi_unit_has_with_api_and_panel_config(self):
        src = self._read("脚本", "install.sh")
        self.assertIn("--root $MULTI_ROOT --with-api", src)
        self.assertIn("ensure_panel_config", src)
        self.assertIn("ensure_panel_config\n    cat > \"$unit\"", src)
        self.assertIn("systemctl disable --now mybot-api.service", src)
        self.assertIn('if [ -d "$MULTI_ROOT/accounts" ]', src)
        # post_setup 多账号分支要校验 mybot-all 是否带 --with-api，没有就补 drop-in
        self.assertIn("systemctl cat mybot-all.service", src)
        self.assertIn("with-api.conf", src)
        self.assertIn("已为 mybot-all 补上 --with-api", src)

    def test_set_password_restart_hint(self):
        sp = self._read("脚本", "set_password.sh")
        self.assertIn("systemctl restart mybot-all", sp)
        self.assertIn('os.path.isdir(os.path.join(root, "accounts"))', sp)

    def test_main_multi_root_alignment_and_backoff(self):
        src = self._read("main_multi.py")
        self.assertIn("NESTBOT_INSTANCES_ROOT", src)
        self.assertIn("ow._acct_state =", src)
        self.assertIn("ow._allowed_qq =", src)
        self.assertIn("ow.CONFIG_FILE", src)
        self.assertIn("api_backoff", src)


if __name__ == "__main__":
    unittest.main()
