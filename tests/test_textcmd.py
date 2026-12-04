"""指令文本提取：@机器人 / 前导斜杠 都要能匹配指令。"""

import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from utils.textcmd import command_text


def _ev(segs, raw=""):
    return {"message": segs, "raw_message": raw}


class CommandTextTest(unittest.TestCase):
    def test_at_segment_plus_slash(self):
        ev = _ev([{"type": "at", "data": {"qq": "740979632"}},
                  {"type": "text", "data": {"text": " /签到"}}])
        self.assertEqual(command_text(ev), "签到")

    def test_slash_only(self):
        self.assertEqual(command_text(_ev([{"type": "text", "data": {"text": "/签到"}}])), "签到")

    def test_fullwidth_slash(self):
        self.assertEqual(command_text(_ev([{"type": "text", "data": {"text": "／签到"}}])), "签到")

    def test_raw_fallback_with_cq(self):
        self.assertEqual(command_text(_ev([], "[CQ:at,qq=740979632] /签到")), "签到")

    def test_plain_text_untouched(self):
        self.assertEqual(command_text(_ev([{"type": "text", "data": {"text": "jm 123456"}}])),
                         "jm 123456")
        self.assertEqual(command_text(_ev([{"type": "text", "data": {"text": "你好"}}])), "你好")

    def test_image_only_is_empty(self):
        self.assertEqual(command_text(_ev([{"type": "image", "data": {"file": "x"}}])), "")


@unittest.skipUnless(os.path.isfile(os.path.join(ROOT, "740979632", "plugins", "wordlib.py")),
                     "需要 740979632 实例副本")
class WordlibTolerantMatchTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # 实例副本按 cwd 读 config.json（缓存目录），导入时切到实例目录再切回
        import importlib.util
        inst = os.path.join(ROOT, "740979632")
        cwd = os.getcwd()
        os.chdir(inst)
        sys.path.insert(0, inst)
        try:
            spec = importlib.util.spec_from_file_location(
                "wordlib_inst_test", os.path.join(inst, "plugins", "wordlib.py"))
            cls.wl = importlib.util.module_from_spec(spec)
            try:
                spec.loader.exec_module(cls.wl)
            except OSError as e:   # 缓存目录不可写（跑在别处/只读 fs）就跳过
                raise unittest.SkipTest(f"实例缓存目录不可用: {e}")
        finally:
            os.chdir(cwd)

    def _match(self, text):
        c, _kw = self.wl.registry.match(command_text(_ev([{"type": "text", "data": {"text": text}}])))
        return c.name if c else None

    def test_at_and_slash_forms(self):
        for t in ("签到", "/签到", " /签到"):
            self.assertEqual(self._match(t), "每日签到", t)
        self.assertEqual(self._match("@依星 签到"), "每日签到")
        self.assertIsNone(self._match("你好"))


if __name__ == "__main__":
    unittest.main()
