"""P2-14：NapCat 缓存目录按配置/当前账号解析，不再硬编码作者 QQ 与 /root/napcat*。"""

import os
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)


class NapcatCachePathTest(unittest.TestCase):
    def setUp(self):
        from utils import paths
        self.paths = paths
        self.tmp = tempfile.TemporaryDirectory(prefix="napcat-path-test-")
        cache = os.path.join(self.tmp.name, "accounts", "9990005", "napcat", "cache", "images")
        os.makedirs(cache, exist_ok=True)
        self.cache = cache

    def tearDown(self):
        self.tmp.cleanup()

    def test_explicit_config_wins(self):
        with mock.patch("utils.config.get_config", return_value="/srv/napcat/images"):
            self.assertEqual(self.paths.napcat_cache_host(), "/srv/napcat/images")

    def test_discovers_by_current_account_qq(self):
        def fake_cfg(key, default=None):
            return "9990005" if key == "BOT_QQ" else default
        with mock.patch("utils.paths.home_dir", return_value=self.tmp.name), \
             mock.patch("utils.config.get_config", side_effect=fake_cfg), \
             mock.patch.object(os, "name", "posix"):
            self.assertEqual(self.paths.napcat_cache_host(), self.cache)

    def test_windows_never_uses_root_path(self):
        with mock.patch("utils.config.get_config", return_value=""), \
             mock.patch.object(os, "name", "nt"):
            out = self.paths.napcat_cache_host()
        self.assertNotIn("/root/", out)
        self.assertTrue(out.endswith(os.path.join("napcat", "cache", "images")))

    def test_parser_bridge_generic_container_mapping(self):
        src = os.path.join(ROOT, ".plugin-src", "parser_bridge.py")
        if not os.path.isfile(src):
            self.skipTest("需要 .plugin-src")
        import importlib.util
        spec = importlib.util.spec_from_file_location("parser_bridge_p2_14", src)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        with mock.patch.object(mod, "_is_windows", return_value=False), \
             mock.patch.object(mod, "_napcat_cache_root", return_value="/other/path"):
            self.assertEqual(mod.host_to_container("/root/napcat9/cache/images/a.jpg"),
                             "/app/cache/images/a.jpg")

    def test_no_hardcoded_author_ids_or_legacy_paths(self):
        src_dir = os.path.join(ROOT, ".plugin-src")
        if not os.path.isdir(src_dir):
            self.skipTest("需要 .plugin-src")
        for name in ("marry.py", "parser_bridge.py", "jm_downloader.py"):
            with open(os.path.join(src_dir, name), encoding="utf-8") as f:
                text = f.read()
            self.assertNotIn("740979632", text, name)
            self.assertNotIn("2551736206", text, name)
            self.assertNotIn("/root/napcat", text, name)


if __name__ == "__main__":
    unittest.main()
