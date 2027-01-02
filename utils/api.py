# utils/api.py
import json
import re
import time
import threading
import requests
import utils.ws
from utils.config import get_napcat_http, get_access_token


# ====== 每账号状态（单进程多账号；旧单实例模式走 "__default__"）======
class _ApiState:
    __slots__ = ("http_backend", "echo_callbacks", "echo_ts", "echo_lock", "send_router",
                 "sent_routes", "delete_handler", "prefer_handler", "bound_handler",
                 "image_uploader", "interaction_handlers", "capability_provider")

    def __init__(self):
        self.http_backend = None
        self.echo_callbacks = {}
        self.echo_ts = {}          # echo → 登记时间（断线/无回执时用于过期清理，防泄漏）
        self.echo_lock = threading.Lock()
        self.send_router = None
        self.sent_routes = {}
        self.delete_handler = None
        self.prefer_handler = None
        self.bound_handler = None
        self.image_uploader = None
        self.interaction_handlers = []
        self.capability_provider = None


_API_STATES = {}
_API_STATES_LOCK = threading.Lock()


def _st():
    """当前账号的 ApiState（没有账号上下文时是 __default__，兼容旧单实例/测试）。"""
    from utils.account import current_account_optional
    acct = current_account_optional()
    key = acct.qq if acct is not None else "__default__"
    with _API_STATES_LOCK:
        st = _API_STATES.get(key)
        if st is None:
            st = _ApiState()
            _API_STATES[key] = st
        return st


def reset_api_states():
    """测试用：清掉所有账号的 api 状态（等价以前直接清 _st().sent_routes 等）。"""
    with _API_STATES_LOCK:
        _API_STATES.clear()


def reset_account_state():
    """账号 stop 时用：把「当前账号」的 api 状态整个换成新的。

    清掉 send_router / delete_handler / prefer_handler / bound_handler /
    image_uploader / http_backend / echo_callbacks / sent_routes —— 否则停掉后
    还残留旧 transport 的引用（换登录模式后还会用旧路由）。
    """
    from utils.account import current_account_optional
    acct = current_account_optional()
    key = acct.qq if acct is not None else "__default__"
    with _API_STATES_LOCK:
        _API_STATES[key] = _ApiState()

_B64_RE = re.compile(r"base64://[A-Za-z0-9+/=]{40,}")


def _shorten_base64(s: str) -> str:
    """发送详情日志里不打印整段 base64（语音/图片），只留长度。"""
    return _B64_RE.sub(lambda m: f"base64://<{len(m.group(0)) - 9} chars>", s)


# NapCat HTTP 地址与 token（2026-12-04：改成每次现读）。
# 原来是 import 期的快照，面板改了 NAPCAT_HTTP / ACCESS_TOKEN 并 SIGUSR1 之后，
# `http_get` 仍然用旧值 —— 表现为"面板显示改了，查询还是打到老地址/老 token"。
# 现在每次调用现读（utils.config 自己带 mtime 缓存，没有额外 IO 成本）。
def _napcat_base() -> str:
    try:
        return str(get_napcat_http() or "http://127.0.0.1:3000").rstrip("/")
    except Exception:
        return "http://127.0.0.1:3000"


def _napcat_token() -> str:
    try:
        return str(get_access_token() or "")
    except Exception:
        return ""

# ====== 平台后端（可选）======
# 默认 None → 走 NapCat HTTP。QQ 官方机器人实例在启动时安装自己的实现
# （见 platforms/qq_official.py），把 get_group_info / send_like 之类的
# NapCat API 翻译成官方平台能做的操作或明确的失败。


def set_http_backend(fn):
    """安装 http_get 后端：fn(action, params) -> dict | None。

    装上之后**不再回退**到 NapCat 地址（那个地址在官方机器人实例里没有意义）。
    """
    _st().http_backend = fn

# ====== WS 发送回调（echo → message_id）======
# 插件通过 ws_send 发送带 echo 的请求，NapCat 返回响应时由主程序
# handle_ws_echo 分发到回调（如拿 message_id 调度撤回）

