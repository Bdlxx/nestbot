"""面板页面片段（服务端渲染）

架构（2026-09-27 改版，用户要求）：
  - `web/panel/index.html` 只留**大框架**：布局、导航、样式、通用交互（Toast/弹窗/
    脏值保护/轮询/图标水合）。它是静态文件，浏览器直接缓存，首屏快。
  - **页面内容由后端生成**（本模块），经 `GET /api/bot/<n>/ui/page/<page>` 交给前端挂载。
    前端只负责"插进来 + 事件委托"，不再自己拼业务 HTML。

所以：改页面结构只改这一个 Python 文件；改交互逻辑才动 index.html。
"""

import html as _html
import json
import time

# 两端共用的页面/小件：配置页、日志页、状态标签、空状态（与 Windows 端同一份字节）
import panel_pages as pp
from panel_pages import esc, fmt_uptime, card, empty_state, status_tag

# ---------------------------------------------------------------- 基础工具

def napcat_text(nc):
    if not nc:
        return '检测中'
    if nc.get('online') is True:
        return '在线'
    if nc.get('online') is False:
        return '离线'
    return '未知' if nc.get('error') else '检测中'


def _napcat_tag_class(nc):
    if nc and nc.get('online') is True:
        return 'success'
    if nc and nc.get('online') is False:
        return 'danger'
    return 'warning'


def _napcat_dot_class(nc):
    if nc and nc.get('online') is True:
        return 'green'
    if nc and nc.get('online') is False:
        return 'red'
    return 'yellow'


def napcat_online_tag(nc):
    return (f'<span class="el-tag {_napcat_tag_class(nc)}">'
            f'<span class="status-dot {_napcat_dot_class(nc)}"></span> {napcat_text(nc)}</span>')


def napcat_restart_btn(nc, small=False):
    """账号不在线才给重启按钮（在线时重启=自找麻烦）；官方机器人没有 NapCat，不显示"""
    if nc and nc.get('platform') == 'qq_official':
        return ''
    if nc and nc.get('online') is True:
        return ''
    style = ' style="margin-top:8px;padding:4px 10px;font-size:12px"' if small else ''
    return f'<button class="btn btn-primary"{style} data-act="napcat-restart">🔄 重启 NapCat</button>'


def napcat_webui_btn(nc, small=False):
    """跳转 NapCat 自己的 WebUI（地址来自实例注册文件，未配置则不显示）"""
    if not nc or not nc.get('webui'):
        return ''
    style = ' style="margin-top:8px;padding:4px 10px;font-size:12px"' if small else ''
    return (f'<a class="btn btn-default"{style} href="{esc(nc["webui"])}" target="_blank" '
            f'rel="noopener">🖥 打开 NapCat 面板</a>')


def napcat_desc(nc, fallback_qq=''):
    login = (nc or {}).get('login') or {}
    if (nc or {}).get('platform') == 'qq_official':
        if login.get('nickname'):
            return f'{esc(login["nickname"])} · AppID {esc((nc or {}).get("qq") or fallback_qq or "")}'
        if (nc or {}).get('error'):
            return esc(nc['error'])
        return 'AppID ' + esc((nc or {}).get('qq') or fallback_qq or '')
    if login.get('nickname'):
        return f'{esc(login["nickname"])} ({esc(login.get("user_id") or "")})'
    if (nc or {}).get('error'):
        return esc(nc['error'])
    return 'QQ ' + esc((nc or {}).get('qq') or fallback_qq or '')


# ---------------------------------------------------------------- 各页面

# ---------------------------------------------------------------- 图标

# 插件 → SVG symbol id（sprite 在 panel.js 里，Linux/桌面共用）。
# 风格统一为线性描边（.ico 的 1.75），来源：Lucide(ISC) book-open / message-square-plus /
# file-video / download / heart；B 站品牌图标 Lucide 已移除，借 MingCute(Apache-2.0) bilibili-line。
# 注：Tabler 的 rings 是「吊环」不是婚戒，所以结婚插件用 heart。
PLUGIN_ICONS = {
    'wordlib': 'book-open',
    'pseudo': 'msg-plus',
    'video_parser': 'file-video',
    'marry': 'heart',
    'jm_downloader': 'download',
    'haruka': 'bilibili',
}


def plugin_icon(key):
    """插件 key → symbol id；未知插件回落通用拼图。"""
    return PLUGIN_ICONS.get(str(key or ''), 'plugin')


def icon_svg(symbol_id, size=None):
    """内联一个 sprite 图标（页面片段里用）。"""
    style = f' style="width:{size}px;height:{size}px"' if size else ''
    return (f'<svg class="ico"{style} aria-hidden="true" focusable="false">'
            f'<use href="#i-{esc(symbol_id)}"></use></svg>')


def _ago(ts):
    """时间戳 → "N 秒/分钟/小时前"（仪表盘官方通道心跳用）"""
    try:
        d = max(0, int(time.time() - float(ts)))
    except Exception:
        return '未知'
    if d < 60:
        return f'{d} 秒前'
    if d < 3600:
        return f'{d // 60} 分钟前'
    return f'{d // 3600} 小时前'


def _dashboard(ctx):
    """仪表盘（2026-11-30 重排）：一张卡一个指标，卡内固定三段（标题 / 数值 / 元信息 + 底部动作）。

    - 卡片等高：`.dash-kpi` 是 flex 列，底部动作 `margin-top:auto` 贴底，内容多少都不影响高度；
    - 运行时长从底部表格提到第一张卡（原来要滚到底才看得到）；
    - 系统信息改两列定义列表（表格每行只有一个值，纯浪费横向空间）；
    - 保留轮询契约：`dashBotVal/dashBotDesc/dashNapcatVal/dashNapcatDesc/dashNapcatAction`
      这几个 id 由 `/ui/status` 直接改文本，不能改名。
    """
    info = ctx.get('info') or {}
    nc = ctx.get('napcat') or {}
    official = (nc.get('platform') == 'qq_official') or bool(ctx.get('official'))
    mode = ctx.get('mode') or ('official' if official else 'napcat')
    mode_label = ctx.get('mode_label') or mode
    offst = ctx.get('official_status') or {}
    plugins = ctx.get('plugins') or []
    group_count = ctx.get('group_count', 0)
    running = bool(info.get('running'))
    nc_label = '官方机器人' if official else 'NapCat 账号'
    nc_icon = 'bot' if official else 'paw'
    mode_tag = {'dual': 'success', 'official': 'info'}.get(mode, 'warning')

    if plugins:
        chips = ''.join(
            f'<div class="chip-btn" role="button" tabindex="0" data-open="config" data-key="{esc(p["key"])}">'
            f'<span style="display:flex">{icon_svg(plugin_icon(p["key"]), 16)}</span>'
            f'<span style="font-size:13px;font-weight:500">{esc(p.get("name_cn") or p["key"])}</span>'
            f'<span style="font-size:11px;color:var(--text-secondary)">{esc(p.get("name_en") or "")}</span>'
            + ('' if p.get('declared') else '<span class="el-tag warning" title="该插件未声明配置项，字段按当前值推断">推断</span>')
            + '</div>' for p in plugins)
    else:
        chips = '<div class="empty-state" style="padding:20px">暂无插件</div>'

    # 官方通道那一行元信息：优先错误原因，其次心跳时间
    off_meta = esc(offst.get('name') or '')
    if offst.get('error'):
        off_meta = esc(offst.get('error'))
    elif offst.get('ts'):
        off_meta += (' · ' if off_meta else '') + '心跳 ' + _ago(offst.get('ts'))

    official_card = f"""
        <section class="dash-kpi">
          <div class="k-top">{icon_svg('play', 14)}官方通道</div>
          <div class="k-val" id="dashOfficialVal" style="color:{'var(--color-success)' if offst.get('online') else 'var(--color-danger)'}">{'在线' if offst.get('online') else '离线'}</div>
          <div class="k-meta">{off_meta or '尚未上报状态'}</div>
          <div class="k-foot"><span class="el-tag {'success' if offst.get('online') else 'danger'}">{'主源' if offst.get('online') else '降级到 NapCat'}</span>
            <span class="k-extra">AppID {esc(nc.get('app_id') or '-')}</span></div>
        </section>""" if mode == 'dual' else ''

    return f"""
      <div class="dash-kpis">
        <section class="dash-kpi">
          <div class="k-top">{icon_svg('bot', 14)}Bot 状态</div>
          <div class="k-val" id="dashBotVal">{'运行中' if running else '已停止'}</div>
          <div class="k-meta" id="dashBotDesc">{esc(info.get('name') or '')} · PID {esc(info.get('pid') or '-')}</div>
          <div class="k-foot"><span class="el-tag {mode_tag}">{esc(mode_label)}</span>
            <span class="k-extra">已运行 {fmt_uptime(info.get('uptime'))}</span></div>
        </section>
        <section class="dash-kpi">
          <div class="k-top">{icon_svg(nc_icon, 14)}{nc_label}</div>
          <div class="k-val" id="dashNapcatVal">{napcat_text(nc)}</div>
          <div class="k-meta" id="dashNapcatDesc">{napcat_desc(nc, info.get('qq'))}</div>
          <div class="k-foot" id="dashNapcatAction">{napcat_restart_btn(nc, True)}{napcat_webui_btn(nc, True)}</div>
        </section>{official_card}
        <section class="dash-kpi">
          <div class="k-top">{icon_svg('plugin', 14)}插件 / 群组</div>
          <div class="k-val">{len(plugins)}<span class="k-sub"> 个插件 · </span>{group_count}<span class="k-sub"> 个群</span></div>
          <div class="k-meta">插件配置见下方「插件概览」</div>
          <div class="k-foot"><a href="#" data-nav="groups" class="k-link">管理群组开关 {icon_svg('external', 12)}</a></div>
        </section>
      </div>
      <div class="card"><div class="card-header"><h3>{icon_svg('plugin', 16)} 插件概览</h3>
        <span style="font-size:12px;color:var(--text-secondary)">点击进入对应插件配置</span></div>
        <div class="card-body"><div style="display:flex;flex-wrap:wrap;gap:10px;padding:4px 0">{chips}</div></div></div>
      <div class="card"><div class="card-header"><h3>{icon_svg('monitor', 16)} 系统信息</h3></div><div class="card-body">
        <dl class="dash-dl">
          <div><dt>机器人</dt><dd>{esc(info.get('name') or '')}（{('AppID ' if official else 'QQ ')}{esc(info.get('qq') or '-')}）</dd></div>
          <div><dt>接入方式</dt><dd>{esc(mode_label)}</dd></div>
          <div><dt>主人 QQ</dt><dd>{esc(info.get('master') or '-')}</dd></div>
          <div><dt>运行目录</dt><dd title="{esc(info.get('dir') or '')}">{esc(info.get('dir') or '-')}</dd></div>
          <div><dt>进程</dt><dd>PID {esc(info.get('pid') or '-')} · Screen {esc(info.get('screen') or '-')}</dd></div>
          <div><dt>{nc_label}</dt><dd>{napcat_text(nc)}{(' · ' + esc((nc.get('login') or {}).get('nickname'))) if (nc.get('login') or {}).get('nickname') else ''}{(' · ' + esc(nc.get('error'))) if nc.get('error') else ''}</dd></div>
        </dl></div></div>"""


