"""扫码登录（utils/napcat_login.py）测试 —— 2026-12-19。

用假的 Runtime / WebUI 代替真实 docker 与 NapCat（虚拟时钟），覆盖计划书 §8.3 的场景：
指令解析、主人/私聊门禁、目标解析、绑定校验、在线不重启、离线重启→只认新码、
已扫码提示、登录成功/扫错号警告、过期自动补发 1 次、超时、并发 busy。

跑法：python -m unittest tests.test_napcat_login -v
"""

import hashlib
import json
import os
import shutil
import unittest
import uuid

import utils.napcat_login as nl

TOOLS = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ".tools")


# ---------------------------------------------------------------------------
# 假件
# ---------------------------------------------------------------------------

class FakeRT:
    """假的外部世界：虚拟时钟 + docker + WebUI。"""

    def __init__(self, root, qq="740979632"):
        self.root = root
        self.qq = qq
        self.t = 10000.0
        self.logs = []
        self.restarts = []
        self.image_times = []
        self.texts = []
        self.qr_mtime = 100.0
        self.qr_data = b"\x89PNG\r\n\x1a\nFAKEQR"
        self.account = qq
        self.token = "SECRET_TOKEN_XYZ"
        self.is_login = False
        self.login_phase = "offline"
        self.uin = ""
        self.refresh_calls = 0
        self.status_fn = None
        self.webui_post = self._post

    # --- 时钟 ---
    def now(self):
        return self.t

    def sleep(self, sec):
        self.t += float(sec)

    def read_text(self, path):
        with open(path, encoding="utf-8") as f:
            return f.read()

    def log(self, level, msg):
        self.logs.append((level, msg))

    # --- docker ---
    def run(self, cmd, timeout=20.0):
        if cmd[:2] == ["docker", "restart"]:
            self.restarts.append(cmd[2])
            self.t += 3.0
            self.qr_mtime = self.t          # 重启后新生成的二维码
            return 0, "", ""
        if cmd[:2] == ["docker", "inspect"]:
            fmt = cmd[-1]
            if "Config.Env" in fmt:
                return 0, "ACCOUNT=%s\nNAPCAT_GID=0\n" % self.account, ""
            if "NetworkMode" in fmt:
                return 0, "host", ""
            if "PortBindings" in fmt:
                return 0, "{}", ""
            return 0, "", ""
        if cmd[:2] == ["docker", "exec"]:
            rest = cmd[2:]
            if rest[1:3] == ["cat", nl.WEBUI_FILE]:
                return 0, json.dumps({"token": self.token, "port": 6099}), ""
            if rest[1:2] == ["stat"]:
                return 0, ("%d\n" % int(self.qr_mtime)), ""
            if rest[1:2] == ["cat"]:
                return 0, "", ""
            return 1, "", "unexpected exec"
        return 1, "", "unexpected command: %r" % (cmd,)

    def run_bytes(self, cmd, timeout=20.0):
        if cmd[:2] == ["docker", "exec"] and cmd[-1] == nl.QR_PATH:
            return 0, self.qr_data, ""
        return 1, b"", "unexpected"

    # --- WebUI ---
    def _post(self, path, payload, headers, timeout):
        if path == "/api/auth/login":
            want = hashlib.sha256((self.token + ".napcat").encode()).hexdigest()
            if payload.get("hash") != want:
                raise nl.WebUIError("HTTP 401")
            return {"code": 0, "data": {"Credential": "CRED-1"}}
        if path == "/api/QQLogin/CheckLoginStatus":
            if self.status_fn is not None:
                return {"code": 0, "data": self.status_fn(self)}
            return {"code": 0, "data": {"isLogin": self.is_login,
                                         "loginPhase": self.login_phase}}
        if path == "/api/QQLogin/GetQQLoginInfo":
            return {"code": 0, "data": {"uin": self.uin, "nick": "x", "online": self.is_login}}
        if path == "/api/QQLogin/RefreshQRcode":
            self.refresh_calls += 1
            self.qr_mtime = self.t
            return {"code": 0, "data": {}}
        raise nl.WebUIError("404 " + path)


