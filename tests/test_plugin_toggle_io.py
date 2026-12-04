"""分群插件开关的写入安全（2026-12-04）。

回归背景：`_save` 原来是 `open(...,'w')` 原地截断写，而 bot 侧 `is_enabled()` **每条消息**
都要 `_load()` 全量解析。面板保存与消息读取撞车时读到半截 JSON，`_load` 的 `except`
返回 `{}` → 该条消息里所有插件判为关闭（默认 False）→ 静默不回复，下一次写入还会把
整份开关表写空。

现在：`_save` 原子写（tmp + os.replace），`_load` 解析失败时返回上一次成功的内容。

跑法：python -m unittest tests.test_plugin_toggle_io -v
"""

import json
import os
import shutil
import unittest
import uuid

import utils.plugin_toggle as pt


class ToggleIoTest(unittest.TestCase):
    def setUp(self):
        # 临时目录建在仓库内、且**不用 mkdtemp**：mkdtemp 用 0o700 建目录，
        # Windows 沙箱对这种私有目录会拒绝写入（PermissionError）。
        base = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ".tools")
        os.makedirs(base, exist_ok=True)
        self.dir = os.path.join(base, "toggle-test-" + uuid.uuid4().hex[:8])
        os.makedirs(self.dir, exist_ok=True)
        self.path = os.path.join(self.dir, "plugin_toggle.json")
        self._orig = pt.TOGGLE_FILE
        pt.TOGGLE_FILE = self.path              # is_enabled / set_enabled 走真实路径
        pt._LAST_GOOD.pop(self.path, None)

    def tearDown(self):
        pt.TOGGLE_FILE = self._orig
        pt._LAST_GOOD.pop(self.path, None)
        shutil.rmtree(self.dir, ignore_errors=True)

    def test_roundtrip(self):
        pt.set_enabled("111", "wordlib", True)
        self.assertTrue(pt.is_enabled("111", "wordlib"))
        self.assertFalse(pt.is_enabled("111", "marry"))

    def test_save_is_atomic_no_tmp_left(self):
        pt.set_enabled("111", "wordlib", True)
        leftovers = [n for n in os.listdir(self.dir) if n.endswith(".tmp")]
        self.assertEqual([], leftovers, "原子写不该留下 .tmp")

    def test_truncated_file_falls_back_to_last_good(self):
        """半截 JSON 时不能返回 {}（那等于把该群插件全关）。"""
        pt.set_enabled("111", "wordlib", True)
        with open(self.path, "w", encoding="utf-8") as f:
            f.write('{"111": {"wordlib": tr')      # 故意截断

        self.assertTrue(pt.is_enabled("111", "wordlib"),
                        "解析失败应沿用上次成功的内容，而不是当成空表")
        self.assertEqual({"111": {"wordlib": True}}, pt._load())

    def test_non_dict_payload_treated_as_bad(self):
        pt.set_enabled("111", "wordlib", True)
        with open(self.path, "w", encoding="utf-8") as f:
            f.write("[1, 2, 3]")
        self.assertTrue(pt.is_enabled("111", "wordlib"))

    def test_writes_after_corruption_keep_last_good(self):
        """坏文件期间写入：以"上次成功的内容"为基线，不会把其他群/插件清空。"""
        pt.set_enabled("111", "wordlib", True)
        pt.set_enabled("222", "marry", True)
        with open(self.path, "w", encoding="utf-8") as f:
            f.write("{broken")
        pt.set_enabled("111", "wordlib", False)
        with open(self.path, encoding="utf-8") as f:
            data = json.load(f)
        self.assertEqual({"111": {"wordlib": False}, "222": {"marry": True}}, data)


if __name__ == "__main__":
    unittest.main()