# ====== 出站投递器（P3，可选）======
# None → 维持原来的"直接写 utils.ws.get_ws()"；装上之后 send_message / ws_send /
# send_forward_msg 交给 delivery.router 按 transport 能力分段发送。

# ====== 出站消息 → transport 映射（撤回用）======
# 双接入时同一条消息可能由官方或 NapCat 发出；ws_delete_msg 只有 message_id，
# 靠发送回执把它记下来，撤回时才知道该找哪条通道。
_ROUTE_MAX = 2000


def set_image_uploader(fn):
    """安装「上传 Markdown 图片素材」回调（双接入用官方素材接口）。"""
    _st().image_uploader = fn


def upload_markdown_image(data: bytes) -> str:
    """上传图片到官方素材库，返回 qqbot-media://image/v1/<token>；未安装返回空。"""
    if _st().image_uploader is None:
        return ""
    try:
        return str(_st().image_uploader(bytes(data)) or "")
    except Exception as e:
        print(f"[官方素材] 上传失败（调用方将降级）: {type(e).__name__}: {e}")
        return ""


def set_bound_handler(fn):
    """安装「官方是否在这个会话可用（有群绑定）」回调（双接入用）。"""
    _st().bound_handler = fn


def official_bound(event):
    """官方在这个群是否真的可用（有绑定）；没有就别用官方同款卡片。"""
    if _st().bound_handler is None:
        return False
    try:
        return bool(_st().bound_handler(event))
    except Exception:
        return False


def set_prefer_handler(fn):
    """安装「这个会话优先用哪条通道发」的回调（双接入用）。"""
    _st().prefer_handler = fn


def prefer_transport(event):
    """返回本会话优先发送的 transport（官方在群且在线 → official）。"""
    if _st().prefer_handler is not None:
        try:
            return str(_st().prefer_handler(event) or "")
        except Exception:
            return ""
    try:
        return str((event.get("_canonical") or {}).get("transport") or "")
    except Exception:
        return ""


def set_delete_handler(fn):
    """安装按 transport 撤回的处理函数：fn(message_id, transport) -> bool。"""
    _st().delete_handler = fn


def has_send_router():
    """是否装了双接入投递器。

    只表示「双接入投递器在不在」，**不能**拿来判断能不能发 markdown 卡片
    （纯官方版没有投递器但官方 markdown 可用）。请改用 ``capabilities(event)``。
    """
    return _st().send_router is not None


_CAPABILITY_KEYS = ("text", "image", "sticker", "voice", "video", "file",
                    "forward", "card_tuwen", "markdown", "keyboard",
                    "ark_send", "at_all", "quote", "recall_other",
                    "member_list", "like")


def set_capability_provider(fn):
    """transport 层安装「当前会话能发什么」的提供者（P1-7）。"""
    _st().capability_provider = fn


def capabilities(event=None) -> dict:
    """统一能力字典（插件不要再用 has_send_router() 判断 markdown）。

    返回 ``{text,image,...,markdown,keyboard,...}`` 布尔字典；
    没有安装提供者时只保证 text=True，其余 False（保守降级）。
    """
    prov = _st().capability_provider
    if prov is not None:
        try:
            res = prov(event)
        except Exception:
            res = None
        if res is not None:
            if isinstance(res, dict):
                return {k: bool(res.get(k, False)) for k in _CAPABILITY_KEYS}
            try:
                return {k: bool(getattr(res, k, False)) for k in _CAPABILITY_KEYS}
            except Exception:
                pass
    return {k: (k == "text") for k in _CAPABILITY_KEYS}


def upload_media(event, path):
    """把本地图片/文件上传到官方素材库，返回 qqbot-media:// 引用；不可用时返回 ""。"""
    if _st().send_router is None:
        return ""
    try:
        return _st().send_router.upload(event, path) or ""
    except Exception as e:
        print(f"上传素材失败：{type(e).__name__}: {e}")
        return ""