def _make_root():
    """在 .tools 下建一个临时"仓库根"：脚本/registry + 一个实例目录。"""
    root = os.path.join(TOOLS, "nl-test-" + uuid.uuid4().hex[:8])
    os.makedirs(os.path.join(root, "脚本", "registry"), exist_ok=True)
    os.makedirs(os.path.join(root, "740979632"), exist_ok=True)
    with open(os.path.join(root, "740979632", "config.json"), "w", encoding="utf-8") as f:
        json.dump({"BOT_QQ": 740979632, "BOT_NAME": "依星"}, f)
    with open(os.path.join(root, "脚本", "registry", "740979632.sh"), "w", encoding="utf-8") as f:
        f.write('INST_MODE="dual"\nINST_QQ="740979632"\nINST_CONTAINER="napcat"\n'
                'INST_PROJECT_DIR="%s"\nINST_BOT_NAME="依星"\n' % os.path.join(root, "740979632"))
    with open(os.path.join(root, "脚本", "registry", "qqbot.sh"), "w", encoding="utf-8") as f:
        f.write('INST_MODE="official"\nINST_QQ="qqbot"\nINST_PROJECT_DIR="%s/qqbot"\n' % root)
    return root


def _event(**kw):
    ev = {"post_type": "message", "message_type": "private", "user_id": "2840771765",
          "raw_message": "扫码登录 依星", "message_id": "m1",
          "message": [{"type": "text", "data": {"text": "扫码登录 依星"}}]}
    ev.update(kw)
    return ev


class _Base(unittest.TestCase):
    def setUp(self):
        self.root = _make_root()
        self._orig_root = nl._repo_root
        nl._repo_root = lambda: self.root
        # MASTER_QQ 走 config：直接打桩 utils.config.get_config
        import utils.config as uc
        self._orig_get = uc.get_config
        uc.get_config = lambda k, d=None: ([2840771765] if k == "MASTER_QQ" else d)

    def tearDown(self):
        import utils.config as uc
        uc.get_config = self._orig_get
        nl._repo_root = self._orig_root
        shutil.rmtree(self.root, ignore_errors=True)

    # -- 公共：同步跑完一条指令 --
    def _run(self, rt, event=None, **kw):
        sent = kw.pop("sent", [])

        def send(ev, msg):
            sent.append(msg)
            if isinstance(msg, list):      # 图片段：给 status_fn 当"已发码"的时间锚点
                rt.image_times.append(rt.t)

        nl.handle_command(event or _event(), rt=rt, send=send, manager=nl.SessionManager(),
                          spawn=lambda fn: fn(), **kw)
        return sent


# ---------------------------------------------------------------------------
# 纯函数
# ---------------------------------------------------------------------------

class ParseTest(unittest.TestCase):
    def test_parse(self):
        self.assertEqual(("扫码登录", "依星"), nl.parse_command("扫码登录 依星"))
        self.assertEqual(("扫码登录", "740979632"), nl.parse_command("/扫码登录 740979632"))
        self.assertEqual(("二维码登录", ""), nl.parse_command("二维码登录"))
        self.assertEqual(("扫码登录", "依星"), nl.parse_command("  ／扫码登录：依星 "))
        self.assertIsNone(nl.parse_command("扫码登录一下"))
        self.assertIsNone(nl.parse_command("帮我扫码登录"))
        self.assertIsNone(nl.parse_command(""))
        self.assertIsNone(nl.parse_command("关注 123"))


class RegistryTest(_Base):
    def test_list_targets_excludes_official(self):
        ts = nl.list_targets(self.root)
        self.assertEqual(["740979632"], [t.qq for t in ts])
        self.assertEqual("napcat", ts[0].container)

    def test_resolve(self):
        ts = nl.list_targets(self.root)
        self.assertEqual("740979632", nl.resolve_target("依星", ts).qq)
        self.assertEqual("740979632", nl.resolve_target("740979632", ts).qq)
        self.assertEqual("740979632", nl.resolve_target("依", ts).qq)
        self.assertIsNone(nl.resolve_target("不存在", ts))
        self.assertIsNone(nl.resolve_target("", ts))


# ---------------------------------------------------------------------------
# 指令门禁
# ---------------------------------------------------------------------------

