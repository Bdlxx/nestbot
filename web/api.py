import os
import sys
import json
import re
import signal
import socket
import subprocess
import shutil
import time
import hashlib
import secrets
import threading
from functools import wraps
from flask import Flask, Response, jsonify, request, send_from_directory, session, redirect

if sys.version_info < (3, 12):
    raise SystemExit("NestBot 需要 Python 3.12 及以上版本，当前是 %s" % sys.version.split()[0])

# ====== 路径 ======
STATIC_DIR = os.path.dirname(os.path.abspath(__file__))
# 添加项目根目录到 Python 路径（使 import utils.* 可用）
_PROJECT_ROOT = os.path.dirname(STATIC_DIR)
if _PROJECT_ROOT not in sys.path:
    sys.path.insert(0, _PROJECT_ROOT)

# 面板自身目录（config_schema / ui_pages 与 api.py 同目录）
if STATIC_DIR not in sys.path:
    sys.path.insert(0, STATIC_DIR)
import config_schema as _cs      # 插件配置 schema（与 Windows 端 AsterCore 同一份实现）
import ui_pages as _ui           # 面板页面片段（页面内容由后端生成，前端只挂载）
import passwords as _pw          # 面板口令哈希（PBKDF2；旧明文/MD5 登录时自动升级）
import utils.panel_token as _panel_token   # QQ 私聊「面板登录」签发的一次性免密令牌

# ====== 鉴权配置 ======
CONFIG_PATH = (os.environ.get('NESTBOT_PANEL_CONFIG') or
               (os.path.join(_PROJECT_ROOT, 'data', 'panel_auth.json')
                if os.name == 'nt' else '/etc/mybot-panel/config.json'))

# 免密链接登录的会话时长（用户 2026-11-08 定：4~5 小时，取 5）
TOKEN_LOGIN_TTL = 5 * 3600

def load_auth_config():
    try:
        with open(CONFIG_PATH, 'r', encoding='utf-8') as f:
            return json.load(f)
    except Exception as e:
        print('加载配置文件失败:', e)
        return {}

auth_config = load_auth_config()
PASSWORDS = auth_config.get('passwords', {})

app = Flask(__name__, static_folder=STATIC_DIR)
_SECRET_KEY = str(auth_config.get('secret_key') or '')
_SECRET_KEY_MISSING = not _SECRET_KEY
# 缺 secret_key 时不能静默用一个"每次重启都变"的随机值：那样会话会随机失效，
# 面板还以为自己在正常工作。这里仍给进程内随机值（模块必须可被测试/工具导入），
# 但真正的启动入口 `main()` 会调 `_require_secret_key()` 直接拒绝。
app.secret_key = _SECRET_KEY or os.urandom(24).hex()


def _require_secret_key() -> bool:
    """生产启动前的硬校验：secret_key 缺失/过短就拒绝启动并给出生成命令。"""
    if _SECRET_KEY_MISSING:
        print("[!] 面板拒绝启动：/etc/mybot-panel/config.json 里缺少 secret_key")
        print('  生成：python3 -c "import secrets;print(secrets.token_urlsafe(48))"')
        return False
    if len(_SECRET_KEY) < 32:
        print(f"[!] 面板拒绝启动：secret_key 太短（{len(_SECRET_KEY)} 字符，至少 32）")
        return False
    return True

@app.after_request
def add_cache_headers(resp):
    """缓存策略：
    - 静态页面框架（HTML/CSS/JS）：允许浏览器缓存（刷新秒开，改版后强刷生效）
    - API 数据接口：禁止缓存（内容每次实时获取）

    顺带做一次信封归一（2026-12-04）：后端历史上 `{success:...}` 与 `{ok:...}` 混用，
    前端 `panel.js` 判 `rd.ok`，于是「保存并重启」永远报失败。
    这里给带 `success` 的 JSON 补一个同值的 `ok`，两边都认。
    """
    if request.path.startswith('/api/'):
        resp.headers['Cache-Control'] = 'no-store, no-cache, must-revalidate'
        resp.headers['Pragma'] = 'no-cache'
        resp.headers['Expires'] = '0'
        try:
            data = resp.get_json(silent=True)
            if (isinstance(data, dict) and 'success' in data
                    and 'ok' not in data and resp.status_code < 500):
                data['ok'] = bool(data['success'])
                resp.set_data(json.dumps(data, ensure_ascii=False))
                resp.mimetype = 'application/json'
        except Exception:
            pass
    else:
        # 静态框架：浏览器缓存（5 分钟，刷新秒开；改版后 Ctrl+F5 强刷生效）
        resp.headers['Cache-Control'] = 'public, max-age=300'
    return resp
app.permanent_session_lifetime = 86400  # 24小时过期

# ====== 登录限流 ======
LOGIN_ATTEMPTS = {}  # ip -> [timestamp, ...]
MAX_LOGIN_ATTEMPTS = 5
LOGIN_BLOCK_SECONDS = 900  # 15分钟
_LOGIN_ATTEMPTS_LAST_SWEEP = 0.0

def _trusted_proxies() -> set:
    """反代地址白名单：只有直连对端在这些地址里才解析转发头。

    配置方式（/etc/mybot-panel/config.json，或 NESTBOT_PANEL_CONFIG 指定路径）：
        "trusted_proxies": ["127.0.0.1", "::1", "10.0.0.0/8"]
    支持精确 IP 与 CIDR；默认只信任本机回环 ["127.0.0.1", "::1"]（nginx 与面板同机）。
    面板直接暴露公网时，外部请求的 remote_addr 不在列表里 → 完全忽略
    X-Forwarded-For / X-Real-IP 等转发头。

    安全约束（N-1）：
    - 只把**直连对端**（request.remote_addr）与 trusted_proxies 比对，转发头里的
      代理地址不能自证可信；XFF / X-Real-IP 均需从右往左剥离可信跳并做 IP 格式校验。
    - 反代场景下所有请求 remote_addr 都是 127.0.0.1，**必须保持 local_bypass=false**，
      否则外部访客经 nginx 转发即可免密获得 master 会话；面板在检测到反代特征时
      会拒绝开启 local_bypass（见 _local_bypass_risk）。
    """
    try:
        cfg = load_auth_config() or {}
        raw = cfg.get('trusted_proxies')
    except Exception:
        raw = None
    if raw is None:
        raw = ['127.0.0.1', '::1']
    if isinstance(raw, str):
        raw = [x.strip() for x in raw.split(',') if x.strip()]
    return {str(x).strip() for x in (raw or []) if str(x).strip()}


def _ip_in_proxies(ip, proxies) -> bool:
    """ip 是否属于可信代理（支持精确 IP 或 CIDR）。"""
    ip = str(ip or '').strip()
    if not ip:
        return False
    import ipaddress
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return ip in proxies
    for entry in proxies:
        try:
            if '/' in entry:
                if addr in ipaddress.ip_network(entry, strict=False):
                    return True
            elif addr == ipaddress.ip_address(entry):
                return True
        except ValueError:
            continue
    return False


def _is_valid_ip(value) -> bool:
    """严格 IP 格式校验（拒绝域名、端口、伪造文本等）。"""
    import ipaddress
    try:
        ipaddress.ip_address(str(value or '').strip())
        return True
    except ValueError:
        return False


def _chain_client_ip(header_value, proxies):
    """从右往左剥离可信跳，取第一个格式合法且不可信的 IP；没有则返回 None。"""
    chain = [x.strip() for x in str(header_value or '').split(',') if x.strip()]
    for part in reversed(chain):
        if not _is_valid_ip(part):
            continue
        if not _ip_in_proxies(part, proxies):
            return part
    return None


def _client_ip():
    """真实客户端 IP。

    安全约束（2026-12-30）：
    - **只有**直连对端（request.remote_addr）是可信反代时才看转发头；
    - X-Forwarded-For / X-Real-IP 都从右往左剥离可信跳，取第一个合法且不可信的 IP
      （忽略客户端伪造的左侧项与非法 IP 文本）；
    - 直连公网时伪造 X-Forwarded-For / X-Real-IP 完全无效。
    """
    peer = str(request.remote_addr or '').strip()
    proxies = _trusted_proxies()
    if not _is_valid_ip(peer) or not _ip_in_proxies(peer, proxies):
        return peer or '127.0.0.1'
    for header in ('X-Forwarded-For', 'X-Real-IP'):
        found = _chain_client_ip(request.headers.get(header), proxies)
        if found:
            return found
    return peer or '127.0.0.1'


def _check_login_rate_limit(ip):
    global _LOGIN_ATTEMPTS_LAST_SWEEP
    now = time.time()
    # P2-5：定期清理过期条目 + 限容量，避免随机 IP 把字典撑大
    if len(LOGIN_ATTEMPTS) > 512 or now - _LOGIN_ATTEMPTS_LAST_SWEEP > 300:
        _LOGIN_ATTEMPTS_LAST_SWEEP = now
        for k in list(LOGIN_ATTEMPTS):
            vals = [t for t in LOGIN_ATTEMPTS[k] if now - t < LOGIN_BLOCK_SECONDS]
            if vals:
                LOGIN_ATTEMPTS[k] = vals
            else:
                LOGIN_ATTEMPTS.pop(k, None)
        if len(LOGIN_ATTEMPTS) > 2000:
            for k in list(LOGIN_ATTEMPTS)[: len(LOGIN_ATTEMPTS) - 2000]:
                LOGIN_ATTEMPTS.pop(k, None)
    if ip in LOGIN_ATTEMPTS:
        # 清理过期记录
        LOGIN_ATTEMPTS[ip] = [t for t in LOGIN_ATTEMPTS[ip] if now - t < LOGIN_BLOCK_SECONDS]
        if len(LOGIN_ATTEMPTS[ip]) >= MAX_LOGIN_ATTEMPTS:
            return False, int(LOGIN_BLOCK_SECONDS - (now - LOGIN_ATTEMPTS[ip][0]))
    return True, 0

def _record_login_attempt(ip, success):
    if success:
        LOGIN_ATTEMPTS.pop(ip, None)
    else:
        LOGIN_ATTEMPTS.setdefault(ip, [])
        LOGIN_ATTEMPTS[ip].append(time.time())

# ====== CSRF 防护 ======
def _allowed_origins() -> set:
    """CSRF 允许的来源：默认"同源"，额外域名写 auth 配置的 allowed_origins。

    2026-12-04：原来是 `'bdlxx.com' in origin` —— 子串匹配，`https://bdlxx.com.evil.tld`
    也能过；而且域名写死在代码里，换域名要改代码。
    """
    host = (request.host or '').strip().lower()
    out = {f"https://{host}", f"http://{host}"}
    try:
        for x in (auth_config.get('allowed_origins') or []):
            x = str(x).strip().rstrip('/').lower()
            if x:
                out.add(x)
    except Exception:
        pass
    return out


def _same_origin_ok() -> bool:
    """Origin / Referer 的 `scheme://host[:port]` 必须精确等于允许来源之一。"""
    allowed = _allowed_origins()
    for header in ('Origin', 'Referer'):
        raw = (request.headers.get(header) or '').strip()
        if not raw:
            continue
        base = '/'.join(raw.split('#', 1)[0].split('/')[:3]).rstrip('/').lower()
        if base in allowed:
            return True
    return False


def _check_csrf():
    """检查请求来源，防止跨站请求伪造"""
    # AJAX 请求必须带 X-Requested-With 头
    if request.headers.get('X-Requested-With') != 'XMLHttpRequest':
        # 对 POST/PUT/DELETE 请求强制检查
        if request.method in ('POST', 'PUT', 'DELETE'):
            if not _same_origin_ok():
                return False
    return True

# ====== 鉴权装饰器 ======
def _session_expired():
    exp = session.get('exp')
    if not exp:
        return False
    try:
        return time.time() > float(exp)
    except Exception:
        return True


def _session_allows_bot(n):
    """实例白名单：QQ 指令登录时按 MASTER_QQ/ADMIN_QQ 算好的列表；密码登录是 '*'（全权）。"""
    allowed = session.get('allowed')
    if allowed == '*':
        return True
    if allowed is None:          # 兼容升级前建立的旧会话
        return True
    return str(n) in [str(x) for x in allowed]