def _manage(ctx):
    retired_banner = ''
    if ctx.get('retired'):
        retired_banner = ('<div class="card"><div class="card-body" style="color:var(--text-secondary)">'
                          '本实例已合并停用（RETIRED）：官方接入已并入 740979632，'
                          '这里仅保留为回退副本，不能启动/重启。'
                          '</div></div>')
    info = ctx.get('info') or {}
    nc = ctx.get('napcat') or {}
    official = (nc.get('platform') == 'qq_official') or bool(ctx.get('official'))
    mode = ctx.get('mode') or ('official' if official else 'napcat')
    mode_label = ctx.get('mode_label') or mode
    offst = ctx.get('official_status') or {}
    running = bool(info.get('running'))
    nc_title = '🤖 QQ 官方机器人' if official else ('🐱 NapCat 账号（普通 QQ）' if mode == 'dual' else '🐱 NapCat 账号')
    qr_btn = '' if official else '<button class="btn btn-primary" data-act="qr">📱 查看二维码</button>'
    dual_official = ''
    if mode == 'dual':
        online = bool(offst.get('online'))
        tag_cls = 'success' if online else 'danger'
        state_txt = '在线' if online else '离线'
        dual_official = f"""
      <div class="card" style="margin-top:16px"><div class="card-header"><h3>🤖 官方机器人（合并版）</h3>
        <span style="font-size:12px;color:var(--text-secondary)">{esc(mode_label)}</span></div>
        <div class="card-body">
          <div style="margin-bottom:10px;display:flex;align-items:center;gap:12px;flex-wrap:wrap">
            <span class="el-tag {tag_cls}">{state_txt}</span>
            <span style="font-size:13px;font-weight:600">{esc(offst.get('name') or '')}</span>
          </div>
          <p class="cf-help" style="margin:0">状态来自 bot 写入的 data/qqbot_status.json（每 30 秒左右刷新）。
          官方掉线不影响普通 QQ 通道；官方恢复后会自动重新成为主源。</p>
        </div></div>"""
    return retired_banner + f"""
      <div class="card"><div class="card-header"><h3>🤖 Bot 管理</h3></div><div class="card-body">
        <div style="margin-bottom:12px;display:flex;align-items:center;gap:12px;flex-wrap:wrap" id="botStatusArea">
          {bot_status_html(info)}
        </div>
        <div style="display:flex;gap:10px;flex-wrap:wrap">
          <button class="btn btn-primary" data-act="start">▶ 启动</button>
          <button class="btn btn-default" data-act="stop">⏹ 停止</button>
          <button class="btn btn-default" data-act="restart">🔄 重启</button>
        </div>
      </div></div>
      <div class="card"><div class="card-header"><h3>{nc_title}</h3></div><div class="card-body">
        <div style="margin-bottom:12px;display:flex;align-items:center;gap:12px;flex-wrap:wrap" id="napcatStatusArea">
          {napcat_status_html(nc, info)}
        </div>
        <div style="display:flex;gap:10px;flex-wrap:wrap">
          {qr_btn}
          <span id="napcatActionArea">{napcat_restart_btn(nc)}{napcat_webui_btn(nc)}</span>
        </div>
        <div id="qrArea" style="display:none;margin-top:14px;border-top:1px solid var(--border-light);padding-top:12px;text-align:center">
          <div style="font-size:13px;font-weight:600;margin-bottom:8px">📱 二维码</div>
          <div id="qrContainer">加载中...</div>
        </div>
      </div></div>{dual_official}"""


def bot_status_html(info):
    """Bot 状态区（整页与轮询共用同一份标记）"""
    info = info or {}
    running = bool(info.get('running'))
    return (f'<span class="el-tag {"success" if running else "danger"}">'
            f'<span class="status-dot {"green" if running else "red"}"></span> {"运行中" if running else "已停止"}</span>'
            f'<span style="font-size:13px;font-weight:600">{esc(info.get("name") or "")}</span>'
            f'<span style="font-size:12px;color:var(--text-secondary)">PID: {esc(info.get("pid") or "-")}'
            f' · 运行时长: {fmt_uptime(info.get("uptime"))}</span>')


def napcat_status_html(nc, info=None):
    info = info or {}
    login = (nc or {}).get('login') or {}
    official = (nc or {}).get('platform') == 'qq_official'
    name = login.get('nickname') or (nc or {}).get('name') or info.get('name') or ''
    qq = login.get('user_id') or (nc or {}).get('qq') or info.get('qq') or ''
    err = (nc or {}).get('error') or ''
    id_label = 'AppID' if official else 'QQ'
    return (napcat_online_tag(nc)
            + f'<span style="font-size:13px;font-weight:600">{esc(name)}</span>'
            + f'<span style="font-size:12px;color:var(--text-secondary)">{id_label} {esc(qq)}'
            + (f' · {esc(err)}' if err else '') + '</span>')


def _groups(ctx):
    """群聊管理（2026-11-30 重排）：卡片网格 → 紧凑列表 + 搜索/过滤。

    原先是 4 列卡片，23 个群占 6 行、每个卡片 60px 高、头像 40px 空色块；
    改成 52px 行式列表（头像 28px、群名单行、插件启用数、未加入标记），
    一屏能扫 12 行，并且带搜索框（前端过滤，见 index.html 的 mounted.groups）。
    """
    tg = ctx.get('toggles') or {}
    groups = tg.get('groups') or []
    plugins = tg.get('plugins') or []
    toggles = tg.get('toggles') or {}
    group_info = tg.get('groupInfo') or {}
    chat_modes = tg.get('chatModes') or {}
    official_groups = set(ctx.get('official_groups') or ())

    if not groups:
        tip = ('官方平台不给群列表接口：把机器人拉进群、在群里 @ 它说一句话，本群就会出现在这里。'
               if ctx.get('official') else
               '群列表来自 NapCat 账号，需要账号在线才能读取。可先到「运行管理」确认账号状态。')
        return ('<div class="card"><div class="card-body">'
                + empty_state('👥', '还没有可管理的群', tip)
                + '<div style="text-align:center;margin-top:14px">'
                + '<button class="btn btn-default" data-refresh="1">重新获取群列表</button></div>'
                + '</div></div>')

    missing = [g for g in groups if group_info and g not in group_info] if group_info else []
    rows = []
    for g in groups:
        gi = group_info.get(g) or {}
        gname = gi.get('name') or g
        avatar = gi.get('avatar') or ''
        on = sum(1 for p in plugins if (toggles.get(g) or {}).get(p))
        mode = (chat_modes.get(g) or {}).get('mode') or 'normal'
        # 在群状态：普通机器人（NapCat 群列表里有它）/ 官方机器人（绑定表或加群事件）
        napcat_in = bool(group_info) and (g in group_info)
        official_in = g in official_groups
        tags = ''
        tags += (f'<span class="gx-in {"on" if napcat_in else "off"}" '
                 f'title="{"普通机器人在群" if napcat_in else "普通机器人不在群（开关存着但不生效）"}">普通</span>')
        tags += (f'<span class="gx-in {"on" if official_in else "off"}" '
                 f'title="{"官方机器人在群" if official_in else "官方机器人不在群"}">官方</span>')
        av = (f'<img class="gx-av" src="{esc(avatar)}" alt="" loading="lazy" '
              f'onerror="this.style.visibility=\'hidden\'">') if avatar else \
             '<span class="gx-av gx-av-ph"></span>'
        rows.append(
            f'<a class="gx-row" href="#" data-open="group" data-key="{esc(g)}" '
            f'data-name="{esc(gname)}" data-gid="{esc(g)}" data-missing="{1 if g in missing else 0}" '
            f'aria-label="进入 {esc(gname)} 的开关设置">'
            f'{av}'
            f'<span class="gx-main"><span class="gx-name" title="{esc(gname)}">{esc(gname)}</span>'
            f'<span class="gx-id">{esc(g)}</span></span>'
            f'<span class="gx-tags">{tags}</span>'
            f'<span class="gx-meta">{on}/{len(plugins)} 个插件</span>'
            f'<span class="gx-arrow">{icon_svg("chev-r", 14)}</span></a>')

    return f"""
      <div class="card">
        <div class="card-header"><h3>{icon_svg('users', 16)} 群聊管理</h3>
          <span class="gx-count" id="gxCount">{len(groups)} 个群</span>
        </div>
        <div class="card-body">
          <div class="gx-bar">
            <label class="gx-search">{icon_svg('search', 14)}
              <input id="gxSearch" type="search" placeholder="搜索群名 / 群号" aria-label="搜索群">
            </label>
            <label class="gx-filter"><input type="checkbox" id="gxMissing"> 只看普通不在群</label>
            <span class="gx-hint" id="gxHint">{f'{len(missing)} 个群普通机器人未加入 · {len(official_groups)} 个群官方在群' if missing else (f'{len(official_groups)} 个群官方在群' if official_groups else '')}</span>
          </div>
          <div class="gx-list" id="gxList">{''.join(rows)}</div>
          <div class="gx-empty" id="gxEmpty" hidden>没有匹配的群</div>
        </div>
      </div>
      <div class="card"><div class="card-header"><h3>{icon_svg('bulb', 16)} 说明</h3></div>
        <div class="card-body gx-note">
          所有插件在每个群默认关闭；也可以在群里直接发命令：<code>开启词库</code> / <code>关闭词库</code>。
          「AI 对话模式」按群设置：先在本群开启「AI 对话」，模式开关才可用；
          关 = 普通（只认 @ 与唤醒词），开 = 伪人（额外会主动接话）。
        </div></div>"""


