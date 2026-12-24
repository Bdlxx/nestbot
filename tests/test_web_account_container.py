"""多账号 BOTS 的 container / napcat_webui 来自旧 install.sh 注册文件。

2026-12-25 实测：accounts/<QQ>/config.json 没有 INST_CONTAINER / INST_NAPCAT_WEBUI，
旧代码猜容器名为 napcat_<QQ> → NapCat 日志页「No such container」；而实际容器是
napcat / napcat2 / napcat3（旧 registry 的 INST_CONTAINER 写着）。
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


class RegistryEnvTest(unittest.TestCase):
    def test_read_registry_env(self):
        tmp = tempfile.TemporaryDirectory(prefix="regenv-")
        self.addCleanup(tmp.cleanup)
        with open(os.path.join(tmp.name, "2551736206.sh"), "w", encoding="utf-8") as f:
            f.write('INST_CONTAINER="napcat2"\nINST_NAPCAT_WEBUI="https://yusheng.bdlxx.com/"\n')
        with mock.patch.object(api, "INSTANCES_DIR", tmp.name), \
             mock.patch.object(api, "LEGACY_INSTANCES_DIR", os.path.join(tmp.name, "none")):
            env = api._read_registry_env("2551736206")
        self.assertEqual("napcat2", env.get("INST_CONTAINER"))
        self.assertEqual("https://yusheng.bdlxx.com/", env.get("INST_NAPCAT_WEBUI"))

    def test_missing_registry_returns_empty(self):
        tmp = tempfile.TemporaryDirectory(prefix="regenv-")
        self.addCleanup(tmp.cleanup)
        with mock.patch.object(api, "INSTANCES_DIR", tmp.name), \
             mock.patch.object(api, "LEGACY_INSTANCES_DIR", os.path.join(tmp.name, "none")):
            self.assertEqual({}, api._read_registry_env("999999999"))

    def test_discover_instances_uses_registry_container_webui(self):
        tmp = tempfile.TemporaryDirectory(prefix="disc-")
        self.addCleanup(tmp.cleanup)
        root = tmp.name
        acct = os.path.join(root, "accounts", "2551736206")
        reg = os.path.join(root, "registry")
        os.makedirs(acct)
        os.makedirs(reg)
        with open(os.path.join(acct, "config.json"), "w", encoding="utf-8") as f:
            json.dump({"BOT_NAME": "羽笙", "BOT_QQ": "2551736206",
                       "NAPCAT_HTTP": "http://127.0.0.1:3002"}, f, ensure_ascii=False)
        with open(os.path.join(reg, "2551736206.sh"), "w", encoding="utf-8") as f:
            f.write('INST_CONTAINER="napcat2"\nINST_NAPCAT_WEBUI="https://yusheng.bdlxx.com/"\n')
        with mock.patch.object(api, "BOTS", {}), \
             mock.patch.object(api, "INSTANCES_ROOT", root), \
             mock.patch.object(api, "INSTANCES_DIR", reg), \
             mock.patch.object(api, "LEGACY_INSTANCES_DIR", os.path.join(root, "none")):
            got = api.discover_instances()
        inst = got.get("2551736206")
        self.assertIsNotNone(inst)
        self.assertEqual("napcat2", inst.get("container"))
        self.assertEqual("https://yusheng.bdlxx.com/", inst.get("napcat_webui"))


if __name__ == "__main__":
    unittest.main()
