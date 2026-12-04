"""dual 启动的回落语义（2026-12-04，对应审查 S1-3）。

回归背景：官方 runtime 在凭据为空白字符串时 `raise SystemExit`。`SystemExit` 属于
BaseException，`DualHost.start` 与 `main.py` 的两层 `except Exception` 都接不住 →
整个进程（连 NapCat 侧）直接退出，而代码注释承诺的是"官方启动失败，回落 NapCat-only"。

现在：runtime 抛 `MissingCredentials`（普通异常），DualHost 的 `_start_official`
再额外兜住 SystemExit，双保险。

跑法：python -m unittest tests.test_dual_fallback -v
"""

import unittest

from transports.dual import DualHost


class _Official:
    def __init__(self, exc=None):
        self.exc = exc
        self.started = False
        self.stopped = False

    def start(self):
        if self.exc is not None:
            raise self.exc
        self.started = True

    def stop(self):
        self.stopped = True


class _Host:
    """只测 `_start_official`：它只需要 official 和 log。"""

    def __init__(self, official):
        self.official = official
        self.logged = []
        self.log = lambda m: self.logged.append(m)


class DualStartFallbackTest(unittest.TestCase):
    def test_success(self):
        host = _Host(_Official())
        self.assertTrue(DualHost._start_official(host))
        self.assertTrue(host.official.started)
        self.assertEqual([], host.logged)

    def test_systemexit_is_contained(self):
        """核心回归：SystemExit 不许穿出去把整个进程带走。"""
        host = _Host(_Official(SystemExit("缺少凭据")))
        self.assertFalse(DualHost._start_official(host))     # 不抛
        self.assertTrue(host.logged and "NapCat-only" in host.logged[0])

    def test_plain_exception_is_contained(self):
        host = _Host(_Official(RuntimeError("装配失败")))
        self.assertFalse(DualHost._start_official(host))
        self.assertIn("RuntimeError", host.logged[0])

    def test_missing_credentials_is_a_normal_exception(self):
        """MissingCredentials 必须是 Exception 子类（否则 dual 兜不住）。"""
        from platforms.qq_official import MissingCredentials, QqApiError

        self.assertTrue(issubclass(MissingCredentials, QqApiError))
        self.assertTrue(issubclass(MissingCredentials, Exception))
        self.assertFalse(issubclass(MissingCredentials, SystemExit))


if __name__ == "__main__":
    unittest.main()
