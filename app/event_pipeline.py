"""单进程多账号的事件主处理链（main.py 的 handle_event 的 per-account 版）。

- 由 AccountManager 给每个账号生成 runtime（plugin_handlers / plugin_meta_by_handler / …）
- 进来时账号上下文已经绑定（use_account），所以 utils.* 全部按当前账号工作
- 内置 NoneBot 暂不支持单进程多账号（_nestbot 恒 None）
"""
import json
import os
import time

from utils.api import send_message
from utils.command_table import build_command_table
from utils.config import get_config as _get_cfg
from utils.plugin_runner import run_plugin

_nestbot = None   # 单进程多账号暂不装内置 NoneBot


def _is_master(user_id):
    ml = _get_cfg("MASTER_QQ", [])
    if not isinstance(ml, list):
        ml = [ml]
    return str(user_id) in [str(m) for m in ml]


def _is_admin(user_id):
    """管理员：实例 config.json 的 ADMIN_QQ（全插件通用）；老实例没配则回退词库 admins"""
    u = str(user_id)
    try:
        al = _get_cfg("ADMIN_QQ", [])
        if not isinstance(al, list):
            al = [al]
        if any(str(x).strip() == u for x in al):
            return True
    except Exception:
        pass
    try:
        from utils.paths import data_dir
        with open(os.path.join(data_dir(), "wordlib_config.json"), encoding="utf-8") as f:
            wl = json.load(f) or {}
        return u in [str(x) for x in (wl.get("admins") or [])]
    except Exception:
        return False


def _panel_allowed_bots(user_id):
    """这个 QQ 在哪些账号里有管理权限（MASTER_QQ / ADMIN_QQ；老实例回退词库 admins）。"""
    u = str(user_id)
    out = []
    try:
        from utils.account import all_accounts
        accts = all_accounts()
    except Exception:
        accts = []
    for a in accts:
        try:
            with open(os.path.join(a.root, "config.json"), encoding="utf-8") as f:
                cfg = json.load(f) or {}
        except Exception:
            continue
        qq = str(cfg.get("BOT_QQ") or a.qq)
        masters = cfg.get("MASTER_QQ") or []
        admins = cfg.get("ADMIN_QQ") or []
        if not isinstance(masters, list):
            masters = [masters]
        if not isinstance(admins, list):
            admins = [admins]
        if u in [str(x) for x in masters] or u in [str(x) for x in admins]:
            out.append(qq)
            continue
        if not admins:
            try:
                with open(os.path.join(a.root, "data", "wordlib_config.json"), encoding="utf-8") as f:
                    wl = json.load(f) or {}
                if u in [str(x) for x in (wl.get("admins") or [])]:
                    out.append(qq)
            except Exception:
                pass
    seen, res = set(), []
    for q in out:
        if q not in seen:
            seen.add(q)
            res.append(q)
    return res