class GateTest(_Base):
    def test_non_master_denied(self):
        rt = FakeRT(self.root)
        sent = self._run(rt, event=_event(user_id="999"))
        self.assertEqual(["「扫码登录」仅主人可用。"], sent)
        self.assertEqual([], rt.restarts)

    def test_group_silently_ignored(self):
        rt = FakeRT(self.root)
        sent = []
        ok = nl.handle_command(_event(message_type="group"), rt=rt,
                               send=lambda ev, m: sent.append(m),
                               manager=nl.SessionManager(), spawn=lambda fn: fn())
        self.assertFalse(ok)
        self.assertEqual([], sent)
        self.assertEqual([], rt.restarts)

    def test_usage_without_arg(self):
        rt = FakeRT(self.root)
        sent = self._run(rt, event=_event(raw_message="扫码登录"))
        self.assertIn("用法", sent[0])
        self.assertIn("依星", sent[0])

    def test_unknown_target(self):
        rt = FakeRT(self.root)
        sent = self._run(rt, event=_event(raw_message="扫码登录 没这个"))
        self.assertIn("没有找到", sent[0])

    def test_official_instance_not_offered(self):
        rt = FakeRT(self.root)
        sent = self._run(rt, event=_event(raw_message="扫码登录 qqbot"))
        self.assertIn("没有找到", sent[0])

    def test_master_via_openid(self):
        ev = _event(user_id="openid-abc")
        ev["_qq_official"] = {"user_openid": "openid-abc"}
        import utils.config as uc
        uc.get_config = lambda k, d=None: (["2840771765", "openid-abc"] if k == "MASTER_QQ" else d)
        self.assertTrue(nl.is_master_event(ev))
        uc.get_config = lambda k, d=None: ([2840771765] if k == "MASTER_QQ" else d)
        self.assertFalse(nl.is_master_event(ev))

    def test_busy_second_command(self):
        rt = FakeRT(self.root)
        mgr = nl.SessionManager()
        sent = []
        pending = []
        kw = dict(rt=rt, send=lambda ev, m: sent.append(m), manager=mgr,
                  spawn=lambda fn: pending.append(fn))
        nl.handle_command(_event(), **kw)
        nl.handle_command(_event(), **kw)
        self.assertTrue(any("正在处理上一次请求" in m for m in sent))
        self.assertEqual(1, len(pending))
        pending[0]()                   # 把第一次跑完
        self.assertFalse(mgr.busy("740979632"))


# ---------------------------------------------------------------------------
# 状态机
# ---------------------------------------------------------------------------