def remember_sent(message_id, transport):
    """把发送回执里的 message_id 记到 transport（DualHost 的 sender 调用）。"""
    if message_id in (None, "") or not transport:
        return
    mid = str(message_id)
    with _st().echo_lock:
        _st().sent_routes[mid] = str(transport)
        if len(_st().sent_routes) > _ROUTE_MAX:
            for k in list(_st().sent_routes)[: len(_st().sent_routes) - _ROUTE_MAX]:
                _st().sent_routes.pop(k, None)


# ---------------------------------------------------------------- 互动回调
# 官方「回调按钮」被点击时，platforms/qq_official.py 先 ack 平台，再把 button_data
# 交给这里注册的处理器（插件在导入时 register_interaction_handler 注册自己的）。
# 处理器返回 True 表示已处理。


def register_interaction_handler(fn):
    """注册按钮回调处理器：fn(payload) -> bool。payload 含 data/group_id/group_openid/user_openid。"""
    if fn not in _st().interaction_handlers:
        _st().interaction_handlers.append(fn)
    return fn


def dispatch_interaction(payload: dict) -> bool:
    for fn in list(_st().interaction_handlers):
        try:
            if fn(payload):
                return True
        except Exception as e:
            print(f"[互动回调] 处理器异常 {getattr(fn, '__name__', fn)}: {type(e).__name__}: {e}")
    return False


def set_send_router(router):
    """安装投递器（传 None 卸载）。组装器启用双接入时才装。"""
    _st().send_router = router


def register_echo(echo, cb):
    """给 transport 层用：登记 echo 回调（等价于 ws_send 内部的注册）。"""
    if not echo:
        return
    with _st().echo_lock:
        _prune_echo_locked()
        _st().echo_callbacks[echo] = cb
        _st().echo_ts[echo] = time.time()


_ECHO_TTL = 600.0            # echo 回调最多保留 10 分钟（NapCat 正常毫秒级回执，没回执说明连接断了）
_ECHO_MAX = 500


def _prune_echo_locked(now=None):
    """清掉过期 / 超量的 echo 回调（调用方已持 echo_lock）。

    2027-01-02 审查：原来只靠收到回执时 pop；ws_send 在连接断开/对端不回 echo 时
    回调会永久留在 dict 里（且闭包持有 on_ok 引用），长跑必泄漏。
    """
    st = _st()
    now = time.time() if now is None else now
    ts = st.echo_ts
    for k in [k for k, t in ts.items() if now - float(t) > _ECHO_TTL]:
        ts.pop(k, None)
        st.echo_callbacks.pop(k, None)
    if len(st.echo_callbacks) > _ECHO_MAX:
        keep = {k for k, _ in sorted(ts.items(), key=lambda kv: kv[1])[-int(_ECHO_MAX * 0.8):]}
        for k in list(st.echo_callbacks):
            if k not in keep:
                st.echo_callbacks.pop(k, None)
                ts.pop(k, None)


def ws_send(event, message, on_ok=None, echo=None):
    """通过 WebSocket 发送消息，NapCat 返回响应时调用 on_ok(data)。
    data 含 message_id（真实发送成功的标识）。返回 True 表示已发送。"""
    if _st().send_router is not None:
        return _st().send_router.send(event, message, on_ok=on_ok, echo=echo)
    msg_type = event.get("message_type")
    user_id = event.get("user_id")
    group_id = event.get("group_id") if msg_type == "group" else None

    if msg_type == "private":
        action = "send_private_msg"
        params = {"user_id": user_id}
    elif msg_type == "group":
        action = "send_group_msg"
        params = {"group_id": group_id}
    else:
        return False

    params["message"] = message
    if echo is None:
        echo = f"ws_{time.time()}_{id(message)}"
    request = {"action": action, "params": params, "echo": echo}
    request_str = json.dumps(request, ensure_ascii=False)

    if not utils.ws.get_ws():
        print("WebSocket 未连接，无法发送")
        return False

    if on_ok is not None:
        with _st().echo_lock:
            _prune_echo_locked()
            _st().echo_callbacks[echo] = on_ok
            _st().echo_ts[echo] = time.time()
    utils.ws.get_ws().send(request_str)
    # NapCat 风格发送日志（不打印完整 JSON）
    try:
        from utils.log import log, log_msg_event
        log_msg_event(event, "发送", msg_content=message)
        log('debug', f'发送详情 <- {_shorten_base64(request_str)}')
    except Exception:
        print(f"通过 WebSocket 发送消息: {action}")
    return True


