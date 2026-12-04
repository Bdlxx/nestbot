# -*- coding: utf-8 -*-
"""群号自动绑定离线测试（不联网、不需要官方凭据）

覆盖：
- 候选唯一 → 直接绑，不发校验消息
- 无候选 → 不绑、不刷消息
- 候选多个 + 内容唯一 → 按内容绑（零打扰）
- 候选多个 + 内容歧义 → 走校验码：发码 → 被"看到" → 绑 → **撤回校验消息**
- 校验码命中多个群 / 超时 → 放弃，不误绑
- 绑定写入失败 → 错误原因透传
- 节流：同一群短时间内只尝试一次
- probe 异常 → 不影响主流程（返回失败而非抛异常）

跑法：python3 -m unittest tests.test_autobind -v
"""

import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from platforms import autobind as ab  # noqa: E402


class FakeTime:
    """把 time.time/sleep 换成可控时钟：校验码轮询不必真等 45 秒。"""

    def __init__(self, start=1000.0):
        self.t = start

    def time(self):
        return self.t

    def sleep(self, seconds):
        self.t += float(seconds)


class FakeProbe:
    def __init__(self, candidates=None, texts=None, raises=False, messages=None):
        self._candidates = list(candidates) if candidates is not None else None
        self._texts = dict(texts or {})
        self._messages = dict(messages or {})   # text -> [msg dict]
        self._raises = raises
        self.calls = []

    def candidates(self, official_qq):
        self.calls.append(("candidates", official_qq))
        if self._raises:
            raise RuntimeError("napcat 不可达")
        return list(self._candidates or [])

    def find_text(self, text, candidates=None, within_sec=600, now=None):
        self.calls.append(("find", text, len(candidates or [])))
        if self._raises:
            raise RuntimeError("napcat 不可达")
        return list(self._texts.get(text, []))

    def feed(self, text, matches):
        self._texts[text] = list(matches)

    def find_message(self, group_id, text, *, within_sec=120, count=15, now=None):
        self.calls.append(("find_message", group_id, text))
        if self._raises:
            raise RuntimeError("napcat 不可达")
        return [m for m in self._messages.get(text, []) if m.get("group_id") == str(group_id)]


def cand(gid, name="", inst="依星", bot_qq="740979632"):
    return {"group_id": str(gid), "name": name, "inst_name": inst, "bot_qq": bot_qq}