def _group_detail(ctx):
    """单个群的开关详情（从群卡片点进来）"""
    gid = str(ctx.get('group_id') or '')
    tg = ctx.get('toggles') or {}
    groups = tg.get('groups') or []
    plugins = tg.get('plugins') or []
    meta = tg.get('_pluginMeta') or {}
    toggles = (tg.get('toggles') or {}).get(gid) or {}
    gi = ctx.get('group_info') or {}
    gname = gi.get('name') or gid or '未知群'
    avatar = gi.get('avatar') or ''
    cm = (tg.get('chatModes') or {}).get(gid) or {}
    cm_mode = cm.get('mode') or 'normal'
    cm_explicit = bool(cm.get('explicit'))
    pseudo_on = bool(toggles.get('pseudo'))
    in_groups = gid in groups if groups else True

    if not gid:
        return ('<div class="empty-state"><div class="icon">⚠️</div><p>没有指定群号</p>'
                '<div style="margin-top:14px"><button class="btn btn-default" data-page="groups">'
                '‹ 返回群列表</button></div></div>')

    avatar_html = (f'<img class="group-card-avatar" src="{esc(avatar)}" alt="" onerror="this.style.display=\'none\'">'
                   if avatar else '<div class="group-card-avatar" style="display:flex;align-items:center;'
                   'justify-content:center;font-size:20px">👥</div>')
    state_label = {'dual': '官方 + 普通', 'official_only': '仅官方',
                   'napcat_only': '仅普通', 'none': '未知'}.get(ctx.get('channel_state'), '-')
    cur_mode = ctx.get('channel_mode') or 'auto'
    _chan_opts = [('auto', '自动（按在群状态）'), ('official_only', '仅官方'),
                  ('napcat_only', '仅普通'), ('dual', '官方 + 普通（协同）')]
    _chan_opts_html = ''.join(
        f'<option value="{v}" {"selected" if v == cur_mode else ""}>{esc(l)}</option>'
        for v, l in _chan_opts)
    chan_card = (f'<div class="card"><div class="card-header"><h3>{icon_svg("plug", 16)} 通道模式</h3>'
                 f'<span class="st-total">当前在群：{esc(state_label)}</span></div>'
                 f'<div class="card-body"><div class="gd-row">'
                 f'<div style="min-width:0;flex:1"><div class="gd-name">发送通道</div>'
                 f'<div class="gd-desc">自动 = 按当前在群状态；也可强制只让官方 / 普通机器人操作</div></div>'
                 f'<select id="chanModeSel" data-gid="{esc(gid)}" class="gd-select">{_chan_opts_html}</select>'
                 f'</div></div></div>')

    out = ['<div style="margin-bottom:12px"><button class="btn btn-default" data-page="groups">'
           '‹ 返回群列表</button></div>',
           chan_card,
           '<div class="card"><div class="card-header" style="gap:12px">',
           avatar_html,
           f'<div style="min-width:0;flex:1"><div class="group-card-name" style="font-size:17px">{esc(gname)}</div>'
           f'<div class="group-card-meta">{esc(gid)}'
           + ('' if in_groups else ' · <span class="el-tag warning" style="font-size:10px;padding:1px 6px">本账号未加入</span>')
           + '</div></div>',
           '<div style="display:flex;gap:8px">',
           '<button class="btn btn-default btn-sm" data-tg-group-all="1">全部开启</button>',
           '<button class="btn btn-default btn-sm" data-tg-group-all="0">全部关闭</button>',
           '</div></div>',
           '<div class="card-body">']

    # 插件开关行（按"常用优先"排序：词库 → AI 对话（含伪人模式子行）→ 视频解析 → 结婚 → JM → 其它）
    _order = ["wordlib", "pseudo", "video_parser", "marry", "jm_downloader"]
    plugins = [p for p in _order if p in plugins] + [p for p in plugins if p not in _order]
    for p in plugins:
        m = meta.get(p) or {}
        label = m.get('name_cn') or p
        en = m.get('name_en') or p
        on = bool(toggles.get(p))
        extra = ''
        if p == 'pseudo':
            extra = (' <span class="el-tag" style="font-size:10px;padding:1px 6px;margin-left:6px">'
                     f'模式：{"伪人" if cm_mode == "pseudo" else "普通"}{"" if cm_explicit else "（默认）"}</span>')
        out.append(
            '<div class="gd-row">'
            f'<div style="min-width:0;flex:1"><div class="gd-name" title="{esc(en)}">{esc(label)}</div>'
            f'<div class="gd-desc">{esc((m.get("description") or "").strip())[:80]}</div></div>'
            f'<label class="el-switch"><input type="checkbox" class="tg-c" data-tgg="{esc(gid)}" '
            f'data-tgp="{esc(p)}" {"checked" if on else ""} aria-label="本群「{esc(label)}」">'
            '<span class="track"></span></label>'
            '</div>')
        if p == 'pseudo':
            # 「AI 对话」只管插件开关；模式是它下面的子开关：开=伪人，关=普通
            out.append(
                '<div class="gd-row gd-sub">'
                '<div style="min-width:0;flex:1"><div class="gd-name">伪人模式'
                '<span class="gd-en">开启后会自动接话；关闭则只回应 @ 和唤醒词</span></div>'
                + ('' if pseudo_on else '<div class="gd-desc">先开启上面的「AI 对话」，这个开关才可用</div>')
                + '</div>'
                f'<label class="el-switch"><input type="checkbox" class="tg-mode" data-tgg="{esc(gid)}" '
                f'{"checked" if cm_mode == "pseudo" else ""} {"disabled" if not pseudo_on else ""} '
                f'aria-label="本群伪人模式"><span class="track"></span></label>'
                '</div>')

    out.append('</div></div>')
    state = {gid: {p: bool(toggles.get(p)) for p in plugins}}
    out.append('<script type="application/json" id="groupsState">'
               + json.dumps(state, ensure_ascii=False).replace('</', '<\\/') + '</script>')
    out.append('<script type="application/json" id="groupsModes">'
               + json.dumps({gid: cm_mode}, ensure_ascii=False).replace('</', '<\\/') + '</script>')
    return ''.join(out)


def _unused_removed():
    pass


