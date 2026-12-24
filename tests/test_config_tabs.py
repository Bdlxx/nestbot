"""顶部 Tab 归类（config_schema.tab_for_group + build_payload 的 tab 字段）。"""
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WEB = os.path.join(ROOT, "web")
if WEB not in sys.path:
    sys.path.insert(0, WEB)

import config_schema as cs


class ConfigTabTest(unittest.TestCase):
    def test_group_to_tab_mapping(self):
        self.assertEqual("指令", cs.tab_for_group("指令"))
        self.assertEqual("文案模板", cs.tab_for_group("回复模板"))
        self.assertEqual("文案模板", cs.tab_for_group("回复文案"))
        self.assertEqual("文案模板", cs.tab_for_group("推送模板"))
        self.assertEqual("语音与表情", cs.tab_for_group("语音"))
        self.assertEqual("语音与表情", cs.tab_for_group("表情包"))
        self.assertEqual("其它", cs.tab_for_group("其它"))
        self.assertEqual(cs.TAB_DEFAULT, cs.tab_for_group("参数"))
        self.assertEqual(cs.TAB_DEFAULT, cs.tab_for_group(""))
        self.assertEqual(cs.TAB_DEFAULT, cs.tab_for_group(None))

    def test_payload_fields_get_tab(self):
        decl = {
            "a": {"type": "text", "label": "A", "group": "参数"},
            "b": {"type": "text", "label": "B", "group": "指令"},
            "c": {"type": "text", "label": "C", "group": "回复模板"},
            "d": {"type": "text", "label": "D", "group": "语音"},
            "e": {"type": "text", "label": "E", "group": "其它"},
            "f": {"type": "text", "label": "F", "group": "参数", "tab": "自定义Tab"},
        }
        p = cs.build_payload(decl, {})
        tabs = {f["name"]: f["tab"] for f in p["fields"]}
        self.assertEqual("基础设置", tabs["a"])
        self.assertEqual("指令", tabs["b"])
        self.assertEqual("文案模板", tabs["c"])
        self.assertEqual("语音与表情", tabs["d"])
        self.assertEqual("其它", tabs["e"])
        self.assertEqual("自定义Tab", tabs["f"])     # tab 显式声明优先


if __name__ == "__main__":
    unittest.main()
