# Windows 启动与使用

> 适用于 Windows 10/11 x64 + Python 3.12（64 位）+ 一个可用的 NapCat（OneBot v11）。
> 不需要命令行：**双击仓库根目录的 `start.bat`** 即可。

## 一、准备

1. **Python 3.12**：从 <https://www.python.org/downloads/> 安装，安装时勾选 **Add python.exe to PATH**。
   装好后可在 cmd 里验证 `py -3 --version`。
2. **NapCat**（协议端，单独运行）：启动后给它配好 OneBot v11 的 **WebSocket 服务器** 和 **HTTP 服务器**，记下：
   - WebSocket 地址，默认 `ws://127.0.0.1:3001/`
   - HTTP 地址，默认 `http://127.0.0.1:3000`
   - `access_token`（如果有）
3. **本仓库**：`git clone` 或下载 zip 解压到任意目录（路径不要带空格更好）。

## NapCat 下载（本仓库 Release）

上游 NapCatQQ 仓库已停更清仓、官方 release 下不到了。本仓库 Release 放了一份实测可用的 Windows 自包含包（免装 QQ）：

- Release 页：<https://github.com/Bdlxx/nestbot/releases/tag/napcat-4.18.38-windows>
- 资产：`NapCat-4.18.38-Windows.zip`（约 118 MB）
- sha256：`8cfef940043783afcadd9305307b7a4c0cdc29f840f6fb26e81c40b54a203f46`

解压后按里面的 `使用说明.txt` 做：双击 `napcat.bat` → 手机 QQ 扫码登录 → 在 `napcat\config` 里放 `onebot11_<你的QQ>.json`
（包里有 `onebot11.示例.json` 模板，改里面的 token）→ 重启 napcat → 再回来看下面「二、双击启动」。

## 二、双击启动

双击仓库根目录的 **`start.bat`**。它会：

1. 检查依赖（缺了会 `pip install -r requirements.txt`）；
2. 生成 `data/panel_auth.json`：面板 `secret_key` + **一个随机面板密码**（只在第一次打印，请记下来）；
3. 同时启动两个进程：`main_multi.py`（机器人，0 账号也常驻，等网页里添加）和 `web/api.py`（网页面板）；
4. 自动打开**带一次性 token 的本地链接**（`http://127.0.0.1:8080/#t=...`）→ 免密直接进面板
   （每次启动新发，用完即废；面板密码仍打印在窗口里，作远程登录用）。

**第一次（还没有账号）**：登录后到「**设置 → 账号**」填「＋ 添加账号」表单：
机器人 QQ / 昵称 / 主人 QQ（必填）、**登录模式**（普通版 NapCat / 双端 / 纯官方版）、
NapCat WebSocket / HTTP（默认值已预填）、access_token（默认空，可留空）；
官方版还要 QQ_APP_ID / QQ_APP_SECRET。保存后 → 主程序自动拉起这个账号（**新账号默认不加载任何插件**）。

然后：
- 在面板的「**群聊管理**」里给要用的群打开插件开关（**默认所有插件在群里都是关的**）；
- 在「插件配置」里改各项配置（顶部按大类 Tab 分组）；
- 账号管理（添加 / 编辑 / 停用 / 删除）在「**设置 → 账号**」（账号总览只显示状态 + 启停）；左上角账号弹层只用于切换账号。
- 设置页顶部有分组（全部｜接入｜权限｜面板安全｜调试发送｜账号）；「面板安全」可改面板密码。
- 「面板安全」还可：**本机免密**（127.0.0.1 直接进，远程仍要密码）、**记住这台设备 30 天**、查看**登录记录 / 访问日志**、撤销已记住设备；登录成功会给主人 QQ 发一条私聊通知。
- 首次登录会弹「设置面板密码」：可改成自己的密码，或点「继续用默认密码」。

## 三、停止 / 再次启动

- **停止**：在启动窗口按 `Ctrl+C`，机器人 + 面板一起停。
- **再次启动**：再双击 `start.bat`（账号、密码、配置都已经保存）。
- 常用参数（可在 cmd 里给 start.bat 传；**PowerShell 里要写 `\.\start.bat`**，`--password` 后面要跟新密码）：
  - `--port 8081`：面板换端口
  - `--password xxx`：重设面板密码
  - `--root <目录>`：数据根目录（默认仓库根）
  - `--no-browser`：不自动开浏览器
  - `--no-bot` / `--no-panel`：只起面板 / 只起机器人

## 四、文件都在哪

| 路径 | 内容 |
|---|---|
| `accounts/<QQ>/config.json` | 账号配置（BOT_QQ / BOT_NAME / MASTER_QQ / WS_URL / ACCESS_TOKEN / NAPCAT_HTTP / PLUGINS…） |
| `accounts/<QQ>/data/` | 该账号的数据（插件配置、消息库等） |
| `data/panel_auth.json` | 面板 secret_key + 登录口令的 PBKDF2 哈希 |
| `plugins/` | 共享插件（`.py` + `docs/plugins/*.md`） |
| `脚本/windows_start.py` | 启动器本体（依赖检查 / 起进程 / 本地免密 token 链接） |

## 五、手动启动（等价于 start.bat）

```bat
cd /d D:\Bdlxx\botnest
set PYTHONPATH=%CD%\.deps;%CD%
set ASTERCORE_HOME=%CD%
.venv\Scripts\python.exe main_multi.py --root .
.venv\Scripts\python.exe web\api.py --host 127.0.0.1 --port 8080
```

（两个窗口分别跑；用启动器则是一条龙。）

## 六、常见问题

- **找不到 Python**：装 Python 时勾选 Add to PATH；或装好后重开窗口。
- **面板拒绝启动（缺 secret_key）**：删掉 `data/panel_auth.json` 再运行 `start.bat`，会重新生成（并打印新密码）。
- **端口 8080 被占用**：`start.bat --port 8081`。
- **日志里 `WebSocket 连接成功，等待事件...` 才算连上 NapCat**；连不上检查 `WS_URL`/`access_token` 与 NapCat 是否在跑。
- **群里发消息没反应**：先确认账号在群、插件在「群聊管理」里给该群打开了（默认全关）。
- **想改机器人 QQ / 主人**：到「设置 → 账号」点该账号的「✏️ 编辑」（QQ 不可改，要换就删除重建）。
- **面板密码忘了**：`start.bat --password 新密码`（重新写入口令）。
