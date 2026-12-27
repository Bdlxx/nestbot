"""2026-12-27 第2批：marry 回执模板化 + 键盘按钮走 commands 配置。"""
import ast
import importlib.util
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)


def _load_marry():
    p = os.path.join(ROOT, ".plugin-src", "marry.py")
    spec = importlib.util.spec_from_file_location("marry_batch2_test", p)
    m = importlib.util.module_from_spec(spec)
    sys.modules["marry_batch2_test"] = m
    spec.loader.exec_module(m)
    return m


MAR = _load_marry()


def _schema():
    with open(os.path.join(ROOT, ".plugin-src", "marry.py"), encoding="utf-8") as f:
        tree = ast.parse(f.read())
    for n in ast.walk(tree):
        if isinstance(n, ast.Assign) and any(getattr(t, "id", None) == "__config_schema__" for t in n.targets):
            return ast.literal_eval(n.value)
    raise KeyError("__config_schema__")


class MarryTemplatingTest(unittest.TestCase):
    def test_new_replies_declared(self):
        by_path = {v.get("path"): v for v in _schema().values() if isinstance(v, dict)}
        for p in ("replies.marry_success", "replies.marry_f_success", "replies.object_display",
                  "replies.enable_group", "replies.enable_global",
                  "replies.disable_group", "replies.disable_global"):
            self.assertIn(p, by_path)
        self.assertIn("{nick}", by_path["replies.marry_success"]["default"])

    def test_keyboard_follows_commands(self):
        orig = MAR._CFG
        MAR._CFG = {"commands": {"my_object": "对象", "marry_t": "送", "marry_ft": "受",
                                  "marry": "送对象", "divorce": "掰了"},
                    "replies": {}, "settings": {}}
        try:
            kb = MAR._marry_keyboard()
        finally:
            MAR._CFG = orig
        btns = [b for row in kb["content"]["rows"] for b in row["buttons"]]
        by_id = {b["id"]: b for b in btns}
        self.assertEqual("送对象", by_id["marry"]["render_data"]["label"])
        self.assertEqual("送对象", by_id["marry"]["action"]["data"])
        self.assertEqual("送@", by_id["marry_at"]["render_data"]["label"])
        self.assertEqual("送 ", by_id["marry_at"]["action"]["data"])
        self.assertEqual("掰了", by_id["divorce"]["action"]["data"])
        self.assertEqual("对象", by_id["my_object"]["action"]["data"])

    def test_reply_template_placeholders(self):
        orig = MAR._CFG
        MAR._CFG = {"commands": {}, "settings": {},
                    "replies": {"marry_success": "娶到 {nick}({qq}) 啦"}}
        try:
            self.assertEqual("娶到 A(2) 啦", MAR.rep("marry_success", "", nick="A", qq="2"))
            self.assertEqual("今天你的老婆是 B(3)",
                             MAR.rep("object_display", "今天你的{role}是 {nick}({qq})",
                                     role="老婆", nick="B", qq="3"))
        finally:
            MAR._CFG = orig


if __name__ == "__main__":
    unittest.main()
