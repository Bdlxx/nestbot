# -*- coding: utf-8 -*-
"""2027-01-02 审查可靠性修复回归：Dispatcher 并发、echo 清理、状态卡临时文件、router 不阻塞收线程、
ui_card 默认模板硬校验、main.py SIGTERM、install.sh registry 转义。"""
import os
import shutil
import sys
import tempfile
import textwrap
import threading
import time
import unittest
from types import SimpleNamespace
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from core.dispatch import Dispatcher  # noqa: E402
from delivery.router import DeliveryRouter  # noqa: E402
from transports.base import Capabilities  # noqa: E402
import utils.api as uapi  # noqa: E402

NOW = 1_800_000_000


def _ev(text="hi", *, uid="2840771765", mid=1, ts=NOW, gid="901287155"):
    return {"time": ts, "self_id": 740979632, "post_type": "message",
            "message_type": "group", "group_id": gid, "user_id": uid,
            "message_id": mid, "message": [{"type": "text", "data": {"text": text}}],
            "raw_message": text,
            "sender": {"user_id": uid, "nickname": "tester", "card": "测试甲"}}


class DispatcherConcurrencyTest(unittest.TestCase):
    def test_concurrent_submit_stats_exact(self):
        d = Dispatcher([lambda e: True], store=None, log=lambda _m: None)

        def worker(tid):
            for i in range(200):
                d.submit("napcat", _ev(f"t{tid}-{i}", mid=tid * 1000 + i))

        ts = [threading.Thread(target=worker, args=(t,)) for t in range(4)]
        for t in ts:
            t.start()
        for t in ts:
            t.join(20)
        st = d.stats()
        self.assertEqual(st["events"], 800)
        self.assertEqual(st["dispatched"], 800)
        self.assertEqual(st["handled"], 800)

    def test_identity_pair_not_lost_under_concurrency(self):
        """两个 transport 线程同时 observe：每轮必须恰好配对成功 1 次（不能因竞态漏配）。"""
        for _round in range(30):
            seen = []
            d = Dispatcher([lambda e: False], store=None, log=lambda _m: None,
                           on_identity=lambda off, nc, sid: seen.append((off, nc, sid)))
            barrier = threading.Barrier(2)

            def t_nap():
                barrier.wait(5)
                d.submit("napcat", _ev("同一句话", uid="2840771765", mid=2))

            def t_off():
                barrier.wait(5)
                d.observe_identity("official", _ev("同一句话", uid="OPENID_ABC", mid=1))

            a, b = threading.Thread(target=t_nap), threading.Thread(target=t_off)
            a.start(); b.start(); a.join(10); b.join(10)
            self.assertEqual(len(seen), 1, f"round {_round}: {seen}")


class EchoCleanupTest(unittest.TestCase):
    def setUp(self):
        uapi.reset_api_states()

    def tearDown(self):
        uapi.reset_api_states()

    def test_stale_echo_callbacks_are_pruned(self):
        st = uapi._st()
        uapi.register_echo("old", lambda e: None)
        st.echo_ts["old"] = time.time() - 10000
        uapi.register_echo("new", lambda e: None)
        self.assertNotIn("old", st.echo_callbacks)
        self.assertNotIn("old", st.echo_ts)
        self.assertIn("new", st.echo_callbacks)
        uapi.handle_ws_echo({"echo": "new", "status": "ok"})
        self.assertNotIn("new", st.echo_callbacks)
        self.assertNotIn("new", st.echo_ts)

    def test_echo_callbacks_capped(self):
        st = uapi._st()
        for i in range(560):
            uapi.register_echo(f"e{i}", lambda e: None)
        self.assertLessEqual(len(st.echo_callbacks), 500)
        self.assertLessEqual(len(st.echo_ts), 500)