class SessionTest(_Base):
    def _rt_online(self):
        rt = FakeRT(self.root)
        rt.is_login = True
        rt.uin = "740979632"
        return rt

    def test_already_online_no_restart(self):
        rt = self._rt_online()
        sent = self._run(rt)
        self.assertTrue(any("已在线，无需扫码登录" in m for m in sent))
        self.assertEqual([], rt.restarts)

    def test_online_uin_mismatch_warns(self):
        rt = self._rt_online()
        rt.uin = "999999"
        sent = self._run(rt)
        self.assertTrue(any("不是后台绑定的" in m for m in sent))

    def test_bot_qq_mismatch_refused(self):
        with open(os.path.join(self.root, "740979632", "config.json"), "w", encoding="utf-8") as f:
            json.dump({"BOT_QQ": 123}, f)
        rt = FakeRT(self.root)
        sent = self._run(rt)
        self.assertTrue(sent[0].startswith("拒绝"))
        self.assertEqual([], rt.restarts)

    def test_accounts_layout_config_fallback(self):
        # 2026-12-27：多账号迁移后 registry 的 INST_PROJECT_DIR 还是旧目录（没 config.json），
        # 实际 config 在 accounts/<qq>/config.json → 不能因此被「读不到 config」拒绝
        os.remove(os.path.join(self.root, "740979632", "config.json"))
        d = os.path.join(self.root, "accounts", "740979632")
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, "config.json"), "w", encoding="utf-8") as f:
            json.dump({"BOT_QQ": 740979632, "BOT_NAME": "依星"}, f)
        rt = self._rt_online()
        sent = self._run(rt)
        self.assertTrue(any("已在线，无需扫码登录" in str(m) for m in sent), sent)

    def test_account_mismatch_refused(self):
        rt = FakeRT(self.root)
        rt.account = "123"
        sent = self._run(rt)
        self.assertTrue(sent[0].startswith("拒绝"))
        self.assertEqual([], rt.restarts)

    def test_offline_full_success_flow(self):
        rt = FakeRT(self.root)

        def status(r):
            if not r.image_times:
                return {"isLogin": False, "loginPhase": "offline"}
            el = r.t - r.image_times[0]
            if el < 5:
                return {"isLogin": False, "loginPhase": "waiting_qrcode"}
            if el < 20:
                return {"isLogin": False, "loginPhase": "qrcode_scanned"}
            r.uin = "740979632"
            return {"isLogin": True, "loginPhase": "ready"}

        rt.status_fn = status
        sent = self._run(rt)
        joined = "\n".join(str(m) for m in sent)
        self.assertIn("正在重启 NapCat 刷新二维码", joined)
        self.assertEqual(["napcat"], rt.restarts)
        self.assertIn("扫码完成，请在手机 QQ 上点击「登录」确认。", sent)
        self.assertTrue(any("登录成功" in m for m in sent))
        self.assertTrue(any(isinstance(m, list) for m in sent), "应发过二维码图片")
        # 二维码图片应是 base64 段
        img = [m for m in sent if isinstance(m, list)][0][0]
        self.assertEqual("image", img["type"])
        self.assertTrue(img["data"]["file"].startswith("base64://"))

    def test_old_qr_is_never_sent(self):
        rt = FakeRT(self.root)
        rt.qr_mtime = 100.0        # 旧图（早于重启）
        # 重启后也不刷新（模拟没有新码）

        def run(self_rt, cmd, timeout=20.0):
            if cmd[:2] == ["docker", "restart"]:
                self_rt.restarts.append(cmd[2])
                return 0, "", ""
            return FakeRT.run(self_rt, cmd, timeout)

        rt.run = lambda cmd, timeout=20.0: run(rt, cmd, timeout)
        rt.status_fn = lambda r: {"isLogin": False, "loginPhase": "offline"}
        sent = self._run(rt)
        self.assertFalse(any(isinstance(m, list) for m in sent), "旧二维码不许发出去")
        self.assertTrue(any("二维码生成超时" in m for m in sent))

    def test_resend_once_then_timeout(self):
        rt = FakeRT(self.root)
        rt.status_fn = lambda r: {"isLogin": False, "loginPhase": "waiting_qrcode"}
        sent = self._run(rt)
        # 第一次发图 + 过期自动补发一次 = 2 张图
        self.assertEqual(2, sum(1 for m in sent if isinstance(m, list)))
        self.assertEqual(1, sum(1 for m in sent if "已过期" in str(m)))
        self.assertTrue(any("扫码超时" in m for m in sent))

    def test_uin_mismatch_after_login(self):
        rt = FakeRT(self.root)
        rt.uin = "111222333"

        def status(r):
            if not r.image_times:
                return {"isLogin": False, "loginPhase": "offline"}
            return {"isLogin": True, "loginPhase": "ready"}

        rt.status_fn = status
        sent = self._run(rt)
        self.assertTrue(any("请确认是否扫错了号" in m for m in sent))

    def test_timeout_without_login(self):
        rt = FakeRT(self.root)
        rt.status_fn = lambda r: {"isLogin": False, "loginPhase": "waiting_qrcode"}
        sent = self._run(rt)
        self.assertTrue(any("扫码超时" in m for m in sent))

    def test_token_never_leaks(self):
        rt = FakeRT(self.root)
        rt.status_fn = lambda r: ({"isLogin": False, "loginPhase": "offline"})
        sent = self._run(rt)
        blob = "\n".join(str(m) for m in sent) + "\n" + "\n".join(str(x) for x in rt.logs)
        self.assertNotIn("SECRET_TOKEN_XYZ", blob)
        self.assertNotIn("CRED-1", blob)


if __name__ == "__main__":
    unittest.main()
