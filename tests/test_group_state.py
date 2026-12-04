"""通道管控（CHANNEL_MODE / GROUP_CHANNEL_MODE）的路由矩阵。

回归背景（2026-12-04）：`allowed_transports` 的 official_only 分支写成了
`"official" in ("dual", "official_only")`（拿通道名比状态名），恒为 False，
导致该模式返回空列表 → DeliveryRouter 的 order 为空 → 该群出站被静默丢弃，
且一行日志都没有。原来的测试只把这个函数整个 monkeypatch 掉，从没测过真实实现。

跑法：python -m unittest tests.test_group_state -v
"""

import unittest

import utils.group_state as gs


class ChannelModeTest(unittest.TestCase):
    def _with(self, mode, state):
        """构造 (全局默认 mode, 该群状态 state) 并调用真实实现。"""
        orig_cfg, orig_state = gs._channel_mode_cfg, gs.group_channel_state
        gs._channel_mode_cfg = lambda: {"global": "auto", "groups": {"111": mode}}
        gs.group_channel_state = lambda gid: state
        try:
            return gs.allowed_transports("111")
        finally:
            gs._channel_mode_cfg, gs.group_channel_state = orig_cfg, orig_state

    def test_auto_follows_presence(self):
        self.assertEqual(self._with("auto", "dual"), ["official", "napcat"])
        self.assertEqual(self._with("auto", "official_only"), ["official"])
        self.assertEqual(self._with("auto", "napcat_only"), ["napcat"])
        self.assertEqual(self._with("auto", "none"), [])

    def test_official_only_never_empty_when_official_in_group(self):
        """回归点：这条在旧代码里是 []，会静默丢光该群出站。"""
        self.assertEqual(self._with("official_only", "official_only"), ["official"])
        self.assertEqual(self._with("official_only", "dual"), ["official"])

    def test_official_only_without_official_is_empty(self):
        # 官方不在群 → 明确空列表（由上层决定不发送），不是 bug
        self.assertEqual(self._with("official_only", "napcat_only"), [])
        self.assertEqual(self._with("official_only", "none"), [])

    def test_napcat_only(self):
        self.assertEqual(self._with("napcat_only", "napcat_only"), ["napcat"])
        self.assertEqual(self._with("napcat_only", "dual"), ["napcat"])
        self.assertEqual(self._with("napcat_only", "official_only"), [])

    def test_dual_mode_degrades_to_whichever_present(self):
        self.assertEqual(self._with("dual", "dual"), ["official", "napcat"])
        self.assertEqual(self._with("dual", "official_only"), ["official"])
        self.assertEqual(self._with("dual", "napcat_only"), ["napcat"])
        self.assertEqual(self._with("dual", "none"), [])

    def test_unknown_mode_falls_back_to_auto(self):
        # 配错值不该把群封死；按 auto 处理
        self.assertEqual(self._with("bogus", "napcat_only"), ["napcat"])


if __name__ == "__main__":
    unittest.main()