def handle_ws_echo(event):
    """main.py on_message 收到带 echo 的 API 响应时调用，分发到已注册回调"""
    echo = event.get("echo")
    if not echo:
        return
    with _st().echo_lock:
        cb = _st().echo_callbacks.pop(echo, None)
        _st().echo_ts.pop(echo, None)
    if cb:
        try:
            cb(event)
        except Exception as e:
            print(f"[WS回调] 执行异常: {e}")


def ws_delete_msg(message_id):
    """撤回消息：双接入时按发送记录路由到对应 transport；否则走原 WebSocket。"""
    mid = str(message_id)
    with _st().echo_lock:
        transport = _st().sent_routes.get(mid)
    if transport and _st().delete_handler is not None:
        try:
            return bool(_st().delete_handler(mid, transport))
        except Exception as e:
            print(f"撤回失败（{transport}）：{type(e).__name__}: {e}")
            return False
    if not utils.ws.get_ws():
        print("WebSocket 未连接，无法撤回")
        return False
    request = {
        "action": "delete_msg",
        "params": {"message_id": message_id},
        "echo": f"del_{message_id}_{time.time()}",
    }
    utils.ws.get_ws().send(json.dumps(request, ensure_ascii=False))
    return True


def send_forward_msg(event, nodes, news=None):
    """发送合并转发消息（通过 WebSocket）
    nodes: [{"name": "昵称", "uin": "QQ号", "content": [消息段列表]}, ...]
    news: 可选，自定义卡片外显文字列表 [{"text": "..."}, ...]
          （NapCat ForwardMsgBuilder 支持，控制合并转发卡片每行显示）
    """
    if _st().send_router is not None:
        return _st().send_router.forward(event, nodes, news=news)
    msg_type = event.get("message_type")
    user_id = event.get("user_id")
    group_id = event.get("group_id") if msg_type == "group" else None

    if msg_type == "private":
        action = "send_private_forward_msg"
        params = {"user_id": user_id}
    elif msg_type == "group":
        action = "send_group_forward_msg"
        params = {"group_id": group_id}
    else:
        return

    messages = []
    for node in nodes:
        messages.append({
            "type": "node",
            "data": {
                "name": node.get("name", "机器人"),
                "uin": node.get("uin", ""),
                "content": node.get("content", [])
            }
        })

    params["messages"] = messages
    if news:
        params["news"] = news

    request = {
        "action": action,
        "params": params,
        "echo": str(time.time())
    }

    request_str = json.dumps(request, ensure_ascii=False)

    if utils.ws.get_ws():
        utils.ws.get_ws().send(request_str)
        try:
            from utils.log import log
            log('info', f'发送 -> 合并转发 ({len(nodes)} 条)')
            # 完整节点内容归入 debug 级
            log('debug', f'转发详情 <- {request_str}')
        except Exception:
            print(f"通过 WebSocket 发送合并转发: {action}")
    else:
        print("WebSocket 未连接，无法发送")