def handle_event(runtime, event):
    """transport 送上来的 OneBot v11 事件：主程序内建功能 → 插件链 → 内置 NoneBot。"""
    if isinstance(event, dict) and not (event.get("_canonical") or {}).get("transport"):
        try:
            from core.canonical import ensure_canonical
            _mode = str(getattr(runtime, "transport_kind", "") or "")
            _tr = "official" if (event.get("_qq_official") or _mode == "official") else "napcat"
            event = ensure_canonical(event, _tr, mode=_mode)
        except Exception:
            pass
    try:
        from utils.log import log, log_msg_event
        plugin_handlers = runtime.plugin_handlers
        plugin_meta_by_handler = runtime.plugin_meta_by_handler

        # 消息事件：NapCat 风格接收日志（不打印完整内容）
        if event.get("post_type") == "message":
            log_msg_event(event, "接收")

        # ===== 面板登录（私聊指令）：主人/管理员 → 一次性免密链接（默认 45 秒、仅私聊发放） =====
        if event.get("post_type") == "message":
            _pl_cmd = str(_get_cfg("PANEL_LOGIN_COMMAND", "面板登录") or "面板登录").strip()
            _pl_raw = (event.get("raw_message") or "").strip().lstrip("/／")
            if _pl_raw == _pl_cmd:
                _pl_sender = event.get("user_id")
                _pl_priv = event.get("message_type") == "private"
                _pl_master = _is_master(_pl_sender)
                _pl_admin = (not _pl_master) and _is_admin(_pl_sender)
                if not _pl_priv:
                    if _pl_master or _pl_admin:
                        send_message(event, f"「{_pl_cmd}」只在私聊里发：加我好友后私聊发送即可。")
                    return
                if not (_pl_master or _pl_admin):
                    send_message(event, f"「{_pl_cmd}」仅主人/管理员可用。")
                    return
                try:
                    import utils.panel_token as _pt
                    _pl_qq = str(_get_cfg("BOT_QQ", "") or "")
                    _ttl = int(_get_cfg("PANEL_TOKEN_TTL", 45) or 45)
                    _role = "master" if _pl_master else "admin"
                    _allowed = _panel_allowed_bots(_pl_sender)
                    if not _allowed:
                        send_message(event, "你还没有任何实例的管理权限（MASTER_QQ / ADMIN_QQ 都没有你）。")
                        return
                    _base = _pt.panel_public_url(lambda k, d=None: _get_cfg(k, d))
                    if not _base:
                        send_message(event, "面板登录还没配置站点地址：请在实例 config.json 里设置 "
                                            "PANEL_PUBLIC_URL（例如 https://面板域名）后重启。")
                        return
                    _tok, _exp = _pt.issue(_pl_qq, _role, _allowed, _ttl)
                    _link = f"{_base}/panel/#t={_tok}"
                    send_message(event, f"🔗 面板登录（{_ttl} 秒内有效，仅一次）：\n{_link}\n"
                                        f"打开即登录；过期就重新发「{_pl_cmd}」。")
                    print(f"[面板登录] 已为 {_pl_sender}（{'主人' if _pl_master else '管理员'}）签发令牌，{_ttl}s 有效")
                except Exception as e:
                    send_message(event, f"面板登录链接生成失败：{type(e).__name__}")
                    print(f"[面板登录] 签发失败: {type(e).__name__} {e}")
                return

        # 主人私聊「命令表」命令
        if (event.get("post_type") == "message"
                and event.get("message_type") == "private"
                and _is_master(event.get("user_id"))):
            raw = event.get("raw_message", "").strip().lstrip("/／")
            if raw == "命令表":
                bot_name = _get_cfg("BOT_NAME", "羽笙")
                table = build_command_table(bot_name=bot_name)
                paragraphs = table.split("\n\n")
                for para in paragraphs:
                    chunk = para.strip()
                    if chunk:
                        send_message(event, chunk)
                        time.sleep(0.5)
                print(f"[命令表] 已发送 {len(paragraphs)} 段给主人")
                return

        # ===== 扫码登录（主人私聊指令「扫码登录 <实例名或QQ>」，2026-12-19）=====
        # 放在插件链之前（同「面板登录」）：只有私聊 + 命令词命中才会接管；
        # 真正的 docker/WebUI 操作在 utils.napcat_login 的后台线程里跑，不阻塞收线程。
        if event.get("post_type") == "message":
            try:
                from utils.napcat_login import handle_command as _try_qr_login
                if _try_qr_login(event):
                    return
            except Exception as _e:
                print(f"[扫码登录] 处理失败: {type(_e).__name__}: {_e}")

        # ===== 群状态指令（#状态）：2026-11-03 从词库插件迁到主程序，渲染成图片 =====
        # 放在插件链之前，所以词库在某个群被关掉也照样能查；也避免被伪人插件当闲聊吃掉
        if event.get("post_type") == "message":
            try:
                from utils.group_status import try_handle as _try_status
                if _try_status(event):
                    return
            except Exception as _e:
                print(f"[状态] 处理失败: {_e}")

        # ===== 实例在线状态指令（#在线状态）：2026-12-24，读 online-watch 的状态文件 =====
        # 同样放在插件链之前（同 #状态）；群/私聊都能发，仅主人/管理员有结果
        if event.get("post_type") == "message":
            try:
                from utils.instance_status import try_handle as _try_inst_status
                if _try_inst_status(event):
                    return
            except Exception as _e:
                print(f"[在线状态] 处理失败: {_e}")

        # ===== 消息处理管线（阶段 1/2）=====
        # WS payload → 协议适配器转 NestEvent → 词库等老插件链 → 内置 NoneBot 注入
        # 老插件先跑（字母序、首个返回 True 独占），未处理时才交给 NoneBot，
        # 现在还没有冲突策略，所以这是最保守的先后关系（阶段 3 再细化）。
        handled = False
        for handler in plugin_handlers:
            pname = plugin_meta_by_handler.get(handler, '')
            from utils.log import set_current_plugin
            set_current_plugin(pname)
            try:
                # 单个插件抛异常只算"没处理"，不能让它吃掉后面所有插件 + 内置 NoneBot
                handled = run_plugin(handler, event, name=pname)
            finally:
                set_current_plugin(None)
            if handled:
                if pname and event.get("post_type") == "message":
                    log('info', f'处理 <- 插件「{pname}」')
                break

        # NoneBot 内置运行时（NESTBOT_ENABLED 打开时才有值）
        if not handled and _nestbot is not None:
            try:
                _nestbot.submit(event)
            except Exception as e:
                print(f"[NoneBot] 事件注入失败: {type(e).__name__}: {e}")
    except Exception as e:
        import traceback
        print(f"处理事件出错: {e}")
        traceback.print_exc()  # 输出完整堆栈
