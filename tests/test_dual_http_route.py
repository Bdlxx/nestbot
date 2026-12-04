"""dual 的 `http_get` 分流（2026-12-04）。

回归背景：官方 transport 在 `install_global=False` 时也装了全局 http 后端，导致 dual
（依星）进程里 NapCat 侧查询能力全被官方语义接管：
`send_like` 恒失败（点赞挂）、`get_group_member_list` 返回空（排行昵称丢）、
`get_group_info` 对未绑定群返回 None（日志群名退化成群号）。

修法：官方后端只在官方独占进程安装；dual 由 `DualHost._http_route` 按参数形态分流
——数字 ID（QQ/群号）先走 NapCat，openid 先走官方，另一边返回 None 再回退一次。

跑法：python -m unittest tests.test_dual_http_route -v
"""

import unittest
from unittest import mock

import utils.api
from transports.dual import DualHost


class _Shim:
    """官方发送桥的最小替身。"""

    def __init__(self, result):
        self.result = result
        self.calls = []

    def http_api(self, action, params):
        self.calls.append(params)
        return self.result


class _Runtime:
    def __init__(self, shim):
        self.shim = shim


class _Transport:
    """OfficialTransport 的最小替身（`_http_route` 经 .runtime.shim 取发送桥）。"""

    def __init__(self, shim):
        self.runtime = _Runtime(shim)


class _Host:
    """DualHost 的最小替身：`_http_route` 只需要 official.runtime.shim 和 log。"""

    def __init__(self, shim):
        self.official = _Transport(shim)
        self.log = lambda *_a, **_k: None


class DualHttpRouteTest(unittest.TestCase):
    def _route(self, shim_result, napcat_result, action, params):
        shim = _Shim(shim_result)
        host = _Host(shim)
        with mock.patch.object(utils.api, "http_get_napcat",
                               return_value=napcat_result) as m:
            res = DualHost._http_route(host, action, params)
        return res, shim, m

    def test_numeric_id_goes_napcat_first(self):
        """点赞：send_like 的 user_id 是数字 → 必须走 NapCat，不能再被官方拒绝。"""
        res, shim, m = self._route({"status": "failed"}, {"status": "ok", "data": {}},
                                   "send_like", {"user_id": "1073464827", "times": 10})
        self.assertEqual("ok", res["status"])
        m.assert_called_once()
        self.assertEqual([], shim.calls, "数字 ID 不该先问官方")

    def test_openid_goes_official_first(self):
        res, shim, m = self._route({"status": "ok", "data": {"group_name": "官方群"}},
                                   {"status": "ok", "data": {"group_name": "NapCat群"}},
                                   "get_group_info", {"group_id": "A1B2C3D4E5"})
        self.assertEqual("官方群", res["data"]["group_name"])
        self.assertEqual(1, len(shim.calls))
        m.assert_not_called()

    def test_official_none_falls_back_to_napcat(self):
        """官方查不到（未绑定）→ 回退 NapCat，而不是直接返回 None。"""
        res, _shim, m = self._route(None, {"status": "ok", "data": {"group_name": "回退群"}},
                                    "get_group_info", {"group_id": "OPENIDXYZ"})
        self.assertEqual("回退群", res["data"]["group_name"])
        m.assert_called_once()

    def test_napcat_failed_then_official_ok(self):
        """NapCat 认识这个 ID 但查不到（官方独有消息）→ 官方还能兜住。"""
        res, shim, m = self._route({"status": "ok", "data": {"from": "official"}},
                                   {"status": "failed", "data": {}},
                                   "get_msg", {"message_id": "123456789"})
        self.assertEqual("official", res["data"]["from"])
        self.assertEqual(1, len(shim.calls))

    def test_both_none_returns_none(self):
        res, _shim, _m = self._route(None, None, "get_stranger_info", {"user_id": "ABCDEF"})
        self.assertIsNone(res)

    def test_caller_params_not_mutated(self):
        params = {"group_id": "315471269"}
        self._route({"status": "ok"}, {"status": "ok"},
                    "get_group_member_list", params)
        self.assertEqual({"group_id": "315471269"}, params)


if __name__ == "__main__":
    unittest.main()