def _account_manage(ctx):
    """设置 → 账号：账号的添加 / 编辑 / 停用 / 启用 / 删除（账号总览只留状态 + 启停）。

    2027-01-02 审查：账号管理是主人级操作（能改主人列表/AppSecret），管理员会话只读；
    后端接口已 master-only，这里同步隐藏操作按钮。
    """
    is_master = bool(ctx.get('panel_is_master', True))
    accts_all = ctx.get('portal_accounts') or []
    accts = [a for a in accts_all if not a.get('disabled')]
    dis = [a for a in accts_all if a.get('disabled')]
    add_btn = ('<button class="btn btn-primary" type="button" data-acct-new>＋ 添加账号</button>'
               if is_master else '')
    out = ['<div id="acctFormSlot"></div>',
           '<div class="card"><div class="card-header"><h3>' + icon_svg('bot', 16) + ' 账号管理</h3>'
           + add_btn + '</div>'
           '<div class="card-body">',
           '<div class="cf-help" style="margin-bottom:6px">'
           '登录模式可选 普通版 / 双端 / 纯官方版；新账号默认不加载插件。'
           '停用 = 不再使用（隐藏）；删除可移回收站或彻底删除。</div>']
    if not is_master:
        out.append('<div class="cf-help" style="padding:8px 0">当前是管理员会话：账号管理只读'
                   '（只有主人 / 密码登录可以添加、编辑、停用或删除账号）。</div>')
    if not accts_all:
        msg = '还没有账号 —— 点右上角「＋ 添加账号」。' if is_master else '还没有账号。'
        out.append('<div class="cf-help" style="padding:8px 0">' + msg + '</div>')
    for a in accts:
        qq = str(a.get('qq') or a.get('num') or '')
        name = esc(a.get('name') or qq)
        st = str(a.get('state') or ('running' if a.get('running') else 'stopped'))
        run = bool(a.get('running'))
        tag = 'success' if run else ('danger' if st == 'error' else 'muted')
        state_txt = _PORTAL_STATE_TXT.get(st, st or '未知')
        ops = (f'''
            <button class="btn btn-default mini" type="button" data-acct-edit="{esc(qq)}">✏️ 编辑</button>
            <button class="btn btn-default mini" type="button" data-acct-disable="{esc(qq)}" data-acct-name="{name}">⛔ 停用</button>
            <button class="btn btn-default mini" type="button" data-acct-del="{esc(qq)}" data-acct-name="{name}">🗑 删除</button>'''
               if is_master else '')
        out.append(f'''
        <div class="acct-mrow" data-acct-row="{esc(qq)}">
          <div class="acct-mmain">
            <div class="acct-mname">{name} <span class="el-tag {tag}">{state_txt}</span></div>
            <div class="acct-meta">QQ {esc(qq)} · {esc(a.get('mode_label') or a.get('mode') or '')} · 已配置插件 {len(a.get('plugins') or [])} 个</div>
          </div>
          <div class="acct-mops">{ops}
          </div>
        </div>''')
    if dis:
        out.append('<div style="margin-top:12px;font-size:13px"><label>'
                   '<input type="checkbox" data-acct-show-disabled> 显示已停用（' + str(len(dis)) + '）</label></div>')
        for a in dis:
            qq = str(a.get('qq') or a.get('num') or '')
            name = esc(a.get('name') or qq)
            ops = (f'''
            <button class="btn btn-default mini" type="button" data-acct-enable="{esc(qq)}">▶ 启用</button>
            <button class="btn btn-default mini" type="button" data-acct-del="{esc(qq)}" data-acct-name="{name}">🗑 删除</button>'''
               if is_master else '')
            out.append(f'''
        <div class="acct-mrow" data-acct-disabled="1" data-acct-row="{esc(qq)}" style="display:none">
          <div class="acct-mmain">
            <div class="acct-mname">{name} <span class="el-tag muted">已停用</span></div>
            <div class="acct-meta">QQ {esc(qq)} · 不再使用（启用后回到账号列表）</div>
          </div>
          <div class="acct-mops">{ops}
          </div>
        </div>''')
    out.append('</div></div>')
    return ''.join(out)

