# NestBot

📦 基于 OneBot v11 的**可扩展 QQ 机器人框架**，预装 WordLib 词库插件 | [v1.1.0 发布说明](https://github.com/Bdlxx/nestbot/releases/tag/v1.1.0)

> **仓库改名（阶段 0）**：对外显示名 **NestBot**；两个仓库已改名为
> `Bdlxx/nestbot`（主仓）与 `Bdlxx/nestbot-Plugins`（插件仓），旧链接由 GitHub 自动重定向。
> **本版不改**代码包名 / import 名（`plugins.*`、`utils.*`）/ 配置目录 —— 下个大版本统一迁移；
> 想现在就写 NoneBot 插件的，用新增的 `nestbot` 包（与老插件体系并存）。
>
> **时间约定**：日志、面板、推送卡片、签到/结婚的"今天"一律按 **北京时间（UTC+8）**，
> 与服务器时区无关，统一走 `utils/timeutil.py`。

```bash
# 推荐：审计安装（下载 → 校验 sha256 → 看一遍 → 再执行）
curl -fsSLO https://github.com/Bdlxx/nestbot/releases/latest/download/install.sh
curl -fsSLO https://github.com/Bdlxx/nestbot/releases/latest/download/install.sh.sha256
sha256sum -c install.sh.sha256
less install.sh          # 先看一遍再跑
bash install.sh
```

```bash
# 快速安装（拉 master，不校验；只在你信任网络与仓库时用）
bash <(curl -s https://raw.githubusercontent.com/Bdlxx/nestbot/master/install.sh)
```

> 为什么有两种：快速那条拉的是 `master` 分支，内容随时变、也没有校验和，出了问题无法复现。
> 审计那条来自 **Release 固定版本** + `sha256` 校验，发布产物由 `脚本/release_install.sh` 生成。

---

## 🪟 Windows 一键启动

Windows 用户不需要敲命令：装好 **Python 3.12** 和 **NapCat** 后，**双击根目录的 `start.bat`**。
首次运行会向导式询问机器人 QQ / 主人 QQ / NapCat 地址，自动生成面板密钥与密码，然后同时启动机器人和网页面板并打开浏览器。
NapCat 用本仓库 Release 里的 [Windows 自包含包](https://github.com/Bdlxx/nestbot/releases/tag/napcat-4.18.38-windows)（官仓已停更，下载不到了）。
详见 **[docs/WINDOWS.md](docs/WINDOWS.md)**。

---

## 🚀 快速开始

从零部署一个机器人实例的完整流程（环境准备 → 部署 → 扫码登录 → 启动 → 开启插件 → Web 面板），
请查看 **[📖 使用教程 (USAGE.md)](USAGE.md)**。

快速上手只需两步：

```bash
# 1. 运行安装脚本（自动保存到 ~/napbot/）
#    审计安装见上面的"下载 + 校验 sha256"；这条是快速路径
bash <(curl -s https://raw.githubusercontent.com/Bdlxx/nestbot/master/install.sh)

# 2. 主菜单选 1 部署新实例 → 输入机器人 QQ → 按向导填写昵称和主人 QQ → 扫码登录 → 启动 Bot
```

> 部署时脚本会询问**机器人昵称**和**主人 QQ**（必填，多个逗号分隔），自动生成 `config.json`。

## 📋 目录

- [🚀 快速开始](#-快速开始)
- [🪟 Windows 一键启动](docs/WINDOWS.md)
- [📖 使用教程 (USAGE.md)](USAGE.md)
- [🔌 支持的协议](#-支持的协议)
- [🤖 内置 NoneBot 运行时](#-内置-nonebot-运行时阶段-2)
- [一键安装脚本](#-一键安装脚本-installsh)
- [Web 管理面板](#-web-管理面板)
- [插件开发 (SDK)](#-插件开发-sdk)
- [内置插件](#-内置插件)
- [项目结构](#-项目结构)

---

## 🔌 支持的协议

机器人通过 **OneBot v11** 标准与 [NapCat](https://napcat.napneko.icu/) 通信，遵循 OneBot v11 消息与事件规范。

### 传输方式

| 通道 | 说明 |
|------|------|
| **WebSocket（正向）** | 机器人作为客户端连接 NapCat（`WS_URL`），接收事件推送、下发 API 调用，为主通道 |
| **HTTP API** | NapCat 的 REST API（`NAPCAT_HTTP`），用于状态探测/管理面板等场景 |
| **QQ 开放平台官方机器人** | 另有一种实例不走 NapCat：`PLATFORM=qq_official` + `QQ_APP_ID/QQ_APP_SECRET`，由 `qqbot_main.py` + `platforms/qq_official.py` 直连官方 WS 网关与 REST（群 @ / 私聊 C2C）。老插件通过 OneBot 形状事件与发送桥复用 |

### 鉴权

- 所有请求携带 `access_token`（NapCat 配置一致）：WebSocket 以 URL 查询参数传入，HTTP 以查询参数/请求头传入
- 机器人配置见 `config.json` 的 `WS_URL` / `NAPCAT_HTTP` / `ACCESS_TOKEN`

### 事件类型（`post_type`）

- `message` —— 群聊/私聊消息（含 `text` / `image` / `video` / `file` / `at` / `forward` 等消息段）
- 携带 `echo` 字段的报文为 API 调用响应（非用户消息），由框架自动过滤

### 消息段支持

文字、图片、视频、文件、@、回复、语音（record）、**合并转发（forward / 聊天记录卡片）** 等；
合并转发通过 `send_group_forward_msg` 发送，支持自定义 `news` 外显（平台 / @作者 / 简介）。

### 官方机器人实例的绑定

官方平台只有 openid，首次使用需要在群里/私聊完成绑定：

- `绑定群号 <QQ群号>`：群主/管理员或把机器人拉进群的人发送
- `绑定QQ <你的QQ号>`：每个用户自己发送

未绑定时机器人会提醒并暂停处理普通消息；绑定后按 QQ 号/群号识别，签到、结婚、头像、面板群卡片等
按 QQ 号工作的功能恢复正常。`/我的绑定` 查看当前绑定，`/解绑QQ` / `/解绑群号` 可解除。

> 本部署的官方机器人实例所有指令统一以 `/` 开头（如 `/签到`、`/#状态`、`/开启AI对话`），
> 发 `/指令` 可获取完整列表；不带 `/` 的文本按普通聊天处理。

默认只有群里 **@ 机器人** 的消息会推给机器人；在手机 QQ 的群设置 → 机器人里把
「机器人可获取的群聊消息范围」改成「获取群内全部消息」后，`/` 指令可以不用 @ 直接发，
普通聊天也会进入插件链（普通模式仍只认 @/唤醒词，伪人模式按伪人规则接话）。

### 适配说明

- 框架只依赖 OneBot v11 的 WebSocket / HTTP 接口，NapCat 之外的 OneBot v11 实现（如 go-cqhttp 等）也可对接
- 机器人账号登录、二维码、状态等由 NapCat 负责，不在本仓库范围

---

## 🤖 内置 NoneBot 运行时（阶段 2）

**NoneBot 以内置库的方式跑在本框架自己的事件循环里**——不额外起进程，NapCat 也不用多连一条 WS。

```
NapCat ──WS──► main.py ──► 协议适配器 ──► NestEvent ──► 词库等老插件链
                                                        └► 内置 NoneBot（none 驱动）
                                                              └► 统一发送接口 send_message ──► WS
```

### 开启

在实例 `config.json` 里加：

```json
{
  "NESTBOT_ENABLED": true,
  "NESTBOT_PLUGINS_DIR": "nonebot_plugins",
  "NESTBOT_COMMAND_START": ["/"],
  "NESTBOT_SUPERUSERS": ["你的QQ"]
}
```

| 配置项 | 默认 | 说明 |
|---|---|---|
| `NESTBOT_ENABLED` | `false` | 必须显式为 true 才装配运行时；缺依赖时只打一行警告，老功能照常 |
| `NESTBOT_PLUGINS_DIR` | `nonebot_plugins` | 相对实例目录；必须是启动目录之内 |
| `NESTBOT_COMMAND_START` | `["/"]` | NoneBot 命令前缀 |
| `NESTBOT_SUPERUSERS` | 回落 `MASTER_QQ` | NoneBot 超级用户 |
| `NESTBOT_API_WHITELIST` | 内置常用查询 API | 走 NapCat HTTP 转接的 API 白名单 |

### 放 NoneBot 插件

把插件 `.py` 丢进 `<实例>/nonebot_plugins/` 即可（以 `_` 开头的会被跳过，可用来临时停用）。
实例的 `runtime.log` 里搜 `[NoneBot]` 看加载结果和异常。

**命令优先级**：老插件链先跑（字母序、首个返回 `True` 独占事件），没被处理的消息才注入 NoneBot；
主程序内建指令（`面板登录`、`命令表`、`#状态`）在更前面，NoneBot 插件不会抢到。

### 开发/测试

```bash
pip3 install -r requirements.txt
python3 -m unittest tests.test_nestbot_embed -v    # 无需 NapCat，用 RecordingTransport
```

内置 NoneBot 用 **none 驱动**，不会监听端口；发送一律经 `nestbot.transport.send_message`。

---

## 📦 一键安装脚本 (`install.sh`)

交互式 TUI 菜单（基于 whiptail），支持多实例独立部署。

### 主菜单

```
1. 📦 部署新实例
2. 🗂  实例管理
3. 🔗 后续设置
Q. 🚪 退出
```

### 部署新实例

为每个 QQ 号创建完全独立的运行环境。输入 QQ 号作为标识，自动创建独立容器 `napcat_{QQ}` 和项目目录 `instances/{QQ}`（位于脚本目录下，以 QQ 号命名）。

### 实例管理

扫描所有已部署实例，支持启停容器、扫码登录、Bot 管理、日志查看、**更新插件**（从插件仓库拉取最新插件）、卸载。

### 后续设置

- `napbot` 全局命令安装
- Web 面板 systemd 服务（公网访问开关、端口自定义）

---

## 🌐 Web 管理面板

基于 Flask，仿 Guoba-Plugin 风格，浅色/深色双主题。

| 页面 | 功能 |
|------|------|
| 📊 **仪表盘** | Bot / NapCat 状态指标卡，快捷操作，系统信息 |
| 🛠️ **运行管理** | Bot 启停，NapCat 二维码查看 |
| ⚙️ **插件配置** | 显示所有已安装插件列表，中英文名显示，表单配置 |
| 👥 **群组开关** | 表格化开关矩阵（行=群号×列=插件名），全选批量操作 |
| 📋 **运行日志** | 彩色日志查看器 |

### 启动

```bash
# 默认 http://127.0.0.1:8080
python web/api.py

# 公网访问
python web/api.py --host 0.0.0.0 --port 8080

# 单实例模式
python web/api.py --bot-dir instances/123456 --bot-name Bot --bot-qq 123456789
```

### 安全

- MD5 密码存储，登录限流（5 次失败冻结 15 分钟）
- CSRF 防护，会话 24 小时过期
- 密码管理：`bash set_password.sh <名称> <密码>`

---

## 🔌 插件开发 (SDK)

### 两端通用 SDK（建议新插件用它写）

新插件建议用 **AsterCore 仓库里的单文件 SDK** —— 同一份插件代码在 Linux 与 Windows 两端都能跑：

- 位置：`AsterCore` 仓库 → `plugin-sdk/python/`
- `nap_sdk.py`：契约与本文档一致（模块级 `handle(event)` + `utils.*`），额外提供三样糖 ——
  规则匹配、**配置三段**（一次声明，Linux WebUI 与 Windows 面板都出表单）、离线自测与
  **可移植性检查**（`sdk.check()` 会抓 `import astercore` / 类 ctx / 硬编码 data 路径）
- 脚手架：`python plugin-sdk/python/new_plugin.py my_plugin --dir plugins`
- 指南与示例：`plugin-sdk/python/README.md` · `plugin-sdk/python/example_plugin.py`

本仓 `utils/` 的 **8 个子模块**（`api` / `config` / `log` / `ws` / `plugin_toggle` /
`command_registry` / `command_table` / `http_client`）是这套 SDK 的**契约本体**；
`tests/test_legacy_compat.py::UtilsSdkSurfaceTest` 把这 8 个名字**钉成守卫**（少一个 CI 就红），
并会真跑一次本地 HTTP（GET 带参 / POST JSON / 连不上→`HttpError`）与命令表生成。

> 易语言 SDK（`plugin-sdk/eyuyan/`）是 **Windows 专用**（编成 DLL 给原生插件加载器用），Linux 端不适用。



框架采用**动态加载**插件架构：主程序启动时扫描 `plugins/` 目录，凡导出 `handle()` 函数的
`.py` 文件都会自动加载（无需手动注册，Web 面板同样自动识别）。

> 插件已拆分到独立仓库 [nestbot-Plugins](https://github.com/Bdlxx/nestbot-Plugins)，
> `install.sh` 部署/更新实例时自动从该仓库拉取插件到 `plugins/` 目录。本仓库仅内置核心词库插件。

### SDK 规范

```python
# plugins/my_plugin.py

# ========== 插件元数据 ==========
__plugin_name_cn__ = "我的插件"      # 中文名称（WebUI 显示用）
__plugin_name_en__ = "my_plugin"     # 英文标识（需与文件名一致）
__plugin_version__ = "1.0.0"
__plugin_desc__  = "功能描述"
__plugin_author__ = "作者名"
# ===============================

from utils.api import send_message

def handle(event: dict) -> bool:
    if event.get("raw_message", "").strip() == "ping":
        send_message(event, "pong")
        return True
    return False
```

### 事件结构

| 字段 | 说明 | 示例 |
|------|------|------|
| `post_type` | 事件类型 | `"message"` |
| `message_type` | 消息类型 | `"group"` / `"private"` |
| `raw_message` | 原始文本 | `"签到"` |
| `user_id` | 发送者 QQ | `123456789` |
| `group_id` | 群号 | `957918829` |
| `message` | 消息段数组 | `[{"type":"text","data":{...}}]` |

### 常用 API

```python
from utils.api import send_message, http_get

send_message(event, "你好！")  # 回复消息
send_message(event, [          # 图文混排
    {"type": "text", "data": {"text": "看："}},
    {"type": "image", "data": {"file": "http://..."}},
])
members = http_get("get_group_member_list", {"group_id": 123456})  # HTTP API
```

### 分群开关

```python
from utils.plugin_toggle import is_enabled, set_enabled

if event.get("message_type") == "group" and not is_enabled(gid, "my_plugin"):
    return False
set_enabled(gid, "my_plugin", True)  # 开关命令
```

### 配置模式

使用独立 JSON 配置文件，WebUI 自动读取并生成表单：

```python
CFG_FILE = os.path.join("data", "my_plugin_config.json")

def cmd(k, default=None):
    return _load().get("commands", {}).get(k, default)

def setting(k, default=None):
    v = _load().get("settings", {}).get(k)
    return v if v is not None else default
```

WebUI 自动识别 `commands`（文本）、`settings`（开关/数字）、`messages`（文本域）。

---

## 📖 插件

### 内置插件：词库 (wordlib)

关键词匹配回复、签到好感度、自定义昵称、点赞、转码。（随主仓库发布）

| 命令 | 说明 |
|------|------|
| `{bot}跟我学` | 添加词条 |
| `{bot}忘掉` | 删除词条 |
| `{bot}回忆一下` | 查询词条 |
| `签到` | 每日签到 |
| `签到排行` | 排行榜 |
| `开启/关闭词库` | 分群开关 |

> 命令和回复模板可在 `data/wordlib_config.json` 自定义。
> 变量参考详见 [VARIABLES.md](VARIABLES.md)。

### 插件仓库插件（install.sh 自动安装）

以下插件由 [nestbot-Plugins](https://github.com/Bdlxx/nestbot-Plugins) 提供，
部署实例时 `install.sh` 自动拉取；更新用「实例管理 → 更新插件」：

| 插件 | 功能 |
|------|------|
| **结婚插件** (marry) | 群内每日结婚/离婚系统，支持成功率和冷却配置 |
| **JM下载** (jm_downloader) | `jm <车号>` 下载禁漫本子并合并为 PDF 分享；`jm详情 <车号>` 查看元信息；自动更新 jmcomic 库（配合 `jm_worker.py` 子进程） |
| **伪人插件** (pseudo_persona) | AI 对话回复，支持 GLM 和 Gemini 双模型切换 |
| **视频解析** (video_parser) | 自动检测群内视频链接并解析去水印，支持抖音、哔哩哔哩、快手、小红书、TikTok |

> 新插件开发完成后 push 到插件仓库，即可通过「更新插件」分发到所有实例。

---

## 📁 项目结构

```
├── install.sh              # 一键安装管理脚本（含插件仓库拉取）
├── set_password.sh         # Web面板密码管理工具
├── watchdog.py             # 看门狗进程（监听「重启」命令）
├── main.py                 # SDK 框架入口（OneBot v11 / NapCat）
├── qqbot_main.py           # QQ 开放平台官方机器人实例入口（不使用 NapCat）
├── platforms/              # 平台接入层（qq_official：官方 WS/REST + OneBot 形状转换）
├── config.json             # 机器人配置（gitignored）
├── plugins/                # 插件目录（动态加载）
│   ├── wordlib.py          # 词库插件（内置）
│   └── README.md           # 插件说明（其余插件由 install.sh 从插件仓库拉取）
├── utils/                  # SDK 工具库
│   ├── api.py              # 消息发送 / 合并转发 / HTTP API
│   ├── config.py           # 配置读取
│   ├── ws.py               # WebSocket 全局引用
│   ├── http_client.py      # HTTP 客户端封装
│   ├── plugin_toggle.py    # 分群开关 + 插件元数据（自动扫描插件目录）
│   └── command_table.py    # 命令表生成
├── nestbot/                # 新增：核心抽象 + 内置 NoneBot 运行时（阶段 1/2）
│   ├── events.py           # NestEvent（统一内部事件）
│   ├── transport.py        # 统一发送接口 send_message
│   ├── adapters/           # 协议适配器注册表（当前 OneBot v11）
│   └── runtime.py          # 后台事件循环 + 线程安全注入
├── requirements.txt        # 依赖（含 nonebot2 / nonebot-adapter-onebot）
├── nonebot_plugins/        # 实例里的 NoneBot 插件目录（install.sh 自动创建）
├── templates/              # NapCat 配置模板
├── web/                    # Web 管理面板（Flask, 8080）
├── data/                   # 运行数据（gitignored）
├── README.md
├── VARIABLES.md            # 变量参考
└── CLAUDE.md               # 开发指引
```
