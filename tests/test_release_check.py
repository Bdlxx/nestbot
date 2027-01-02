"""P2-6 发布清单校验回归：commit SHA + 关键文件 SHA256。"""

import hashlib
import json
import os
import shutil
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "脚本"))
import release_check  # noqa: E402
import updater  # noqa: E402


class ReleaseCheckTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="release-check-test-")
        self.main_sha = "a" * 40
        self.plugin_sha = "b" * 40
        self.main = os.path.join(self.tmp.name, "nestbot-" + self.main_sha)
        self.plugin = os.path.join(self.tmp.name, "nestbot-Plugins-" + self.plugin_sha)
        for root in (self.main, self.plugin):
            os.makedirs(root, exist_ok=True)
        for rel in release_check.MAIN_FILES:
            p = os.path.join(self.main, rel.replace("/", os.sep))
            os.makedirs(os.path.dirname(p), exist_ok=True)
            with open(p, "w", encoding="utf-8") as f:
                f.write("main:" + rel)
        for rel in release_check.PLUGIN_FILES:
            p = os.path.join(self.plugin, rel.replace("/", os.sep))
            os.makedirs(os.path.dirname(p), exist_ok=True)
            with open(p, "w", encoding="utf-8") as f:
                f.write("plugin:" + rel)
        self.manifest_path = os.path.join(self.tmp.name, "release-manifest.json")

    def tearDown(self):
        self.tmp.cleanup()

    def test_build_and_verify(self):
        m = release_check.build_manifest(self.main, self.plugin)
        self.assertEqual(m["main_sha"], self.main_sha)
        self.assertEqual(m["plugins_sha"], self.plugin_sha)
        release_check.write_manifest(self.manifest_path, m)
        loaded = release_check.load_manifest(self.manifest_path)
        self.assertEqual(release_check.verify_manifest(loaded, self.main, self.plugin), [])

    def test_tamper_detected(self):
        m = release_check.build_manifest(self.main, self.plugin)
        with open(os.path.join(self.main, "main.py"), "w", encoding="utf-8") as f:
            f.write("tampered")
        problems = release_check.verify_manifest(m, self.main, self.plugin)
        self.assertTrue(any("main.py" in p for p in problems))

    def test_extracted_sha_mismatch_detected(self):
        m = release_check.build_manifest(self.main, self.plugin)
        fake = os.path.join(self.tmp.name, "nestbot-" + "c" * 40)
        shutil.copytree(self.main, fake)
        problems = release_check.verify_manifest(m, fake, self.plugin)
        self.assertTrue(any("main_sha" in p for p in problems))

    def test_updater_offline_mode_ignores_manifest(self):
        root = os.path.join(self.tmp.name, "server")
        os.makedirs(root, exist_ok=True)
        os.makedirs(os.path.join(root, "脚本"), exist_ok=True)
        shutil.copyfile(os.path.join(ROOT, "脚本", "deploy_code.py"),
                        os.path.join(root, "脚本", "deploy_code.py"))
        rc = updater.main(["--no-restart",
                           "--main-source", self.main,
                           "--plugin-source", self.plugin,
                           "--manifest", os.path.join(self.tmp.name, "no-such-manifest.json"),
                           "--root", root])
        self.assertEqual(rc, 0)
        self.assertTrue(os.path.isfile(os.path.join(root, "main.py")))

    def test_manifest_covers_all_runtime_files(self):
        """2027-01-02 审查：清单必须覆盖 core/transports/delivery/utils 等全部运行文件，不只 8 个关键文件。"""
        for rel, body in (("core/dispatch.py", "x = 1\n"),
                          ("transports/dual.py", "y = 2\n"),
                          ("delivery/router.py", "z = 3\n"),
                          ("utils/group_state.py", "w = 4\n")):
            p = os.path.join(self.main, rel.replace("/", os.sep))
            os.makedirs(os.path.dirname(p), exist_ok=True)
            with open(p, "w", encoding="utf-8") as f:
                f.write(body)
        p = os.path.join(self.plugin, "pseudo_persona_core", "extra_mod.py")
        with open(p, "w", encoding="utf-8") as f:
            f.write("q = 5\n")
        m = release_check.build_manifest(self.main, self.plugin)
        for rel in ("core/dispatch.py", "transports/dual.py", "delivery/router.py",
                    "utils/group_state.py"):
            self.assertIn(rel, m["main_files"])
        self.assertIn("pseudo_persona_core/extra_mod.py", m["plugin_files"])
        self.assertEqual(release_check.verify_manifest(m, self.main, self.plugin), [])
        with open(os.path.join(self.main, "core", "dispatch.py"), "w", encoding="utf-8") as f:
            f.write("tampered")
        problems = release_check.verify_manifest(m, self.main, self.plugin)
        self.assertTrue(any("core/dispatch.py" in p for p in problems), problems)

    def _make_tar(self, members):
        import io
        import tarfile
        path = os.path.join(self.tmp.name, "evil.tar.gz")
        with tarfile.open(path, "w:gz") as tf:
            for name, data in members:
                info = tarfile.TarInfo(name)
                info.size = len(data)
                tf.addfile(info, io.BytesIO(data))
        return path

    def test_extract_tarball_rejects_traversal(self):
        evil = self._make_tar([("../evil.txt", b"x")])
        dest = os.path.join(self.tmp.name, "out1")
        with self.assertRaises(ValueError):
            release_check.extract_tarball(evil, dest)
        self.assertFalse(os.path.exists(os.path.join(self.tmp.name, "evil.txt")))
        with self.assertRaises(ValueError):
            updater._extract(evil, os.path.join(self.tmp.name, "out2"))
        self.assertFalse(os.path.exists(os.path.join(self.tmp.name, "evil.txt")))

    def test_extract_tarball_rejects_absolute(self):
        evil = self._make_tar([("/tmp/nestbot-abs-evil.txt", b"x")])
        with self.assertRaises(ValueError):
            release_check.extract_tarball(evil, os.path.join(self.tmp.name, "out3"))

    def test_extract_tarball_accepts_normal(self):
        good = self._make_tar([("nestbot-abc/README.md", b"hi")])
        dest = os.path.join(self.tmp.name, "out4")
        root = release_check.extract_tarball(good, dest)
        self.assertTrue(os.path.isdir(root))
        self.assertTrue(os.path.isfile(os.path.join(root, "README.md")))


if __name__ == "__main__":
    unittest.main()
