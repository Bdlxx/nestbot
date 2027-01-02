# -*- coding: utf-8 -*-
"""面板登录私聊指令（「面板登录」）——main.py 与 app/event_pipeline.py 共用实现。

2027-01-02 审查：这段代码原来在两处逐字复制（Duplicated Code），改一处容易漏另一处；
收成一个纯函数：调用方只传「配置读取 / 主人判定 / 管理员判定 / 可管理实例 / 发送」几个回调。
"""
from __future__ import annotations


def handle_panel_login(event, cfg_get, is_master, is_admin, allowed_bots, send_message):
    """命中「面板登录」指令就处理并返回 True；否则 False。

    规则与拆分前完全一致：仅私聊发放；主人/管理员可签发一次性令牌（默认 45 秒）；
    没有管理权限的实例不出现在令牌的 allowed 列表里。
    """
    if not isinstance(event, dict) or event.get("post_type") != "message":
        return False
    cmd = str(cfg_get("PANEL_LOGIN_COMMAND", "面板登录") or "面板登录").strip()
    raw = (event.get("raw_message") or "").strip().lstrip("/／")
    if raw != cmd:
        return False
    sender = event.get("user_id")
    is_priv = event.get("message_type") == "private"
    master = bool(is_master(sender))
    admin = (not master) and bool(is_admin(sender))
    if not is_priv:
        if master or admin:
            send_message(event, f"「{cmd}」只在私聊里发：加我好友后私聊发送即可。")
        return True
    if not (master or admin):
        send_message(event, f"「{cmd}」仅主人/管理员可用。")
        return True
    try:
        import utils.panel_token as _pt
        qq = str(cfg_get("BOT_QQ", "") or "")
        ttl = int(cfg_get("PANEL_TOKEN_TTL", 45) or 45)
        role = "master" if master else "admin"
        allowed = allowed_bots(sender)
        if not allowed:
            send_message(event, "你还没有任何实例的管理权限（MASTER_QQ / ADMIN_QQ 都没有你）。")
            return True
        base = _pt.panel_public_url(lambda k, d=None: cfg_get(k, d))
        if not base:
            send_message(event, "面板登录还没配置站点地址：请在实例 config.json 里设置 "
                                "PANEL_PUBLIC_URL（例如 https://面板域名）后重启。")
            return True
        tok, _exp = _pt.issue(qq, role, allowed, ttl)
        link = f"{base}/panel/#t={tok}"
        send_message(event, f"🔗 面板登录（{ttl} 秒内有效，仅一次）：\n{link}\n"
                            f"打开即登录；过期就重新发「{cmd}」。")
        print(f"[面板登录] 已为 {sender}（{'主人' if master else '管理员'}）签发令牌，{ttl}s 有效")
    except Exception as e:
        send_message(event, f"面板登录链接生成失败：{type(e).__name__}")
        print(f"[面板登录] 签发失败: {type(e).__name__} {e}")
    return True
