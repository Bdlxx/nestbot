"""`readonly` 字段在「JSON 原文」页签下也要被保护（2026-12-04，审查 S2-10）。

回归背景：`save_config` 的 raw 分支走 `_legacy_merge`（按提交内容整份合并），
`config_schema.validate_and_merge` 里 `if field.get("readonly"): continue` 那行被整段跳过，
于是声明为只读的字段（`command_labels`、`_note`、伪人的内部阈值等）可以被面板改写。

现在 raw 分支合并后再调 `_restore_readonly()`：按字段 `path` 把磁盘原值还原；
磁盘上本来没有的只读字段，则从提交结果里删掉。

跑法：python -m unittest tests.test_panel_readonly -v
"""

import os
import sys
import unittest

_WEB = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "web")
if _WEB not in sys.path:
    sys.path.insert(0, _WEB)

import api as panel_api                      # noqa: E402


class PathHelperTest(unittest.TestCase):
    def test_get_and_set(self):
        d = {"a": {"b": 1}}
        self.assertEqual(1, panel_api._path_get(d, "a.b"))
        self.assertIsNone(panel_api._path_get(d, "a.c"))
        panel_api._path_set(d, "a.c", 2)
        self.assertEqual({"a": {"b": 1, "c": 2}}, d)
        panel_api._path_set(d, "x.y.z", 3)          # 中间层不存在时自建
        self.assertEqual(3, panel_api._path_get(d, "x.y.z"))

    def test_delete(self):
        d = {"a": {"b": 1, "c": 2}}
        panel_api._path_delete(d, "a.b")
        self.assertEqual({"a": {"c": 2}}, d)
        panel_api._path_delete(d, "nope")            # 不存在也不炸
        panel_api._path_delete(d, "a.nope")
        self.assertEqual({"a": {"c": 2}}, d)


class RestoreReadonlyTest(unittest.TestCase):
    FIELDS = [
        {"name": "command_labels", "path": "command_labels", "readonly": True},
        {"name": "free_n", "path": "pseudo.free_n", "readonly": True},
        {"name": "temperature", "path": "settings.temperature", "readonly": False},
    ]

    def test_readonly_is_restored(self):
        original = {"command_labels": {"old": "旧名"},
                    "settings": {"temperature": 0.7}}
        merged = {"command_labels": {"hacked": "改了"},
                  "settings": {"temperature": 1.5}}
        panel_api._restore_readonly(merged, original, self.FIELDS)
        self.assertEqual({"old": "旧名"}, merged["command_labels"])
        self.assertEqual(1.5, merged["settings"]["temperature"], "非只读字段不该被动")

    def test_readonly_absent_on_disk_is_removed(self):
        original = {"command_labels": {}}
        merged = {"command_labels": {}, "pseudo": {"free_n": 999}}
        panel_api._restore_readonly(merged, original, self.FIELDS)
        self.assertNotIn("free_n", merged.get("pseudo") or {},
                         "磁盘上没有的只读字段，不该被 JSON 页签凭空创建")

    def test_undeclared_plugin_is_untouched(self):
        original = {"a": 1}
        merged = {"a": 2}
        panel_api._restore_readonly(merged, original, [])
        self.assertEqual({"a": 2}, merged)


if __name__ == "__main__":
    unittest.main()