class StatusCardCleanupTest(unittest.TestCase):
    def test_prune_old_and_unlink_quiet(self):
        from utils import status_card
        with tempfile.TemporaryDirectory() as d:
            old = os.path.join(d, "status_1.png")
            fresh = os.path.join(d, "status_2.png")
            sub = os.path.join(d, "avatars")
            os.makedirs(sub)
            avatar = os.path.join(sub, "old.png")
            for p in (old, fresh, avatar):
                with open(p, "wb") as f:
                    f.write(b"x")
            os.utime(old, (time.time() - 3600, time.time() - 3600))
            os.utime(avatar, (time.time() - 3600, time.time() - 3600))
            status_card._prune_old(d)
            self.assertFalse(os.path.exists(old))
            self.assertTrue(os.path.exists(fresh))
            self.assertTrue(os.path.exists(avatar))       # 子目录（头像缓存）不动
            status_card.unlink_quiet(fresh)
            self.assertFalse(os.path.exists(fresh))
            status_card.unlink_quiet(fresh)               # 幂等

    def test_send_png_deletes_temp_file(self):
        from utils import group_status
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "status_x.png")
            with open(p, "wb") as f:
                f.write(b"png")
            with mock.patch.object(group_status, "send_message") as sm:
                self.assertTrue(group_status._send_png({"message_type": "private"}, p))
                self.assertTrue(sm.called)
            self.assertFalse(os.path.exists(p))


OFFICIAL_CAPS = Capabilities(text=True, image=True, voice=True, video=True, file=True,
                             forward=False, card_tuwen=True, markdown=True, keyboard=True,
                             at_all=False, quote=True, member_list=False, like=False)
NAPCAT_CAPS = Capabilities(text=True, image=True, sticker=True, voice=True, video=True,
                           file=True, forward=True, card_tuwen=True, markdown=False,
                           keyboard=False, at_all=True, quote=True, member_list=True, like=True)


class RouterGapAsyncTest(unittest.TestCase):
    def test_cross_transport_gap_does_not_block_caller(self):
        sent = []
        lock = threading.Lock()

        def sender(name):
            def _send(event, segs, on_ok):
                with lock:
                    sent.append((name, time.monotonic()))
                return True
            return _send

        router = DeliveryRouter({"official": sender("official"), "napcat": sender("napcat")},
                                {"official": OFFICIAL_CAPS, "napcat": NAPCAT_CAPS},
                                order=("official", "napcat"), gap_sec=0.4,
                                log=lambda _m: None)
        segs = [{"type": "text", "data": {"text": "hi"}},
                {"type": "video", "data": {"url": "u"}}]
        import utils.group_state as gs
        with mock.patch.object(gs, "allowed_transports", return_value=["official", "napcat"]), \
             mock.patch.object(gs, "napcat_in_group", return_value=True):
            t0 = time.monotonic()
            ok = router.send(_ev(), segs)
            elapsed = time.monotonic() - t0
            self.assertTrue(ok)
            self.assertLess(elapsed, 0.3, "send() 不应在收线程里等跨通道间隔")
            deadline = time.monotonic() + 3
            while time.monotonic() < deadline and len(sent) < 2:
                time.sleep(0.02)
        self.assertEqual([x[0] for x in sent], ["official", "napcat"])
        self.assertGreaterEqual(sent[1][1] - sent[0][1], 0.3)


class UiCardDefaultEnforcementTest(unittest.TestCase):
    def test_template_without_default_is_rejected(self):
        from utils.ui_card import registry
        orig = (dict(registry._TEMPLATES), dict(registry._DEFAULTS),
                list(registry._LOAD_ERRORS), registry._LOADED)
        try:
            registry._TEMPLATES.clear()
            registry._DEFAULTS.clear()
            registry._LOAD_ERRORS.clear()
            registry._TEMPLATES[("status", "nodefault")] = SimpleNamespace(
                purpose="status", name="nodefault", is_default=False)
            registry._finalize_defaults()
            self.assertNotIn(("status", "nodefault"), registry._TEMPLATES)
            self.assertTrue(any("缺少 is_default" in e for e in registry._LOAD_ERRORS))
        finally:
            registry._TEMPLATES.clear(); registry._TEMPLATES.update(orig[0])
            registry._DEFAULTS.clear(); registry._DEFAULTS.update(orig[1])
            registry._LOAD_ERRORS[:] = orig[2]
            registry._LOADED = orig[3]