def send_message(event, message):
    """通过 WebSocket 发送消息，message 可以是字符串或消息段列表。
    含 forward（合并转发）段时自动改用 send_forward_msg（QQ 合并转发需
    send_group_forward_msg 动作，send_group_msg 无法解析 forward 段）"""
    if _st().send_router is not None:
        return _st().send_router.send(event, message)
    msg_type = event.get("message_type")
    user_id = event.get("user_id")
    group_id = event.get("group_id") if msg_type == "group" else None

    # 检测合并转发段：message 是列表且含 type=forward，或本身就是 forward 列表
    if isinstance(message, list) and any(
        isinstance(m, dict) and m.get("type") == "forward" for m in message
    ):
        forward_seg = next(m for m in message if isinstance(m, dict) and m.get("type") == "forward")
        fdata = forward_seg.get("data", {})
        nodes = fdata.get("messages") or []
        news = fdata.get("news")
        # 转为 send_forward_msg 期望的节点格式
        node_list = []
        for n in nodes:
            nd = n.get("data", {})
            node_list.append({
                "name": nd.get("name", "机器人"),
                "uin": nd.get("uin", ""),
                "content": nd.get("content", []),
            })
        send_forward_msg(event, node_list, news=news)
        return

    if msg_type == "private":
        action = "send_private_msg"
        params = {"user_id": user_id}
    elif msg_type == "group":
        action = "send_group_msg"
        params = {"group_id": group_id}
    else:
        return

    params["message"] = message

    request = {
        "action": action,
        "params": params,
        "echo": str(time.time())
    }

    request_str = json.dumps(request, ensure_ascii=False)

    if utils.ws.get_ws():
        utils.ws.get_ws().send(request_str)
        # NapCat 风格发送日志（不打印完整 JSON）
        try:
            from utils.log import log, log_msg_event
            log_msg_event(event, "发送", msg_content=message)
            # 完整请求体归入 debug 级（默认不显示，切「全部/仅调试」可见）
            log('debug', f'发送详情 <- {_shorten_base64(request_str)}')
        except Exception:
            print(f"通过 WebSocket 发送消息: {action}")
    else:
        print("WebSocket 未连接，无法发送")

def http_get_napcat(action, params=None):
    """NapCat HTTP 直连（**不受** `_st().http_backend` 影响）。

    两个用途：
    1. 没装平台后端时的默认查询路径（`http_get` 的最后一步）；
    2. dual 实例的分流后端用它把"数字 ID"类查询交回 NapCat
       （点赞 / 群成员列表 / 群信息），否则会被官方后端全接管，见 DualHost._http_route。
    """
    url = f"{_napcat_base()}/{action}"
    query = dict(params or {})
    token = _napcat_token()
    if token:
        query["access_token"] = token
    try:
        resp = requests.get(url, params=query or None, timeout=5)
        if resp.status_code == 200:
            return resp.json()
        print(f"HTTP请求失败: {resp.status_code}")
        return None
    except Exception as e:
        print(f"HTTP请求异常: {e}")
        return None


def http_post_napcat(action, params=None, timeout=10):
    """NapCat-only 动作（表情回应 / 发 Ark JSON / 发视频等）的统一出口（P1-9）。

    不走平台后端：纯官方版没有 NapCat，调用方应先看 ``capabilities()``
    （如 forward/ark_send）或 ``group_state.napcat_in_group`` 是否可用，
    无能力就明确降级，而不是连接一个不存在的地址。
    """
    url = f"{_napcat_base()}/{action}"
    query = {}
    token = _napcat_token()
    if token:
        query["access_token"] = token
    try:
        resp = requests.post(url, params=query or None, json=dict(params or {}),
                             timeout=float(timeout or 10))
        if resp.status_code == 200:
            return resp.json()
        print(f"HTTP POST 请求失败: {resp.status_code}")
        return None
    except Exception as e:
        print(f"HTTP POST 请求异常: {e}")
        return None


# 如果你还需要通过 HTTP 主动调用 API（如获取群成员列表），可保留以下函数
def http_get(action, params=None):
    """通过 HTTP GET 调用 NapCat API（用于主动查询）

    若实例安装了平台后端（QQ 官方机器人），先问后端；后端返回 None 表示
    "这个平台做不到"，直接返回 None，不再去连不存在的 NapCat。
    """
    if _st().http_backend is not None:
        try:
            return _st().http_backend(action, params or {})
        except Exception as e:
            print(f"平台后端 {action} 异常: {e}")
            return None
    return http_get_napcat(action, params)
