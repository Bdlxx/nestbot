"""QQ 扫码登录（主程序内建 · 主人私聊指令「扫码登录」）。

依据：《QQ 扫码登录（官方机器人私聊）功能计划书》v1.0（2026-12-19 主人批准，§11 取默认值）。
线上约定（计划书 §5，逐条对应）：

- **仅主人** + **仅私聊**（群聊直接不响应，交给插件链）；
- 只登录**该实例后台绑定的 QQ**：registry QQ == config.json 的 BOT_QQ == 容器 env ACCOUNT；
- 先查 NapCat WebUI 登录状态：
  - 已在线 → 只核对 `GetQQLoginInfo.uin`（不一致要警告），**不重启**；
  - 离线 → `docker restart` 刷新二维码 → 只接受 **mtime ≥ 发起重启的时刻** 的新图；
- 发图后每 2.5 秒看一次 `loginPhase`：已扫码提示一次、登录成功核对 uin、过期自动补发 1 次、
  105 秒没动静调 `RefreshQRcode` 兜底、5 分钟超时；
- 每个容器同一时刻只跑一个会话；后台线程执行，不阻塞收线程（计划书 §5.3）；
- WebUI token / Credential 只在内存里用，**不打印**（日志只记状态与计数）。

测试缝：`Runtime` 把"外部世界"（时间、docker、WebUI）收成一个对象，`tests/test_napcat_login.py`
用假件整体替换；`SessionManager.start(..., spawn=...)` 允许同步执行（测试里不用真线程）。
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import subprocess
import threading
import time

# ---- 计划书 §5.5 / §5.7 的数值 ------------------------------------------------
QR_WAIT_SEC = 45.0          # 重启后等新二维码的最长时间
MONITOR_SEC = 300.0         # 扫码监视总时长（约 5 分钟）
POLL_SEC = 2.5              # 监视间隔
REFRESH_AFTER_SEC = 105.0   # 二维码约 2 分钟有效；过了这个点还没新图就调 RefreshQRcode
MAX_AUTO_RESEND = 1         # 过期自动补发最多 1 次（官方被动回复 5 次配额，计划书 §5.7）
QR_VALID_HINT = "二维码约 2 分钟有效"
QR_PATH = "/app/napcat/cache/qrcode.png"
WEBUI_FILE = "/app/napcat/config/webui.json"
COMMANDS = ("扫码登录", "二维码登录")


# ---------------------------------------------------------------------------
# 外部世界（真机）
# ---------------------------------------------------------------------------

class Runtime:
    """真机实现：时间 / docker / 文件 / 日志。测试里换成同名方法的假件。"""

    def now(self) -> float:
        return time.time()

    def sleep(self, sec: float) -> None:
        time.sleep(sec)

    def run(self, cmd, timeout: float = 20.0):
        """跑一条命令，返回 (returncode, stdout 文本, stderr 文本)。"""
        try:
            p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
            return p.returncode, p.stdout or "", p.stderr or ""
        except Exception as e:      # noqa: BLE001 - 超时/找不到命令都算失败
            return 255, "", f"{type(e).__name__}: {e}"

    def run_bytes(self, cmd, timeout: float = 20.0):
        """同上，但 stdout 是 bytes（读 PNG 用）。"""
        try:
            p = subprocess.run(cmd, capture_output=True, timeout=timeout)
            return p.returncode, p.stdout or b"", (p.stderr or b"").decode("utf-8", "replace")
        except Exception as e:      # noqa: BLE001
            return 255, b"", f"{type(e).__name__}: {e}"

    def read_text(self, path: str) -> str:
        with open(path, encoding="utf-8") as f:
            return f.read()

    def log(self, level: str, msg: str) -> None:
        try:
            from utils.log import log as _log
            _log(level, msg)
        except Exception:           # noqa: BLE001 - 日志失败不许影响流程
            print(msg)


DEFAULT_RUNTIME = Runtime()


# ---------------------------------------------------------------------------
# 目标发现（脚本/registry/<QQ>.sh）
# ---------------------------------------------------------------------------

class Target:
    """一个可扫码登录的 NapCat 实例。"""

    __slots__ = ("qq", "name", "container", "project_dir")

    def __init__(self, qq: str, name: str, container: str, project_dir: str):
        self.qq = str(qq)
        self.name = str(name or f"Bot_{qq}")
        self.container = str(container)
        self.project_dir = str(project_dir)

    def label(self) -> str:
        return f"{self.name}（{self.qq}）"

    def __repr__(self):  # pragma: no cover - 仅调试
        return f"Target({self.qq}, {self.name}, {self.container})"


def _repo_root() -> str:
    """仓库根（含 脚本/registry 的那层）。

    实例里的 `utils/napcat_login.py` 在 `<repo>/<QQ>/utils/`，仓库根的模板在 `<repo>/utils/`，
    两种布局都要能找到 —— 从 `__file__` 往上试，再看 `ASTERCORE_HOME`。
    """
    here = os.path.dirname(os.path.abspath(__file__))
    cands = []
    for _ in range(4):
        cands.append(here)
        here = os.path.dirname(here)
    env = os.environ.get("ASTERCORE_HOME")
    if env:
        cands.append(env)
    for c in cands:
        if c and os.path.isdir(os.path.join(c, "脚本", "registry")):
            return c
    return cands[-1] if cands else os.getcwd()


def load_registry(root: str = None) -> dict:
    """读 脚本/registry/*.sh → {qq: {INST_XXX: 值}}。"""
    reg_dir = os.path.join(root or _repo_root(), "脚本", "registry")
    out = {}
    try:
        files = sorted(os.listdir(reg_dir))
    except Exception:
        return out
    for fn in files:
        if not fn.endswith(".sh"):
            continue
        qq = fn[:-3]
        env = {}
        try:
            with open(os.path.join(reg_dir, fn), encoding="utf-8", errors="replace") as f:
                for line in f:
                    line = line.strip()
                    if line.startswith("INST_") and "=" in line:
                        k, _, v = line.partition("=")
                        env[k.strip()] = v.strip().strip('"').strip("'")
        except Exception:
            continue
        out[qq] = env
    return out


def _config_path(t: "Target") -> str:
    """绑定校验用的 config.json 路径。

    2026-12-24 多账号迁移后实例数据在 <repo>/accounts/<QQ>/config.json；
    服务器本地 registry 的 INST_PROJECT_DIR 还可能是旧的 <repo>/<QQ>（没有 config.json）。
    旧路径有 config 就用它（旧单实例布局），否则用 accounts/<QQ> 兜底。
    """
    primary = os.path.join(t.project_dir, "config.json")
    if os.path.isfile(primary):
        return primary
    alt = os.path.join(_repo_root(), "accounts", t.qq, "config.json")
    if os.path.isfile(alt):
        return alt
    return primary


def _is_official(env: dict) -> bool:
    return ((env.get("INST_MODE") or "").strip() == "official"
            or (env.get("INST_PLATFORM") or "").strip() == "qq_official")


def list_targets(root: str = None) -> list:
    """当前可扫码登录的 NapCat 实例（排除官方实例 / 没有容器的条目）。"""
    out = []
    for qq, env in load_registry(root).items():
        if _is_official(env):
            continue
        container = (env.get("INST_CONTAINER") or "").strip()
        if not container:
            continue
        out.append(Target(
            qq=qq,
            name=(env.get("INST_BOT_NAME") or f"Bot_{qq}").strip(),
            container=container,
            project_dir=(env.get("INST_PROJECT_DIR") or "").strip(),
        ))
    return out


def targets_text(targets) -> str:
    return "、".join(f"{t.name}({t.qq})" for t in targets) or "（无）"


def resolve_target(query: str, targets=None):
    """名字或 QQ 精确匹配；否则做唯一的包含匹配；没找到/不唯一返回 None。"""
    q = str(query or "").strip()
    if not q:
        return None
    ts = list(targets) if targets is not None else list_targets()
    for t in ts:
        if q == t.qq or q == t.name:
            return t
    hits = [t for t in ts if q in t.name or q in t.qq]
    return hits[0] if len(hits) == 1 else None


# ---------------------------------------------------------------------------
# 指令解析 / 主人判定
# ---------------------------------------------------------------------------

def parse_command(text):
    """返回 (命令词, 参数) 或 None。允许前导 `/` `／` 与 `@机器人` 前缀。"""
    s = str(text or "").strip()
    if s.startswith("/") or s.startswith("／"):
        s = s[1:].strip()
    s = re.sub(r"^\[CQ:at,[^\]]*\]\s*", "", s).strip()
    for cmd in COMMANDS:
        if s == cmd:
            return cmd, ""
        if s.startswith(cmd) and len(s) > len(cmd) and s[len(cmd)] in " \t\r\n:：,，":
            return cmd, s[len(cmd):].strip(" \t\r\n:：,，")
    return None


def is_master_event(event: dict) -> bool:
    """主人判定：MASTER_QQ 里的 QQ 号与 openid 都认（官方未绑定时 user_id 是 openid）。"""
    try:
        from utils.config import get_config
        ml = get_config("MASTER_QQ", []) or []
    except Exception:
        ml = []
    if not isinstance(ml, (list, tuple, set)):
        ml = [ml]
    ids = {str(x).strip() for x in ml if str(x).strip()}
    cands = {str(event.get("user_id") or "").strip()}
    meta = event.get("_qq_official")
    if isinstance(meta, dict):
        cands.add(str(meta.get("user_openid") or "").strip())
    cands.discard("")
    return bool(ids & cands)


# ---------------------------------------------------------------------------
# NapCat WebUI 客户端（计划书 §2.3）
# ---------------------------------------------------------------------------

class WebUIError(RuntimeError):
    """WebUI 请求失败。**消息里只放状态码/业务码**，不放响应体（可能含凭据）。"""


def _data(j):
    if isinstance(j, dict) and isinstance(j.get("data"), dict):
        return j["data"]
    return j if isinstance(j, dict) else {}


class WebUI:
    """NapCat WebUI 的最小客户端：登录换 Credential、查状态、查 uin、RefreshQRcode。"""

    def __init__(self, base: str, token: str, *, post=None, timeout: float = 6.0):
        self.base = str(base).rstrip("/")
        self._token = str(token or "")
        self._cred = ""
        self._post = post or self._default_post
        self.timeout = float(timeout)

    # -- 真实网络 ----------------------------------------------------------
    def _default_post(self, path, payload, headers, timeout):
        import requests

        try:
            r = requests.post(self.base + path, json=payload, headers=headers, timeout=timeout)
        except Exception as e:      # noqa: BLE001
            raise WebUIError(f"请求失败: {type(e).__name__}")
        try:
            j = r.json()
        except Exception:
            raise WebUIError(f"HTTP {r.status_code}（响应不是 JSON）")
        if r.status_code >= 400:
            raise WebUIError(f"HTTP {r.status_code}")
        if isinstance(j, dict) and j.get("code") not in (0, None):
            raise WebUIError(f"code={j.get('code')}")
        return j

    # -- 鉴权 --------------------------------------------------------------
    def login(self) -> None:
        """POST /api/auth/login {"hash": sha256(token + ".napcat")} → data.Credential。"""
        h = hashlib.sha256((self._token + ".napcat").encode("utf-8")).hexdigest()
        j = self._post("/api/auth/login", {"hash": h}, {}, self.timeout)
        cred = str((_data(j) or {}).get("Credential") or "")
        if not cred:
            raise WebUIError("登录响应缺少 Credential")
        self._cred = cred

    def _auth_post(self, path: str, payload=None) -> dict:
        if not self._cred:
            self.login()
        try:
            return self._post(path, payload or {}, {"Authorization": "Bearer " + self._cred},
                              self.timeout)
        except WebUIError as e:
            if "401" not in str(e):
                raise
            # Credential 约 1 小时有效：过期就重新登录一次再试
            self._cred = ""
            self.login()
            return self._post(path, payload or {}, {"Authorization": "Bearer " + self._cred},
                              self.timeout)

    def status(self) -> dict:
        return _data(self._auth_post("/api/QQLogin/CheckLoginStatus"))

    def info(self) -> dict:
        return _data(self._auth_post("/api/QQLogin/GetQQLoginInfo"))

    def refresh_qr(self) -> dict:
        return _data(self._auth_post("/api/QQLogin/RefreshQRcode"))


# ---------------------------------------------------------------------------
# docker / 文件 小工具
# ---------------------------------------------------------------------------

def _account_of(rt, container: str) -> str:
    """容器 env ACCOUNT（绑定 QQ）。"""
    rc, out, _ = rt.run(["docker", "inspect", container, "--format",
                         "{{range .Config.Env}}{{println .}}{{end}}"], timeout=15)
    if rc != 0:
        return ""
    for line in out.splitlines():
        if line.startswith("ACCOUNT="):
            return line.split("=", 1)[1].strip()
    return ""


def _qr_mtime(rt, container: str):
    """容器里 qrcode.png 的 mtime（epoch 秒）；拿不到返回 None（不猜）。"""
    rc, out, _ = rt.run(["docker", "exec", container, "stat", "-c", "%Y", QR_PATH], timeout=10)
    if rc != 0:
        return None
    try:
        return float(str(out).strip().split()[0])
    except Exception:
        return None


def _qr_bytes(rt, container: str):
    """读 qrcode.png 的字节；失败返回 b""。"""
    rc, out, _ = rt.run_bytes(["docker", "exec", container, "cat", QR_PATH], timeout=15)
    return out if rc == 0 and out else b""


def _host_webui_port(rt, container: str, inner_port: int):
    """容器里的 WebUI 端口 → 宿主机上能访问的端口。

    host 网络：容器端口就是宿主端口；bridge：看 docker 的 PortBindings。
    """
    rc, out, _ = rt.run(["docker", "inspect", container, "--format",
                         "{{.HostConfig.NetworkMode}}"], timeout=15)
    if rc != 0:
        raise WebUIError("docker inspect 失败（容器不存在？）")
    mode = out.strip()
    if mode == "host":
        return int(inner_port)
    rc, out, _ = rt.run(["docker", "inspect", container, "--format",
                         "{{json .HostConfig.PortBindings}}"], timeout=15)
    if rc != 0:
        raise WebUIError("docker inspect（端口）失败")
    try:
        pb = json.loads(out or "{}")
        for e in pb.get("%d/tcp" % int(inner_port)) or []:
            hp = str((e or {}).get("HostPort") or "").strip()
            if hp.isdigit():
                return int(hp)
    except Exception:
        pass
    raise WebUIError("找不到 WebUI 的宿主端口映射")


def _webui_for(rt, target: Target):
    """读容器里的 webui.json（token 不落日志）→ 组装 WebUI 客户端。"""
    rc, out, _ = rt.run(["docker", "exec", target.container, "cat", WEBUI_FILE], timeout=10)
    if rc != 0:
        raise WebUIError("读不到 WebUI 配置（容器未运行？）")
    try:
        j = json.loads(out)
    except Exception:
        raise WebUIError("WebUI 配置解析失败")
    token = str(j.get("token") or "")
    if not token:
        raise WebUIError("WebUI 配置里没有 token")
    inner = int(j.get("port") or 6099)
    host_port = _host_webui_port(rt, target.container, inner)
    post = getattr(rt, "webui_post", None)
    return WebUI(f"http://127.0.0.1:{host_port}", token, post=post, timeout=6.0)


# ---------------------------------------------------------------------------
# 会话状态机（计划书 §5.3）
# ---------------------------------------------------------------------------

class SessionManager:
    """每容器同一时刻只允许一个会话；会话结束（成功/超时/失败）即释放。"""

    def __init__(self):
        self._lock = threading.Lock()
        self._sessions = {}      # qq -> LoginSession（只在运行期间存在）

    def busy(self, qq: str) -> bool:
        with self._lock:
            return str(qq) in self._sessions

    def start(self, target, event, rt, send, spawn=None) -> str:
        """返回 "started" 或 "busy"。spawn 默认起 daemon 线程（测试里可传同步执行）。"""
        spawn = spawn or _spawn
        with self._lock:
            if target.qq in self._sessions:
                return "busy"
            session = LoginSession(target, event, rt, send)
            self._sessions[target.qq] = session
        rt.log("info", f"[扫码登录] 开始：{target.name}({target.qq})")

        def runner():
            try:
                session.run()
            finally:
                with self._lock:
                    if self._sessions.get(target.qq) is session:
                        self._sessions.pop(target.qq, None)
                rt.log("info", f"[扫码登录] 会话结束：{target.name}({target.qq})")

        spawn(runner)
        return "started"


def _spawn(fn):
    threading.Thread(target=fn, name="napcat-login", daemon=True).start()


class LoginSession:
    """一次扫码登录：绑定校验 → 在线判定 → 重启 → 等新码 → 发图 → 监视到成功/超时。"""

    def __init__(self, target: Target, event: dict, rt: Runtime, send):
        self.t = target
        self.event = event
        self.rt = rt
        self.send = send
        self.ui = None

    # -- 小工具 ------------------------------------------------------------
    def _log(self, level, msg):
        self.rt.log(level, f"[扫码登录] {self.t.name}({self.t.qq}) {msg}")

    def _say(self, text: str):
        try:
            self.send(self.event, text)
        except Exception as e:      # noqa: BLE001 - 发送失败不许炸状态机
            self._log("warn", f"发消息失败: {type(e).__name__}")

    def _send_image(self, data: bytes) -> bool:
        seg = [{"type": "image", "data": {
            "file": "base64://" + base64.b64encode(data).decode("ascii")}}]
        try:
            self.send(self.event, seg)
            return True
        except Exception as e:      # noqa: BLE001
            self._log("warn", f"发二维码图片失败: {type(e).__name__}")
            return False

    def _status(self):
        try:
            return self.ui.status()
        except Exception:
            # 重启容器后 Credential 可能失效：清掉，下次 status() 会自动重新 login
            try:
                self.ui._cred = ""
            except Exception:
                pass
            return None

    def _uin(self) -> str:
        try:
            return str((self.ui.info() or {}).get("uin") or "")
        except Exception:
            return ""

    # -- 主流程 ------------------------------------------------------------
    def run(self) -> None:
        try:
            self._run()
        except Exception as e:      # noqa: BLE001
            self._log("error", f"会话异常: {type(e).__name__}: {e}")
            self._say(f"{self.t.name} 的扫码登录流程出错（{type(e).__name__}），请稍后重试或到面板查看。")

    def _run(self) -> None:
        t = self.t
        # 1) 绑定校验：config.json 的 BOT_QQ 与容器 ACCOUNT 都必须等于 registry 的 QQ
        try:
            cfg = json.loads(self.rt.read_text(_config_path(t)))
            cfg_qq = str(cfg.get("BOT_QQ") or "").strip()
        except Exception:
            self._say(f"拒绝：读不到 {t.name} 的 config.json，无法核对绑定 QQ。")
            return
        if cfg_qq != t.qq:
            self._say(f"拒绝：{t.name} 的 config.json 里 BOT_QQ 是 {cfg_qq or '（空）'}，"
                      f"与注册表里的 {t.qq} 不一致。")
            return
        acct = _account_of(self.rt, t.container)
        if acct != t.qq:
            self._say(f"拒绝：容器 {t.container} 的 ACCOUNT 是 {acct or '（空）'}，"
                      f"与绑定 QQ {t.qq} 不一致。")
            return

        # 2) WebUI 状态：在线就不重启
        try:
            self.ui = _webui_for(self.rt, t)
            st = self.ui.status()
        except Exception as e:      # noqa: BLE001
            self._say(f"无法连接 {t.name} 的 NapCat WebUI（{type(e).__name__}），"
                      f"容器可能未运行或 WebUI 未就绪。")
            return
        if st.get("isLogin"):
            uin = self._uin()
            if uin and uin != t.qq:
                self._say(f"⚠️ {t.name} 当前在线的 QQ 是 {uin}，不是后台绑定的 {t.qq}；"
                          f"如需登录 {t.qq} 请先在手机 QQ 上退出该账号。")
            elif not uin:
                self._say(f"{t.name}（{t.qq}）已在线，但读不到当前登录 QQ，无法核对是否绑定账号。")
            else:
                self._say(f"{t.name}（{t.qq}）已在线，无需扫码登录。")
            return

        # 3) 离线 → 重启容器刷新二维码（基线取"发起重启的时刻"）
        self._say("正在重启 NapCat 刷新二维码，请稍候…")
        restart_at = self.rt.now()
        rc, _out, err = self.rt.run(["docker", "restart", t.container], timeout=120)
        if rc != 0:
            self._say(f"重启 {t.name} 的 NapCat 失败：{str(err or '').strip()[:120] or '未知错误'}")
            return

        # 4) 等新二维码：mtime >= 重启发起时刻才算新图（旧图残留是最容易踩的坑）
        deadline = self.rt.now() + QR_WAIT_SEC
        data = b""
        qr_mtime = None
        while self.rt.now() < deadline:
            st = self._status()
            if st and st.get("isLogin"):
                self._say(f"{t.name}（{t.qq}）重启后已自动恢复在线，无需扫码。")
                return
            mt = _qr_mtime(self.rt, t.container)
            if mt is not None and mt >= restart_at - 2:      # 容器与宿主同一内核时钟；留 2s 容差
                data = _qr_bytes(self.rt, t.container)
                if data:
                    qr_mtime = mt
                    break
            self.rt.sleep(1.5)
        if not data:
            self._say("二维码生成超时，请稍后重试或到面板查看。")
            return

        # 5) 发二维码 + 说明
        ok_img = self._send_image(data)
        self._say(f"请用 {t.name}（{t.qq}）的 QQ 扫码登录。\n{QR_VALID_HINT}，过期后会自动补发新码；"
                  f"也可以重新发送「扫码登录 {t.name}」。"
                  + ("" if ok_img else "\n（图片发送失败，请到面板查看二维码。）"))
        qr_sent_at = self.rt.now()

        # 6) 监视
        self._monitor(qr_sent_at, qr_mtime)

    def _monitor(self, qr_sent_at: float, last_mtime) -> None:
        t = self.t
        deadline = qr_sent_at + MONITOR_SEC
        notified_scanned = False
        resent = 0
        refreshed_via_api = False
        while self.rt.now() < deadline:
            self.rt.sleep(POLL_SEC)
            st = self._status()
            if st is None:
                continue
            if st.get("isLogin"):
                uin = self._uin()
                if uin and uin != t.qq:
                    self._say(f"⚠️ {t.name} 登录成功，但登录的 QQ 是 {uin}（后台绑定 {t.qq}），请确认是否扫错了号。")
                elif not uin:
                    self._say(f"{t.name}（{t.qq}）登录成功，但读不到登录 QQ（无法核对绑定），请到面板确认。")
                else:
                    self._say(f"{t.name}（{t.qq}）登录成功。")
                return
            phase = str(st.get("loginPhase") or "")
            if phase == "qrcode_scanned" and not notified_scanned:
                self._say("扫码完成，请在手机 QQ 上点击「登录」确认。")
                notified_scanned = True
            if notified_scanned:
                continue
            mt = _qr_mtime(self.rt, t.container)
            if mt is not None and mt != last_mtime:
                # 文件更新了 = NapCat 自己换了新码（过期）
                if resent < MAX_AUTO_RESEND:
                    data = _qr_bytes(self.rt, t.container)
                    if data:
                        self._send_image(data)
                        self._say("二维码已过期，已自动刷新，请重新扫码（旧码作废）。")
                        resent += 1
                        last_mtime = mt
                        continue
                last_mtime = mt
            if (not refreshed_via_api and resent < MAX_AUTO_RESEND
                    and self.rt.now() - qr_sent_at >= REFRESH_AFTER_SEC):
                # 105 秒还没新图：请求 NapCat 主动刷新一次（失败不影响后续轮询）
                try:
                    self.ui.refresh_qr()
                except Exception:
                    pass
                refreshed_via_api = True
        self._say(f"扫码超时，请重新发送「扫码登录 {t.name}」。")

    # -- 状态快照（测试/排障用）---------------------------------------------
    @property
    def state(self) -> str:
        return "running"


# ---------------------------------------------------------------------------
# 指令入口（main.py 调用）
# ---------------------------------------------------------------------------

def _default_send(event, message):
    from utils.api import send_message
    return send_message(event, message)


DEFAULT_MANAGER = SessionManager()
_seen_lock = threading.Lock()


def handle_command(event, *, send=None, rt=None, manager=None, spawn=None) -> bool:
    """主程序在插件链之前调用的入口。返回 True 表示这条消息已被本指令处理。

    - 只有私聊 + 命令词命中时才响应；群聊返回 False（不回应，交给插件链）。
    - 非主人 → 回一句拒绝（私聊）。
    - 参数缺失/找不到实例 → 用法与可选项。
    - 目标实例已有会话在跑 → 「正在处理上一次请求」。
    """
    if not isinstance(event, dict) or event.get("post_type") != "message":
        return False
    parsed = parse_command(event.get("raw_message") or "")
    if not parsed:
        return False
    if event.get("message_type") != "private":
        return False                    # 群聊不响应

    send = send or _default_send
    rt = rt or DEFAULT_RUNTIME
    manager = manager if manager is not None else DEFAULT_MANAGER

    if not is_master_event(event):
        try:
            send(event, "「扫码登录」仅主人可用。")
        except Exception:
            pass
        return True

    arg = parsed[1]
    targets = list_targets()
    if not arg:
        try:
            send(event, f"用法：扫码登录 <实例名或QQ>\n可登录实例：{targets_text(targets)}")
        except Exception:
            pass
        return True

    tgt = resolve_target(arg, targets)
    if tgt is None:
        try:
            send(event, f"没有找到可登录的实例「{arg}」。\n可选项：{targets_text(targets)}")
        except Exception:
            pass
        return True

    result = manager.start(tgt, event, rt, send, spawn=spawn)
    if result == "busy":
        try:
            send(event, f"{tgt.name} 正在处理上一次请求，请稍候。")
        except Exception:
            pass
    return True