def _settings(ctx):
    """设置页（2026-11-30 重排）：分区表单，不再拿「项目 / 值」表格装表单。

    分区：接入方式（只读概览）→ 官方凭据 → 权限（主人/管理员）→ 调试发送。
    表单控件沿用共用表单样式 `.cf-field`；保存仍走底部操作栏（`PANEL.saveSettings`），
    所以 `setMasterQQ / setAdmins / setOfficialSecret / setActiveGroups` 这几个 id 不能改。
    """
    master = ctx.get('master_qq') or []
    admins = ctx.get('admins') or []
    meta = ctx.get('settings_meta') or {}
    official = bool(ctx.get('official'))
    mode = meta.get('mode') or ('official' if official else 'napcat')
    mode_label = meta.get('mode_label') or {'napcat': '普通 QQ 版', 'official': '官方 QQ 版',
                                            'dual': '合并版'}.get(mode, mode)
    dual = mode == 'dual'
    off = meta.get('official') or {}
    has_wl = bool(meta.get('has_wordlib_plugin'))
    legacy = bool(meta.get('admins_legacy'))
    owner_label = '主人 QQ / openid' if mode in ('official', 'dual') else '主人 QQ'
    admin_label = '管理员 QQ / openid' if mode in ('official', 'dual') else '管理员 QQ'
    mode_tag = {'dual': 'success', 'official': 'info'}.get(mode, 'warning')

    id_hint = ''
    if official:
        id_hint = ('官方平台的用户标识是 openid；绑定 QQ 后会自动把 QQ 追加进来，openid 保留。')
    elif dual:
        id_hint = ('合并版：NapCat 侧按 QQ 号识别，官方侧按 openid 识别；同一个人的两边各填一行最稳。')
    placeholder = '一行一个 QQ 号 / openid' if mode != 'napcat' else '一行一个 QQ 号'

    admin_hint = ('管理员与主人同权（各插件的开关/参数/词条/模型切换都能用），'
                  '仅 <code>jm更新</code>（装依赖）与 <code>B站登录</code>（换登录凭证）仍为主人专属。')
    if legacy:
        admin_hint += ' ⚠️ 这个实例以前只在词库插件里配过管理员，保存后会统一迁到全局 ADMIN_QQ。'

    # ---------------- 接入方式（只读概览） ----------------
    tr_text = '、'.join(meta.get('transports') or []) or '-'
    app_id = off.get('app_id') or '（未配置）'
    secret_state = '已保存（留空不改）' if off.get('has_secret') else '未设置'
    primary = '、'.join(off.get('primary_groups') or []) or '按官方收到的消息自动判定'
    # 绑定群去重：qq_bindings 按 openid 存、qqbot_groups 有的版本也按 openid 存，
    # 直接拼会出「同一个群两行」（一行有群号、一行只有 openid）。按「有群号的那行」为主，
    # 用 openid 反查补名字，剩下对不上群号的 openid 单独列出。
    _rows = meta.get('groups') or []
    _num, _oid2gid = {}, {}
    for g in _rows:
        gid = str(g.get('group_id') or '')
        oid = str(g.get('openid') or '')
        if gid.isdigit():
            _num.setdefault(gid, {'group_id': gid, 'openid': '', 'name': ''})
            if oid:
                _num[gid]['openid'] = oid
                _oid2gid[oid] = gid
    for g in _rows:
        gid = str(g.get('group_id') or '')
        oid = str(g.get('openid') or '')
        nm = str(g.get('name') or '')
        if not nm:
            continue
        target = gid if gid.isdigit() else _oid2gid.get(oid or gid, '')
        if target and target in _num and not _num[target]['name']:
            _num[target]['name'] = nm
    _extra = {}
    for g in _rows:
        gid = str(g.get('group_id') or '')
        oid = str(g.get('openid') or '')
        key = gid if gid.isdigit() else (oid or gid)
        if key in _num or _oid2gid.get(key) or not key:
            continue
        _extra.setdefault(key, {'group_id': '', 'openid': key, 'name': str(g.get('name') or '')})
    bound_groups = list(_num.values()) + list(_extra.values())
    mode_card = f"""
      <div class="card">
        <div class="card-header"><h3>{icon_svg('plug', 16)} 接入方式</h3>
          <span class="el-tag {mode_tag}">{esc(mode_label)}</span></div>
        <div class="card-body">
          <dl class="dash-dl">
            <div><dt>接入模式</dt><dd>{esc(mode_label)}（{esc(mode)}）</dd></div>
            <div><dt>启用通道</dt><dd>{esc(tr_text)}</dd></div>
            {f'<div><dt>官方 AppID</dt><dd>{esc(app_id)}</dd></div>' if mode != 'napcat' else ''}
            {f'<div><dt>官方主源群</dt><dd>{esc(primary)}</dd></div>' if mode != 'napcat' else ''}
            {f'<div><dt>已绑定官方群</dt><dd>{len(bound_groups)} 个</dd></div>' if mode != 'napcat' else ''}
            <div><dt>当前主人</dt><dd>{esc('、'.join(master) or '（未设置）')}</dd></div>
          </dl>
        </div>
      </div>"""

    # ---------------- 官方凭据（官方 / 合并版） ----------------
    cred_card = ''
    if mode in ('official', 'dual'):
        rows = []
        for g in bound_groups:
            rows.append(
                f"<tr><td class='mono'>{esc(g.get('group_id') or '-')}</td>"
                f"<td>{esc(g.get('name') or '-')}</td>"
                f"<td class='mono st-text' title='{esc(g.get('openid') or '')}'>{esc(g.get('openid') or '-')}</td></tr>")
        groups_html = (''.join(rows) or
                       '<tr><td colspan="3" class="st-empty">还没有已绑定的官方群'
                       '（在群里 @ 官方机器人发「/绑定群号」后出现）</td></tr>')
        cred_card = f"""
      <div class="card">
        <div class="card-header"><h3>{icon_svg('lock', 16)} 官方凭据</h3>
          <span class="st-total">AppSecret {esc(secret_state)}</span></div>
        <div class="card-body">
          <div class="set-grid">
            <div class="cf-field">
              <label for="setOfficialSecret">官方 AppSecret</label>
              <div class="cf-inline">
                <input id="setOfficialSecret" type="password" autocomplete="new-password"
                       placeholder="留空 = 不修改；填写则覆盖（不回显）">
                <button class="mini" type="button" onclick="cfgPeek(this)">显示</button>
              </div>
              <div class="cf-help">AppID 在实例 <code>config.json</code> 里；面板只能改 Secret。保存后需重启实例生效。</div>
            </div>
            <div class="cf-field">
              <label for="setActiveGroups">官方「主动发送」白名单</label>
              <textarea id="setActiveGroups" rows="3" spellcheck="false"
                placeholder="留空 = 按平台权限自动判断">{esc(chr(10).join(off.get('active_groups') or []))}</textarea>
              <div class="cf-help">官方主动发送需群主授权；未授权的群日志里会出现 40034105 并自动回退 NapCat。</div>
            </div>
          </div>
          <div class="table-wrapper" style="margin-top:6px"><table class="el-table">
            <thead><tr><th width="140">群号</th><th>群名</th><th>group_openid</th></tr></thead>
            <tbody>{groups_html}</tbody></table></div>
        </div>
      </div>"""

    # ---------------- 权限 ----------------
    perm_card = f"""
      <div class="card">
        <div class="card-header"><h3>{icon_svg('crown', 16)} 权限</h3>
          <span class="st-total">改完点底部「保存」立即生效，不用重启</span></div>
        <div class="card-body">
          <div class="set-grid">
            <div class="cf-field">
              <label for="setMasterQQ">{esc(owner_label)}<span class="cf-type"> · 必填</span></label>
              <textarea id="setMasterQQ" rows="4" spellcheck="false" placeholder="{placeholder}">{esc(chr(10).join(master))}</textarea>
              <div class="cf-help">一行一个（逗号分隔也行），至少填一个。写入 <code>config.json</code> 的
                <code>MASTER_QQ</code>，各插件每次判断都重新读取。</div>
            </div>
            <div class="cf-field">
              <label for="setAdmins">{esc(admin_label)}</label>
              <textarea id="setAdmins" rows="4" spellcheck="false" placeholder="{placeholder}">{esc(chr(10).join(admins))}</textarea>
              <div class="cf-help">写入 <code>ADMIN_QQ</code>（并同步旧版词库 <code>admins</code>）。{admin_hint}</div>
            </div>
          </div>
          {f'<div class="set-note">{esc(id_hint)}</div>' if id_hint else ''}
        </div>
      </div>"""

    # ---------------- 调试发送 ----------------
    dbg_groups = ctx.get('debug_groups') or []
    dbg_users = ctx.get('debug_users') or []

    def _dbg_items(rows, kind):
        if not rows:
            return ('<div class="cf-help" style="padding:8px 0">（没有可选的'
                    + ('群' if kind == 'group' else '好友') + '）</div>')
        out = []
        for r in rows:
            value = r.get('value') or ''
            label = r.get('label') or value
            num = r.get('num') or value
            avatar = r.get('avatar') or ''
            if avatar:
                av = (f'<img class="dbg-av" src="{esc(avatar)}" alt="" loading="lazy" '
                      f'onerror="this.style.visibility=&#39;hidden&#39;">')
            else:
                av = ('<span class="dbg-av dbg-av-ph" aria-hidden="true">'
                      + ('👥' if kind == 'group' else '👤') + '</span>')
            out.append(f'<button type="button" class="dbg-item" data-dbg-pick="{esc(value)}">' + av
                       + f'<span class="dbg-itxt"><span class="dbg-iname">{esc(label)}</span>'
                       + f'<span class="dbg-iid">{esc(num)}</span></span></button>')
        return ''.join(out)

    dbg_target_ph = ('群 group_openid（可下拉选已知群）' if official else '群号（纯数字）')
    dbg_user_ph = ('用户 openid（可下拉选主人/管理员）' if official else 'QQ 号（纯数字）')
    dbg_hint = ('官方机器人：群里只有被 @ 的消息才会进 bot，主动发送可能受平台权限/频控限制；'
                '群目标填 group_openid，私聊填 openid（群里 @ 它发「我的ID」可查）。'
                if official else
                'NapCat 实例：调试发送走 NapCat HTTP，目标填纯数字 QQ 号/群号。')
    if dual:
        dbg_hint = ('合并版：通道选「自动」时官方优先（不可用会回退 NapCat）；'
                    '官方通道的群目标用 group_openid，NapCat 通道用群号。')
    channel_field = ''
    if mode in ('official', 'dual'):
        channel_field = """
            <div class="dbg-segwrap">
              <span class="dbg-seglabel">通道</span>
              <div class="dbg-seg" role="group" aria-label="通道" data-dbg-seg="channel">
                <button type="button" class="dbg-seg-btn on" data-dbg-seg-val="auto" title="自动（官方优先，不可用回退 NapCat）">自动</button>
                <button type="button" class="dbg-seg-btn" data-dbg-seg-val="napcat" title="NapCat（普通 QQ）">NapCat</button>
                <button type="button" class="dbg-seg-btn" data-dbg-seg-val="official" title="官方机器人">官方</button>
              </div>
              <input type="hidden" id="dbgChannel" value="auto">
            </div>"""
    dbg_group_items = _dbg_items(dbg_groups, 'group')
    dbg_user_items = _dbg_items(dbg_users, 'private')
    debug_card = f"""
      <div class="card">
        <div class="card-header"><h3>{icon_svg('flask', 16)} 调试发送</h3>
          <span class="st-total">让 bot 主动发一条消息，仅本面板可用</span></div>
        <div class="card-body">
          <div class="dbg-bar">
            <div class="dbg-segwrap">
              <span class="dbg-seglabel">发送方式</span>
              <div class="dbg-seg" role="group" aria-label="发送方式" data-dbg-seg="mode">
                <button type="button" class="dbg-seg-btn on" data-dbg-seg-val="group">群聊发送</button>
                <button type="button" class="dbg-seg-btn" data-dbg-seg-val="private">私聊发送</button>
              </div>
              <input type="hidden" id="dbgMode" value="group">
            </div>
            {channel_field}
          </div>
          <div class="cf-field" style="margin-top:12px">
            <label for="dbgTarget">目标</label>
            <input id="dbgTarget" type="text" autocomplete="off"
                   data-ph-group="{dbg_target_ph}" data-ph-private="{dbg_user_ph}"
                   placeholder="{dbg_target_ph}">
            <div class="dbg-picker" data-dbg-picker="group">{dbg_group_items}</div>
            <div class="dbg-picker" data-dbg-picker="private" hidden>{dbg_user_items}</div>
            <div class="cf-help" style="margin-top:4px">点下面列表里的头像 / 名字选目标，也可以直接输号码。</div>
          </div>
          <div class="cf-field" style="margin-top:12px">
            <label for="dbgText">内容</label>
            <textarea id="dbgText" rows="3" placeholder="输入要发送的测试消息"></textarea>
          </div>
          <div class="dbg-actions">
            <button class="btn btn-primary" type="button" id="dbgSendBtn">发送</button>
            <span id="dbgResult" class="cf-help" role="status" aria-live="polite"></span>
          </div>
          <div class="cf-help" style="margin-top:10px">{dbg_hint}</div>
        </div>
      </div>"""

    # ---------- 面板安全：改面板密码 + 访问安全 + 登录/访问日志（2026-12-25） ----------
    sec = ctx.get('panel_security') or {}
    sec_local = bool(sec.get('local_bypass', False))
    sec_default = bool(sec.get('password_is_default'))
    _mlbl = {'password': '密码登录', 'remember': '记住设备', 'local': '本机免密',
             'token': '一次性令牌', 'logout': '退出登录'}
    _lrows = ''
    for r in (sec.get('logins') or []):
        _ok = bool(r.get('ok'))
        _lrows += ('<tr><td>' + esc(str(_fmt_ts(r.get('ts') or 0))) + '</td><td>' + esc(str(r.get('ip') or ''))
                   + '</td><td>' + esc(str(_mlbl.get(r.get('method'), r.get('method') or '')))
                   + '</td><td><code title="' + esc(str(r.get('ua') or '')) + '">' + esc(str(r.get('fp') or '')) + '</code>'
                   + (' <span class="el-tag success">成功</span>' if _ok else ' <span class="el-tag danger">失败</span>')
                   + (' <span class="cf-help">' + esc(str(r.get('note') or '')) + '</span>' if r.get('note') else '')
                   + '</td></tr>')
    _arows = ''
    for r in (sec.get('access') or []):
        _arows += ('<tr><td>' + esc(str(_fmt_ts(r.get('ts') or 0))) + '</td><td>' + esc(str(r.get('ip') or ''))
                   + '</td><td>' + esc(str(r.get('method') or '')) + '</td><td><code>' + esc(str(r.get('path') or ''))
                   + '</code></td><td>' + esc(str(r.get('status') or '')) + '</td></tr>')
    _devrows = ''
    for d in (sec.get('devices') or []):
        _devrows += ('<tr><td>' + esc(str(d.get('name') or '')) + '</td><td>' + esc(str(_fmt_ts(d.get('created') or 0)))
                     + '</td><td>' + esc(str(_fmt_ts(d.get('last') or 0))) + '</td><td>' + esc(str(d.get('ip') or ''))
                     + '</td><td><code>' + esc(str(d.get('fp') or '')) + '</code></td>'
                     + '<td><button class="btn btn-default mini" type="button" data-device-revoke="'
                     + esc(str(d.get('id') or '')) + '">撤销</button></td></tr>')
    _ltable = ('<table class="sec-table"><thead><tr><th>时间</th><th>IP</th><th>方式</th><th>设备指纹</th></tr></thead><tbody>'
               + _lrows + '</tbody></table>') if _lrows else '<div class="cf-help">还没有登录记录。</div>'
    _atable = ('<table class="sec-table"><thead><tr><th>时间</th><th>IP</th><th>方法</th><th>路径</th><th>状态</th></tr></thead><tbody>'
               + _arows + '</tbody></table>') if _arows else '<div class="cf-help">还没有访问日志。</div>'
    _dtable = ('<table class="sec-table"><thead><tr><th>账号</th><th>记住时间</th><th>最近使用</th><th>IP</th><th>指纹</th><th></th></tr></thead><tbody>'
               + _devrows + '</tbody></table>') if _devrows else '<div class="cf-help">没有记住的设备（登录时勾「记住这台设备」才会有）。</div>'
    _dft_warn = ('<div class="el-tag warning" style="display:block;padding:8px 12px;margin-bottom:10px;white-space:normal">'
                 '你正在使用首次启动时生成的<b>默认密码</b>（只在启动窗口打印过）。建议改成自己的密码。</div>') if sec_default else ''
    safety_card = f"""
      <div class="card">
        <div class="card-header"><h3>{icon_svg('lock', 16)} 面板密码</h3>
          <span class="st-total">登录面板用的密码（与账号无关）</span></div>
        <div class="card-body">
          {_dft_warn}
          <div class="cf-field">
            <label for="pwdOld">当前面板密码</label>
            <input id="pwdOld" type="password" autocomplete="current-password" placeholder="改密码前先验证当前密码">
          </div>
          <div class="cf-field">
            <label for="pwdNew">新面板密码</label>
            <input id="pwdNew" type="password" autocomplete="new-password" placeholder="至少 8 位">
          </div>
          <div class="cf-field">
            <label for="pwdNew2">再输一次</label>
            <input id="pwdNew2" type="password" autocomplete="new-password">
          </div>
          <div class="k-foot"><button class="btn btn-primary" type="button" id="pwdSaveBtn">保存新密码</button>
            <span id="pwdMsg" class="cf-help"></span></div>
          <div class="cf-help" style="margin-top:8px">改完立即生效；当前登录不会被踢，下次登录用新密码。改密码需要先输入当前密码（仍是首次启动的默认密码时除外）。</div>
        </div>
      </div>
      <div class="card">
        <div class="card-header"><h3>{icon_svg('lock', 16)} 访问安全</h3>
          <span class="st-total">本机免密 / 登录通知 / 记住设备</span></div>
        <div class="card-body">
          <label class="cf-check" style="display:flex;gap:8px;align-items:center">
            <input type="checkbox" id="secLocalBypass" {'checked' if sec_local else ''}> 本机免密访问
          </label>
          <div class="cf-help" style="margin-top:6px">开启后：来自本机（127.0.0.1 / ::1）的访问直接进入面板，不用输密码；
            其它地方（公网 / 其它设备）仍然需要密码或「记住这台设备」。</div>
          <div class="k-foot" style="margin-top:10px">
            <button class="btn btn-primary" type="button" id="secSaveBtn">保存访问设置</button>
            <span id="secMsg" class="cf-help"></span>
          </div>
          <div class="cf-help" style="margin-top:8px">登录成功会给该账号的主人 QQ 发一条私聊通知（时间 / IP / 设备 / 方式）。</div>
        </div>
      </div>
      <div class="card">
        <div class="card-header"><h3>{icon_svg('lock', 16)} 登录记录</h3>
          <span class="st-total">最近 25 条（留存于 data/panel_login.jsonl）</span></div>
        <div class="card-body">
          {_ltable}
        </div>
      </div>
      <div class="card">
        <div class="card-header"><h3>{icon_svg('lock', 16)} 访问日志</h3>
          <span class="st-total">最近 25 条（留存于 data/panel_access.jsonl）</span></div>
        <div class="card-body">
          {_atable}
        </div>
      </div>
      <div class="card">
        <div class="card-header"><h3>{icon_svg('lock', 16)} 记住的设备</h3>
          <span class="st-total">30 天有效，可撤销</span></div>
        <div class="card-body">
          {_dtable}
        </div>
      </div>"""

    account_card = _account_manage(ctx)

    # ---------------- 渲染：UI 卡片模板（2026-12-27） ----------------
    _ucc = ctx.get('ui_card_ctx') or {}
    _ucp = _ucc.get('purposes') or []
    _uc_error = _ucc.get('error') or ''
    render_tab_btn = ''
    render_tab_html = ''
    if _ucp:
        _blocks = []
        for _bp in _ucp:
            _purpose = str(_bp.get('purpose') or '')
            _opts = []
            _previews = []
            for _t in (_bp.get('templates') or []):
                _tn = str(_t.get('name') or '')
                _label = str(_t.get('display_name') or _tn)
                if _t.get('is_default'):
                    _label += '（默认）'
                _sel = ' selected' if _tn == _bp.get('selected') else ''
                _opts.append('<option value="' + esc(_tn) + '"' + _sel + '>' + esc(_label) + '</option>')
                _src = ('/api/bot/' + esc(str(ctx.get('bot_num') or ''))
                        + '/ui-cards/preview/' + esc(_purpose) + '/' + esc(_tn) + '.png')
                _desc = str(_t.get('description') or '')
                _previews.append(
                    '<figure style="margin:0;max-width:300px;flex:1 1 240px">'
                    '<img src="' + _src + '" loading="lazy" alt="' + esc(_label)
                    + '" style="width:100%;height:auto;border:1px solid var(--border,#e6ebf3);border-radius:12px;display:block;background:#fff">'
                    '<figcaption style="font-size:12px;color:var(--text-secondary,#64748b);padding:6px 2px">'
                    + esc(_label) + ('<br>' + esc(_desc) if _desc else '')
                    + '</figcaption></figure>')
            _blocks.append(
                '<div class="card" style="margin-bottom:12px"><div class="card-header">'
                '<h3>' + esc(str(_bp.get('label') or _purpose)) + ' <span style="font-weight:400;font-size:12px;color:var(--text-secondary)">'
                + esc(_purpose) + '</span></h3>'
                '<select data-ui-card-purpose="' + esc(_purpose) + '" onchange="PANEL.saveUiCardTemplate(this)" '
                'aria-label="' + esc(str(_bp.get('label') or _purpose)) + ' 模板" style="min-width:160px">'
                + ''.join(_opts) + '</select></div>'
                '<div class="card-body"><div style="display:flex;gap:12px;flex-wrap:wrap">'
                + ''.join(_previews) + '</div></div></div>')
        render_tab_btn = '<button type="button" role="tab" data-st-tab-go="render">渲染</button>'
        render_tab_html = (
            '<div data-st-tab="render">'
            '<div class="card"><div class="card-body" style="font-size:13px;color:var(--text-secondary)">'
            '每个用途可独立选择渲染模板，选完立即生效（写入实例 config.json 的 <code>UI_CARD_TEMPLATES</code>）。'
            '下面的图是各模板的 sample_data 示例；标题用「状态 / 列表 / 内容 / 资料 / 排行 / 通知」划分用途。'
            + (('<br><span style="color:#b45309">' + esc(_uc_error) + '</span>') if _uc_error else '')
            + '</div></div>' + ''.join(_blocks) + '</div>')

    tabs = ('<div class="cf-nav st-tabs" data-st-tabs role="tablist" aria-label="设置分组" style="margin-bottom:12px">'
            '<button type="button" role="tab" class="on" data-st-tab-go="all">全部</button>'
            '<button type="button" role="tab" data-st-tab-go="access">接入</button>'
            '<button type="button" role="tab" data-st-tab-go="perm">权限</button>'
            '<button type="button" role="tab" data-st-tab-go="safe">面板安全</button>'
            '<button type="button" role="tab" data-st-tab-go="debug">调试发送</button>'
            + render_tab_btn +
            '<button type="button" role="tab" data-st-tab-go="acct">账号</button>'
            '</div>')
    return (tabs
            + f'<div data-st-tab="access">{mode_card}{cred_card}</div>'
            + f'<div data-st-tab="perm">{perm_card}</div>'
            + f'<div data-st-tab="safe">{safety_card}</div>'
            + f'<div data-st-tab="debug">{debug_card}</div>'
            + render_tab_html
            + f'<div data-st-tab="acct">{account_card}</div>')