class MainSigtermTest(unittest.TestCase):
    def test_main_handles_sigterm(self):
        with open(os.path.join(ROOT, "main.py"), encoding="utf-8") as f:
            src = f.read()
        self.assertIn("SIGTERM", src)
        self.assertIn("_on_stop", src)
        self.assertIn("while not stop_evt.is_set():", src)


class InstallShRegistryEscapeTest(unittest.TestCase):
    def test_source_uses_printf_q(self):
        with open(os.path.join(ROOT, "脚本", "install.sh"), encoding="utf-8") as f:
            src = f.read()
        for line in ("printf 'INST_QQ=%q\\n'", "printf 'INST_BOT_NAME=%q\\n'",
                     "printf 'INST_WS=%q\\n'", "printf 'INST_MULTI_ROOT=%q\\n'"):
            self.assertIn(line, src)
        self.assertIn('[[ "$qq" =~ ^[0-9]+$ ]]', src)
        # registry 路径必须单独一行算（同一行 `local qq=$1 f=".../${qq}.sh"` 里 ${qq} 会先展开为空）
        self.assertNotIn('local qq=$1 f="$INSTANCES_DIR/${qq}.sh"', src)

    @unittest.skipUnless(shutil.which("bash") or os.path.isfile("C:/Program Files/Git/bin/bash.exe"),
                         "需要 bash")
    def test_injection_value_roundtrips_without_execution(self):
        bash = shutil.which("bash") or "C:/Program Files/Git/bin/bash.exe"
        install_sh = os.path.join(ROOT, "脚本", "install.sh")
        import subprocess
        try:
            probe = subprocess.run([bash, "-c", "echo __bash_ok__"], capture_output=True,
                                   text=True, timeout=30)
        except Exception as e:
            self.skipTest(f"bash 无法启动：{type(e).__name__}: {e}")
        if probe.returncode != 0 or "__bash_ok__" not in (probe.stdout or ""):
            self.skipTest("bash 在本环境不可用（沙箱/信号管道限制）: "
                          + ((probe.stderr or "").strip().splitlines() or [""])[-1])
        with tempfile.TemporaryDirectory() as tmp:
            marker = os.path.join(tmp, "pwned").replace("\\", "/")
            home = os.path.join(tmp, "home")
            os.makedirs(home)
            evil = 'evil"; touch %s; echo "' % marker
            wrapper = textwrap.dedent(r'''
                set -u
                cd "$1"
                export HOME="$2"
                eval "$(sed '/入口/q' "$3")"
                INST_QQ=123; INST_CONTAINER=c; INST_PROJECT_DIR=/p; INST_NAP_DIR=/n
                INST_SCREEN=s; INST_HTTP=http://x; INST_WS='ws://x/?access_token=t&a=b'
                INST_TOKEN='tok'; INST_BOT_NAME="$4"; INST_MULTI=0; INST_MULTI_ROOT=''
                save_instance 123 || exit 3
                [ -f "$1/registry/123.sh" ] || { echo "registry-file-missing"; exit 7; }
                unset INST_BOT_NAME INST_WS
                load_instance 123
                [ "$INST_BOT_NAME" = "$4" ] || { echo "roundtrip-mismatch: $INST_BOT_NAME"; exit 4; }
                [ "$INST_WS" = 'ws://x/?access_token=t&a=b' ] || { echo "ws-mismatch"; exit 5; }
                [ ! -e "$5" ] || { echo "INJECTED"; exit 6; }
                echo OK
            ''')
            import subprocess
            p = subprocess.run([bash, "-c", wrapper, "bash", tmp, home, install_sh, evil, marker],
                               capture_output=True, text=True, timeout=60)
            self.assertEqual(p.returncode, 0, (p.stdout, p.stderr))
            self.assertIn("OK", p.stdout)


if __name__ == "__main__":
    unittest.main()