def login_required(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        if session.get('authenticated') and _session_expired():
            session.clear()
        if not session.get('authenticated'):
            try:
                _auto_login()
            except Exception:
                pass
        if not session.get('authenticated'):
            return jsonify({'error': '未登录', 'need_login': True}), 401
        # 会话自动续期
        session.permanent = True
        session.modified = True

        if not _check_csrf():
            return jsonify({'error': '请求来源无效，拒绝操作'}), 403
        _va = request.view_args or {}
        _n = _va.get('n', _va.get('num'))
        if _n is not None and not _session_allows_bot(_n):
            return jsonify({'error': '无权访问该实例', 'need_login': False}), 403
        return f(*args, **kwargs)
    return decorated

# 实例注册/目录规范
# 现布局：<项目根>/<QQ>（实例项目） + <项目根>/脚本/registry/<QQ>.sh（注册）
# 旧布局（兼容）：<项目根>/instances/<QQ>、/tmp/napbot_instances/<QQ>.sh、/root/mybot_<QQ>
_BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
INSTANCES_ROOT = os.environ.get('NESTBOT_INSTANCES_ROOT') or _BASE_DIR
INSTANCES_DIR = os.path.join(_BASE_DIR, '脚本', 'registry')
LEGACY_INSTANCES_DIR = "/tmp/napbot_instances"
INST_PROJECT_PREFIX = "/root/mybot_"

# 实例动态发现：仓库不内置任何具体实例（依星/羽笙等），
# 由 install.sh 部署时创建 instances/<QQ> 注册，或本地 registry 文件注册；
# 没有任何实例时提供示例实例（123456）供演示
BOTS = {}
CURRENT_BOT = None

# 示例实例（仅当未发现任何实例时展示）
EXAMPLE_BOT = {
    'name': '示例机器人',
    'screen': 'bot_123456',
    'dir': os.path.join(INSTANCES_ROOT, '123456'),
    'qq': '123456',
    'master': '',
    'napcat_port': 3000,
    'example': True,
}


def _parse_napcat_port(http_url):
    """从 INST_HTTP 解析 NapCat HTTP 端口（http://127.0.0.1:3000 → 3000）"""
    try:
        from urllib.parse import urlparse
        return urlparse(http_url).port or 3000
    except Exception:
        return 3000


def _read_master_qq(project_dir):
    """读取实例项目 config.json 的 MASTER_QQ"""
    cfg = read_json(os.path.join(project_dir, 'config.json'))
    ml = cfg.get('MASTER_QQ', '')
    if isinstance(ml, list):
        return '、'.join(str(m) for m in ml)
    return str(ml or '')


def _read_registry_env(qq):
    """install.sh 注册文件（脚本/registry/<qq>.sh）里的 INST_* 变量。

    2026-12-25 审计遗留：多账号 BOTS 只从 accounts/<qq>/config.json 造，里面没有
    INST_CONTAINER / INST_NAPCAT_WEBUI —— 但旧注册文件里还有（napcat/napcat2/napcat3、
    yixing/yusheng.bdlxx.com）。NapCat 日志 / 二维码 / 重启 / WebUI 入口都要用它们。
    """
    out = {}
    for reg_dir in (INSTANCES_DIR, LEGACY_INSTANCES_DIR):
        p = os.path.join(reg_dir, f"{qq}.sh")
        try:
            with open(p, "r", encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if line.startswith("INST_") and "=" in line:
                        k, _, v = line.partition("=")
                        out[k.strip()] = v.strip().strip('"').strip("'")
        except OSError:
            continue
        if out:
            break
    return out


def discover_instances() -> dict:
    """动态发现所有已部署实例，返回 {编号: {name, screen, dir, qq, master, napcat_port}}

    实例来源（去重合并，按 dir 判重）：
    1. BOTS 硬编码（本地生产实例，如 依星/羽笙）
    2. install.sh 注册文件 /tmp/napbot_instances/<QQ>.sh
    3. install.sh 项目目录规范 /root/mybot_<QQ>
    """
    result = {}
    seen_dirs = set()

    def _add(num, inst):
        d = inst.get('dir', '')
        if not d or d in seen_dirs:
            return
        seen_dirs.add(d)
        result[num] = inst

    # 1. 硬编码实例
    for n, b in BOTS.items():
        _add(n, dict(b))

    # 2. install.sh 注册文件（新布局 + 旧布局兼容）
    for reg_dir in (INSTANCES_DIR, LEGACY_INSTANCES_DIR):
        if not os.path.isdir(reg_dir):
            continue
        for fname in sorted(os.listdir(reg_dir)):
            if not fname.endswith('.sh'):
                continue
            qq = fname[:-3]
            # 实例标识允许纯数字 QQ，也允许 qqbot 这类短名（官方机器人没有 QQ 号）
            if not re.match(r'^[0-9A-Za-z_-]{2,32}$', qq):
                continue
            try:
                env = {}
                with open(os.path.join(reg_dir, fname), 'r', encoding='utf-8') as f:
                    for line in f:
                        line = line.strip()
                        if line.startswith('INST_') and '=' in line:
                            k, _, v = line.partition('=')
                            env[k.strip()] = v.strip().strip('"').strip("'")
            except Exception:
                continue
            project_dir = env.get('INST_PROJECT_DIR', f"{INSTANCES_ROOT}/{qq}")
            if not os.path.isdir(project_dir):
                continue
            # 2026-12-27：旧 <root>/<QQ>/ 迁移后没有 config.json → 不再算实例（否则删除账号后
            # registry 还会把它加回 BOTS → 删不掉的幽灵账号）。
            if not os.path.isfile(os.path.join(project_dir, 'config.json')):
                continue
            # accounts/<QQ> 统一交给 2.5 段读实时 config：别让 registry 的旧名/旧 DISABLED
            # 占住 seen_dirs 把 2.5 段整段跳过（新装 registry 的 INST_PROJECT_DIR 就是 accounts/<QQ>）。
            if os.path.abspath(project_dir).startswith(
                    os.path.abspath(os.path.join(INSTANCES_ROOT, 'accounts')) + os.sep):
                continue
            if project_dir in seen_dirs:
                continue
            seen_dirs.add(project_dir)
            result[qq] = {
                'name': env.get('INST_BOT_NAME') or f"Bot_{qq}",
                'screen': env.get('INST_SCREEN') or f"bot_{qq}",
                'dir': project_dir,
                'qq': qq,
                'master': _read_master_qq(project_dir),
                'napcat_port': _parse_napcat_port(env.get('INST_HTTP', '')),
                'container': env.get('INST_CONTAINER') or f"napcat_{qq}",
                # 可选：NapCat WebUI 访问路径（供面板"打开 NapCat 面板"跳转用）
                'napcat_webui': env.get('INST_NAPCAT_WEBUI', ''),
                # 平台：onebot_v11（默认，NapCat） / qq_official（QQ 开放平台官方机器人）
                'platform': (env.get('INST_PLATFORM') or 'onebot_v11').strip(),
                'mode': (env.get('INST_MODE') or '').strip(),
                'app_id': env.get('INST_APP_ID', '') or _instance_app_id(project_dir),
            }

    # 2.5 单进程多账号新布局：<root>/accounts/<QQ>/config.json
    _acc_root = os.path.join(INSTANCES_ROOT, 'accounts')
    try:
        _acc_names = sorted(os.listdir(_acc_root))
    except OSError:
        _acc_names = []
    for _qq in _acc_names:
        _d = os.path.join(_acc_root, _qq)
        if not os.path.isfile(os.path.join(_d, 'config.json')) or _d in seen_dirs:
            continue
        try:
            _cfg = read_json(os.path.join(_d, 'config.json')) or {}
        except Exception:
            continue
        if _cfg.get('RETIRED'):
            continue
        _reg_env = _read_registry_env(_qq)
        _tr = _cfg.get('TRANSPORTS') or []
        _trs = [str(x) for x in _tr] if isinstance(_tr, (list, tuple)) else []
        # dual = official + napcat 都有；纯官方版只写 official
        _dual = ('official' in _trs and 'napcat' in _trs)
        _platform = 'qq_official' if str(_cfg.get('PLATFORM') or '') == 'qq_official' else 'onebot_v11'
        seen_dirs.add(_d)
        result[_qq] = {
            'name': str(_cfg.get('BOT_NAME') or f"Bot_{_qq}"),
            'screen': f"bot_{_qq}",
            'dir': _d,
            'qq': str(_cfg.get('BOT_QQ') or _qq),
            'master': _read_master_qq(_d),
            'napcat_port': _parse_napcat_port(str(_cfg.get('NAPCAT_HTTP') or '')),
            'container': _reg_env.get('INST_CONTAINER') or f"napcat_{_qq}",
            'napcat_webui': str(_cfg.get('NAPCAT_WEBUI') or _reg_env.get('INST_NAPCAT_WEBUI') or ''),
            'platform': _platform,
            'mode': 'dual' if _dual else ('official' if _platform == 'qq_official' else 'napcat'),
            'app_id': str(_cfg.get('QQ_APP_ID') or ''),
            'disabled': bool(_cfg.get('DISABLED')),
        }

    # 3. install.sh 项目目录规范（新布局 instances/<QQ> + 旧布局 /root/mybot_<QQ>）
    import glob
    dirs = sorted(glob.glob(os.path.join(INSTANCES_ROOT, '*'))) + sorted(glob.glob(f"{INST_PROJECT_PREFIX}*"))
    for d in dirs:
        if not os.path.isdir(d) or not os.path.exists(os.path.join(d, 'main.py')):
            continue
        if d.startswith(INSTANCES_ROOT + os.sep):
            qq = os.path.basename(d)
        elif d.startswith(INST_PROJECT_PREFIX):
            qq = d[len(INST_PROJECT_PREFIX):]
        else:
            continue
        if not re.match(r'^[0-9A-Za-z_-]{2,32}$', qq) or d in seen_dirs:
            continue
        _add(qq, {
            'name': f"Bot_{qq}",
            'screen': f"bot_{qq}",
            'dir': d,
            'qq': qq,
            'master': _read_master_qq(d),
            'napcat_port': 3000,
            'container': f"napcat_{qq}",
            'platform': 'onebot_v11',
            'app_id': '',
        })

    # 2026-12-25：不再兜底塞示例实例（123456）——0 账号就是要「没有账号」→ 网页面板走空态添加。
    return result


def _container_for(n):
    """获取实例的 NapCat 容器名（BOTS 动态发现，编号为 QQ 号）"""
    b = BOTS.get(n, {})
    c = b.get('container')
    if c:
        return c
    qq = b.get('qq') or str(n)
    return f"napcat_{qq}"


def _napcat_http_info(b):
    """读取实例 config.json 里的 NapCat HTTP 地址与令牌（探测账号在线状态用）"""
    cfg = read_json(os.path.join(b.get('dir', ''), 'config.json'))
    http = cfg.get('NAPCAT_HTTP') or f"http://127.0.0.1:{b.get('napcat_port', 3000)}"
    return str(http).rstrip('/'), str(cfg.get('ACCESS_TOKEN') or '')


def _instance_app_id(project_dir):
    """官方实例的 AppID：注册文件没写时从 config.json 的 QQ_APP_ID 读（只读展示用）。"""
    cfg = read_json(os.path.join(project_dir or '', 'config.json'))
    return str(cfg.get('QQ_APP_ID') or '')


def _is_official(b):
    """True = QQ 开放平台官方机器人实例（没有 NapCat 容器/二维码）"""
    return str((b or {}).get('platform') or '').strip() == 'qq_official'


def _official_status(b):
    """读官方机器人进程自己写的状态文件（<实例>/data/qqbot_status.json）。

    面板是独立进程，不能直接问 bot；进程每 15 秒落一次盘，超过 90 秒没更新
    就按「进程没起来/已停止」展示。
    """
    out = {'online': False, 'login': None, 'error': '', 'webui': '',
           'platform': 'qq_official', 'qq': str(b.get('app_id') or ''),
           'name': b.get('name') or ''}
    path = os.path.join(b.get('dir', ''), 'data', 'qqbot_status.json')
    st = read_json(path)
    if not st:
        out['error'] = '还没有官方机器人状态（进程可能未启动）'
        return out
    try:
        age = time.time() - int(st.get('updated_at') or 0)
    except Exception:
        age = 10 ** 9
    if age > 90:
        out['error'] = f'状态 {int(age)} 秒未更新（进程可能已停止）'
        return out
    out['online'] = bool(st.get('online'))
    out['qq'] = str(st.get('app_id') or out['qq'] or '')
    out['login'] = {'user_id': str(st.get('bot_id') or out['qq'] or ''),
                    'nickname': str(st.get('bot_name') or b.get('name') or '')}
    if not out['online']:
        out['error'] = st.get('error') or '未连接到 QQ 开放平台网关'
    return out


def _napcat_online(b):
    """查询 NapCat 的**账号在线状态**（容器在跑 ≠ QQ 在线，必须问 NapCat 本身）

    官方机器人实例没有 NapCat：改读 bot 自己写的网关状态文件。

    返回 {online: True/False/None, login: {...}/None, error: str}
    online=None 表示探测失败（接口不可用/超时/未安装 requests），前端按"未知"展示。
    """
    if _is_official(b):
        return _official_status(b)
    http, token = _napcat_http_info(b)
    out = {'online': None, 'login': None, 'error': ''}
    if not http:
        out['error'] = '未配置 NapCat 地址'
        return out
    try:
        import requests
    except ImportError:
        out['error'] = 'requests 未安装'
        return out
    params = {'access_token': token} if token else {}
    try:
        r = requests.post(f"{http}/get_status", params=params, timeout=5)
        j = r.json() if r.status_code == 200 else {}
        if j.get('status') == 'ok':
            out['online'] = bool((j.get('data') or {}).get('online'))
        else:
            out['error'] = str(j.get('message') or j.get('wording') or f"HTTP {r.status_code}")[:120]
    except Exception as e:
        # 连不上 NapCat（容器未就绪/进程未起/端口不通）→ 账号必然不可用，按离线处理，
        # 前端会显示"离线"并给出重启按钮（比"未知"更贴近实际可用性）
        out['online'] = False
        out['error'] = 'NapCat 接口无响应: ' + str(e)[:80]
    # 登录身份（登录态仍有效时可取，用于展示昵称；掉线时可能取不到）
    try:
        r = requests.post(f"{http}/get_login_info", params=params, timeout=5)
        j = r.json() if r.status_code == 200 else {}
        if j.get('status') == 'ok':
            out['login'] = j.get('data') or None
    except Exception:
        pass
    return out


def _napcat_webui(b):
    """该实例的 NapCat WebUI 地址（来自实例注册文件的 INST_NAPCAT_WEBUI）

    约定用**同源相对路径**（如 /yixing/napcat/），由 Nginx 反代到各容器的 6099；
    未配置则返回空串，前端不显示跳转按钮。官方机器人没有 NapCat，恒为空。
    """
    if _is_official(b):
        return ''
    return str(b.get('napcat_webui') or '')


def _systemd_unit_for(b):
    """该实例对应的 systemd 单元名（按 QQ 派生；存在则由 systemd 托管）"""
    return f"mybot-bot-{b.get('qq')}.service"


def _unit_exists(unit):
    try:
        r = subprocess.run(["systemctl", "list-unit-files", str(unit), "--no-legend"],
                           capture_output=True, text=True, timeout=5)
        return bool((r.stdout or '').strip())
    except Exception:
        return False


def _acct_ctl_path():
    return os.path.join(INSTANCES_ROOT, "data", "account_ctl.sock")


def _acct_ctl(req, timeout=8):
    """多账号（mybot-all）控制口：成功 → dict；连不上 → None。"""
    import json as _json, socket as _socket
    path = _acct_ctl_path()
    try:
        if hasattr(_socket, "AF_UNIX"):
            s = _socket.socket(_socket.AF_UNIX, _socket.SOCK_STREAM)
            s.settimeout(timeout)
            s.connect(path)
        else:
            s = _socket.socket(_socket.AF_INET, _socket.SOCK_STREAM)
            s.settimeout(timeout)
            with open(path + ".port", encoding="utf-8") as pf:
                s.connect(("127.0.0.1", int(pf.read().strip())))
        s.sendall((_json.dumps(req, ensure_ascii=False) + "\n").encode("utf-8"))
        buf = b""
        while b"\n" not in buf:
            chunk = s.recv(65536)
            if not chunk:
                break
            buf += chunk
        s.close()
        return _json.loads(buf.decode("utf-8").strip() or "{}")
    except Exception:
        return None


def _multi_state():
    """多账号模式：控制口能 list 时返回 ({qq: status}, 主进程 pid)，否则 (None, '')。"""
    r = _acct_ctl({"cmd": "list"})
    if not r or not r.get("ok"):
        return None, ''
    return {str(a.get("qq")): a for a in (r.get("accounts") or [])}, str(r.get("pid") or '')


def _parse_ps_line(line: str, qq: str):
    """从 `ps -eo pid,etimes,args` 的一行里认出 bot 主进程，返回 (pid, etimes) 或 None。

    2026-12-04：原来用 `ps ... | grep -w '{qq}' | ...` 走 shell，qq 来自实例注册文件，
    属于命令注入面。现在 ps 输出在 Python 里过滤，不经过 shell。
    """
    parts = str(line or '').split(None, 2)
    if len(parts) < 3:
        return None
    pid, etimes, args = parts[0], parts[1], parts[2]
    if 'main.py' not in args or '--bot-name' not in args:
        return None
    if 'SCREEN' in args:
        return None
    # 只认 --bot-qq 后面那个独立的 qq（避免 123 命中 1234）
    tokens = args.split()
    for i, tok in enumerate(tokens):
        if tok == '--bot-qq' and i + 1 < len(tokens):
            return (pid, etimes) if tokens[i + 1] == str(qq) else None
        if tok.startswith('--bot-qq='):
            return (pid, etimes) if tok.split('=', 1)[1] == str(qq) else None
    return None


_BOT_PROC_CACHE = {}


def _bot_proc(b):
    """探测 bot 主进程（python3 main.py --bot-name ... --bot-qq ...）的真实状态。
    返回 (running, pid, uptime)。基于进程表而非 screen 会话：
    screen 窗口挂着不代表 bot 进程存活（进程退出/崩溃时 screen 仍在）。"""
    qq = str(b.get('qq') or '')
    _ck = (qq, str(b.get('dir') or ''))
    _ent = _BOT_PROC_CACHE.get(_ck)
    if _ent is not None and time.time() - _ent[0] < 1.5:
        return _ent[1]
    _ma, _mpid = _multi_state()
    if _ma is not None and qq in _ma:
        a = _ma.get(qq) or {}
        running = a.get('state') == 'running'
        try:
            uptime = int(max(0, time.time() - float(a.get('started_at') or 0))) if running else 0
        except Exception:
            uptime = 0
        _res = (running, (_mpid if running else ''), uptime)
        _BOT_PROC_CACHE[_ck] = (time.time(), _res)
        return _res
    try:
        r = subprocess.run(["ps", "-eo", "pid,etimes,args"],
                           capture_output=True, text=True, timeout=5)
        for line in (r.stdout or '').splitlines():
            hit = _parse_ps_line(line, qq)
            if not hit:
                continue
            pid, etimes = hit
            try:
                _res = (True, pid, int(etimes))
                _BOT_PROC_CACHE[_ck] = (time.time(), _res)
                return _res
            except (ValueError, TypeError):
                _res = (True, pid, 0)
                _BOT_PROC_CACHE[_ck] = (time.time(), _res)
                return _res
    except Exception:
        pass
    _res = (False, '', 0)
    _BOT_PROC_CACHE[_ck] = (time.time(), _res)
    if len(_BOT_PROC_CACHE) > 256:
        for _k in list(_BOT_PROC_CACHE)[:128]:
            _BOT_PROC_CACHE.pop(_k, None)
    return _res


def _bot_info(b):
    """Bot 概览数据（页面片段与 /info 接口共用同一份口径）"""
    running, pid, uptime = _bot_proc(b)
    # 展示用：官方机器人没有 QQ 号，显示 AppID；b['qq'] 仍是实例键（qqbot）
    app_id = str(b.get('app_id') or '') or _instance_app_id(b.get('dir', ''))
    display_qq = (app_id or b['qq']) if _is_official(b) else b['qq']
    return {'success': True, 'name': b['name'], 'qq': display_qq, 'master': b['master'],
            'dir': b['dir'], 'screen': b['screen'], 'running': running,
            'status': 'running' if running else 'stopped', 'pid': pid, 'uptime': uptime}


def _toggles_payload(b, plugin_keys):
    """群组开关矩阵 + 群信息（/plugins 与页面片段 groups 共用）"""
    import utils.plugin_toggle as _pt
    group_info = {}
    canon = {}
    if _is_official(b):
        # 官方平台：绑定过的群用 QQ 群号做规范键，未绑定的用 group_openid
        bc = read_json(os.path.join(b['dir'], 'config.json'))
        aliases = bc.get('QQ_GROUP_ALIASES') or {}
        if not isinstance(aliases, dict):
            aliases = {}
        bind = read_json(os.path.join(b['dir'], 'data', 'qq_bindings.json')) or {}
        for oid, g in (bind.get('groups') or {}).items():
            if isinstance(g, dict) and g.get('group_id'):
                canon[str(oid)] = str(g['group_id'])
                group_info[str(g['group_id'])] = {
                    'name': str(g.get('name') or aliases.get(oid) or f"群 {g['group_id']}"),
                    'avatar': f"https://p.qlogo.cn/gh/{g['group_id']}/{g['group_id']}/"}
        known = read_json(os.path.join(b['dir'], 'data', 'qqbot_groups.json')) or {}
        if isinstance(known, dict):
            for oid, info in known.items():
                oid = str(oid)
                key = canon.get(oid, oid)
                if key in group_info:
                    continue
                name = str((info or {}).get('name') or aliases.get(oid) or key)
                group_info[key] = {'name': name, 'avatar': ''}
        for gid, name in aliases.items():
            key = canon.get(str(gid), str(gid))
            group_info.setdefault(key, {'name': str(name) or key, 'avatar': ''})
    else:
        try:
            import requests as _req
            bc = read_json(os.path.join(b['dir'], 'config.json'))
            nh = bc.get('NAPCAT_HTTP', 'http://127.0.0.1:3000')
            tk = bc.get('ACCESS_TOKEN', '')
            gl = _req.get(f'{nh}/get_group_list', params={'access_token': tk}, timeout=5).json()
            if gl.get('status') == 'ok' and gl.get('data'):
                for g in gl['data']:
                    gid = str(g.get('group_id', ''))
                    group_info[gid] = {'name': g.get('group_name') or '未知群',
                                       'avatar': f'https://p.qlogo.cn/gh/{gid}/{gid}/'}
        except Exception as e:
            print(f'[API] 获取群列表失败: {e}')
    tg = _pt.get_toggles_matrix(os.path.join(b['dir'], 'data'), list(plugin_keys))
    raw_toggles = tg.get('toggles') or {}
    if canon:
        merged = {}
        for gid, row in raw_toggles.items():
            cg = canon.get(str(gid), str(gid))
            merged.setdefault(cg, {}).update(row or {})
        raw_toggles = merged
    all_groups = sorted({canon.get(str(g), str(g)) for g in (tg.get('groups') or [])}
                        | set(group_info) | set(raw_toggles))
    tg['groups'] = all_groups
    tg['toggles'] = {gid: raw_toggles.get(gid, {p: False for p in tg['plugins']}) for gid in all_groups}
    tg['groupInfo'] = group_info
    tg['_pluginMeta'] = {k: {'name_cn': v['name_cn'], 'name_en': v['name_en']}
                         for k, v in _pt.get_plugin_meta(None, _plugins_dir(b)).items()}
    # AI 对话模式（按群）：群里有单独设置就用它，否则回落全局 chat_mode
    pc = read_json(os.path.join(b['dir'], 'data', 'persona_config.json')) or {}
    gmodes = pc.get('group_chat_modes') or {}
    if canon and isinstance(gmodes, dict):
        gmodes = {canon.get(str(g), str(g)): v for g, v in gmodes.items()}
    default_mode = (str(pc.get('chat_mode') or 'normal').strip().lower() or 'normal')
    if default_mode not in ('normal', 'pseudo'):
        default_mode = 'normal'
    tg['chatModeDefault'] = default_mode
    tg['chatModes'] = {}
    for gid in all_groups:
        v = str(gmodes.get(gid) or '').strip().lower()
        tg['chatModes'][gid] = {'mode': v if v in ('normal', 'pseudo') else default_mode,
                                'explicit': v in ('normal', 'pseudo')}
    return tg


def refresh_bots():
    """启动时重建 BOTS：动态发现所有实例（保留现有引用兼容）"""
    global BOTS
    discovered = discover_instances()
    if discovered:
        BOTS = discovered


def reload_bots():
    """账号增删改后从磁盘重建 BOTS：清掉已删除/停用的旧条目，并读回新 config。

    注意：discover_instances() 第一步会把「现有 BOTS」也带进结果 → 不能直接用 refresh_bots()
    做删除（已删的账号会一直留在 BOTS）。这里先置空再 discover。
    """
    global BOTS
    old = BOTS
    try:
        BOTS = {}
        BOTS = discover_instances() or {}
    except Exception:
        BOTS = old
        raise


MODE_LABELS = {'napcat': '普通 QQ 版', 'official': '官方 QQ 版', 'dual': '合并版'}


def _mode(b):
    """实例接入模式：napcat / official / dual（旧实例按 registry + TRANSPORTS 推断）"""
    m = str((b or {}).get('mode') or '').strip()
    if m in MODE_LABELS:
        return m
    if _is_official(b):
        return 'official'
    try:
        cfg = read_json(os.path.join(b.get('dir', ''), 'config.json')) or {}
        tr = cfg.get('TRANSPORTS') or []
        if isinstance(tr, (list, tuple)) and 'official' in [str(x) for x in tr]:
            return 'dual'
    except Exception:
        pass
    return 'napcat'


def _is_dual(b):
    return _mode(b) == 'dual'


def _official_online(b):
    """官方网关状态（双源/官方实例）：bot 会周期性写 data/qqbot_status.json"""
    path = os.path.join(b.get('dir', ''), 'data', 'qqbot_status.json')
    try:
        d = read_json(path) or {}
    except Exception:
        d = {}
    ts = float(d.get('ts') or d.get('updated_at') or 0)
    online = bool(d.get('online'))
    if not ts or time.time() - ts > 180:
        online = False
    return {'online': online, 'ts': ts,
            'name': str(d.get('name') or b.get('name') or ''),
            'error': str(d.get('error') or '')}


def _is_retired(b):
    try:
        return bool((read_json(os.path.join(b['dir'], 'config.json')) or {}).get('RETIRED'))
    except Exception:
        return False


@app.route('/api/bots')
def api_bots():
    """返回全部实例列表（供门户/面板切换）。

    2026-12-04：这个接口原来没有 `@login_required`，返回体里带 `dir`（绝对路径）、
    `screen`（进程名），匿名就能拿到"服务器目录结构 + 每个账号的 QQ + 进程名"。
    现在未登录只回展示必需字段；路径类字段只有登录后（且在该会话的实例白名单内）才给。
    """
    authed = bool(session.get('authenticated')) and not _session_expired()
    safe_keys = ('num', 'name', 'qq', 'platform', 'mode', 'mode_label',
                 'running', 'retired', 'current', 'disabled')
    items = []
    for n, b in BOTS.items():
        running, pid, uptime = _bot_proc(b)
        item = {
            'num': n,
            'name': b['name'],
            'qq': b['qq'],
            'dir': b['dir'],
            'screen': b['screen'],
            'platform': b.get('platform') or 'onebot_v11',
            'mode': _mode(b),
            'mode_label': MODE_LABELS.get(_mode(b), _mode(b)),
            'running': running,
            'retired': _is_retired(b),
            'current': (CURRENT_BOT == n),
            'disabled': bool(b.get('disabled')),
        }
        if not authed:
            item = {k: item[k] for k in safe_keys}
        items.append(item)
    items = [i for i in items if _session_allows_bot(i['num'])]
    return jsonify({'bots': items})

def read_json(path):
    if os.path.exists(path):
        try:
            with open(path, 'r', encoding='utf-8') as f:
                return json.load(f)
        except:
            pass
    return {}

def write_json(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    # 原子写入：先写临时文件再替换，避免插件热更新读到半截文件
    tmp = path + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    try:
        os.chmod(tmp, 0o600)     # 可能含 API Key / Cookie / AppSecret（P2-10）
    except Exception:
        pass
    os.replace(tmp, path)

# ====== 账号管理（2026-12-25 浏览器里添加/编辑/停用/删除账号）======
NEW_BOT_ID = "__new__"          # 0 账号时的占位 bot 参数：只服务 portal 页几个必需接口
ACCT_MODE_LABELS = {'napcat': '普通版', 'dual': '双端', 'official': '纯官方版'}


def _is_new_bot(num):
    """0 账号时面板用 bot=__new__ 打开「账号总览」空态（不在 BOTS 里）。"""
    return str(num) == NEW_BOT_ID and not BOTS


def _acct_mode_of(cfg):
    """登录模式（与运行期 app/account_manager.py 同一套判定：utils.transport_mode.detect_mode）。"""
    from utils.transport_mode import detect_mode
    return detect_mode(lambda k, d=None: (cfg or {}).get(k, d))


def _acct_qq_list(v):
    return [x for x in qq_list(v) if x]


def _strip_access_token(ws):
    """去掉 WS_URL 里的 access_token（表单里 token 是单独字段，保存时再拼回去）。"""
    from urllib.parse import urlsplit, parse_qsl, urlencode, urlunsplit
    ws = str(ws or '')
    if 'access_token=' not in ws:
        return ws
    try:
        u = urlsplit(ws)
        q = [(k, v) for k, v in parse_qsl(u.query, keep_blank_values=True) if k != 'access_token']
        return urlunsplit((u.scheme, u.netloc, u.path, urlencode(q), u.fragment))
    except Exception:
        return ws


def _acct_cfg_from_form(data, qq, base=None):
    """账号表单 → accounts/<QQ>/config.json 内容。返回 (err, cfg)。"""
    cfg = dict(base or {})
    name = str(data.get('name') if 'name' in data else (cfg.get('BOT_NAME') or '')).strip()
    if not name:
        name = f'Bot_{qq}'
    if len(name) > 40:
        return '昵称太长（最多 40 字）', None
    masters = _acct_qq_list(data.get('master') if 'master' in data else cfg.get('MASTER_QQ'))
    if not masters:
        return '主人 QQ 不能为空', None
    mode = str(data.get('mode') or '').strip() or _acct_mode_of(cfg)
    if mode not in ACCT_MODE_LABELS:
        return '登录模式不对', None
    cfg['BOT_NAME'] = name
    cfg['BOT_QQ'] = str(qq)
    cfg['MASTER_QQ'] = masters
    if mode == 'official':
        cfg['TRANSPORTS'] = ['official']
        cfg['PLATFORM'] = 'qq_official'
    elif mode == 'dual':
        cfg['TRANSPORTS'] = ['napcat', 'official']
        cfg.pop('PLATFORM', None)
    else:
        cfg['TRANSPORTS'] = ['napcat']
        cfg.pop('PLATFORM', None)
    if mode in ('napcat', 'dual'):
        ws = str(data.get('ws') if 'ws' in data else (cfg.get('WS_URL') or '')).strip() or 'ws://127.0.0.1:3001/'
        http = str(data.get('http') if 'http' in data else (cfg.get('NAPCAT_HTTP') or '')).strip() or 'http://127.0.0.1:3000'
        token = str(data.get('token') if 'token' in data else (cfg.get('ACCESS_TOKEN') or '')).strip()
        ws = _strip_access_token(ws)
        if token and 'access_token=' not in ws:
            ws += ('&' if '?' in ws else '?') + 'access_token=' + token
        cfg['NAPCAT_HTTP'] = http
        cfg['ACCESS_TOKEN'] = token
        cfg['WS_URL'] = ws
    else:
        for k in ('NAPCAT_HTTP', 'ACCESS_TOKEN', 'WS_URL'):
            cfg.pop(k, None)
    if mode in ('official', 'dual'):
        app_id = str(data.get('app_id') if 'app_id' in data else (cfg.get('QQ_APP_ID') or '')).strip()
        app_secret = str(data.get('app_secret') if 'app_secret' in data else (cfg.get('QQ_APP_SECRET') or '')).strip()
        if not app_id or not app_secret:
            return '官方版需要 QQ_APP_ID 和 QQ_APP_SECRET', None
        cfg['QQ_APP_ID'] = app_id
        cfg['QQ_APP_SECRET'] = app_secret
        if 'primary_groups' in data:
            pg = _acct_qq_list(data.get('primary_groups'))
            if pg:
                cfg['PRIMARY_GROUPS'] = pg
            else:
                cfg.pop('PRIMARY_GROUPS', None)
    else:
        for k in ('QQ_APP_ID', 'QQ_APP_SECRET', 'PRIMARY_GROUPS'):
            cfg.pop(k, None)
    return None, cfg


def _is_master_session():
    """当前面板会话是不是主人（密码登录 / 本机免密 / 记住设备默认 master；QQ 令牌登录管理员是 admin）。"""
    return (session.get('role') or 'master') == 'master'


def _acct_locate(qq):
    """QQ 号 → BOTS 的 (编号, bot dict)。"""
    for n, b in BOTS.items():
        if str(b.get('qq')) == str(qq):
            return n, b
    return None, None


@app.route('/api/accounts', methods=['POST'])
@login_required
def accounts_create():
    # 2027-01-02 审查 #2：账号的增/改/停/删/启属于主人级操作（能改主人列表、AppSecret）。
    # QQ 令牌登录的管理员会话（role=admin）不能做，否则可自提为 master / 窃取凭据。
    if not _is_master_session():
        return jsonify({'ok': False, 'error': '只有主人（密码登录）可以添加账号'}), 403
    data = request.get_json(silent=True) or {}
    qq = str(data.get('qq') or '').strip()
    if not re.fullmatch(r'\d{5,12}', qq):
        return jsonify({'ok': False, 'error': 'QQ 号要 5~12 位数字'}), 400
    adir = os.path.join(INSTANCES_ROOT, 'accounts', qq)
    if os.path.isfile(os.path.join(adir, 'config.json')):
        return jsonify({'ok': False, 'error': f'账号 {qq} 已存在'}), 400
    err, cfg = _acct_cfg_from_form(data, qq)
    if err:
        return jsonify({'ok': False, 'error': err}), 400
    cfg['PLUGINS'] = []          # 新账号默认不加载任何插件（自己去插件配置里开）
    os.makedirs(os.path.join(adir, 'data'), exist_ok=True)
    write_json(os.path.join(adir, 'config.json'), cfg)
    reload_bots()
    ctl = _acct_ctl({'cmd': 'rescan'}, timeout=30)
    return jsonify({'ok': True, 'qq': qq, 'rescan': ctl})


@app.route('/api/accounts/<qq>', methods=['GET'])
@login_required
def accounts_detail(qq):
    """编辑账号时回填表单用。"""
    if not _session_allows_bot(qq):
        return jsonify({'ok': False, 'error': '无权访问该实例'}), 403
    _n, b = _acct_locate(qq)
    if b is None:
        return jsonify({'ok': False, 'error': f'账号 {qq} 不存在'}), 404
    cfg = read_json(os.path.join(b['dir'], 'config.json')) or {}
    token = str(cfg.get('ACCESS_TOKEN') or '')
    app_secret = str(cfg.get('QQ_APP_SECRET') or '')
    is_master = _is_master_session()
    return jsonify({'ok': True, 'qq': str(qq),
                    'name': str(cfg.get('BOT_NAME') or b.get('name') or qq),
                    'master': _acct_qq_list(cfg.get('MASTER_QQ')),
                    'mode': _acct_mode_of(cfg),
                    'ws': _strip_access_token(str(cfg.get('WS_URL') or '')),
                    'http': str(cfg.get('NAPCAT_HTTP') or ''),
                    # 管理员会话不回明文密钥（只回是否已配置）；改账号本来就只给主人
                    'token': token if is_master else '',
                    'app_id': str(cfg.get('QQ_APP_ID') or ''),
                    'app_secret': app_secret if is_master else '',
                    'has_token': bool(token),
                    'has_app_secret': bool(app_secret),
                    'primary_groups': _acct_qq_list(cfg.get('PRIMARY_GROUPS')),
                    'disabled': bool(cfg.get('DISABLED')),
                    'retired': bool(cfg.get('RETIRED'))})


@app.route('/api/accounts/<qq>/edit', methods=['POST'])
@login_required
def accounts_edit(qq):
    if not _is_master_session():
        return jsonify({'ok': False, 'error': '只有主人（密码登录）可以编辑账号'}), 403
    if not _session_allows_bot(qq):
        return jsonify({'ok': False, 'error': '无权访问该实例'}), 403
    _n, b = _acct_locate(qq)
    if b is None:
        return jsonify({'ok': False, 'error': f'账号 {qq} 不存在'}), 404
    data = request.get_json(silent=True) or {}
    cfp = os.path.join(b['dir'], 'config.json')
    err, cfg = _acct_cfg_from_form(data, qq, base=read_json(cfp) or {})
    if err:
        return jsonify({'ok': False, 'error': err}), 400
    write_json(cfp, cfg)
    reload_bots()
    # 正在跑才需要重启（改 TRANSPORTS 等要重新建 transport）；没跑就只存盘
    ma, _ = _multi_state()
    st = str(((ma or {}).get(str(qq)) or {}).get('state') or '')
    if st == 'running':
        _acct_ctl({'cmd': 'restart', 'qq': str(qq)}, timeout=30)
    return jsonify({'ok': True, 'qq': str(qq)})


@app.route('/api/accounts/<qq>/disable', methods=['POST'])
@login_required
def accounts_disable(qq):
    if not _is_master_session():
        return jsonify({'ok': False, 'error': '只有主人（密码登录）可以停用账号'}), 403
    if not _session_allows_bot(qq):
        return jsonify({'ok': False, 'error': '无权访问该实例'}), 403
    _n, b = _acct_locate(qq)
    if b is None:
        return jsonify({'ok': False, 'error': f'账号 {qq} 不存在'}), 404
    _acct_ctl({'cmd': 'stop', 'qq': str(qq)}, timeout=30)   # stop 会记 desired-stopped
    cfp = os.path.join(b['dir'], 'config.json')
    cfg = read_json(cfp) or {}
    cfg['DISABLED'] = True
    write_json(cfp, cfg)
    reload_bots()
    _acct_ctl({'cmd': 'rescan'}, timeout=30)
    return jsonify({'ok': True, 'qq': str(qq)})


@app.route('/api/accounts/<qq>/enable', methods=['POST'])
@login_required
def accounts_enable(qq):
    if not _is_master_session():
        return jsonify({'ok': False, 'error': '只有主人（密码登录）可以启用账号'}), 403
    if not _session_allows_bot(qq):
        return jsonify({'ok': False, 'error': '无权访问该实例'}), 403
    _n, b = _acct_locate(qq)
    if b is None:
        return jsonify({'ok': False, 'error': f'账号 {qq} 不存在'}), 404
    cfp = os.path.join(b['dir'], 'config.json')
    cfg = read_json(cfp) or {}
    cfg.pop('DISABLED', None)
    write_json(cfp, cfg)
    reload_bots()
    _acct_ctl({'cmd': 'rescan'}, timeout=30)
    return jsonify({'ok': True, 'qq': str(qq)})


@app.route('/api/accounts/<qq>/delete', methods=['POST'])
@login_required
def accounts_delete(qq):
    if not _is_master_session():
        return jsonify({'ok': False, 'error': '只有主人（密码登录）可以删除账号'}), 403
    if not _session_allows_bot(qq):
        return jsonify({'ok': False, 'error': '无权访问该实例'}), 403
    _n, b = _acct_locate(qq)
    if b is None:
        return jsonify({'ok': False, 'error': f'账号 {qq} 不存在'}), 404
    data = request.get_json(silent=True) or {}
    mode = str(data.get('mode') or 'trash')
    if mode not in ('trash', 'purge'):
        return jsonify({'ok': False, 'error': '删除方式不对'}), 400
    if mode == 'purge' and str(data.get('confirm_qq') or '').strip() != str(qq):
        return jsonify({'ok': False, 'error': '请输入 QQ 号确认删除'}), 400
    d = os.path.abspath(b['dir'])
    base = os.path.abspath(os.path.join(INSTANCES_ROOT, 'accounts'))
    if not d.startswith(base + os.sep):
        return jsonify({'ok': False, 'error': '拒绝：不是 accounts/<QQ> 目录'}), 400
    _acct_ctl({'cmd': 'stop', 'qq': str(qq)}, timeout=30)
    if mode == 'trash':
        trash = os.path.join(base, '.trash')
        os.makedirs(trash, exist_ok=True)
        from utils import timeutil as _tu
        dest = os.path.join(trash, f'{qq}-{_tu.stamp("%Y%m%d-%H%M%S")}')
        shutil.move(d, dest)
        res = {'moved_to': dest}
    else:
        shutil.rmtree(d)
        res = {'deleted': True}
    reload_bots()
    _acct_ctl({'cmd': 'rescan'}, timeout=30)
    res.update({'ok': True, 'qq': str(qq), 'mode': mode})
    return jsonify(res)


# ====== 实例级设置（主人 / 管理员 QQ）======
def qq_list(value):
    """把「列表 / 逗号或空白分隔的字符串」规整成去重且保序的字符串列表"""
    if isinstance(value, str):
        items = value.replace('，', ',').replace('、', ',').replace('\n', ',')
        items = [x for part in items.split(',') for x in part.split()]
    elif isinstance(value, (list, tuple, set)):
        items = list(value)
    else:
        items = []
    out = []
    for item in items:
        text = str(item).strip()
        if text and text not in out:
            out.append(text)
    return out


def is_qq(text):
    """QQ 号：5~12 位纯数字（机器人/用户都够用，且能挡住随手填的文字）"""
    return isinstance(text, str) and text.isdigit() and 5 <= len(text) <= 12


def _debug_targets(b):
    """设置页「调试发送」的候选：群（群号/openid）+ 人（QQ/openid）。

    官方实例的群候选来自绑定表 + qqbot_groups + plugin_toggle；绑定过的群用群号做值
    （发送桥会自动反查 openid）。NapCat 实例的群号来自 plugin_toggle。
    """
    cfg = read_json(os.path.join(b.get('dir', ''), 'config.json'))
    aliases = cfg.get('QQ_GROUP_ALIASES') or {}
    if not isinstance(aliases, dict):
        aliases = {}
    bind = read_json(os.path.join(b.get('dir', ''), 'data', 'qq_bindings.json')) or {}
    canon, bound_users = {}, []
    _friends = {}
    if not _is_official(b):
        try:
            import requests as _req
            _bc = read_json(os.path.join(b.get('dir', ''), 'config.json'))
            _nh = _bc.get('NAPCAT_HTTP', 'http://127.0.0.1:3000')
            _tk = _bc.get('ACCESS_TOKEN', '')
            _fl = _req.get(f'{_nh}/get_friend_list', params={'access_token': _tk}, timeout=5).json()
            if _fl.get('status') == 'ok' and _fl.get('data'):
                for _x in _fl['data']:
                    _qq = str(_x.get('user_id') or '')
                    if _qq:
                        _friends[_qq] = str(_x.get('nickname') or _x.get('remark') or '')
        except Exception:
            _friends = {}
    if isinstance(bind, dict):
        for oid, g in (bind.get('groups') or {}).items():
            if isinstance(g, dict) and g.get('group_id'):
                num = str(g['group_id'])
                canon[str(oid)] = num
                aliases.setdefault(num, str(g.get('name') or f"群 {num}"))
        for oid, u in (bind.get('users') or {}).items():
            if isinstance(u, dict) and u.get('qq'):
                qq = str(u['qq'])
                nick = str(u.get('nickname') or '')
                bound_users.append({'value': qq, 'label': f"{nick}（{qq}）" if nick else qq,
                                    'name': nick or qq, 'num': qq,
                                    'avatar': f'https://q1.qlogo.cn/g?b=qq&nk={qq}&s=100' if qq.isdigit() else ''})

    known = read_json(os.path.join(b.get('dir', ''), 'data', 'qqbot_groups.json')) or {}
    if isinstance(known, dict):
        for gid, info in known.items():
            gid = str(gid)
            if gid and gid not in aliases and isinstance(info, dict) and info.get('name'):
                aliases[gid] = str(info['name'])
    tg = read_json(os.path.join(b.get('dir', ''), 'data', 'plugin_toggle.json')) or {}
    gids = set(str(k) for k in aliases)
    if isinstance(known, dict):
        gids.update(str(k) for k in known)
    for k, v in (tg or {}).items():
        if str(k).startswith('_'):
            continue
        if isinstance(v, dict):
            gids.add(str(k))

    try:
        _gi = (_toggles_payload(b, []).get('groupInfo') or {})   # 与群聊开关同源：群名/头像
    except Exception:
        _gi = {}
    groups, seen = [], set()
    for g in sorted(gids):
        value = canon.get(g, g)
        if value in seen:
            continue
        seen.add(value)
        _ginfo = _gi.get(value) or {}
        _gname = str(_ginfo.get('name') or aliases.get(value) or aliases.get(g) or value)
        _gav = str(_ginfo.get('avatar') or '')
        if not _gav and str(value).isdigit():
            _gav = f'https://p.qlogo.cn/gh/{value}/{value}/'
        groups.append({'value': value, 'label': _gname, 'num': value, 'avatar': _gav})

    users, seen_u = [], set()
    for u in bound_users:
        if u['value'] not in seen_u:
            seen_u.add(u['value'])
            users.append(u)
    for key in ('MASTER_QQ', 'ADMIN_QQ'):
        raw = cfg.get(key) or []
        if not isinstance(raw, (list, tuple, set)):
            raw = [raw]
        for u in raw:
            u = str(u).strip()
            if u and u not in seen_u:
                seen_u.add(u)
                _nick = _friends.get(u) or ''
                users.append({'value': u, 'label': _nick or u, 'name': _nick or u, 'num': u,
                              'avatar': f'https://q1.qlogo.cn/g?b=qq&nk={u}&s=100' if u.isdigit() else ''})
    # 所有好友（NapCat get_friend_list）也可以作为私聊候选
    for _qq, _nick in _friends.items():
        if _qq not in seen_u and _qq.isdigit():
            seen_u.add(_qq)
            users.append({'value': _qq, 'label': _nick or _qq, 'name': _nick or _qq, 'num': _qq,
                          'avatar': f'https://q1.qlogo.cn/g?b=qq&nk={_qq}&s=100'})
    return groups, users


def instance_settings(b):
    """读取实例级设置：主人 QQ（config.json 的 MASTER_QQ）+ 管理员 QQ（ADMIN_QQ）

    管理员是**全插件通用**的（各插件都按 config.json 的 ADMIN_QQ 判权）；
    老实例只在词库 admins 里配过管理员 → 没写 ADMIN_QQ 时先展示旧值（保存时统一迁过去）。
    """
    cfg = read_json(os.path.join(b['dir'], 'config.json'))
    wl_path = os.path.join(b['dir'], 'data', 'wordlib_config.json')
    wl = read_json(wl_path)
    admins = qq_list(cfg.get('ADMIN_QQ'))
    legacy_admins = qq_list(wl.get('admins'))
    if not admins and legacy_admins:
        admins = legacy_admins
    app_id = str(b.get('app_id') or '') or _instance_app_id(b.get('dir', ''))
    display_id = (app_id or b.get('qq') or '') if _is_official(b) else str(b.get('qq') or '')
    mode = _mode(b)
    transports = cfg.get('TRANSPORTS') or (['napcat'] if mode == 'napcat' else ['official'])
    if isinstance(transports, str):
        transports = [transports]
    groups = []
    try:
        bind = read_json(os.path.join(b['dir'], 'data', 'qq_bindings.json')) or {}
        known = read_json(os.path.join(b['dir'], 'data', 'qqbot_groups.json')) or {}
        seen = set()
        for oid, g in ((bind.get('groups') or {}) if isinstance(bind, dict) else {}).items():
            if not isinstance(g, dict):
                continue
            gnum = str(g.get('group_id') or '')
            item = {'openid': str(oid), 'group_id': gnum,
                    'name': str(g.get('name') or (known.get(gnum) or {}).get('name') or '')}
            groups.append(item)
            seen.add(gnum or str(oid))
        for gid, info in (known if isinstance(known, dict) else {}).items():
            gid = str(gid)
            if gid and gid not in seen and isinstance(info, dict):
                groups.append({'openid': str(info.get('openid') or ''), 'group_id': gid,
                               'name': str(info.get('name') or '')})
    except Exception:
        groups = []
    return {
        'master': qq_list(cfg.get('MASTER_QQ')),
        'admins': admins,
        'admins_legacy': bool(legacy_admins and not cfg.get('ADMIN_QQ')),
        'bot_qq': display_id,
        'bot_name': b.get('name') or '', 
        'has_wordlib_config': os.path.exists(wl_path),
        'has_wordlib_plugin': os.path.exists(os.path.join(_plugins_dir(b), 'wordlib.py')),
        'mode': mode,
        'mode_label': MODE_LABELS.get(mode, mode),
        'transports': [str(x) for x in transports],
        'official': {
            'app_id': app_id,
            'has_secret': bool(str(cfg.get('QQ_APP_SECRET') or '').strip()),
            'active_groups': [str(x) for x in (cfg.get('QQ_ACTIVE_GROUPS') or [])],
            'primary_groups': [str(x) for x in (cfg.get('PRIMARY_GROUPS') or [])],
            'require_binding': bool(cfg.get('QQ_REQUIRE_BINDING', True)),
        },
        'groups': groups,
    }

# ====== 插件配置声明（schema）======
# 面板不再靠"猜"配置 JSON 的形状：可配置项**由插件自己声明**（模块级 __config_schema__），
# 面板只实现「字段类型 → 控件」这套映射，所以加插件不用改面板。

def _plugin_source_path(pd, meta):
    """插件源码路径（按 name_en 推导，与主程序的模块名一致）"""
    name_en = (meta or {}).get('name_en') or ''
    p = os.path.join(pd, name_en + '.py') if name_en else ''
    return p if p and os.path.exists(p) else ''


_DECL_CACHE = {}


def _read_declared_schema(src_path):
    """按 (路径, mtime, 大小) 缓存 __config_schema__ 的解析结果。

    面板每次 /plugins、/plugins/<k>/schema 都要读一遍声明；pseudo_persona.py 单文件
    ast.parse 就要 100ms+，缓存后只剩一次 stat。文件改动（mtime/大小变）自动失效。
    """
    if not src_path:
        return _read_declared_schema_raw(src_path)
    try:
        st = os.stat(src_path)
    except OSError:
        return _read_declared_schema_raw(src_path)
    key = (src_path, st.st_mtime_ns, st.st_size)
    hit = _DECL_CACHE.get(key)
    if hit is not None:
        return hit
    res = _read_declared_schema_raw(src_path)
    if len(_DECL_CACHE) > 64:      # 实例/插件不多，简单封顶即可
        _DECL_CACHE.clear()
    _DECL_CACHE[key] = res
    return res


def _read_declared_schema_raw(src_path):
    """读插件源码里的模块级 __config_schema__。

    **用 ast 解析，绝不 import**：老插件导入期有副作用（video_parser 会注册解析器、
    起线程/子进程），面板进程里 import 它们是事故。
    返回 (声明 dict|None, 来源, 错误列表)
    """
    if not src_path:
        return None, '', []
    try:
        with open(src_path, 'r', encoding='utf-8') as fh:
            src = fh.read()
    except Exception as e:
        return None, '', [f'读不到插件源码: {e}']
    try:
        import ast as _ast
        tree = _ast.parse(src)
    except SyntaxError as e:
        return None, '', [f'插件源码语法错误: {e}']
    for node in tree.body:
        targets = list(getattr(node, 'targets', []) or [])
        if getattr(node, 'target', None) is not None:
            targets.append(node.target)
        for t in targets:
            if isinstance(t, getattr(__import__('ast'), 'Name')) and t.id == '__config_schema__':
                try:
                    import ast as _ast2
                    val = _ast2.literal_eval(node.value)
                except Exception as e:
                    return None, '__config_schema__', [f'__config_schema__ 必须是字面量字典: {e}']
                if not isinstance(val, dict):
                    return None, '__config_schema__', ['__config_schema__ 必须是 dict']
                return val, '__config_schema__', []
    return None, '', []


_SECRET_MASK = "********"


def _secret_is_blank(v):
    """空 / None / 掩码：都表示「管理员会话没看到真实密钥、也没主动填新值」。"""
    if v is None:
        return True
    if isinstance(v, str):
        s = v.strip()
        return s == "" or s == _SECRET_MASK
    if isinstance(v, (list, dict)):
        return len(v) == 0
    return False


def _mask_secret_keys(obj):
    """递归：名字像密钥的键（cookie/token/secret...）的非空字符串值 → 掩码。原地改。"""
    if isinstance(obj, dict):
        for k in list(obj.keys()):
            v = obj[k]
            if isinstance(v, str) and v.strip() and _cs.is_secret_key(str(k)):
                obj[k] = _SECRET_MASK
            else:
                _mask_secret_keys(v)
    elif isinstance(obj, list):
        for x in obj:
            _mask_secret_keys(x)


def _mask_config_values(values, fields):
    """按归一化后的字段表把密钥类字段替换成掩码（返回新 dict，不改原配置对象）。

    2027-01-02 审查收尾：插件配置接口（`/api/bot/<n>/plugins/<key>/schema`）过去把
    persona_config 里的模型 API Key / 运营商 Key / TTS Key 原样回给任何已登录会话
    （包括 QQ 令牌登录的管理员）。现在非主人会话只看到掩码；保存时由
    `_fill_submitted_secrets` / `_restore_config_secrets` 把掩码还原成磁盘原值。
    """
    import copy
    out = copy.deepcopy(values) if isinstance(values, dict) else {}
    for f in fields or []:
        path = _cs.field_path(f)
        ftype = f.get("type")
        if ftype == "password":
            if _cs.has_path(out, path):
                cur = _cs.get_path(out, path)
                if not _secret_is_blank(cur):
                    _cs.set_path(out, path, _SECRET_MASK)
        elif ftype == "object_list":
            if not _cs.has_path(out, path):
                continue
            arr = _cs.get_path(out, path)
            subs = [sf.get("name") for sf in (f.get("item_fields") or [])
                    if sf.get("type") == "password"]
            if not subs or not isinstance(arr, list):
                continue
            for item in arr:
                if not isinstance(item, dict):
                    continue
                for sk in subs:
                    if sk and not _secret_is_blank(item.get(sk)):
                        item[sk] = _SECRET_MASK
        elif ftype == "json" or (ftype == "list" and f.get("item_type") == "json"):
            if _cs.has_path(out, path):
                _mask_secret_keys(_cs.get_path(out, path))
    return out


def _restore_secret_keys(new, old):
    """把 new 里仍为空/掩码的密钥键，按 old 的原值还原（原地改 new）。"""
    if isinstance(new, dict) and isinstance(old, dict):
        for k in list(new.keys()):
            if k not in old:
                continue
            nv, ov = new[k], old[k]
            if isinstance(nv, str) and _cs.is_secret_key(str(k)) and _secret_is_blank(nv):
                if not _secret_is_blank(ov):
                    new[k] = ov
            else:
                _restore_secret_keys(nv, ov)
    elif isinstance(new, list) and isinstance(old, list):
        for a, b in zip(new, old):
            _restore_secret_keys(a, b)


def _fill_submitted_secrets(submitted, original, fields):
    """提交的表单（字段名 → 值）里，密钥字段若是空/掩码 → 填入磁盘原值（原地改）。

    这样管理员「只改了别的字段就保存」不会把 API Key 清空；管理员自己填了新值则照常覆盖。
    """
    if not isinstance(submitted, dict) or not isinstance(original, dict):
        return submitted
    for f in fields or []:
        name = f.get("name")
        if not name:
            continue
        path = _cs.field_path(f)
        ftype = f.get("type")
        old = _cs.get_path(original, path) if _cs.has_path(original, path) else None
        if ftype == "password":
            if _secret_is_blank(submitted.get(name)) and not _secret_is_blank(old):
                submitted[name] = old
        elif ftype == "object_list":
            cur_arr = submitted.get(name)
            if not isinstance(cur_arr, list) or not isinstance(old, list):
                continue
            subs = [sf.get("name") for sf in (f.get("item_fields") or [])
                    if sf.get("type") == "password"]
            if not subs:
                continue
            idf = f.get("id_field") or "id"
            old_by_id = {}
            old_by_idx = {}
            for i, it in enumerate(old):
                if not isinstance(it, dict):
                    continue
                old_by_idx[i] = it
                if it.get(idf):
                    old_by_id[str(it.get(idf))] = it
            for i, it in enumerate(cur_arr):
                if not isinstance(it, dict):
                    continue
                src = old_by_id.get(str(it.get(idf))) if it.get(idf) else None
                if src is None:
                    src = old_by_idx.get(i)
                if not isinstance(src, dict):
                    continue
                for sk in subs:
                    if sk and _secret_is_blank(it.get(sk)) and not _secret_is_blank(src.get(sk)):
                        it[sk] = src.get(sk)
    return submitted


def _restore_config_secrets(merged, original, fields):
    """合并完成后的兜底（也覆盖 JSON 原文页签）：把掩码/空的密钥字段还原成磁盘原值。"""
    if not isinstance(merged, dict) or not isinstance(original, dict):
        return merged
    for f in fields or []:
        path = _cs.field_path(f)
        ftype = f.get("type")
        old = _cs.get_path(original, path) if _cs.has_path(original, path) else None
        cur = _cs.get_path(merged, path) if _cs.has_path(merged, path) else None
        if ftype == "password":
            if _secret_is_blank(cur) and not _secret_is_blank(old):
                _cs.set_path(merged, path, old)
        elif ftype == "object_list":
            if not isinstance(cur, list) or not isinstance(old, list):
                continue
            subs = [sf.get("name") for sf in (f.get("item_fields") or [])
                    if sf.get("type") == "password"]
            if not subs:
                continue
            idf = f.get("id_field") or "id"
            old_by_id = {str(it.get(idf)): it for it in old
                         if isinstance(it, dict) and it.get(idf)}
            for i, it in enumerate(cur):
                if not isinstance(it, dict):
                    continue
                if it.get(idf) and str(it.get(idf)) in old_by_id:
                    src = old_by_id[str(it.get(idf))]
                elif i < len(old) and isinstance(old[i], dict):
                    src = old[i]
                else:
                    continue
                for sk in subs:
                    if sk and _secret_is_blank(it.get(sk)) and not _secret_is_blank(src.get(sk)):
                        it[sk] = src.get(sk)
        elif ftype == "json" or (ftype == "list" and f.get("item_type") == "json"):
            _restore_secret_keys(cur, old)
    return merged


def _plugin_cfg_payload(b, meta, pkey=None, *, mask_secrets=False):
    """一个插件的完整配置数据：声明字段 + 当前值 + 是否声明 + schema 自身的问题

    mask_secrets=True（非主人会话）时，password 字段 / 对象列表的 password 子字段 /
    json 里的密钥键都替换成 `********`；values 与 flat 也基于掩码后的配置重建，
    不会从旁路泄漏真实密钥。
    """
    dd = os.path.join(b['dir'], 'data')
    pd = _plugins_dir(b)
    cf = (meta or {}).get('config_file') or ''
    cfg = read_json(os.path.join(dd, cf)) if cf else {}
    declared, declared_by, errs = _read_declared_schema(_plugin_source_path(pd, meta))
    payload = _cs.build_payload(declared, cfg)
    if mask_secrets:
        masked = _mask_config_values(cfg, payload.get('fields') or [])
        payload = _cs.build_payload(declared, masked)
        payload['masked'] = True
    payload['schema_errors'] = list(payload.get('schema_errors') or []) + list(errs or [])
    payload['declared_by'] = declared_by
    payload['plugin'] = pkey or (meta or {}).get('name_en') or ''
    payload['plugin_name'] = (meta or {}).get('name_cn') or payload['plugin']
    payload['config_file'] = cf
    return payload


def _legacy_merge(merged, cfg):
    """未声明 schema 的老插件：沿用历史前缀解码（cmd_/msg_/setting_/cfg_/admins），
    并支持点号路径 —— 与 build_payload 的 flat 视图一致，语义与改动前完全一样。"""
    for k, v in (cfg or {}).items():
        if k == 'admins':
            merged['admins'] = v
        elif k.startswith('cmd_'):
            merged.setdefault('commands', {})[k.replace('cmd_', '', 1)] = v
        elif k.startswith('msg_'):
            merged.setdefault('messages', {})[k.replace('msg_', '', 1)] = v
        elif k.startswith('setting_'):
            key = k.replace('setting_', '', 1)
            old_val = merged.get('settings', {}).get(key)
            # 布尔型设置（开关）：统一转 bool，保证保存后重载仍是开关
            if isinstance(old_val, bool) or str(v).lower() in ('true', 'false'):
                v = (str(v).lower() == 'true')
            elif isinstance(v, str) and v.replace('.', '', 1).replace('-', '', 1).isdigit():
                v2 = float(v) if '.' in v else int(v)
                v = type(old_val)(v2) if isinstance(old_val, (int, float)) else v2
            merged.setdefault('settings', {})[key] = v
        elif k.startswith('cfg_'):
            key = k.replace('cfg_', '', 1)
            if isinstance(v, str) and v.lower() in ('true', 'false'):
                v = (v.lower() == 'true')
            merged[key] = v
        elif '.' in k:
            _cs.set_path(merged, k, v)      # 面板回传的未声明键（扁平路径）
        else:
            merged[k] = v
    return merged


def build_fields_from_cfg(cfg, prefix='cmd'):
    fields = []
    cmds = cfg.get('commands', {})
    replies = cfg.get('replies', {})
    if not cmds and not replies:
        return fields
    for k, v in cmds.items():
        fields.append({'k': prefix + '_cmd_' + k, 'l': '命令「' + k + '」', 't': 'text', 'v': v, 'cfg_file': 'plugins_config.json'})
    for k, v in replies.items():
        field_type = 'textarea' if '{' in v and len(v) > 30 else 'text'
        fields.append({'k': prefix + '_rep_' + k, 'l': '回复「' + k + '」', 't': field_type, 'v': v})
    return fields

# ====== 鉴权接口 ======
def _save_auth_config(data) -> bool:
    """原子写面板鉴权配置（0600）。登录时把旧格式口令升级成 PBKDF2 用。"""
    try:
        os.makedirs(os.path.dirname(CONFIG_PATH) or ".", exist_ok=True)
        tmp = CONFIG_PATH + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
        try:
            os.chmod(tmp, 0o600)
        except Exception:
            pass
        os.replace(tmp, CONFIG_PATH)
        return True
    except Exception as e:
        print(f"[面板] 写鉴权配置失败（口令升级未落盘）：{type(e).__name__}: {e}")
        return False


def _upgrade_password(pwd: str, matched_key: str) -> None:
    """把命中的旧格式条目原地换成 PBKDF2（只在登录成功后调用）。"""
    global PASSWORDS
    try:
        name = PASSWORDS.get(matched_key)
        cfg = load_auth_config()
        pw = dict(cfg.get("passwords") or {})
        if matched_key not in pw:
            return
        pw.pop(matched_key, None)
        pw[_pw.hash_password(pwd)] = name
        cfg["passwords"] = pw
        if _save_auth_config(cfg):
            PASSWORDS = pw
            print("[面板] 口令已从旧格式（明文/MD5）升级为 PBKDF2，重启面板后依然有效")
    except Exception as e:
        print(f"[面板] 口令升级失败（下次登录会再试）：{type(e).__name__}: {e}")


_PW_DUMMY_HASH = None      # 哑哈希（首次校验时生成；用于把校验次数补成常数）


def _verify_password(pwd):
    """验证密码；命中旧格式（明文 / MD5）时当场升级为 PBKDF2。

    2026-12-04：原来只支持"明文 或 MD5"两种配置格式，配置文件泄露 ≈ 全量口令泄露。
    现在新格式（`pbkdf2_sha256$...`）优先；旧条目仍能被认出来，但只用于**一次**升级：
    升级成功后写回 `/etc/mybot-panel/config.json`（原子写 + 0600）。
    返回 (成功, bot_name)。
    """
    pwd = str(pwd or "")
    if not pwd:
        return False, None
    global _PW_DUMMY_HASH
    if _PW_DUMMY_HASH is None:
        _PW_DUMMY_HASH = _pw.hash_password("nestbot-panel-dummy-password")
    items = list(PASSWORDS.items())
    matched = None
    legacy_hit = None
    # 不提前 return：所有条目都校验完（含哑哈希补足到固定次数），响应耗时与
    # "命中的是第几条 / 一共配了几条口令"无关（审查：口令校验时序侧信道）。
    for key, name in items:
        if _pw.is_current(key):
            if _pw.verify_password(pwd, key) and matched is None:
                matched = name
        elif _pw.legacy_match(pwd, key) and legacy_hit is None:
            legacy_hit = (key, name)
    for _ in range(max(0, 3 - len(items))):
        _pw.verify_password(pwd, _PW_DUMMY_HASH)
    if matched is not None:
        return True, matched
    if legacy_hit is not None:
        _upgrade_password(pwd, legacy_hit[0])
        return True, legacy_hit[1]
    return False, None

# ====== 面板安全（2026-12-25）：本地免密 / 记住设备 / 登录日志 / 访问日志 ======
REMEMBER_COOKIE = 'panel_remember'
REMEMBER_TTL = 30 * 24 * 3600


def _panel_data_path(name):
    return os.path.join(INSTANCES_ROOT, 'data', name)


def _panel_log_add(name, rec, cap=2000):
    """追加一行 JSONL 日志（登录/访问）；文件过大就裁到最近 cap 行。失败不抛。"""
    try:
        p = _panel_data_path('panel_' + name + '.jsonl')
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, 'a', encoding='utf-8') as f:
            f.write(json.dumps(rec, ensure_ascii=False) + '\n')
        try:
            os.chmod(p, 0o600)          # 登录 IP / UA / 指纹属敏感日志：同机其他用户不可读
        except Exception:
            pass
        try:
            if os.path.getsize(p) > 768 * 1024:
                with open(p, encoding='utf-8') as f:
                    lines = f.readlines()[-cap:]
                tmp = p + '.tmp'
                with open(tmp, 'w', encoding='utf-8') as f:
                    f.writelines(lines)
                try:
                    os.chmod(tmp, 0o600)
                except Exception:
                    pass
                os.replace(tmp, p)
        except Exception:
            pass
    except Exception:
        pass


def _panel_log_tail(name, n=20):
    try:
        p = _panel_data_path('panel_' + name + '.jsonl')
        with open(p, 'rb') as f:
            f.seek(0, 2)
            size = f.tell()
            f.seek(max(0, size - 128 * 1024))
            data = f.read().decode('utf-8', 'replace')
        out = []
        for ln in data.splitlines():
            ln = ln.strip()
            if not ln:
                continue
            try:
                out.append(json.loads(ln))
            except Exception:
                pass
        return out[-n:][::-1]
    except Exception:
        return []


def _req_ua():
    try:
        return (request.headers.get('User-Agent') or '')[:300]
    except Exception:
        return ''


def _req_fp():
    """设备指纹：UA + Accept-Language 的短 sha256（只用于日志展示，不参与鉴权）。"""
    try:
        raw = (request.headers.get('User-Agent') or '') + '|' + (request.headers.get('Accept-Language') or '')
    except Exception:
        raw = ''
    return hashlib.sha256(raw.encode('utf-8')).hexdigest()[:12]


def _panel_login_record(ok, method, name='', note=''):
    try:
        _panel_log_add('login', {
            'ts': time.time(), 'ip': _client_ip(), 'ua': _req_ua(), 'fp': _req_fp(),
            'ok': bool(ok), 'method': method, 'name': name or '', 'note': note or ''})
    except Exception:
        pass


def _is_loopback_ip(ip):
    ip = str(ip or '').strip().lower()
    return ip in ('::1', '::ffff:127.0.0.1') or ip.startswith('127.')


def _is_local_request():
    # 只用直连对端判断「本机」，不信任任何可被客户端伪造的转发头
    return _is_loopback_ip(request.remote_addr or '')


# 反向代理转发头特征：出现任意一个即说明请求可能经过同机 nginx 等反代
_PROXY_HEADERS = ('X-Forwarded-For', 'X-Forwarded-Proto', 'X-Forwarded-Host',
                  'X-Forwarded-Port', 'X-Real-IP', 'Forwarded', 'X-Original-URL')

# 面板设置接口对 trusted_proxies 的说明（N-1：文档化，别再让人手改代码）
_TRUSTED_PROXIES_DOC = (
    'trusted_proxies 写在面板鉴权配置文件（/etc/mybot-panel/config.json 或 '
    'NESTBOT_PANEL_CONFIG 指向的文件）中，支持 IP / CIDR，默认仅 ["127.0.0.1", "::1"]；'
    '只有直连对端在其中时才采信 X-Forwarded-For / X-Real-IP（从右往左剥离可信跳）。'
    '同机反代时 remote_addr 恒为 127.0.0.1，必须保持 local_bypass=false，否则外部访客'
    '可经反代免密获得 master 会话。'
)


def _request_via_proxy() -> bool:
    """当前请求是否带有反代转发头（不信任来源，只作风险判定）。"""
    try:
        return any(request.headers.get(h) for h in _PROXY_HEADERS)
    except Exception:
        return False


def _reverse_proxy_configured() -> bool:
    """面板配置中是否存在反代特征。"""
    try:
        cfg = load_auth_config() or {}
    except Exception:
        return False
    # 显式配置 trusted_proxies / allowed_origins / behind_reverse_proxy 均表示部署在反代后面
    return bool(cfg.get('trusted_proxies') is not None
                or cfg.get('allowed_origins')
                or cfg.get('behind_reverse_proxy')
                or cfg.get('reverse_proxy'))


def _local_bypass_risk() -> str:
    """返回 local_bypass 在当前部署下的风险说明；无反代风险时返回空串。"""
    reasons = []
    if _request_via_proxy():
        reasons.append('请求携带反代转发头（X-Forwarded-For / X-Real-IP 等），'
                       '同机反代下 remote_addr 恒为 127.0.0.1，开启「本机免密」会让外部访客'
                       '免密获得 master 会话')
    if _reverse_proxy_configured():
        reasons.append('配置中存在反代特征（trusted_proxies / allowed_origins / '
                       'behind_reverse_proxy），必须保持 local_bypass=false')
    return '；'.join(reasons)


def _local_bypass_on():
    try:
        # 默认关闭；反代/转发头场景强制失效，不能用「看起来像本机」的 remote_addr 换 master 会话
        cfg = load_auth_config() or {}
        return bool(cfg.get('local_bypass', False)) and not _local_bypass_risk()
    except Exception:
        return False


def _devices_path():
    return _panel_data_path('panel_devices.json')


def _devices_load():
    try:
        with open(_devices_path(), encoding='utf-8') as f:
            d = json.load(f) or {}
    except Exception:
        d = {}
    if not isinstance(d, dict):
        d = {}
    if not isinstance(d.get('tokens'), dict):
        d['tokens'] = {}
    return d


def _devices_save(d):
    try:
        p = _devices_path()
        os.makedirs(os.path.dirname(p), exist_ok=True)
        tmp = p + '.tmp'
        with open(tmp, 'w', encoding='utf-8') as f:
            json.dump(d, f, ensure_ascii=False, indent=2)
        try:
            os.chmod(tmp, 0o600)
        except Exception:
            pass
        os.replace(tmp, p)
    except Exception:
        pass


def _devices_issue(name):
    tok = secrets.token_urlsafe(32)
    h = hashlib.sha256(tok.encode('utf-8')).hexdigest()
    d = _devices_load()
    now = time.time()
    d['tokens'][h] = {'name': name or '', 'created': now, 'last': now,
                      'ip': _client_ip(), 'ua': _req_ua(), 'fp': _req_fp(),
                      'exp': now + REMEMBER_TTL}
    _devices_save(d)
    return tok


def _devices_find(tok):
    if not tok:
        return '', None
    h = hashlib.sha256(tok.encode('utf-8')).hexdigest()
    d = _devices_load()
    rec = d['tokens'].get(h)
    if not isinstance(rec, dict):
        return '', None
    try:
        if float(rec.get('exp') or 0) < time.time():
            d['tokens'].pop(h, None)
            _devices_save(d)
            return '', None
    except Exception:
        pass
    return h, rec


def _devices_touch(h):
    d = _devices_load()
    rec = d['tokens'].get(h)
    if isinstance(rec, dict):
        rec['last'] = time.time()
        rec['ip'] = _client_ip()
        rec['fp'] = _req_fp()
        rec['ua'] = _req_ua()
        _devices_save(d)


def _devices_list():
    d = _devices_load()
    out = []
    now = time.time()
    for h, rec in (d.get('tokens') or {}).items():
        if not isinstance(rec, dict):
            continue
        try:
            if float(rec.get('exp') or 0) < now:
                continue
        except Exception:
            continue
        out.append({'id': h[:12], 'name': rec.get('name') or '',
                    'created': rec.get('created') or 0,
                    'last': rec.get('last') or rec.get('created') or 0,
                    'ip': rec.get('ip') or '', 'ua': rec.get('ua') or '',
                    'fp': rec.get('fp') or ''})
    out.sort(key=lambda x: -float(x.get('last') or 0))
    return out


def _devices_revoke(prefix):
    """按 12 位前缀撤销设备 token；返回撤销个数。"""
    d = _devices_load()
    n = 0
    for h in list(d['tokens']):
        if h.startswith(str(prefix)):
            d['tokens'].pop(h, None)
            n += 1
    if n:
        _devices_save(d)
    return n


def _devices_revoke_token(tok):
    h = hashlib.sha256((tok or '').encode()).hexdigest()
    d = _devices_load()
    if h in d['tokens']:
        d['tokens'].pop(h, None)
        _devices_save(d)
        return True
    return False


def _make_session(name, role='master', allowed='*', ttl=86400):
    session.clear()
    session.permanent = True
    session['authenticated'] = True
    session['bot_name'] = name or ''
    session['role'] = role
    session['allowed'] = allowed
    session['exp'] = time.time() + ttl


def _notify_login(bot_name_or_qq, method_label):
    """登录成功 → 给该账号的 MASTER_QQ 私聊发一条通知（NapCat 通道；失败不影响登录）。"""
    try:
        b = None
        for _n, x in BOTS.items():
            if str(x.get('qq')) == str(bot_name_or_qq) or x.get('name') == bot_name_or_qq:
                b = x
                break
        if not b:
            return
        masters = [m for m in qq_list(b.get('master') or '') if str(m).isdigit()]
        if not masters:
            return
        ip = _client_ip()
        ua = _req_ua() or '未知设备'
        fp = _req_fp()
        from utils import timeutil as _tu
        ts = _tu.stamp('%Y-%m-%d %H:%M:%S')
        text = (f"【NestBot 面板登录通知】\n时间：{ts}\n账号：{b.get('name') or bot_name_or_qq}\n"
                f"方式：{method_label}\nIP：{ip}\n设备：{ua[:120]}\n指纹：{fp}")
        http, token = _napcat_http_info(b)
        if not http:
            return

        def _send():
            try:
                import requests
                for m in masters:
                    requests.post(f"{http}/send_private_msg",
                                  params={'access_token': token} if token else None,
                                  json={'user_id': int(m), 'message': text}, timeout=8)
            except Exception:
                pass

        threading.Thread(target=_send, daemon=True).start()
    except Exception:
        pass


def _auto_login():
    """未登录时尝试：本地免密 → 记住设备 cookie。成功返回 True。"""
    if session.get('authenticated'):
        return True
    try:
        if session.get('no_auto'):
            return False
        if _local_bypass_on() and _is_local_request():
            _make_session('本地', 'master', '*', 86400)
            _panel_login_record(True, 'local', '本地')
            return True
        tok = request.cookies.get(REMEMBER_COOKIE) or ''
        if tok:
            h, rec = _devices_find(tok)
            if rec:
                name = str(rec.get('name') or '')
                _make_session(name, 'master', '*', 86400)
                _devices_touch(h)
                _panel_login_record(True, 'remember', name)
                _notify_login(name, '记住设备')
                return True
    except Exception:
        pass
    return False


def _panel_security_ctx():
    try:
        cfg = load_auth_config() or {}
    except Exception:
        cfg = {}
    risk = _local_bypass_risk()
    return {'local_bypass': _local_bypass_on(),
            'local_bypass_risk': risk,
            'trusted_proxies': sorted(_trusted_proxies()),
            'trusted_proxies_doc': _TRUSTED_PROXIES_DOC,
            'password_is_default': bool(cfg.get('password_is_default')),
            'logins': _panel_log_tail('login', 25),
            'access': _panel_log_tail('access', 25),
            'devices': _devices_list()}


@app.after_request
def _panel_access_log_hook(resp):
    """访问日志：记录 /api/ 与页面请求（跳过大静态文件）。"""
    try:
        p = request.path or ''
        if p.startswith('/api/') or p.startswith('/panel'):
            ext = os.path.splitext(p)[1].lower()
            if ext not in ('.js', '.css', '.woff2', '.woff', '.ttf', '.png', '.ico', '.svg'):
                _panel_log_add('access', {'ts': time.time(), 'ip': _client_ip(),
                                          'method': request.method, 'path': p[:300],
                                          'status': int(getattr(resp, 'status_code', 0) or 0)})
    except Exception:
        pass
    return resp


@app.route('/api/panel-security', methods=['GET', 'POST'])
@login_required
def panel_security_api():
    if request.method == 'GET':
        return jsonify(_panel_security_ctx())
    data = request.get_json(silent=True) or {}
    cfg = load_auth_config() or {}
    changed = False
    if 'local_bypass' in data:
        want = bool(data.get('local_bypass'))
        risk = _local_bypass_risk()
        if want and risk:
            # 反代场景拒绝开启；顺带把历史遗留的 true 强制关掉并告警
            if cfg.get('local_bypass'):
                cfg['local_bypass'] = False
                _save_auth_config(cfg)
            sc = _panel_security_ctx()
            return jsonify({'ok': False, 'error': '检测到反向代理特征，禁止开启本机免密：' + risk,
                            'local_bypass': False, 'local_bypass_risk': risk,
                            'trusted_proxies': sc['trusted_proxies'],
                            'trusted_proxies_doc': sc['trusted_proxies_doc']}), 400
        cfg['local_bypass'] = want
        changed = True
    if data.get('keep_default') is True:
        cfg['password_is_default'] = False
        changed = True
    if changed:
        if not _save_auth_config(cfg):
            return jsonify({'ok': False, 'error': '写入面板配置失败'}), 500
    sc = _panel_security_ctx()
    return jsonify({'ok': True, 'local_bypass': sc['local_bypass'],
                    'local_bypass_risk': sc['local_bypass_risk'],
                    'trusted_proxies': sc['trusted_proxies'],
                    'trusted_proxies_doc': sc['trusted_proxies_doc'],
                    'password_is_default': sc['password_is_default']})


@app.route('/api/panel-devices/<sid>/revoke', methods=['POST'])
@login_required
def panel_device_revoke(sid):
    if (session.get('role') or 'master') != 'master':
        return jsonify({'ok': False, 'error': '只有主人可以撤销设备'}), 403
    n = _devices_revoke(str(sid))
    return jsonify({'ok': True, 'revoked': n})


def _bot_path(bot_name):
    """通用面板路径（仓库不内置具体实例页面）"""
    return 'panel'

@app.route('/api/portal-login', methods=['POST'])
def portal_login():
    data = request.get_json()
    if not data:
        return jsonify({'success': False, 'message': '请输入密码'}), 200
    pwd = data.get('password', '').strip()

    # 限流检查
    client_ip = _client_ip()
    allowed, wait = _check_login_rate_limit(client_ip)
    if not allowed:
        return jsonify({'success': False, 'message': f'登录尝试过于频繁，请 {wait} 秒后重试'}), 429

    ok, bot_name = _verify_password(pwd)
    if ok:
        _record_login_attempt(client_ip, success=True)
        _panel_login_record(True, 'password', bot_name)
        session.clear()
        session.permanent = True
        session['authenticated'] = True
        session['bot_name'] = bot_name
        session['role'] = 'master'          # 密码登录 = 全权（没有 QQ 身份可判，保持原行为）
        session['allowed'] = '*'
        session['exp'] = time.time() + 86400
        # 找到密码对应的实例编号（按名称匹配 BOTS；匹配不到则用当前实例）
        num = None
        for n, b in BOTS.items():
            if b.get('name') == bot_name:
                num = n
                break
        if not BOTS:
            resp = jsonify({'success': True, 'message': f'正在进入{bot_name}面板',
                            'redirect': f'/panel/?bot={NEW_BOT_ID}&page=portal'})
        else:
            if num is None:
                num = CURRENT_BOT
            path = _bot_path(bot_name)
            resp = jsonify({'success': True, 'message': f'正在进入{bot_name}面板',
                            'redirect': f'/{path}/?bot={num}'})
        try:
            if data.get('remember'):
                tok = _devices_issue(bot_name)
                xf = request.headers.get('X-Forwarded-Proto') or ''
                resp.set_cookie(REMEMBER_COOKIE, tok, max_age=REMEMBER_TTL,
                                httponly=True, samesite='Lax', path='/',
                                secure=bool(request.is_secure or xf == 'https'))
            _notify_login(bot_name, '密码登录')
        except Exception:
            pass
        return resp
    else:
        _record_login_attempt(client_ip, success=False)
        _panel_login_record(False, 'password', '', '密码错误')
        time.sleep(1)  # 防时序攻击
        return jsonify({'success': False, 'message': '密码错误'}), 200

@app.route('/api/panel-token-login', methods=['POST'])
def panel_token_login():
    """QQ 私聊「面板登录」签发的一次性令牌 → 直接建会话。
    45 秒有效、只能用一次；实例白名单来自令牌（按 MASTER_QQ/ADMIN_QQ 算好）。"""
    if (request.headers.get('X-Requested-With') or '') != 'XMLHttpRequest':
        return jsonify({'ok': False, 'message': '请求来源无效'}), 403
    client_ip = _client_ip()
    allowed, wait = _check_login_rate_limit(client_ip)
    if not allowed:
        return jsonify({'ok': False, 'message': f'尝试过于频繁，请 {wait} 秒后重试'}), 429
    data = request.get_json(silent=True) or {}
    rec = _panel_token.consume(str(data.get('token') or '').strip())
    if not rec:
        _record_login_attempt(client_ip, success=False)
        return jsonify({'ok': False, 'message': '链接无效或已过期（45 秒有效，只能用一次）'}), 403
    qq = str(rec.get('bot_qq') or '')
    num = None
    for n, b in BOTS.items():
        if str(b.get('qq')) == qq:
            num = n
            break
    if num is None and rec.get('local'):
        # 本地启动器签发的免密链接：没账号 → 账号总览空态；有账号但 bot_qq 空 → 进第一个
        if not qq and BOTS:
            num = next(iter(BOTS))
            qq = str(BOTS[num].get('qq') or num)
        elif not BOTS and not qq:
            num = NEW_BOT_ID
    if num is None:
        _record_login_attempt(client_ip, success=False)
        return jsonify({'ok': False, 'message': '该令牌对应的实例不存在'}), 404
    _record_login_attempt(client_ip, success=True)
    _panel_login_record(True, 'token', (BOTS.get(num) or {}).get('name') or '', '')
    session.clear()
    session.permanent = True
    session['authenticated'] = True
    session['bot_name'] = (BOTS.get(num) or {}).get('name') or '（还没有账号）'
    session['role'] = rec.get('role') or 'admin'
    session['allowed'] = rec.get('allowed') or ([qq] if qq else ['*'])
    session['exp'] = time.time() + TOKEN_LOGIN_TTL
    print(f"[面板登录] 令牌登录成功：{session['role']} → {session.get('bot_name')}({qq})")
    if num == NEW_BOT_ID:
        return jsonify({'ok': True, 'message': '登录成功', 'redirect': f'/panel/?bot={NEW_BOT_ID}&page=portal'})
    return jsonify({'ok': True, 'message': '登录成功', 'redirect': f"/panel/?bot={qq}", })

@app.route('/api/check-auth')
def check_auth():
    if session.get('authenticated') and _session_expired():
        session.clear()
    if not session.get('authenticated'):
        try:
            _auto_login()
        except Exception:
            pass
    if session.get('authenticated'):
        if _session_expired():
            session.clear()
            return jsonify({'authenticated': False}), 200
        return jsonify({'authenticated': True, 'bot': session.get('bot_name'),
                        'role': session.get('role') or 'master',
                        'allowed': session.get('allowed')})
    return jsonify({'authenticated': False}), 200

@app.route('/api/panel-password', methods=['POST'])
@login_required
def panel_password_change():
    """设置页「面板密码」：新密码（≥8 位）→ 写 panel_auth（当前登录名那条），立即生效。"""
    global PASSWORDS
    if (session.get('role') or 'master') != 'master':
        return jsonify({'ok': False, 'error': '只有主人（密码登录）可以改面板密码'}), 403
    data = request.get_json(silent=True) or {}
    newpwd = str(data.get('password') or '')
    if len(newpwd) < 8:
        return jsonify({'ok': False, 'error': '新密码至少 8 位'}), 400
    cfg = load_auth_config()
    # 2027-01-02 审查：改密必须验旧密码（30 天「记住设备」cookie / 本机免密被拿到即可锁死主人）。
    # 例外：仍是首次启动默认密码时（首次登录弹窗没有旧密码可输，且默认密码本来就公开在启动日志）。
    if not cfg.get('password_is_default'):
        oldpwd = str(data.get('old_password') or '')
        if not oldpwd:
            return jsonify({'ok': False, 'error': '请输入当前面板密码'}), 400
        ok_old, _old_name = _verify_password(oldpwd)
        if not ok_old:
            return jsonify({'ok': False, 'error': '当前面板密码不正确'}), 403
        cfg = load_auth_config()
    pw = dict(cfg.get('passwords') or {})
    name = session.get('bot_name')
    hit = [k for k, v in pw.items() if v == name]
    if not hit:
        hit = list(pw.keys())[:1]
        if hit:
            name = pw.get(hit[0]) or name    # 本地免密 / 记住设备的 session 名不是密码条目的 name
    if hit:
        for k in hit:
            pw.pop(k, None)
    else:
        name = name or 'admin'
    pw[_pw.hash_password(newpwd)] = name
    cfg['passwords'] = pw
    cfg['password_is_default'] = False
    if not _save_auth_config(cfg):
        return jsonify({'ok': False, 'error': '写入面板配置失败'}), 500
    PASSWORDS = pw
    return jsonify({'ok': True, 'name': name})


@app.route('/api/logout', methods=['POST'])
def do_logout():
    tok = request.cookies.get(REMEMBER_COOKIE) or ''
    if tok:
        try:
            _devices_revoke_token(tok)
        except Exception:
            pass
    try:
        _panel_login_record(True, 'logout', session.get('bot_name') or '', '退出登录')
    except Exception:
        pass
    session.clear()
    session['no_auto'] = True      # 退出后别被“本地免密”立刻又自动登进去
    resp = jsonify({'success': True, 'message': '已退出登录'})
    resp.delete_cookie(REMEMBER_COOKIE, path='/')
    return resp

# ====== 管理接口（需登录） ======
@app.route('/api/status')
@login_required
def api_status():
    result = {}
    for n, bot in BOTS.items():
        running, pid, uptime = _bot_proc(bot)
        result[n] = {'running': running, 'name': bot['name'], 'status': 'running' if running else 'stopped',
                     'pid': pid, 'uptime': uptime}
    return jsonify({'success': True, 'bot1': result.get(1), 'bot2': result.get(2)})

@app.route('/api/bot/<n>/info')
@login_required
def bot_info(n):
    if _is_new_bot(n):
        return jsonify({'success': True, 'name': '（还没有账号）', 'qq': '', 'master': '',
                        'app_id': '', 'dir': '', 'screen': '', 'running': False,
                        'status': 'stopped', 'napcat_port': 0, 'pid': None, 'uptime': 0,
                        'platform': 'onebot_v11', 'mode': 'napcat',
                        'mode_label': MODE_LABELS.get('napcat', ''), 'container': ''})
    if n not in BOTS: return jsonify({'error': '无效编号'}), 404
    b = BOTS[n]
    running, pid, uptime = _bot_proc(b)
    info = _bot_info(b)
    return jsonify({'success': True, 'name': b['name'], 'qq': info['qq'], 'master': b['master'],
                    'app_id': b.get('app_id') or '',
                    'dir': b['dir'], 'screen': b['screen'], 'running': running,
                    'status': 'running' if running else 'stopped',
                    'napcat_port': b['napcat_port'], 'pid': pid, 'uptime': uptime,
                    'platform': b.get('platform') or 'onebot_v11',
                    'mode': _mode(b),
                    'mode_label': MODE_LABELS.get(_mode(b), _mode(b)),
                    'container': _container_for(n),
                    'retired': _is_retired(b), 'disabled': bool(b.get('disabled'))})

@app.route('/api/bot/<num>/settings', methods=['GET', 'POST'])
@login_required
def bot_settings(num):
    """实例级设置：主人 QQ（config.json）+ 管理员 QQ（词库插件 admins）

    GET  读当前值（设置页本身走服务端渲染，这个接口给脚本/排障用）
    POST 保存：校验 QQ 号 → 原子写 → 主人列表立即生效；管理员列表写完后通知 bot 重载
    """
    if num not in BOTS: return jsonify({'ok': False, 'error': '无效编号'}), 404
    b = BOTS[num]
    if request.method == 'GET':
        return jsonify({'ok': True, 'data': instance_settings(b)})

    data = request.get_json(silent=True) or {}
    # 防面板内提权（2026-12-04）：QQ 免密登录拿到的 admin 会话不能改主人列表 / AppSecret，
    # 否则管理员可以把自己写成主人、把真主人踢掉。
    # 老会话（本次升级前建立）没有 role 字段 —— 那时只有密码登录，等价于 master，
    # 与 check_auth 的默认值保持一致，避免升级后把主人自己锁在外面。
    if (session.get('role') or 'master') != 'master':
        if 'master' in data or 'official_secret' in data:
            return jsonify({'ok': False,
                            'error': '只有主人（密码登录）可以修改主人列表 / AppSecret'}), 403
    master = qq_list(data.get('master'))
    admins = qq_list(data.get('admins'))
    official = _is_official(b)
    mode = _mode(b)
    secret = str(data.get('official_secret') or '').strip()
    active_groups = qq_list(data.get('active_groups')) if 'active_groups' in data else None
    def _valid_id(v):
        if official:
            # 官方机器人是 openid（字母数字下划线短横），不是 QQ 号
            return bool(re.match(r'^[0-9A-Za-z_-]{5,64}$', str(v or '')))
        return is_qq(v)
    errors = {}
    if not master:
        errors['master'] = '至少填一个主人 ID' if official else '至少填一个主人 QQ'
    for field, values in (('master', master), ('admins', admins)):
        bad = [v for v in values if not _valid_id(v)]
        if bad:
            label = '不是合法 openid' if official else '不是合法 QQ 号'
            errors[field] = label + '：' + '、'.join(bad[:3]) + ('…' if len(bad) > 3 else '')
    if errors:
        # 精确到字段的错误：前端可直接标红，且**一个字节都不写**
        return jsonify({'ok': False, 'error': '校验未通过', 'field_errors': errors}), 400

    cfg_path = os.path.join(b['dir'], 'config.json')
    cfg = read_json(cfg_path)
    if not cfg:
        return jsonify({'ok': False, 'error': f'实例缺少 config.json：{cfg_path}'}), 400
    if secret and not re.match(r'^[0-9A-Za-z_\-+.=]{16,128}$', secret):
        errors['official_secret'] = 'AppSecret 格式不对（应为字母数字，长度 16~128）'
        if errors:
            return jsonify({'ok': False, 'error': '校验未通过', 'field_errors': errors}), 400
    try:
        # 存整数：与 MASTER_QQ 一致（各插件判权时统一 str() 比较，两种都吃）
        if official:
            cfg['MASTER_QQ'] = list(master)     # openid 必须原样保存（不能转 int）
            cfg['ADMIN_QQ'] = list(admins)
        else:
            cfg['MASTER_QQ'] = [int(x) for x in master]
            cfg['ADMIN_QQ'] = [int(x) for x in admins]     # 管理员 = 全插件通用，写在实例 config.json
        if secret:
            cfg['QQ_APP_SECRET'] = secret      # 只写不回显
        if active_groups is not None and mode in ('official', 'dual'):
            cfg['QQ_ACTIVE_GROUPS'] = [str(x) for x in active_groups]
        write_json(cfg_path, cfg)
        b['master'] = '、'.join(master)       # 面板 /info、仪表盘立即显示新值

        note = '设置已保存'
        wl_path = os.path.join(b['dir'], 'data', 'wordlib_config.json')
        if os.path.exists(wl_path) or os.path.exists(os.path.join(_plugins_dir(b), 'wordlib.py')):
            # 旧版词库还读自己的 admins：镜像一份，避免"面板删了但旧通道还认"
            wl = read_json(wl_path)
            if wl.get('admins') != admins:
                wl['admins'] = admins
                write_json(wl_path, wl)
        _notify_bot_reload(str(b['qq']))
        note += '；已通知 bot 重载配置'
    except Exception as e:
        return jsonify({'ok': False, 'error': f'写入失败：{e}'}), 500
    return jsonify({'ok': True, 'msg': note, 'data': instance_settings(b)})


def _debug_send_via_official(b, mode, target, text):
    """官方调试发送：走 bot 的 data/control.sock（复用官方鉴权与被动回复上下文）。返回 dict。"""
    cfg = read_json(os.path.join(b['dir'], 'config.json')) or {}
    sock_path = str(cfg.get('QQ_CONTROL_SOCKET') or
                    os.path.join(b['dir'], 'data', 'control.sock'))
    try:
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.settimeout(30)
        sock.connect(sock_path)
        sock.sendall((json.dumps({'action': 'send', 'mode': mode, 'target': target,
                                  'text': text}, ensure_ascii=False) + '\n').encode('utf-8'))
        buf = b''
        while b'\n' not in buf and len(buf) < 65536:
            chunk = sock.recv(4096)
            if not chunk:
                break
            buf += chunk
        sock.close()
        resp = json.loads(buf.decode('utf-8', 'replace').strip() or '{}')
        if not isinstance(resp, dict):
            return {'ok': False, 'error': '官方调试通道返回格式异常'}
        return resp
    except (FileNotFoundError, ConnectionRefusedError):
        return {'ok': False,
                'error': '官方机器人进程未运行，或调试通道还没就绪（data/control.sock 不存在）'}
    except socket.timeout:
        return {'ok': False, 'error': '调试通道超时（bot 没在 30 秒内返回）'}
    except Exception as e:
        return {'ok': False, 'error': f'{type(e).__name__}: {e}'}


def _debug_send_via_napcat(b, mode, target, text):
    """NapCat HTTP 调试发送（send_group_msg / send_private_msg）。返回 dict。"""
    if not str(target).isdigit():
        return {'ok': False, 'error': 'NapCat 实例的目标必须是纯数字 QQ 号/群号'}
    http, token = _napcat_http_info(b)
    action = 'send_group_msg' if mode == 'group' else 'send_private_msg'
    payload = {'group_id': int(target)} if mode == 'group' else {'user_id': int(target)}
    payload['message'] = text
    try:
        import requests
        r = requests.post(f"{http}/{action}", params={'access_token': token} if token else None,
                          json=payload, timeout=15)
        try:
            j = r.json()
        except Exception:
            j = {}
        if j.get('status') == 'ok':
            return {'ok': True, 'message_id': str((j.get('data') or {}).get('message_id') or ''),
                    'mode': mode, 'target': target}
        msg = j.get('message') or j.get('wording') or f'HTTP {r.status_code}'
        return {'ok': False, 'error': str(msg)[:300]}
    except Exception as e:
        return {'ok': False, 'error': f'{type(e).__name__}: {e}'}


@app.route('/api/bot/<n>/debug-send', methods=['POST'])
@login_required
def debug_send(n):
    """设置页「调试发送」：让 bot 主动发一条私聊/群聊消息。

    - NapCat 实例：直接调它的 HTTP API（send_private_msg / send_group_msg）
    - 官方机器人实例：走 bot 自己监听的 Unix socket（data/control.sock），
      这样发送会复用被动回复上下文、官方鉴权与错误处理，面板不需要存 AppSecret
    """
    if n not in BOTS:
        return jsonify({'ok': False, 'error': '无效编号'}), 404
    b = BOTS[n]
    data = request.get_json(silent=True) or {}
    mode = str(data.get('mode') or '').strip()
    target = str(data.get('target') or '').strip()
    text = str(data.get('text') or '')
    channel = str(data.get('channel') or 'auto').strip()
    if mode not in ('group', 'private'):
        return jsonify({'ok': False, 'error': 'mode 只能是 group / private'}), 400
    if not target:
        return jsonify({'ok': False, 'error': '请填写目标（群号/group_openid 或 QQ 号/openid）'}), 400
    if not text.strip():
        return jsonify({'ok': False, 'error': '发送内容不能为空'}), 400
    if channel not in ('auto', 'napcat', 'official'):
        return jsonify({'ok': False, 'error': 'channel 只能是 auto / napcat / official'}), 400
    inst_mode = _mode(b)
    cfg_now = read_json(os.path.join(b['dir'], 'config.json')) or {}
    has_official = inst_mode == 'official' or bool(str(cfg_now.get('QQ_APP_ID') or '').strip())

    if channel == 'auto':
        # 自动：官方优先；dual 官方失败 → 回退 NapCat（与界面提示「不可用会回退」一致）
        prefer_official = (inst_mode == 'official'
                           or (inst_mode == 'dual' and has_official))
        if not prefer_official:
            return jsonify(_debug_send_via_napcat(b, mode, target, text))
        resp = _debug_send_via_official(b, mode, target, text)
        if resp.get('ok'):
            resp.setdefault('channel', 'official')
            return jsonify(resp)
        if inst_mode == 'dual':
            resp2 = _debug_send_via_napcat(b, mode, target, text)
            if resp2.get('ok'):
                resp2['channel'] = 'napcat'
                resp2['fallback_from'] = 'official'
                resp2['warning'] = '官方通道失败，已回退 NapCat：' + str(resp.get('error') or '')
                return jsonify(resp2)
            return jsonify({'ok': False,
                            'error': f"官方通道：{resp.get('error')}；NapCat 回退也失败：{resp2.get('error')}"})
        return jsonify(resp)

    if channel == 'official':
        if not has_official:
            return jsonify({'ok': False, 'error': '这个实例没有配置官方机器人凭据，不能走官方通道'}), 400
        return jsonify(_debug_send_via_official(b, mode, target, text))

    return jsonify(_debug_send_via_napcat(b, mode, target, text))


_LOG_COUNT = {}   # path -> [已统计到的字节数, 行数]（增量统计，避免每次全量 readlines）


def _tail_lines(path, n_lines, block=64 * 1024):
    """从文件尾部倒着读，只取最后 n_lines 行。

    老实现每次 readlines() 整个 runtime.log（47 万行 ≈ 30MB），面板 5 秒自动刷新
    一次就是持续 30MB 读取。改成按块从尾部 seek。
    """
    try:
        size = os.path.getsize(path)
    except OSError:
        return []
    if size <= 0:
        return []
    with open(path, 'rb') as f:
        data = b''
        pos = size
        while pos > 0 and data.count(b'\n') <= n_lines:
            step = min(block, pos)
            pos -= step
            f.seek(pos)
            data = f.read(step) + data
        lines = data.split(b'\n')
        if lines and lines[-1] == b'':
            lines.pop()
        if pos > 0 and lines:
            lines = lines[1:]          # 第一行可能是被截断的半行
        return [x.decode('utf-8', 'replace') for x in lines[-n_lines:]]


def _count_lines(path):
    """文件行数（增量：只在文件增长时数新增部分）。"""
    try:
        size = os.path.getsize(path)
    except OSError:
        return 0
    cur = _LOG_COUNT.get(path)
    if cur and size >= cur[0]:
        cnt = cur[1]
        try:
            with open(path, 'rb') as f:
                f.seek(cur[0])
                while True:
                    chunk = f.read(1 << 20)
                    if not chunk:
                        break
                    cnt += chunk.count(b'\n')
        except OSError:
            return cnt
    else:
        cnt = 0
        try:
            with open(path, 'rb') as f:
                while True:
                    chunk = f.read(1 << 20)
                    if not chunk:
                        break
                    cnt += chunk.count(b'\n')
        except OSError:
            return 0
    _LOG_COUNT[path] = [size, cnt]
    return cnt


def _journal_account_log(b, n_lines):
    """多账号：没有 runtime.log 时，从 mybot-all 的 journal 里按账号名捞日志。

    单实例 main.py 用 Tee 写 runtime.log；多账号 main_multi 只 print 到 stdout（→ journal），
    所以 accounts/<QQ>/runtime.log 不存在、日志页会是空的（2026-12-25 审计 B1）。
    匹配形如 `MM-DD HH:MM:SS [info] 依星 | ...` 的行，或控制口的 `[账号 740979632]` 行。
    返回 list[str]；读不到 / 无匹配 → None。
    """
    name = str(b.get('name') or '').strip()
    qq = str(b.get('qq') or '')
    if not name and not qq:
        return None
    try:
        r = subprocess.run(["journalctl", "-u", "mybot-all", "-o", "cat",
                            "-n", "3000", "--no-pager"],
                           capture_output=True, text=True, timeout=5)
    except Exception:
        return None
    if r.returncode != 0 or not r.stdout:
        return None
    want_name = (name + " | ") if name else None
    want_acct = ("[账号 %s]" % qq) if qq else None
    rows = []
    for ln in r.stdout.splitlines():
        if (want_name and want_name in ln) or (want_acct and want_acct in ln):
            rows.append(ln)
    if not rows:
        return None
    return rows[-int(n_lines):]


@app.route('/api/bot/<n>/log')
@login_required
def bot_log(n):
    if n not in BOTS: return jsonify({'error': '无效编号'}), 404
    b = BOTS[n]
    log_file = os.path.join(b['dir'], 'runtime.log')
    if not os.path.exists(log_file):
        log_file = os.path.join(b['dir'], 'log.txt')
    # 行数参数（默认 100，上限 1000）
    try:
        n_lines = int(request.args.get('lines', 100))
    except (TypeError, ValueError):
        n_lines = 100
    n_lines = min(max(n_lines, 20), 1000)
    if os.path.exists(log_file):
        lines = _tail_lines(log_file, n_lines)
        return jsonify({'log': '\n'.join(lines), 'total': _count_lines(log_file)})
    # 多账号：没有 runtime.log 时回退 journal（mybot-all），按账号名过滤（审计 B1）
    jl = _journal_account_log(b, n_lines)
    if jl:
        return jsonify({'log': '\n'.join(jl), 'total': len(jl)})
    return jsonify({'log': '暂无日志', 'total': 0})

@app.route('/api/bot/<n>/napcat-log')
@login_required
def bot_napcat_log(n):
    if n not in BOTS: return jsonify({'error': '无效编号'}), 404
    if _is_official(BOTS[n]):
        return jsonify({'log': '该实例使用 QQ 开放平台官方机器人接入，没有 NapCat 容器日志。\n'
                               '请看「运行日志」页（runtime.log）。'})
    container = _container_for(n)
    try:
        try:
            n_lines = int(request.args.get('lines', 30))
        except (TypeError, ValueError):
            n_lines = 30
        n_lines = min(max(n_lines, 20), 1000)
        # 2026-12-25：capture_output=True 与 stderr= 互斥（ValueError）→ NapCat 日志页一打开就「获取失败」。
        r = subprocess.run(["docker", "logs", str(container), "--tail", str(int(n_lines))],
                           stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=8)
        return jsonify({'log': r.stdout or '容器日志为空'})
    except Exception as e:
        return jsonify({'log': '获取失败: ' + str(e)})

@app.route('/api/bot/<n>/napcat-status')
@login_required
def napcat_status(n):
    """NapCat 状态 = **账号在线状态**（不再检测容器状态）

    容器在跑不代表账号可用：NTQQ 掉线 / 登录态失效时容器仍是 running，
    但机器人收不到任何消息，所以以 NapCat 上报的账号在线状态为准。
    返回：{online: True/False/None, login: {user_id,nickname}/None, error}
    """
    if n not in BOTS: return jsonify({'error': '无效编号'}), 404
    b = BOTS[n]
    info = _napcat_online(b)
    return jsonify({'online': info.get('online'),
                    'login': info.get('login'),
                    'error': info.get('error') or '',
                    'qq': info.get('qq') or b.get('qq'),
                    'name': b.get('name'),
                    'platform': b.get('platform') or 'onebot_v11',
                    'webui': _napcat_webui(b)})

@app.route('/api/bot/<n>/napcat-qr')
@login_required
def napcat_qr(n):
    if n not in BOTS: return jsonify({'error': '无效编号'}), 404
    if _is_official(BOTS[n]):
        return jsonify({'qr': None,
                        'error': '官方机器人没有登录二维码：在 q.qq.com 后台配置沙箱/正式环境并用 QQ 添加机器人到群。'})
    container = _container_for(n)
    try:
        r = subprocess.run(["docker", "exec", str(container), "cat",
                            "/app/napcat/cache/qrcode.png"],
                           capture_output=True, timeout=10)
        if r.returncode != 0 or not r.stdout:
            return jsonify({'qr': None, 'error': '暂无二维码，NapCat可能未启动或未生成二维码'})
        import base64
        qr_b64 = base64.b64encode(r.stdout).decode()
        return jsonify({'qr': qr_b64, 'container': container})
    except Exception as e:
        return jsonify({'qr': None, 'error': str(e)})


@app.route('/api/bot/<n>/napcat-restart', methods=['POST'])
@login_required
def napcat_restart(n):
    """重启 NapCat 容器（账号离线时的恢复手段）

    离线两类常见原因：① NTQQ 连接坏了 → 重启即恢复；
    ② 登录态失效 → 重启后转等待扫码，需配合「查看二维码」。
    重启后回读一次在线状态，把结果与提示一并返回给前端。
    """
    if n not in BOTS: return jsonify({'error': '无效编号'}), 404
    b = BOTS[n]
    if _is_official(b):
        return jsonify({'success': False,
                        'message': '官方机器人没有 NapCat 可重启；请在「运行管理」重启 Bot 进程，'
                                   '并检查 q.qq.com 的 AppID/AppSecret 与机器人状态。'})
    container = _container_for(n)
    try:
        r = subprocess.run(["docker", "restart", str(container)],
                           capture_output=True, text=True, timeout=120)
        if r.returncode != 0:
            msg = (r.stderr or r.stdout or '').strip() or 'docker restart 失败'
            return jsonify({'success': False, 'message': 'NapCat 重启失败: ' + msg})
        time.sleep(3)
        info = _napcat_online(b)
        if info.get('online'):
            return jsonify({'success': True, 'online': True,
                            'message': f"{b['name']} NapCat 已重启，账号已在线"})
        return jsonify({'success': True, 'online': False,
                        'message': f"{b['name']} NapCat 已重启，账号仍未在线"
                                   "（登录态可能已失效，请点「查看二维码」扫码登录）"})
    except Exception as e:
        return jsonify({'error': str(e)}), 500

@app.route('/api/bot/<n>/<action>', methods=['POST'])
@login_required
def bot_action(n, action):
    """Bot 启停/重启：直接用 screen 操作（BOTS 编号为动态 QQ 号，
    不依赖 bot 命令的固定 1/2 编号，任何实例通用）"""
    if n not in BOTS: return jsonify({'error': '无效编号'}), 404
    b = BOTS[n]
    if action not in ('stop', 'start', 'restart'):
        return jsonify({'error': '未知操作'}), 400
    if action in ('start', 'restart') and _is_retired(b):
        return jsonify({'success': False,
                        'message': f"{b['name']} 已合并停用（RETIRED），不能启动；"
                                   "回退请用该实例的 main_legacy.py"})
    # 多账号模式（mybot-all）：账号级 start/stop/restart 走控制口
    _ma, _ = _multi_state()
    if _ma is not None and str(b.get('qq')) in _ma:
        r = _acct_ctl({"cmd": action, "qq": str(b.get('qq'))})
        if not r or not r.get("ok"):
            return jsonify({'success': False,
                            'message': f"{b['name']} {action} 失败: {(r or {}).get('error') or '控制口无响应'}"})
        time.sleep(1.0)
        running, _, _ = _bot_proc(b)
        if action in ('start', 'restart') and not running:
            return jsonify({'success': False, 'message': f"{b['name']} {action} 失败: 控制口未拉起"})
        return jsonify({'success': True, 'message': f"{b['name']} {action} 完成（多账号）"})
    # 若该实例已交给 systemd 托管（mybot-bot-<QQ>.service），必须用 systemctl 操作：
    # 否则 screen 方式会再起一个重复实例（同一账号双开，消息会重复回复）
    unit = _systemd_unit_for(b)
    if _unit_exists(unit):
        try:
            r = subprocess.run(["systemctl", action, str(unit)],
                               capture_output=True, text=True, timeout=30)
            if r.returncode != 0:
                msg = (r.stderr or r.stdout or '').strip() or 'systemctl 执行失败'
                return jsonify({'success': False, 'message': f"{b['name']} {action} 失败: {msg}"})
            time.sleep(1.5)
            running, pid, _ = _bot_proc(b)
            if action in ('start', 'restart') and not running:
                return jsonify({'success': False,
                                'message': f"{b['name']} {action} 失败: systemd 未拉起进程"})
            return jsonify({'success': True,
                            'message': f"{b['name']} {action} 完成（systemd 托管）"})
        except Exception as e:
            return jsonify({'error': str(e)}), 500

    sn = b['screen']
    # 看门狗 screen 名：本地 bot→watchdog1、bot2→watchdog2，动态实例用 watchdog_<QQ>
    if sn == 'bot':
        wsn = 'watchdog1'
    elif sn == 'bot2':
        wsn = 'watchdog2'
    else:
        wsn = f"watchdog_{b['qq']}"
    try:
        if action in ('stop', 'restart'):
            # 注意：screen -S 是前缀匹配！'-S bot' 会同时命中 bot2，
            # 'watchdog1' 会命中 watchdog2。必须先查精确会话名（PID.name）再 quit
            for name in (sn, wsn):
                _quit_screen_exact(name)
        if action in ('start', 'restart'):
            # argv 列表 + cwd，不拼 shell（实例名/QQ 都来自注册文件，拼字符串就是注入面）
            r = subprocess.run(["screen", "-dmS", str(sn), "python3", "main.py",
                                "--bot-name", str(b['name']), "--bot-qq", str(b['qq'])],
                               cwd=b['dir'], capture_output=True, text=True, timeout=10)
            time.sleep(1.5)
            # 校验启动是否真正生效（screen 静默失败时返回码可能为 0，需检查进程）
            running, pid, _ = _bot_proc(b)
            if not running:
                msg = (r.stderr or '').strip() or 'screen 启动失败（可能权限受限）'
                return jsonify({'success': False, 'message': f"{b['name']} {action} 失败: {msg}"})
        time.sleep(1)
        return jsonify({'success': True, 'message': f"{b['name']} {action} 完成"})
    except Exception as e:
        return jsonify({'error': str(e)}), 500


def _quit_screen_exact(name):
    """精确关闭指定名字的 screen 会话（按 PID.name 精确匹配，避免前缀误杀 bot2）"""
    try:
        r = subprocess.run(["screen", "-ls"], capture_output=True, text=True, timeout=5)
        for line in (r.stdout or '').splitlines():
            # 行格式: "12345.name\t(Detached)"
            parts = line.strip().split('\t')
            if not parts:
                continue
            session = parts[0].strip()
            if '.' not in session:
                continue
            _, sname = session.split('.', 1)
            if sname == name:
                subprocess.run(["screen", "-S", session, "-X", "quit"], timeout=10)
                print(f"[API] 已关闭 screen 会话 {session}")
    except Exception as e:
        print(f"[API] 关闭 screen {name} 失败: {e}")

# ====== 插件配置 API ======
# 常见回复模板键的中文名（Web 面板展示；插件配置 message_labels 优先）
DEFAULT_MSG_LABELS = {
    "usage": "用法提示", "busy": "繁忙提示", "querying": "查询中提示", "no_pdf": "无PDF提示",
    "send_fail": "发送失败提示", "fail": "失败提示", "timeout": "超时提示",
    "pdf_header": "PDF分享标题", "detail_header": "详情标题", "recall_notice": "撤回提醒",
    "sign_success": "签到成功", "sign_already": "今日已签到", "sign_fail": "签到失败",
    "nickname_set": "昵称设置成功", "nickname_fail": "昵称设置失败", "nickname_format_error": "昵称格式错误",
    "nickname_empty": "昵称不能为空", "praise_success": "点赞成功", "praise_already": "今日已点赞",
    "praise_fail": "点赞失败", "rank_empty": "排行榜为空", "rank_title": "排行榜标题",
    "rank_item": "排行条目", "add_step1": "添加词条-步骤1", "add_step2": "添加词条-步骤2",
    "add_step3": "添加词条-步骤3", "add_success_exact": "添加成功(精准)", "add_success_fuzzy": "添加成功(模糊)",
    "add_format_error": "添加格式错误", "add_empty": "添加内容为空", "keyword_empty": "关键词为空",
    "reply_empty": "回复为空", "mode_invalid": "模式无效", "delete_success": "删除成功",
    "delete_reply_success": "删除回复成功", "delete_not_found": "关键词不存在", "delete_idx_invalid": "序号无效",
    "delete_format_error": "删除格式错误", "wordlib_empty": "词库为空", "query_list_title": "词库列表标题",
    "query_list_item": "词库列表项", "query_detail_title": "词库详情标题", "query_detail_item": "词库详情项",
    "query_no_reply": "无回复", "encode_start": "转码开始", "encode_result": "转码结果",
    "encode_timeout": "转码超时", "delete_reply_idx_invalid": "删除回复序号无效",
    "delete_idx_must_number": "删除序号须为数字", "delete_idx_positive": "删除序号须为正数",
    "switch_glm": "切换GLM成功", "switch_gemini": "切换Gemini成功",
    "current_model": "当前模型", "history_cleared": "历史已清除", "all_history_cleared": "全部历史已清除",
    "whats_up": "打招呼", "check_image": "看图提示", "no_reply": "无回复提示",
}

# 常见参数键的中文名（Web 面板设置标签；插件配置 setting_labels 优先）
DEFAULT_SETTING_LABELS = {
    "enabled": "插件开关",
    # JM下载
    "auto_update": "自动更新jmcomic库", "update_interval_hours": "更新检查间隔(小时)",
    "send_pdf": "发送PDF", "delete_after_send": "发送后清理文件",
    "concurrent_image": "并发下载图片数", "concurrent_photo": "并发下载章节数",
    "download_dir": "下载目录", "task_timeout_seconds": "任务超时(秒)",
    "cleanup_delay_seconds": "清理延迟(秒)", "recall_enabled": "消息自动撤回",
    "recall_seconds": "前置消息撤回时间(秒)", "recall_prefix_seconds": "前置消息撤回时间(秒)",
    "recall_pdf_seconds": "PDF提醒撤回时间(秒)", "recall_file_seconds": "PDF文件撤回时间(秒)", "recall_notice": "撤回前提醒",
    "debounce_seconds": "下载防抖间隔(秒,0=关闭)",
    # 结婚
    "success_rate": "结婚成功率(%)", "divorce_cd_hours": "离婚冷却(小时)",
    # 词库
    "favor_add_min": "好感度增加下限", "favor_add_max": "好感度增加上限",
    "favor_minus_min": "好感度扣除下限", "favor_minus_max": "好感度扣除上限",
    "nickname_need_favor": "设置昵称所需好感度", "rank_top_n": "排行榜人数",
    "praise_count": "点赞次数", "encode_timeout": "转码超时(秒)",
    # 伪人
    "current_model": "当前AI模型", "split_count": "消息分段数",
    "split_delay_min": "分段最小延迟(秒)", "split_delay_max": "分段最大延迟(秒)",
    "reply_probability": "回复概率", "random_reply_probability": "随机回复概率",
    "record_group_unrelated": "记录无关群消息", "max_history": "历史消息上限",
    "context_window": "上下文窗口(条)", "temperature": "温度参数",
    "max_tokens": "最大Token数", "api_timeout": "API超时(秒)",
    "health_check_interval": "健康检查间隔(秒)", "default_persona": "默认人设(第一层,留空用内置)",
    "user_persona": "自定义人格(第二层,深度演绎)", "group_model_map": "分群模型映射",
    # 视频解析
    "max_images": "最大图片数", "auto_send_video": "自动发送视频",
    "auto_send_images": "自动发送图片", "show_source": "显示来源",
    "merge_images": "合并图片", "@_reply": "@回复",
    "douyin_cookie": "抖音Cookie", "browser_timeout": "下载超时(秒)",
    # 视频解析 - 新解析核心
    "download_retry_times": "下载重试次数", "download_max_size": "下载大小上限(MB)",
    "download_max_duration": "视频时长上限(秒)", "forward_threshold": "合并转发阈值(段数)",
    "debounce_seconds": "解析防抖间隔(秒,0=关闭)", "show_download_fail_tip": "下载失败提示",
    "audio_to_file": "音频以文件发送", "proxy": "代理地址",
    "bili_video_quality": "B站画质", "bili_video_codec": "B站编码",
    "bili_cookie": "B站Cookie(含SESSDATA,填后重启生效，绕过412风控)",
}


@app.route('/api/bot/<num>/plugins')
@login_required
def get_plugins(num):
    if _is_new_bot(num):
        return jsonify({'bot': {'name': '（还没有账号）'}, 'plugins': {}})
    if num not in BOTS: return jsonify({'error': '无效编号'}), 404
    b = BOTS[num]
    dd = os.path.join(b['dir'], 'data')
    pd = _plugins_dir(b)
    import utils.plugin_toggle as _pt

    plugins = {}

    # 动态扫描插件目录：与主程序实际加载的插件（有 handle()）保持一致
    avail_list = list(_pt.get_available_plugins(pd))

    # 1. 插件元数据（**可配置项由插件自己声明**，见 /plugins/<key>/schema 接口；
    #    这里只给导航与概览用的轻量信息，不再猜配置 JSON 的形状）
    for pkey, meta in avail_list:
        cf = meta.get('config_file')
        decl, _dby, decl_errs = _read_declared_schema(_plugin_source_path(pd, meta))
        plugins[pkey] = {
            'name_cn': meta.get('name_cn') or pkey,
            'icon': _ui.plugin_icon(pkey),
            'display': meta.get('name_cn') or pkey,
            'name_en': meta.get('name_en') or '',
            'description': meta.get('description', ''),
            'version': meta.get('version', ''),
            'author': meta.get('author', ''),
            'config_file': cf or '',
            'has_config': bool(cf and os.path.exists(os.path.join(dd, cf))),
            'declared': bool(decl),
            'declared_fields': len(decl or {}),
            'schema_errors': decl_errs,
        }

    # 2. 群组开关表格数据（helper 与页面片段共用）
    #    ?lite=1 供侧栏二级菜单用：只要插件名/图标，跳过要连 NapCat 取群列表的 _toggles
    if not request.args.get('lite'):
        plugins['_toggles'] = _toggles_payload(b, [k for k, _ in avail_list])

    safe_bot = {k: v for k, v in b.items() if k not in ('dir', 'screen', 'napcat_port')}
    return jsonify({'bot': safe_bot, 'plugins': plugins})


def _notify_bot_reload(qq):
    """Web 保存配置后，通知运行中的 bot 进程（SIGUSR1）立即重载配置"""
    _ma, _ = _multi_state()
    if _ma is not None and str(qq) in _ma:
        r = _acct_ctl({"cmd": "reload", "qq": str(qq)})
        print(f"[API] 多账号 reload {qq}: {(r or {}).get('ok')}")
        return
    try:
        r = subprocess.run(["ps", "-eo", "pid,etimes,args"],
                           capture_output=True, text=True, timeout=5)
        pids = []
        for line in (r.stdout or '').splitlines():
            hit = _parse_ps_line(line, str(qq))
            if hit and hit[0] not in pids:
                pids.append(hit[0])
        for pid in pids:
            os.kill(int(pid), signal.SIGUSR1)
        if pids:
            print(f"[API] 已通知 bot {qq} (PID {','.join(pids)}) 重载配置")
        else:
            print(f"[API] 未找到 bot {qq} 进程，跳过重载通知")
    except Exception as e:
        print(f"[API] 通知 bot 重载失败: {e}")


@app.route('/api/bot/<num>/plugins/<pkey>/schema')
@login_required
def get_plugin_schema(num, pkey):
    """插件可配置项声明（面板据此渲染表单）。

    没有声明的插件返回按当前值**推断**的字段（declared=false）：面板会注明
    "自动推断"，并永远保留 JSON 原文兜底 —— 不会出现"空页面"。
    """
    if num not in BOTS: return jsonify({'ok': False, 'error': '无效编号'}), 404
    b = BOTS[num]
    pd = _plugins_dir(b)
    import utils.plugin_toggle as _pt
    meta = _pt.get_plugin_meta(pkey, pd)
    if not meta:
        return jsonify({'ok': False, 'error': f'未知插件: {pkey}'}), 404
    # 非主人会话（QQ 令牌登录的管理员）看不到插件配置里的明文密钥，只看到掩码
    payload = _plugin_cfg_payload(b, meta, pkey, mask_secrets=not _is_master_session())
    return jsonify({'ok': True, 'data': payload})


def _normalize_model_rows(merged):
    """对象列表里的模型记录：补 id / protocol、显示名去重。

    面板存的是"文件里的值"，插件内存里的归一化不会回写文件，
    所以在保存这一步就做掉，避免"保存一次就把主键弄丢"（本轮踩过）。
    """
    models = merged.get('models')
    if not isinstance(models, list):
        return merged
    used_ids = {str(m.get('id')) for m in models if isinstance(m, dict) and m.get('id')}
    # 运营商预设（providers）：补主键 p1/p2…、名称去重（模型行的 preset 引用 id）
    provs = merged.get('providers')
    if isinstance(provs, list):
        used_p = {str(p.get('id')) for p in provs if isinstance(p, dict) and p.get('id')}
        seen_pnames = set()
        for p in provs:
            if not isinstance(p, dict):
                continue
            if not p.get('id'):
                i = 1
                while f"p{i}" in used_p:
                    i += 1
                p['id'] = f"p{i}"
                used_p.add(p['id'])
            pbase = str(p.get('name') or '运营商').strip() or '运营商'
            pname, pn = pbase, 2
            while pname in seen_pnames:
                pname = f"{pbase}-{pn}"
                pn += 1
            seen_pnames.add(pname)
            p['name'] = pname

    seen_names = set()
    for m in models:
        if not isinstance(m, dict):
            continue
        if not m.get('id'):
            i = 1
            while f"m{i}" in used_ids:
                i += 1
            m['id'] = f"m{i}"
            used_ids.add(m['id'])
        if not m.get('protocol'):
            m['protocol'] = 'openai'
        base = str(m.get('name') or m.get('model') or '模型').strip() or '模型'
        name, n = base, 2
        while name in seen_names:
            name = f"{base}-{n}"
            n += 1
        seen_names.add(name)
        m['name'] = name
    return merged


def _store_db_path(b):
    """消息库文件路径：实例 config.json 的 STORE.path（相对实例目录）"""
    try:
        cfg = read_json(os.path.join(b['dir'], 'config.json')) or {}
        rel = (cfg.get('STORE') or {}).get('path') or 'data/msgstore.db'
        return rel if os.path.isabs(rel) else os.path.join(b['dir'], rel)
    except Exception:
        return os.path.join(b['dir'], 'data/msgstore.db')


def _store_overview(b):
    """消息库概览（只读）。路径跟随实例 config.json 的 STORE.path。"""
    try:
        from core.store import read_overview
        return read_overview(_store_db_path(b), limit=30)
    except Exception as e:
        return {'enabled': False, 'path': '', 'size': 0, 'counts': {},
                'schema': [], 'messages': [], 'sends': [],
                'error': f'{type(e).__name__}: {e}'}


def _official_group_ids(b):
    """官方机器人已绑定的群号集合（group_membership 事件 + qq_bindings 绑定表）。"""
    ids = set()
    try:
        gs = read_json(os.path.join(b['dir'], 'data', 'group_membership.json')) or {}
        for k, v in (gs.get('official') or {}).items():
            if (v or {}).get('in'):
                ids.add(str(k))
    except Exception:
        pass
    try:
        bind = read_json(os.path.join(b['dir'], 'data', 'qq_bindings.json')) or {}
        for _oid, g in (bind.get('groups') or {}).items():
            gid = str((g or {}).get('group_id') or '')
            if gid:
                ids.add(gid)
    except Exception:
        pass
    return ids


def _portal_accounts():
    """账号总览（门户 dashboard）的数据：当前会话可见的所有账号 + 运行态（多账号控制口优先）。"""
    ma, mpid = _multi_state()
    out = []
    for n, b in BOTS.items():
        if _is_retired(b):
            continue
        if not _session_allows_bot(n):
            continue
        running, pid, uptime = _bot_proc(b)
        mode = _mode(b)
        qq = str(b.get('qq') or n)
        a = (ma or {}).get(qq) or {}
        st = str(a.get('state') or ('running' if running else 'stopped'))
        _disabled = bool(b.get('disabled'))
        if _disabled:                      # 已停用（DISABLED）：不跑、默认隐藏
            st = 'disabled'
            running = False
            uptime = 0
        # 2026-12-25 审计 B4：原来看运行时 plugins（有 handle 的才列），账号停止时为空 → 「插件 0 个」。
        # 改成看 config 的 PLUGINS 白名单（已配置），与账号是否在跑无关；没有 config 才回退运行时清单。
        _pl = []
        try:
            _cfg = read_json(os.path.join(str(b.get('dir') or ''), 'config.json')) or {}
            _pl = [str(x) for x in (_cfg.get('PLUGINS') or []) if str(x).strip()]
        except Exception:
            _pl = []
        if not _pl:
            _pl = list(a.get('plugins') or [])
        out.append({
            'num': n, 'qq': qq, 'name': b.get('name') or qq,
            'mode': mode, 'mode_label': MODE_LABELS.get(mode, mode),
            'platform': b.get('platform') or 'onebot_v11',
            'running': running, 'state': st,
            'disabled': _disabled,
            'transport': a.get('transport') or mode,
            'plugins': _pl,
            'broken': len(a.get('broken') or {}),
            'error': a.get('error') or '',
            'uptime': uptime, 'pid': pid,
        })
    out.sort(key=lambda x: (0, int(x['qq'])) if str(x['qq']).isdigit() else (1, str(x['qq'])))
    return out


def _plugins_dir(b):
    """插件目录：旧单实例布局 = <实例>/plugins；单进程多账号（accounts/<QQ>）→ 共享 <root>/plugins。"""
    d = os.path.join(b.get('dir', ''), 'plugins')
    if os.path.isdir(d):
        return d
    # 共享 plugins 跟 INSTANCES_ROOT（= NESTBOT_INSTANCES_ROOT 可覆盖）走；
    # 不能从 __file__ 反推代码根：--root 自定义数据根时两者不同（Windows 测试根）。
    shared = os.path.join(INSTANCES_ROOT, 'plugins')
    if os.path.isdir(shared):
        return shared
    return d


def _plugin_info_data(pd, pkey, meta):
    """插件详情页数据：元数据 + 模块说明(docstring) + 配置项分组概览（只读，绝不 import 插件）。"""
    out = {'key': pkey, 'name_cn': (meta or {}).get('name_cn') or pkey,
           'name_en': (meta or {}).get('name_en') or '',
           'description': (meta or {}).get('description') or '',
           'config_file': (meta or {}).get('config_file') or '',
           'version': '', 'author': '', 'desc': '', 'doc': '',
           'supported_modes': [], 'required_capabilities': [],
           'has_source': False, 'groups': [], 'field_count': 0,
           'readme': '', 'readme_path': ''}
    src = _plugin_source_path(pd, meta)
    if not src:
        return out
    out['has_source'] = True
    try:
        _en = out.get('name_en') or pkey
        for _cand in (os.path.join(pd, 'docs', 'plugins', _en + '.md'),
                      os.path.join(pd, _en + '.md'),
                      os.path.join(pd, _en + '.README.md')):
            if os.path.isfile(_cand):
                with open(_cand, encoding='utf-8') as _f:
                    out['readme'] = _f.read().strip()
                out['readme_path'] = _cand
                break
    except Exception:
        pass
    try:
        import ast as _ast
        with open(src, encoding='utf-8') as f:
            tree = _ast.parse(f.read())
        out['doc'] = (_ast.get_docstring(tree) or '').strip()
        kmap = {'__plugin_version__': 'version', '__plugin_author__': 'author',
                '__plugin_desc__': 'desc', '__plugin_name_cn__': 'name_cn',
                '__plugin_name_en__': 'name_en'}
        for node in tree.body:
            if isinstance(node, _ast.Assign) and isinstance(node.value, _ast.Constant) \
                    and isinstance(node.value.value, str):
                for t in node.targets:
                    if isinstance(t, _ast.Name) and t.id in kmap and not out[kmap[t.id]]:
                        out[kmap[t.id]] = node.value.value
            if isinstance(node, _ast.Assign) and isinstance(node.targets[0], _ast.Name) \
                    and node.targets[0].id in ("__supported_modes__", "__required_capabilities__"):
                try:
                    val = _ast.literal_eval(node.value)
                    if isinstance(val, (list, tuple, set)):
                        key = ("supported_modes" if node.targets[0].id == "__supported_modes__"
                               else "required_capabilities")
                        out[key] = [str(x) for x in val]
                except Exception:
                    pass
    except Exception:
        pass
    try:
        decl, _dby, _errs = _read_declared_schema(src)
        if decl:
            import config_schema as _cs
            fields, _e = _cs.normalize_schema(decl)
            out['field_count'] = len(fields)
            groups = {}
            for _name, f in fields.items():
                g = f.get('group') or '其他'
                groups.setdefault(g, []).append(f.get('label') or _name)
            out['groups'] = [{'name': g, 'labels': v, 'count': len(v)}
                             for g, v in groups.items()]
    except Exception:
        pass
    return out


def _ui_card_page_ctx(b):
    """设置页「渲染」tab 的数据：每个 purpose 可选模板 + 当前选择（不读文件里的 sample）。"""
    out = {"purposes": [], "error": ""}
    try:
        from utils import ui_card as _uc
        from utils.ui_card.purposes import PURPOSES as _P
        cfg = read_json(os.path.join(b.get("dir", ""), "config.json")) or {}
        mapping = cfg.get("UI_CARD_TEMPLATES")
        if not isinstance(mapping, dict):
            mapping = {}
        for p in _uc.list_purposes():
            ts = _uc.list_templates(p)
            if not ts:
                continue
            names = [t["name"] for t in ts]
            sel = mapping.get(p)
            if sel not in names:
                sel = next((t["name"] for t in ts if t.get("is_default")), names[0])
            out["purposes"].append({
                "purpose": p,
                "label": (_P.get(p) or {}).get("label") or p,
                "selected": sel,
                "templates": [{"name": t["name"], "display_name": t["display_name"],
                               "description": t.get("description") or "",
                               "is_default": bool(t.get("is_default"))}
                              for t in ts],
            })
    except Exception as e:
        out["error"] = f"{type(e).__name__}: {e}"
    return out


def _page_ctx(b, num, page):
    """页面片段需要的上下文；只取该页真正要用的东西（少一次请求就快一点）"""
    pd = _plugins_dir(b)
    dd = os.path.join(b['dir'], 'data')
    import utils.plugin_toggle as _pt
    avail = list(_pt.get_available_plugins(pd))
    _m = _mode(b)
    ctx = {'bot_num': num, 'bot': {k: v for k, v in b.items() if k != 'dir'},
           'official': _is_official(b), 'retired': _is_retired(b),
           'mode': _m, 'mode_label': MODE_LABELS.get(_m, _m),
           'panel_is_master': _is_master_session()}
    if page in ('dashboard', 'manage'):
        ctx['info'] = _bot_info(b)
        ctx['napcat'] = _napcat_online(b)
        ctx['napcat']['webui'] = _napcat_webui(b)
        ctx['napcat']['platform'] = b.get('platform') or 'onebot_v11'
        ctx['napcat']['app_id'] = b.get('app_id') or ''
        ctx['official'] = _is_official(b)
        ctx['official_status'] = _official_online(b)
    if page == 'settings':
        ctx['official'] = _is_official(b)
    if page == 'store':
        ctx['store'] = _store_overview(b)
        # 群名映射（消息库里只有 qq:<群号>，名字得从 NapCat 群列表拿）
        try:
            _tg = _toggles_payload(b, [k for k, _ in avail])
            ctx['group_names'] = {str(g): str((v or {}).get('name') or '')
                                  for g, v in (_tg.get('groupInfo') or {}).items()}
        except Exception:
            ctx['group_names'] = {}
    if page == 'dashboard':
        ctx['plugins'] = [{'key': k, 'name_cn': m.get('name_cn'), 'name_en': m.get('name_en'),
                           'declared': bool(_read_declared_schema(_plugin_source_path(pd, m))[0])}
                          for k, m in avail]
        tg = _toggles_payload(b, [k for k, _ in avail])
        ctx['group_count'] = len(tg.get('groups') or [])
    if page == 'groups':
        ctx['toggles'] = _toggles_payload(b, [k for k, _ in avail])
        ctx['official_groups'] = _official_group_ids(b)
        try:
            ctx['channel_modes'] = (read_json(os.path.join(b['dir'], 'config.json')) or {}).get('GROUP_CHANNEL_MODE') or {}
        except Exception:
            ctx['channel_modes'] = {}
    if page == 'group':
        # 单群详情：只把这个群的数据喂给页面（提交时也只提交这一个群，后端是按群合并的）
        gid = str(request.args.get('group') or '').strip()
        tg = _toggles_payload(b, [k for k, _ in avail])
        ctx['group_id'] = gid
        ctx['group_info'] = (tg.get('groupInfo') or {}).get(gid) or {}
        off = _official_group_ids(b)
        napcat_in = bool((tg.get('groupInfo') or {}).get(gid))
        official_in = gid in off
        ctx['napcat_in'] = napcat_in
        ctx['official_in'] = official_in
        ctx['channel_state'] = ('dual' if (napcat_in and official_in)
                                else ('official_only' if official_in
                                      else ('napcat_only' if napcat_in else 'none')))
        try:
            cm = (read_json(os.path.join(b['dir'], 'config.json')) or {}).get('GROUP_CHANNEL_MODE') or {}
            ctx['channel_mode'] = str(cm.get(gid) or 'auto')
        except Exception:
            ctx['channel_mode'] = 'auto' 
        ctx['toggles'] = {
            'groups': [gid] if gid else [],
            'plugins': tg.get('plugins') or [],
            'toggles': {gid: (tg.get('toggles') or {}).get(gid) or {}},
            '_pluginMeta': tg.get('_pluginMeta') or {},
            'groupInfo': tg.get('groupInfo') or {},
            'chatModes': {gid: (tg.get('chatModes') or {}).get(gid) or {}},
            'chatModeDefault': tg.get('chatModeDefault'),
        }
    if page == 'config':
        pkey = request.args.get('plugin') or ''
        if not pkey and avail:
            pkey = avail[0][0]
        meta = _pt.get_plugin_meta(pkey, pd) if pkey else None
        ctx['plugin_key'] = pkey
        ctx['plugin_name'] = (meta or {}).get('name_cn') or pkey
    if page == 'plugin_info':
        pkey = request.args.get('plugin') or ''
        ctx['plugin_key'] = pkey
        try:
            import utils.plugin_toggle as _pt2
            _metas = dict(_pt2.get_available_plugins(pd))
        except Exception:
            _metas = {}
        ctx['plugin_info'] = _plugin_info_data(pd, pkey, _metas.get(pkey) or {}) if pkey else None
    if page == 'portal':
        ctx['portal_accounts'] = _portal_accounts()
    if page == 'settings':
        st = instance_settings(b)
        ctx['master_qq'] = st['master']
        ctx['admins'] = st['admins']
        ctx['settings_meta'] = st
        ctx['ui_card_ctx'] = _ui_card_page_ctx(b)
        ctx['debug_groups'], ctx['debug_users'] = _debug_targets(b)
        ctx['portal_accounts'] = _portal_accounts()   # 设置 → 账号：账号管理列表
        ctx['panel_security'] = _panel_security_ctx()  # 面板安全：本地免密/登录日志/访问日志/设备
    return ctx


@app.route('/api/bot/<num>/store')
@login_required
def api_store(num):
    """消息库/发送审计（只读 JSON，面板「消息库」页与排错用）。"""
    if num not in BOTS:
        return jsonify({'error': '无效编号'}), 404
    return jsonify(_store_overview(BOTS[num]))


@app.route('/api/bot/<n>/channel-mode', methods=['GET', 'POST'])
@login_required
def channel_mode(n):
    """每群独立的通道管控：GROUP_CHANNEL_MODE = {群号: auto|official_only|napcat_only|dual}。"""
    if n not in BOTS:
        return jsonify({'error': '无效编号'}), 404
    b = BOTS[n]
    cfg_path = os.path.join(b['dir'], 'config.json')
    if request.method == 'GET':
        try:
            modes = (read_json(cfg_path) or {}).get('GROUP_CHANNEL_MODE') or {}
            return jsonify({'ok': True, 'data': modes})
        except Exception as e:
            return jsonify({'ok': False, 'error': f'{type(e).__name__}: {e}'})
    data = request.get_json() or {}
    gid = str(data.get('group_id') or '').strip()
    mode = str(data.get('mode') or 'auto').strip().lower()
    if not gid:
        return jsonify({'ok': False, 'error': '缺少 group_id'})
    if mode not in ('auto', 'official_only', 'napcat_only', 'dual'):
        return jsonify({'ok': False, 'error': 'mode 只能是 auto/official_only/napcat_only/dual'})
    try:
        cfg = read_json(cfg_path) or {}
        modes = dict(cfg.get('GROUP_CHANNEL_MODE') or {})
        if mode == 'auto':
            modes.pop(gid, None)
        else:
            modes[gid] = mode
        cfg['GROUP_CHANNEL_MODE'] = modes
        tmp = cfg_path + '.tmp'
        with open(tmp, 'w', encoding='utf-8') as f:
            json.dump(cfg, f, ensure_ascii=False, indent=2)
        os.replace(tmp, cfg_path)
        try:
            os.chmod(cfg_path, 0o600)
        except Exception:
            pass
        return jsonify({'ok': True, 'mode': mode})
    except Exception as e:
        return jsonify({'ok': False, 'error': f'{type(e).__name__}: {e}'})


@app.route('/api/bot/<n>/store/messages')
@login_required
def store_messages(n):
    """消息库：按时间倒序游标分页（面板「加载更多」用）。"""
    if n not in BOTS: return jsonify({'error': '无效编号'}), 404
    try:
        limit = min(max(int(request.args.get('limit', 50)), 1), 200)
    except (TypeError, ValueError):
        limit = 50
    try:
        before = int(request.args.get('before') or 0)
    except (TypeError, ValueError):
        before = 0
    try:
        from core.store import read_messages
        data = read_messages(_store_db_path(BOTS[n]), before=before, limit=limit,
                             sid=(request.args.get('sid') or '').strip(),
                             kind=(request.args.get('kind') or '').strip(),
                             q=(request.args.get('q') or '').strip())
        return jsonify({'ok': True, 'data': data})
    except Exception as e:
        return jsonify({'ok': False, 'error': f'{type(e).__name__}: {e}'})


@app.route('/api/bot/<n>/store/sends')
@login_required
def store_sends(n):
    """消息库：投递记录分页（可按状态筛）。"""
    if n not in BOTS: return jsonify({'error': '无效编号'}), 404
    try:
        limit = min(max(int(request.args.get('limit', 50)), 1), 200)
    except (TypeError, ValueError):
        limit = 50
    try:
        before = int(request.args.get('before') or 0)
    except (TypeError, ValueError):
        before = 0
    try:
        from core.store import read_sends
        data = read_sends(_store_db_path(BOTS[n]), before=before, limit=limit,
                          status=(request.args.get('status') or '').strip())
        return jsonify({'ok': True, 'data': data})
    except Exception as e:
        return jsonify({'ok': False, 'error': f'{type(e).__name__}: {e}'})


@app.route('/api/bot/<num>/ui/page/<page>')
@login_required
def ui_page(num, page):
    """页面内容片段。

    框架（web/panel/index.html）是静态文件、浏览器直接缓存，首屏快；
    页面内容统一由后端生成（web/ui_pages.py），前端只挂载 + 事件委托。
    """
    if _is_new_bot(num):
        if page == 'portal':
            return jsonify({'ok': True, 'data': _ui.render_page(
                'portal', {'portal_accounts': _portal_accounts(), 'bot_num': num})})
        if page == 'settings':
            # 0 账号也能进设置 → 账号里添加（其余设置块用空 ctx）
            vctx = {'bot_num': num, 'portal_accounts': _portal_accounts(),
                    'master_qq': [], 'admins': [], 'settings_meta': {'mode': 'napcat'},
                    'official': False}
            return jsonify({'ok': True, 'data': _ui.render_page('settings', vctx)})
        return jsonify({'ok': False, 'error': '还没有账号：先到「设置 → 账号」添加账号'}), 404
    if num not in BOTS: return jsonify({'ok': False, 'error': '无效编号'}), 404
    if page not in _ui.PAGES:
        return jsonify({'ok': False, 'error': f'未知页面: {page}'}), 404
    return jsonify({'ok': True, 'data': _ui.render_page(page, _page_ctx(BOTS[num], num, page))})


@app.route('/api/bot/<num>/ui-cards/preview/<purpose>/<name>.png')
@login_required
def ui_cards_preview(num, purpose, name):
    """模板预览（用该模板的 sample_data 渲染）；设置页「渲染」tab 的 <img> 用。"""
    if num not in BOTS:
        return ('', 404)
    try:
        from utils import ui_card as _uc
        t = _uc.get_template(purpose, name)
        if t is None:
            return ('', 404)
        png = _uc.render(purpose, t.sample_data, template=name)
        return Response(png, mimetype='image/png')
    except Exception as e:
        return (f"[ui_card] 预览失败: {type(e).__name__}: {e}", 500,
                {'Content-Type': 'text/plain; charset=utf-8'})


@app.route('/api/bot/<num>/ui-cards/template', methods=['POST'])
@login_required
def ui_cards_set_template(num):
    """设置页「渲染」tab：选某个 purpose 的模板 → 写实例 config 的 UI_CARD_TEMPLATES。"""
    if num not in BOTS:
        return jsonify({'ok': False, 'error': '无效编号'}), 404
    data = request.get_json(silent=True) or {}
    purpose = str(data.get('purpose') or '').strip()
    name = str(data.get('template') or '').strip()
    try:
        from utils import ui_card as _uc
        if purpose not in _uc.list_purposes():
            return jsonify({'ok': False, 'error': f'未知 purpose: {purpose}'}), 400
        if name and _uc.get_template(purpose, name) is None:
            return jsonify({'ok': False, 'error': f'未知模板: {name}'}), 400
    except Exception as e:
        return jsonify({'ok': False, 'error': f'{type(e).__name__}: {e}'}), 500
    b = BOTS[num]
    cfg_path = os.path.join(b['dir'], 'config.json')
    cfg = read_json(cfg_path) or {}
    if not cfg:
        return jsonify({'ok': False, 'error': '实例缺少 config.json'}), 400
    mapping = cfg.get('UI_CARD_TEMPLATES')
    if not isinstance(mapping, dict):
        mapping = {}
    if name:
        mapping[purpose] = name
    else:
        mapping.pop(purpose, None)
    cfg['UI_CARD_TEMPLATES'] = mapping
    try:
        write_json(cfg_path, cfg)
    except Exception as e:
        return jsonify({'ok': False, 'error': f'写入失败：{type(e).__name__}: {e}'}), 500
    return jsonify({'ok': True, 'msg': f'模板已切换：{purpose} → {name or "默认"}'})


@app.route('/api/bot/<num>/ui/status')
@login_required
def ui_status(num):
    """轮询用的状态片段（Bot / NapCat 状态区）：标记只在后端维护一份，前端不拼 HTML"""
    if _is_new_bot(num):
        return jsonify({'ok': True, 'data': {'html': {}, 'text': {}}})
    if num not in BOTS: return jsonify({'ok': False, 'error': '无效编号'}), 404
    b = BOTS[num]
    info = _bot_info(b)
    nc = _napcat_online(b)
    nc['webui'] = _napcat_webui(b)
    return jsonify({'ok': True, 'data': {
        # 状态区一律用"元素 id → 内容"的通用形状：两端页面骨架相同，外壳一套代码就能套用
        'html': {
            'botStatusArea': _ui.bot_status_html(info),
            'napcatStatusArea': _ui.napcat_status_html(nc, info),
            'napcatActionArea': _ui.napcat_restart_btn(nc) + _ui.napcat_webui_btn(nc),
            'dashNapcatAction': _ui.napcat_restart_btn(nc, True) + _ui.napcat_webui_btn(nc, True),
        },
        'text': {
            'dashBotVal': '运行中' if info['running'] else '已停止',
            'dashBotDesc': f"{info.get('name') or ''} · PID {info.get('pid') or '-'}",
            'dashNapcatVal': _ui.napcat_text(nc),
            'dashNapcatDesc': _ui.napcat_desc(nc, info.get('qq')),
        },
        'napcat_online': nc.get('online'),
    }})


_MISSING = object()


def _path_get(d, path, default=None):
    cur = d
    for part in str(path or "").split("."):
        if not isinstance(cur, dict) or part not in cur:
            return default
        cur = cur[part]
    return cur


def _path_set(d, path, value):
    parts = [p for p in str(path or "").split(".") if p]
    if not parts:
        return
    cur = d
    for part in parts[:-1]:
        nxt = cur.get(part)
        if not isinstance(nxt, dict):
            nxt = {}
            cur[part] = nxt
        cur = nxt
    cur[parts[-1]] = value


def _path_delete(d, path):
    parts = [p for p in str(path or "").split(".") if p]
    if not parts:
        return
    cur = d
    for part in parts[:-1]:
        cur = cur.get(part) if isinstance(cur, dict) else None
        if not isinstance(cur, dict):
            return
    if isinstance(cur, dict):
        cur.pop(parts[-1], None)


def _restore_readonly(merged, original, fields):
    """把声明为 `readonly` 的字段按磁盘原值写回（2026-12-04，审查 S2-10）。

    JSON 原文页签走的是 `_legacy_merge`：它按提交内容整份合并，`config_schema` 里
    `if field.get("readonly"): continue` 那行被整段跳过 —— "只读"只剩表单上的摆设。
    这里按字段的 `path` 把磁盘值还原；磁盘上本来没有的就删掉，不让它凭空出现。
    """
    for f in fields or []:
        if not f.get("readonly"):
            continue
        path = f.get("path") or f.get("name")
        if not path:
            continue
        old = _path_get(original, path, _MISSING)
        if old is _MISSING:
            _path_delete(merged, path)
        else:
            _path_set(merged, path, old)


@app.route('/api/bot/<num>/config', methods=['POST'])
@login_required
def save_config(num):
    if num not in BOTS: return jsonify({'error': '无效编号'}), 404
    data = request.get_json() or {}
    plugin = data.get('plugin')
    cfg = data.get('cfg', {})
    raw = bool(data.get('raw'))          # JSON 原文页签：原样写入，不做类型校验


    b = BOTS[num]
    dd = os.path.join(b['dir'], 'data')
    pd = _plugins_dir(b)

    import utils.plugin_toggle as _pt
    meta = _pt.get_plugin_meta(plugin, pd)
    if not meta:
        return jsonify({'error': f'未知插件: {plugin}'}), 400

    cf = meta.get('config_file')
    if not cf:
        return jsonify({'ok': True, 'msg': '该插件无需配置'})

    config_path = os.path.join(dd, cf)
    original = read_json(config_path)
    merged = dict(original or {})

    payload = _plugin_cfg_payload(b, meta, plugin)
    is_master = _is_master_session()
    if payload['declared'] and not raw:
        # 插件**自己声明**了配置项 → 按声明做类型转换与校验（path 决定写回哪一段）
        fields = {f['name']: f for f in payload['fields']}
        if not is_master:
            # 非主人看到/提交的是掩码或空：还原成磁盘原值，避免"只改别的字段"把密钥清空
            _fill_submitted_secrets(cfg, original or {}, payload['fields'])
        ok, merged, errs = _cs.validate_and_merge(fields, merged, cfg, strict=True)
        if not ok:
            # 精确到字段的错误：前端能标红到控件，且**一字节都不落盘**
            return jsonify({'ok': False, 'error': '配置校验未通过', 'field_errors': errs}), 400
    else:
        # 未声明（或 JSON 原文页签）：沿用历史语义原样合并
        merged = _legacy_merge(merged, cfg)
        if raw and payload['declared']:
            _restore_readonly(merged, original, payload['fields'])
    if not is_master:
        # 兜底（JSON 原文页签 / 未声明插件的嵌套密钥）：掩码或空 → 磁盘原值
        _restore_config_secrets(merged, original or {}, payload['fields'])

    merged = _normalize_model_rows(merged)   # 模型库：补主键/协议、显示名去重
    write_json(config_path, merged)
    # 通知 bot 立即重载配置（web 端与插件实际配置保持同步，无需重启/轮询）
    _notify_bot_reload(str(b['qq']))
    return jsonify({'ok': True, 'validated': bool(payload['declared']) and not raw,
                    'msg': '配置已保存并生效'})


def _url_is_safe_outbound(url: str):
    """SSRF 防护：只允许 http(s) 且域名解析出的**所有** IP 都是公网地址。

    返回 (ok, 原因)。面板对 `/model-test` 这类"替用户请求任意 URL"的接口必须先过这里，
    否则它就是一个带鉴权的内网读原语。
    """
    from utils import safe_http as _safe
    return _safe.validate_url(url)


@app.route('/api/bot/<num>/model-test', methods=['POST'])
@login_required
def model_test(num):
    """测试一条模型记录是否可用（面板「模型管理」行尾的「测试」按钮）。

    直接把表单里**当前这一行**的值发过去测，所以不用先保存；
    请求是 OpenAI 兼容的最小调用（一句「你好」，最多 8 token）。
    """
    if num not in BOTS: return jsonify({'error': '无效编号'}), 404
    d = request.get_json(silent=True) or {}
    name = str(d.get('name') or '').strip()
    model = str(d.get('model') or '').strip()
    url = str(d.get('url') or '').strip()
    key = str(d.get('key') or '').strip()
    # 选了「运营商预设」而没填地址/密钥：从配置里的 providers 继承（与插件同一优先级）
    pid = str(d.get('preset') or '').strip()
    if pid and not (url and key):
        try:
            _pcfg = read_json(os.path.join(BOTS[num]['dir'], 'data', 'persona_config.json')) or {}
            for _p in (_pcfg.get('providers') or []):
                if isinstance(_p, dict) and str(_p.get('id') or '') == pid:
                    url = url or str(_p.get('url') or '').strip()
                    key = key or str(_p.get('key') or '').strip()
                    break
        except Exception:
            pass
    if not key or not url:
        # 非主人会话里表单回显的是掩码/空（管理员看不到密钥）：按 id/显示名从磁盘找原值，
        # 这样「测试」按钮仍能测已保存的模型（密钥只在服务端使用，不回显）
        try:
            _pcfg = read_json(os.path.join(BOTS[num]['dir'], 'data', 'persona_config.json')) or {}
            _want = str(d.get('id') or '').strip()
            for _m in (_pcfg.get('models') or []):
                if not isinstance(_m, dict):
                    continue
                if ((_want and str(_m.get('id') or '') == _want)
                        or (name and str(_m.get('name') or '') == name)):
                    url = url or str(_m.get('url') or '').strip()
                    key = key or str(_m.get('key') or '').strip()
                    break
        except Exception:
            pass
    if not model:
        return jsonify({'ok': False, 'data': {'error': '没填「调用名称」'}})
    if not url:
        return jsonify({'ok': False, 'data': {'error': '没填「调用地址」'}})
    if not key:
        return jsonify({'ok': False, 'data': {'error': '没填「API 密钥」'}})
    # 地址补全规则与插件一致：完整端点原样用，只给 /v1 或域名则补 /chat/completions
    endpoint = url if re.search(r'/chat/completions/?$', url) else url.rstrip('/')
    if not re.search(r'/chat/completions/?$', endpoint):
        endpoint += '/chat/completions' if re.search(r'/v\d+$', endpoint) else '/v1/chat/completions'
    # SSRF 防护（2026-12-04）：这行按钮会让面板进程带着用户填的 API Key 去请求任意 URL，
    # 并且把响应前 200 字回显 —— 等于一个"读内网"的原语（127.0.0.1:8080 面板自身、
    # :3000 NapCat、docker 网段、云元数据）。只放行解析到公网地址的 http(s)。
    safe, why = _url_is_safe_outbound(endpoint)
    if not safe:
        return jsonify({'ok': False, 'data': {'error': f'地址不安全：{why}'}})
    import time as _t
    from utils import safe_http as _safe
    t0 = _t.time()
    try:
        # 只解析一次 → 固定该公网 IP 建连（保留 TLS 证书/SNI 校验）→ 不跟随重定向
        r = _safe.post_json(
            endpoint,
            {'model': model,
             'messages': [{'role': 'user', 'content': '你好'}],
             'max_tokens': 8},
            headers={'Authorization': f'Bearer {key}'},
            timeout=(10, 40), max_bytes=1_000_000)
        latency = int((_t.time() - t0) * 1000)
        body = {}
        try:
            body = r.json()
        except Exception:
            body = {}
        if r.status_code != 200:
            err = (body.get('error') or {})
            msg = err.get('message') if isinstance(err, dict) else str(err or '')
            return jsonify({'ok': False, 'data': {
                'error': f'HTTP {r.status_code}',
                'status': r.status_code, 'latency_ms': latency,
                'detail': (msg or (r.text or ''))[:200]}})
        text = ''
        try:
            text = (body['choices'][0]['message']['content'] or '').strip()
        except Exception:
            pass
        return jsonify({'ok': True, 'data': {'status': 200, 'latency_ms': latency,
                                             'model': model, 'name': name,
                                             'preview': text[:40]}})
    except Exception as e:
        return jsonify({'ok': False, 'data': {'error': str(e)[:200]}})


@app.route('/api/bot/<num>/group-toggles', methods=['POST'])
@login_required
def save_group_toggles(num):
    """批量保存群组开关"""
    if num not in BOTS: return jsonify({'error': '无效编号'}), 404
    data = request.get_json() or {}
    toggles = data.get('toggles', {})
    modes = data.get('modes') or {}
    if not toggles and not modes:
        return jsonify({'error': '参数无效'}), 400
    b = BOTS[num]
    import utils.plugin_toggle as _pt
    if toggles:
        _pt.set_batch_toggles(toggles, os.path.join(b['dir'], 'data'))
    # 「AI 对话模式」按群保存：写到 persona_config.json 的 group_chat_modes，
    # 然后 SIGUSR1 让伪人插件 reload_config()，不用重启（面板保存配置同一条通道）
    if modes:
        # 只接受「该群 AI 对话已开启」的模式写入：前端虽然已经灰锁，后端再兜一层，
        # 免得插件关着也被改成伪人（用户 2026-11-02 报的问题）
        import utils.plugin_toggle as _ptx
        matrix = _ptx.get_toggles_matrix(os.path.join(b['dir'], 'data'), ['pseudo'])
        pseudo_state = dict((matrix.get('toggles') or {}))
        for gid, on in (toggles or {}).items():
            if isinstance(on, dict) and 'pseudo' in on:
                pseudo_state[str(gid)] = dict(pseudo_state.get(str(gid)) or {}, pseudo=on['pseudo'])
        pc_path = os.path.join(b['dir'], 'data', 'persona_config.json')
        pc = read_json(pc_path) or {}
        gm = dict(pc.get('group_chat_modes') or {})
        applied = 0
        for gid, mode in modes.items():
            m = str(mode or '').strip().lower()
            if m not in ('normal', 'pseudo'):
                continue
            if not (pseudo_state.get(str(gid)) or {}).get('pseudo'):
                print(f'[API] 忽略模式写入：群 {gid} 的「AI 对话」未开启')
                continue
            gm[str(gid)] = m
            applied += 1
        pc['group_chat_modes'] = gm
        tmp = pc_path + '.tmp'
        with open(tmp, 'w', encoding='utf-8') as f:
            json.dump(pc, f, ensure_ascii=False, indent=2)
        os.replace(tmp, pc_path)
        _notify_bot_reload(str(b['qq']))
    msg = '群组开关已保存' if toggles else 'AI 对话模式已保存'
    if toggles and modes:
        msg = '群组开关与 AI 对话模式已保存'
    if modes and not applied:
        msg = '未保存模式：该群的「AI 对话」未开启，请先开启插件再切模式'
    return jsonify({'ok': True, 'msg': msg})

@app.route('/api/bot/<num>/restart', methods=['POST'])
@login_required
def restart_bot(num):
    """重启 Bot（复用 bot_action 的 screen 逻辑，支持动态实例编号）"""
    return bot_action(num, 'restart')

@app.route('/api/bot/<num>/status')
@login_required
def get_status(num):
    if _is_new_bot(num):
        return jsonify({'running': False, 'status': 'stopped', 'pid': None, 'uptime': 0})
    if num not in BOTS: return jsonify({'error': '无效编号'}), 404
    b = BOTS[num]
    running, pid, uptime = _bot_proc(b)
    return jsonify({'running': running, 'status': 'running' if running else 'stopped',
                    'pid': pid, 'uptime': uptime,
                    'retired': _is_retired(b), 'disabled': bool(b.get('disabled'))})

@app.route('/api/bot/<num>/screen-log')
@login_required
def bot_screen_log(num):
    # 2026-12-04：路由参数是 <num>、函数参数原来写成 n，Flask 调用必 TypeError（恒 500，无调用方）。
    if num not in BOTS: return jsonify({'error': '无效编号'}), 404
    b = BOTS[num]
    log_file = os.path.join(b['dir'], 'runtime.log')
    if os.path.exists(log_file):
        try:
            with open(log_file, 'r', encoding='utf-8', errors='replace') as f:
                lines = f.readlines()
            return jsonify({'log': ''.join(lines[-200:])})
        except Exception as e:
            return jsonify({'log': f'读取日志失败: {e}'})
    # fallback: try screen hardcopy
    try:
        tmpfile = f'/tmp/bot_{num}_screen_log.txt'
        subprocess.run(['screen', '-S', b['screen'], '-X', 'hardcopy', tmpfile], timeout=5, capture_output=True)
        if os.path.exists(tmpfile):
            with open(tmpfile, 'r', encoding='utf-8', errors='replace') as f:
                log_content = f.read()
            return jsonify({'log': log_content})
    except:
        pass
    return jsonify({'log': '暂无日志，请先启动机器人'})

# ====== 静态页面路由 ======
@app.route('/')
def login():
    return send_from_directory(STATIC_DIR, 'index.html')

@app.route('/panel/')
def serve_panel():
    return send_from_directory(os.path.join(STATIC_DIR, 'panel'), 'index.html')

@app.route('/panel/config/')
def serve_panel_config():
    """旧版独立配置页（web/panel/config/index.html，988 行旧 UI）已废弃（2026-12-25 审计 B3）。

    现行配置页 = /panel/?page=config；老书签用 302 带过去，避免 404。
    """
    return redirect('/panel/?page=config', code=302)

# 面板静态资源只放行这些；源码/配置类后缀一律 404
_STATIC_DENY_SUFFIX = ('.py', '.pyc', '.pyo', '.json', '.md', '.sh', '.sql',
                       '.db', '.log', '.ini', '.cfg', '.toml')


def _static_allowed(path: str) -> bool:
    low = str(path or '').lower()
    if '__pycache__' in low or low.endswith(_STATIC_DENY_SUFFIX):
        return False
    return True


@app.route('/panel/<path:p>')
def serve_panel_static(p):
    if not _static_allowed(p):
        return jsonify({'error': 'not found'}), 404
    return send_from_directory(os.path.join(STATIC_DIR, 'panel'), p)

@app.route('/<path:p>')
def stat(p):
    """根目录静态资源（登录页的 html/css/js/图标）。

    2026-12-04：原来把整个 `web/` 当静态根，`GET /api.py` 能直接下载面板后端源码
    （含鉴权逻辑与全部接口）。现在按后缀黑名单拦截源码/配置类文件。
    """
    if not _static_allowed(p):
        return jsonify({'error': 'not found'}), 404
    return send_from_directory(STATIC_DIR, p)

if __name__ == '__main__':
    import argparse
    _parser = argparse.ArgumentParser(description='MyBot Web Panel')
    _parser.add_argument('--host', default='127.0.0.1', help='监听地址（0.0.0.0 开放公网）')
    _parser.add_argument('--port', type=int, default=8080, help='监听端口')
    _parser.add_argument('--bot-dir', default=None, help='单实例模式：指定当前实例项目目录')
    _parser.add_argument('--bot-name', default=None, help='单实例模式：机器人名称')
    _parser.add_argument('--bot-qq', default=None, help='单实例模式：机器人QQ号')
    _parser.add_argument('--bot-screen', default='bot', help='单实例模式：screen会话名')
    _args = _parser.parse_args()

    # 安全基线：没有固定 secret_key 就不许起（否则所有会话重启即失效，且 Cookie 可伪造）
    if not _require_secret_key():
        raise SystemExit(1)

    # 动态发现所有已部署实例（install.sh 注册表 + 项目目录 + 硬编码）
    refresh_bots()

    # 单实例模式：仅保留指定实例并设为当前，但面板仍可通过 /api/bots 看到全部
    if _args.bot_dir:
        only = {
            'name': _args.bot_name or 'Bot',
            'screen': _args.bot_screen,
            'dir': _args.bot_dir,
            'qq': _args.bot_qq or '',
            'master': _read_master_qq(_args.bot_dir),
            'napcat_port': 6099,
        }
        matched = [n for n, b in BOTS.items() if b.get('dir') == _args.bot_dir]
        if matched:
            CURRENT_BOT = matched[0]
            BOTS = {CURRENT_BOT: dict(BOTS[CURRENT_BOT])}
        else:
            _nums = [int(k) for k in BOTS if str(k).isdigit()]
            CURRENT_BOT = str(max(_nums) + 1) if _nums else '1'
            BOTS = {CURRENT_BOT: only}
    else:
        # 默认模式：选中第一个在线实例（或第一个实例）
        # 2026-12-27：accounts 布局没有 main.py → 旧判断咬不中；改成看是否在跑（_bot_proc）。
        CURRENT_BOT = next((n for n, b in BOTS.items()
                            if not b.get('disabled') and _bot_proc(b)[0]), None)             or next(iter(BOTS), None)

    app.run(host=_args.host, port=_args.port, debug=False)