class AutoBinderTest(unittest.TestCase):
    def setUp(self):
        self.fake_time = FakeTime()
        self._orig_time = ab.time
        ab.time = self.fake_time

    def tearDown(self):
        ab.time = self._orig_time

    def make(self, probe, **kw):
        kw.setdefault("log", lambda *a, **k: None)
        kw.setdefault("poll_interval", 1.0)
        kw.setdefault("poll_timeout", 10)
        return ab.AutoBinder(probe, kw.pop("official_qq", "4016403846"), **kw)

    def test_single_candidate_binds_without_message(self):
        probe = FakeProbe([cand("315471269", "测试群")])
        binder = self.make(probe)
        sent, bound, recalled = [], [], []
        res = binder.try_bind(
            group_openid="G1", trigger_text="随便说句",
            send_token=lambda t: (sent.append(t) or "mid"),
            bind=lambda gid, name: (bound.append((gid, name)) or (True, "ok")),
            recall=lambda mid: recalled.append(mid),
        )
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["group_id"], "315471269")
        self.assertEqual(res["method"], "候选唯一")
        self.assertEqual(bound, [("315471269", "测试群")])
        self.assertEqual(sent, [], "候选唯一时不该往群里发校验消息")

    def test_no_candidate_does_nothing(self):
        probe = FakeProbe([])
        binder = self.make(probe)
        res = binder.try_bind(group_openid="G1", trigger_text="hi",
                              send_token=lambda t: "mid",
                              bind=lambda gid, name: (True, "ok"))
        self.assertFalse(res["ok"])
        self.assertIn("没有", res["reason"])

    def test_multi_candidate_content_match(self):
        probe = FakeProbe([cand("1111"), cand("2222")])
        probe.feed("晚上好呀", [cand("2222", "二群")])
        binder = self.make(probe)
        sent, bound = [], []
        res = binder.try_bind(
            group_openid="G1", trigger_text="晚上好呀",
            send_token=lambda t: (sent.append(t) or "mid"),
            bind=lambda gid, name: (bound.append(gid) or (True, "ok")),
        )
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["method"], "内容匹配")
        self.assertEqual(bound, ["2222"])
        self.assertEqual(sent, [])

    def test_multi_candidate_ambiguous_then_token(self):
        probe = FakeProbe([cand("1111"), cand("2222")])
        probe.feed("hello", [cand("1111"), cand("2222")])   # 内容歧义
        binder = self.make(probe)
        sent, bound, recalled = [], [], []

        def send_token(text):
            sent.append(text)
            code = text.rsplit(" ", 1)[-1]
            probe.feed(code, [cand("2222", "二群")])         # 下一轮轮询能看到
            return "mid-1"

        res = binder.try_bind(
            group_openid="G1", trigger_text="hello",
            send_token=send_token,
            bind=lambda gid, name: (bound.append(gid) or (True, "ok")),
            recall=lambda mid: recalled.append(mid),
        )
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["method"], "校验码")
        self.assertEqual(bound, ["2222"])
        self.assertEqual(len(sent), 1, "应只发一条校验消息")
        self.assertTrue(sent[0].startswith("绑定校验 "))
        self.assertEqual(recalled, ["mid-1"], "绑定成功要撤回校验消息")

    def test_token_seen_in_two_groups_gives_up(self):
        probe = FakeProbe([cand("1111"), cand("2222")])
        probe.feed("hello", [cand("1111"), cand("2222")])
        binder = self.make(probe)
        bound = []

        def send_token(text):
            code = text.rsplit(" ", 1)[-1]
            probe.feed(code, [cand("1111"), cand("2222")])
            return "mid"

        res = binder.try_bind(group_openid="G1", trigger_text="hello",
                              send_token=send_token,
                              bind=lambda gid, name: (bound.append(gid) or (True, "ok")))
        self.assertFalse(res["ok"])
        self.assertEqual(bound, [], "歧义时绝不能瞎绑")

    def test_token_timeout(self):
        probe = FakeProbe([cand("1111"), cand("2222")])
        probe.feed("hello", [cand("1111"), cand("2222")])
        binder = self.make(probe, poll_timeout=5)
        res = binder.try_bind(group_openid="G1", trigger_text="hello",
                              send_token=lambda t: "mid",
                              bind=lambda gid, name: (True, "ok"))
        self.assertFalse(res["ok"])
        self.assertIn("没被其他机器人看到", res["reason"])

    def test_bind_failure_propagates(self):
        probe = FakeProbe([cand("315471269")])
        binder = self.make(probe)
        res = binder.try_bind(group_openid="G1", trigger_text="",
                              send_token=lambda t: "mid",
                              bind=lambda gid, name: (False, "群号已被别的群占用"))
        self.assertFalse(res["ok"])
        self.assertIn("占用", res["reason"])

    def test_probe_error_is_not_fatal(self):
        probe = FakeProbe(raises=True)
        binder = self.make(probe)
        res = binder.try_bind(group_openid="G1", trigger_text="hi",
                              send_token=lambda t: "mid",
                              bind=lambda gid, name: (True, "ok"))
        self.assertFalse(res["ok"])

    def test_short_text_skips_content_match(self):
        probe = FakeProbe([cand("1111"), cand("2222")])
        probe.feed("?", [cand("1111")])              # 即使只有一处命中也不该用
        binder = self.make(probe)
        sent, bound = [], []

        def send_token(text):
            sent.append(text)
            probe.feed(text.rsplit(" ", 1)[-1], [cand("1111")])
            return "mid"

        res = binder.try_bind(group_openid="G1", trigger_text="?",
                              send_token=send_token,
                              bind=lambda gid, name: (bound.append(gid) or (True, "ok")))
        self.assertTrue(res["ok"])
        self.assertEqual(res["method"], "校验码", "太短的内容不该参与内容匹配")
        self.assertEqual(sent and len(sent), 1)

    # ---------------- 发言人识别 ----------------
    def _msg(self, qq, nick, text="晚上好呀", gid="315471269"):
        return {"group_id": gid, "user_id": qq, "nick": nick,
                "msg_text": text, "msg_time": 0}

    def test_identify_user_unique(self):
        probe = FakeProbe(messages={"晚上好呀": [self._msg("2551736206", "羽笙")]})
        binder = self.make(probe)
        res = binder.identify_user("315471269", "晚上好呀", nick="羽笙", card="")
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["qq"], "2551736206")

    def test_identify_user_uses_card_or_nickname(self):
        probe = FakeProbe(messages={"晚上好呀": [self._msg("2551736206", "群名片A")]})
        binder = self.make(probe)
        res = binder.identify_user("315471269", "晚上好呀", nick="羽笙", card="群名片A")
        self.assertTrue(res["ok"], res)

    def test_identify_user_nickname_mismatch(self):
        probe = FakeProbe(messages={"晚上好呀": [self._msg("2551736206", "羽笙")]})
        binder = self.make(probe)
        res = binder.identify_user("315471269", "晚上好呀", nick="别人", card="别人")
        self.assertFalse(res["ok"])

    def test_identify_user_ambiguous(self):
        probe = FakeProbe(messages={"晚上好呀": [
            self._msg("111111", "羽笙"), self._msg("222222", "羽笙")]})
        binder = self.make(probe)
        res = binder.identify_user("315471269", "晚上好呀", nick="羽笙", card="")
        self.assertFalse(res["ok"])
        self.assertIn("无法确定", res["reason"])

    def test_identify_user_short_text_skipped(self):
        probe = FakeProbe(messages={"嗯": [self._msg("111111", "羽笙", "嗯")]})
        binder = self.make(probe)
        res = binder.identify_user("315471269", "嗯", nick="羽笙")
        self.assertFalse(res["ok"])
        self.assertNotIn("find_message", [c[0] for c in probe.calls])

    def test_identify_user_not_found(self):
        probe = FakeProbe(messages={})
        binder = self.make(probe)
        res = binder.identify_user("315471269", "晚上好呀", nick="羽笙")
        self.assertFalse(res["ok"])
        self.assertIn("没找到", res["reason"])

    def test_throttle(self):
        binder = self.make(FakeProbe([]), throttle_sec=600)
        self.assertTrue(binder.should_try("G1", now=1000))
        self.assertFalse(binder.should_try("G1", now=1100))
        self.assertTrue(binder.should_try("G1", now=1700))
        self.assertTrue(binder.should_try("G2", now=1700))

    def test_backoff_and_give_up(self):
        binder = self.make(FakeProbe([]), throttle_sec=600, max_tries=3)
        self.assertTrue(binder.should_try("G1", now=1000))
        binder.note_result("G1", False)                  # 第 1 次失败 → 下次等 2x
        self.assertFalse(binder.should_try("G1", now=1000 + 900))
        self.assertTrue(binder.should_try("G1", now=1000 + 1300))
        binder.note_result("G1", False)                  # 第 2 次失败 → 4x
        self.assertFalse(binder.should_try("G1", now=1000 + 1300 + 2000))
        self.assertTrue(binder.should_try("G1", now=1000 + 1300 + 2500))
        binder.note_result("G1", False)                  # 第 3 次失败 → 不再尝试
        self.assertFalse(binder.should_try("G1", now=999999))
        binder.note_result("G1", True)                   # 成功后可恢复
        self.assertTrue(binder.should_try("G1", now=1000000))


if __name__ == "__main__":
    unittest.main(verbosity=2)