def _fmt_ts(ts):
    # 2026-12-04：面板里的时间统一按北京时间显示（原来跟服务器本地时区）
    try:
        from utils.timeutil import fmt as _tz_fmt

        return _tz_fmt(int(ts), '%m-%d %H:%M:%S', default='-')
    except Exception:
        return '-'


def _sid_label(sid, names):
    """qq:917566681 → 群名 + 号码（单行；拿不到名字就只显示号码）"""
    sid = str(sid or '')
    gid = sid.split(':', 1)[1] if ':' in sid else sid
    name = (names or {}).get(gid) or ''
    if name:
        return (f'<span class="st-name">{esc(name)}</span>'
                f'<span class="st-sid">· {esc(gid)}</span>')
    return f'<span class="st-name">{esc(gid or sid)}</span>'


def _store_msg_row(m, names):
    text = (m.get('text_norm') or '').strip().replace('\n', ' ')
    if len(text) > 80:
        text = text[:80] + '…'
    body = (esc(text) if text else '<span class="st-empty">（无文本）</span>')
    return (
        f'<tr data-ts="{int(m.get("created_at") or 0)}">'
        f'<td class="st-time">{_fmt_ts(m.get("created_at"))}</td>'
        f'<td class="st-sid-cell">{_sid_label(m.get("sid"), names)}</td>'
        f'<td class="st-time">{esc(str(m.get("uid") or "-").split(":")[-1])}</td>'
        f'<td><span class="st-kind">{esc(m.get("modality") or "text")}</span></td>'
        f'<td class="st-text">{body}</td>'
        f'<td class="st-time">{esc(m.get("primary_transport") or "-")}</td></tr>')


