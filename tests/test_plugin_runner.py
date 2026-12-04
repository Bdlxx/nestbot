"""插件失败隔离（2026-12-04，对应审查 S1-7）。

回归背景：`main.py` 的插件链只有 `try/finally`（清插件名），没有 `except`：
单个插件抛异常会冒到外层兜底，**后面所有插件和内置 NoneBot 都收不到这条消息**。
`utils/plugin_runner.run_plugin` 负责把异常与慢调用挡在单个插件边界内。

跑法：python -m unittest tests.test_plugin_runner -v
"""

import unittest

from utils.plugin_runner import run_plugin


class PluginRunnerTest(unittest.TestCase):
    def setUp(self):
        self.msgs = []

    def _log(self, level, msg):
        self.msgs.append((level, msg))

    def test_normal_true_means_exclusive(self):
        self.assertTrue(run_plugin(lambda e: True, {"x": 1}, name="p", log=self._log))
        self.assertEqual([], self.msgs)

    def test_normal_false_passes_through(self):
        self.assertFalse(run_plugin(lambda e: False, {}, name="p", log=self._log))

    def test_none_return_is_false(self):
        self.assertFalse(run_plugin(lambda e: None, {}, name="p", log=self._log))

    def test_exception_is_isolated(self):
        """关键回归：异常不许外抛，且要留下 error 日志。"""
        def boom(_event):
            raise RuntimeError("炸了")

        self.assertFalse(run_plugin(boom, {}, name="坏插件", log=self._log))
        levels = [lv for lv, _ in self.msgs]
        self.assertIn("error", levels)
        self.assertIn("坏插件", self.msgs[0][1])

    def test_exception_does_not_stop_next_plugin(self):
        """模拟真实调用链：坏插件之后的好插件仍然能拿到事件。"""
        seen = []

        def boom(_event):
            raise ValueError("x")

        def good(event):
            seen.append(event)
            return True

        self.assertFalse(run_plugin(boom, {"m": 1}, name="a", log=self._log))
        self.assertTrue(run_plugin(good, {"m": 1}, name="b", log=self._log))
        self.assertEqual([{"m": 1}], seen)

    def test_slow_plugin_warns_but_completes(self):
        import time

        def slow(_event):
            time.sleep(0.02)
            return True

        self.assertTrue(run_plugin(slow, {}, name="慢插件", warn_sec=0.01, log=self._log))
        self.assertTrue(any(lv == "warn" and "慢插件" in m for lv, m in self.msgs))

    def test_fast_plugin_does_not_warn(self):
        self.assertTrue(run_plugin(lambda e: True, {}, name="p", warn_sec=5, log=self._log))
        self.assertEqual([], self.msgs)


if __name__ == "__main__":
    unittest.main()