def _store_send_row(x):
    stt = x.get('status') or 'queued'
    cls = {'sent': 'success', 'failed': 'danger', 'queued': 'warning'}.get(stt, 'info')
    detail = x.get('error') or (x.get('segments') or '')
    if len(detail) > 90:
        detail = detail[:90] + '…'
    return (
        f'<tr data-ts="{int(x.get("created_at") or 0)}">'
        f'<td class="st-time">{_fmt_ts(x.get("created_at"))}</td>'
        f'<td class="st-time">{esc(x.get("transport") or "-")}</td>'
        f'<td class="st-time">{esc(x.get("target") or "-")}</td>'
        f'<td><span class="el-tag {cls}">{esc(stt)}</span></td>'
        f'<td class="st-text mono">{esc(detail)}</td></tr>')


def _store(ctx):
    """消息库（2026-11-30 重排）：概览卡 + 可筛选/可分页的消息表与投递表。

    分页是"加载更多"（游标 = 当前最后一行的 created_at），接口见
    `/api/bot/<n>/store/messages|sends`；筛选条件走同一组参数。
    """
    st = ctx.get('store') or {}
    names = ctx.get('group_names') or {}
    if not st.get('enabled'):
        hint = st.get('error') or '实例 config.json 里 STORE.enabled=false，或还没生成 data/msgstore.db'
        return ('<div class="card"><div class="card-body">'
                + empty_state('🗄️', '消息库未启用', hint) + '</div></div>')
    c = st.get('counts') or {}
    size_mb = (st.get('size') or 0) / 1024 / 1024
    schema = st.get('schema') or []

    kpis = f"""
      <div class="dash-kpis">
        <section class="dash-kpi">
          <div class="k-top">{icon_svg('chat', 14)}消息</div>
          <div class="k-val">{int(c.get('messages') or 0):,}</div>
          <div class="k-meta">事件 {int(c.get('events') or 0):,} · 观察 {int(c.get('message_observations') or 0):,}</div>
          <div class="k-foot"><span class="k-extra">双源各记一条 observation</span></div>
        </section>
        <section class="dash-kpi">
          <div class="k-top">{icon_svg('outbox', 14)}发送记录</div>
          <div class="k-val">{int(c.get('sends') or 0):,}</div>
          <div class="k-meta">失败 {int((st.get('send_status') or {}).get('failed') or 0):,} · 成功 {int((st.get('send_status') or {}).get('sent') or 0):,}</div>
          <div class="k-foot"><a href="#" class="k-link" data-store-filter="failed">只看失败 {icon_svg('chev-r', 12)}</a></div>
        </section>
        <section class="dash-kpi">
          <div class="k-top">{icon_svg('users', 14)}会话 / 身份</div>
          <div class="k-val">{int(c.get('sessions') or 0)} <span class="k-sub">/ {int(c.get('identities') or 0)}</span></div>
          <div class="k-meta">sessions / identities</div>
          <div class="k-foot"><span class="k-extra">按群、按人各一个</span></div>
        </section>
        <section class="dash-kpi">
          <div class="k-top">{icon_svg('archive', 14)}库大小</div>
          <div class="k-val">{size_mb:.1f} <span class="k-sub">MB</span></div>
          <div class="k-meta">schema {esc(','.join(str(x) for x in schema) or '-')} · 保留 30 天(events/sends)</div>
          <div class="k-foot"><span class="k-extra">含 WAL</span></div>
        </section>
      </div>"""

    # 会话下拉：sid + 群名 + 条数
    sid_opts = ['<option value="">全部会话</option>']
    for row in (st.get('sessions_top') or []):
        sid = str(row.get('sid') or '')
        gid = sid.split(':', 1)[-1]
        nm = names.get(gid) or gid
        sid_opts.append(f'<option value="{esc(sid)}">{esc(nm)}（{int(row.get("n") or 0)}）</option>')

    msgs = st.get('messages') or []
    mrows = ''.join(_store_msg_row(m, names) for m in msgs)
    sends = st.get('sends') or []
    srows = ''.join(_store_send_row(x) for x in sends)

    return (kpis + f"""
      <div class="card">
        <div class="card-header"><h3>{icon_svg('chat', 16)} 消息</h3>
          <span class="st-total" id="stMsgCount">最近 {len(msgs)} 条</span></div>
        <div class="card-body">
          <div class="st-bar" data-st-names="{esc(json.dumps(names, ensure_ascii=False))}">
            <select class="st-sel" id="stMsgSid">{''.join(sid_opts)}</select>
            <select class="st-sel" id="stMsgKind">
              <option value="">全部类型</option>
              <option value="text">text</option><option value="image">image</option>
              <option value="sticker">sticker</option><option value="record">record</option>
              <option value="video">video</option><option value="file">file</option>
            </select>
            <label class="gx-search">{icon_svg('search', 14)}
              <input id="stMsgQ" type="search" placeholder="搜索消息内容" aria-label="搜索消息内容">
            </label>
            <span class="st-hint" id="stMsgHint"></span>
          </div>
          <div class="table-wrapper st-wrap">
            <table class="el-table st-table">
              <thead><tr><th width="130">时间</th><th width="230">会话</th><th width="120">发送者</th>
              <th width="80">类型</th><th>内容</th><th width="80">主源</th></tr></thead>
              <tbody id="stMsgBody">{mrows or f'<tr><td colspan="6">{empty_state("chat", "还没有消息")}</td></tr>'}</tbody>
            </table>
          </div>
          <div class="st-more"><button class="btn btn-default" id="stMsgMore" data-store-more="messages">加载更多</button></div>
        </div>
      </div>
      <div class="card">
        <div class="card-header"><h3>{icon_svg('outbox', 16)} 投递记录</h3>
          <span class="st-total" id="stSendCount">最近 {len(sends)} 条</span></div>
        <div class="card-body">
          <div class="st-bar">
            <select class="st-sel" id="stSendStatus">
              <option value="">全部状态</option>
              <option value="failed">failed</option><option value="sent">sent</option>
              <option value="queued">queued</option>
            </select>
            <span class="st-hint">按段记录：哪一段由哪个通道发出</span>
          </div>
          <div class="table-wrapper st-wrap">
            <table class="el-table st-table">
              <thead><tr><th width="130">时间</th><th width="90">通道</th><th width="150">目标</th>
              <th width="90">状态</th><th>错误 / 片段</th></tr></thead>
              <tbody id="stSendBody">{srows or f'<tr><td colspan="5">{empty_state("outbox", "还没有发送记录")}</td></tr>'}</tbody>
            </table>
          </div>
          <div class="st-more"><button class="btn btn-default" id="stSendMore" data-store-more="sends">加载更多</button></div>
        </div>
      </div>""")


_PORTAL_STATE_TXT = {'running': '运行中', 'stopped': '已停止', 'starting': '启动中',
                      'stopping': '停止中', 'error': '运行出错', 'disabled': '已停用'}


def _portal(ctx):
    """账号总览：所有账号状态 + 启动/停止/重启（账号的增删改在「设置 → 账号」）。"""
    accts = [a for a in (ctx.get('portal_accounts') or []) if not a.get('disabled')]
    total = len(accts)
    running = sum(1 for a in accts if a.get('running'))
    bn = esc(str(ctx.get('bot_num') or ''))
    settings_href = f'/panel/?bot={bn}&page=settings'
    if not accts:
        return ('<div class="card"><div class="card-body">'
                '还没有可见的账号 —— 到 <a class="btn btn-default mini" href="' + settings_href + '">'
                '设置 → 账号</a> 里添加 / 管理账号。'
                '</div></div>')
    cards = []
    for a in accts:
        qq = str(a.get('qq') or a.get('num') or '')
        num = str(a.get('num') or qq)
        name = esc(a.get('name') or qq)
        st = str(a.get('state') or ('running' if a.get('running') else 'stopped'))
        run = bool(a.get('running'))
        tag = 'success' if run else ('danger' if st == 'error' else 'muted')
        state_txt = _PORTAL_STATE_TXT.get(st, st or '未知')
        mode = a.get('mode') or 'napcat'
        mode_label = a.get('mode_label') or mode
        plugins = a.get('plugins') or []
        err = a.get('error') or ''
        err_html = (f'<div class="k-meta" style="color:var(--color-danger)">{esc(err)}</div>'
                    if err else '')
        btns = []
        if not run:
            btns.append(f'<button class="btn btn-primary" data-portal-act="start" data-portal-qq="{esc(qq)}" '
                        f'data-portal-label="启动「{name}」">▶ 启动</button>')
        if run:
            btns.append(f'<button class="btn btn-default" data-portal-act="restart" data-portal-qq="{esc(qq)}" '
                        f'data-portal-label="重启「{name}」">🔄 重启</button>')
            btns.append(f'<button class="btn btn-default" data-portal-act="stop" data-portal-qq="{esc(qq)}" '
                        f'data-portal-label="停止「{name}」">⏹ 停止</button>')
        btns.append(f'<a class="btn btn-default" href="/panel/?bot={esc(num)}">进入该账号 →</a>')
        links = ''.join(
            f'<a class="btn btn-default" href="/panel/?bot={esc(num)}&page={page}">{label}</a>'
            for page, label in (('groups', '群聊管理'), ('logs', '运行日志'), ('config', '插件配置')))
        plugin_title = (f' title="插件：{esc("、".join(str(p) for p in plugins))}"' if plugins else '')
        cards.append(f"""
        <section class="dash-kpi" data-portal-card="{esc(num)}" data-portal-qq="{esc(qq)}" data-portal-name="{name}">
          <div class="k-top">{icon_svg('bot', 14)} {name}
            <span class="el-tag {tag}" style="margin-left:auto">{state_txt}</span></div>
          <div class="k-val">{state_txt}</div>
          <div class="k-meta"{plugin_title}>QQ {esc(qq)} · {esc(mode_label)} · 已配置插件 {len(plugins)} 个</div>
          <div class="k-meta">已运行 {fmt_uptime(a.get('uptime'))}</div>
          {err_html}
          <div class="k-foot" style="margin-top:auto">{''.join(btns)}</div>
          <div class="k-foot" style="margin-top:8px;padding-top:0">{links}</div>
        </section>""")
    return f"""
      <div class="dash-kpis" style="margin-bottom:14px">
        <section class="dash-kpi">
          <div class="k-top">{icon_svg('dashboard', 14)} 账号总览</div>
          <div class="k-val">{total}<span class="k-sub"> 个账号</span></div>
          <div class="k-meta">运行中 {running} · 已停止/异常 {total - running}</div>
          <div class="k-foot">
            <button class="btn btn-default" data-portal-restart-all title="依次重启下方全部可见账号">🔄 全部重启</button>
            <button class="btn btn-default" data-refresh>🔄 刷新</button>
          </div>
        </section>
      </div>
      <div class="dash-kpis">{''.join(cards)}</div>
      <div class="card"><div class="card-body" style="font-size:12px;color:var(--text-secondary)">
        在这里可以一次看到全部账号的状态并直接启动 / 停止 / 重启；「全部重启」会依次重启下方每个可见账号。
        账号的添加 / 编辑 / 停用 / 删除在 <a href="{settings_href}">设置 → 账号</a> 里。
      </div></div>"""


def _md_inline(s):
    import re as _re
    s = _re.sub(r'`([^`]+)`', r'<code>\1</code>', s)
    s = _re.sub(r'\*\*([^*]+)\*\*', r'<strong>\1</strong>', s)
    s = _re.sub(r'\[([^\]]+)\]\((https?://[^)\s]+)\)',
                r'<a href="\2" target="_blank" rel="noopener">\1</a>', s)
    return s


def _md_light(text):
    """极简 Markdown → HTML（标题 / 列表 / 代码块 / 引用 / 加粗 / 行内代码 / 链接）。
    先 html.escape 再替换，安全。给插件 README 用。"""
    import html as _h
    import re as _re
    s0 = _h.escape((text or '').strip())
    out = []
    in_code = False
    in_list = False

    def close_list():
        nonlocal in_list
        if in_list:
            out.append('</ul>')
            in_list = False

    for raw in s0.splitlines():
        line = raw.rstrip()
        st = line.strip()
        if st.startswith('```'):
            if in_code:
                out.append('</code></pre>')
                in_code = False
            else:
                close_list()
                out.append('<pre style="background:var(--bg-input);padding:10px;border-radius:8px;overflow:auto"><code>')
                in_code = True
            continue
        if in_code:
            out.append(line)
            continue
        if not st:
            close_list()
            continue
        m = _re.match(r'^(#{1,4})\s+(.+)$', st)
        if m:
            close_list()
            lvl = min(len(m.group(1)) + 1, 5)
            out.append(f'<h{lvl} style="margin:16px 0 8px">{_md_inline(m.group(2))}</h{lvl}>')
            continue
        m = _re.match(r'^[-*]\s+(.+)$', st)
        if m:
            if not in_list:
                out.append('<ul style="margin:6px 0;padding-left:22px">')
                in_list = True
            out.append('<li>' + _md_inline(m.group(1)) + '</li>')
            continue
        m = _re.match(r'^&gt;\s?(.*)$', st)
        if m:
            close_list()
            out.append('<div style="border-left:3px solid var(--border-color);padding:2px 10px;'
                       'color:var(--text-secondary)">' + _md_inline(m.group(1)) + '</div>')
            continue
        close_list()
        out.append('<p style="margin:6px 0;line-height:1.7">' + _md_inline(st) + '</p>')
    if in_list:
        out.append('</ul>')
    if in_code:
        out.append('</code></pre>')
    return '\n'.join(out)


def _plugin_info(ctx):
    """插件详情页：元数据 + 模块说明 + 配置项分组概览（只读）。"""
    info = ctx.get('plugin_info')
    if not info or not info.get('key'):
        return ('<div class="card"><div class="card-body">没有指定插件。'
                '请从「插件配置」的插件菜单进入。</div></div>')
    key = esc(info.get('key'))
    name = esc(info.get('name_cn') or info.get('key'))
    en = esc(info.get('name_en') or '')
    desc = esc(info.get('desc') or info.get('description') or '')
    readme = (info.get('readme') or '').strip()
    doc = (info.get('doc') or '').strip()
    groups = info.get('groups') or []
    if groups:
        gchips = ''.join(
            f'<div class="chip-btn" title="{esc("、".join(str(x) for x in (g.get("labels") or [])))}">'
            f'<span style="font-weight:600">{esc(g.get("name") or "其他")}</span>'
            f'<span style="font-size:11px;color:var(--text-secondary)"> {g.get("count") or 0} 项</span></div>'
            for g in groups)
        ghtml = ('<div style="display:flex;flex-wrap:wrap;gap:8px">' + gchips + '</div>')
    else:
        ghtml = '<div class="empty-state" style="padding:12px">该插件没有声明配置项（可在「插件配置 → JSON 原文」里直接编辑）。</div>'
    if readme:
        dochtml = _md_light(readme)
    elif doc:
        dochtml = ('<pre style="white-space:pre-wrap;word-break:break-word;font:inherit;'
                   'line-height:1.7;margin:0;color:var(--text-primary)">' + esc(doc) + '</pre>')
    else:
        dochtml = '<div class="empty-state" style="padding:12px">这个插件没有模块说明文档。</div>'
    return f"""
      <div class="card">
        <div class="card-header" style="display:flex;align-items:center;gap:10px;flex-wrap:wrap">
          <h3 style="margin:0">{icon_svg('plugin', 16)} {name}</h3>
          <span class="el-tag muted" style="font-weight:400">{en or key}</span>
          <span style="margin-left:auto;display:flex;gap:8px;flex-wrap:wrap">
            <button class="btn btn-primary" data-open="config" data-key="{key}">去配置</button>
            <button class="btn btn-default" data-nav="config">返回插件配置</button>
          </span>
        </div>
        <div class="card-body">
          <p style="margin:0 0 10px">{desc or '（没有描述）'}</p>
          <dl class="dash-dl">
            <div><dt>插件标识</dt><dd>{key}</dd></div>
            <div><dt>版本</dt><dd>{esc(info.get('version') or '-')}</dd></div>
            <div><dt>作者</dt><dd>{esc(info.get('author') or '-')}</dd></div>
            <div><dt>配置文件</dt><dd>{esc(info.get('config_file') or '-')}</dd></div>
            <div><dt>配置项</dt><dd>{info.get('field_count') or 0} 项 · {len(groups)} 个分组</dd></div>
            <div><dt>支持版本</dt><dd>{esc(' / '.join(info.get('supported_modes') or []) or '未声明')}</dd></div>
            <div><dt>所需能力</dt><dd>{esc(' / '.join(info.get('required_capabilities') or []) or '无特殊要求')}</dd></div>
          </dl>
        </div>
      </div>
      <div class="card"><div class="card-header"><h3>{icon_svg('book-open', 16)} 插件说明（README）</h3></div>
        <div class="card-body">{dochtml}</div></div>
      <div class="card"><div class="card-header"><h3>{icon_svg('settings', 16)} 配置项分组</h3></div>
        <div class="card-body">{ghtml}</div></div>"""


PAGES = {
    'portal': (_portal, '账号总览', []),
    'plugin_info': (_plugin_info, '插件详情', []),
    'dashboard': (_dashboard, '仪表盘', []),
    'manage': (_manage, '运行管理', []),
    'groups': (_groups, '群聊管理', []),
    'group': (_group_detail, '群聊详情', []),
    'config': (pp.config_page, '插件配置', ['save', 'save_restart']),
    'store': (_store, '消息库', []),
    'logs': (lambda ctx: pp.logs_page(ctx, '运行日志', 'runtime.log'), '运行日志', []),
    'napcat_logs': (lambda ctx: pp.logs_page(ctx, 'NapCat 容器日志', '', napcat=True), 'NapCat 日志', []),
    'settings': (_settings, '设置', ['save']),
}

ACTION_TITLES = {
    'groups': lambda ctx: f'群组开关（{len((ctx.get("toggles") or {}).get("groups") or [])} 个群 × '
                          f'{len((ctx.get("toggles") or {}).get("plugins") or [])} 个插件）',
    'config': lambda ctx: f'正在配置：{ctx.get("plugin_name") or ctx.get("plugin_key") or ""}',
    'settings': lambda ctx: f'设置：{ctx.get("settings_meta", {}).get("bot_name") or ctx.get("bot", {}).get("name") or ""}'
                            f'（{("AppID " if ctx.get("bot", {}).get("platform") == "qq_official" else "QQ ")}'
                            f'{ctx.get("settings_meta", {}).get("bot_qq") or ctx.get("bot", {}).get("qq") or "-"}）',
}


def render_page(page, ctx):
    """渲染一个页面的片段。返回给 /api/bot/<n>/ui/page/<page> 的 data 部分。"""
    h = ctx.get('_html')
    fn, title, actions = PAGES.get(page, PAGES['dashboard'])
    title = ctx.get('title_override') or title
    at = ACTION_TITLES.get(page)
    return {
        'page': page,
        'crumb': title,
        'html': fn(ctx),
        'actions': actions,
        'action_title': at(ctx) if at else (title if actions else ''),
        'generated_at': int(time.time()),
    }
