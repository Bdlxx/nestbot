# 本地开发环境迁移手册（Windows 11 + WSL2）

这个包是服务器上 `/root/botnest` 的**可运行快照**：代码（含未提交改动）、插件源码、一个模板实例、本地启动脚本。
目标是在你自己的 Windows 电脑上**跑起面板 + bot + NapCat**，用一个**测试 QQ**登录，不再依赖服务器。

> ⚠️ 两件事先说在前面
> 1. **不要用生产 QQ 登录本地 NapCat**。同一个 QQ 同时只能有一个客户端在线，本地登录会把服务器上的依星/羽笙踢下线。
> 2. 包里的 `private/` 目录含服务器真实凭据（config.json、CLAUDE.md 里的运维记录），**只放在本机，别上传网盘/GitHub**。

---

## 0. 包里有什么

```
botnest/
├── main.py / main_legacy.py / qqbot_main*.py   入口
├── core/ delivery/ transports/ platforms/      P0~P5 架构（服务器工作区版本，未推 GitHub）
├── utils/ web/ plugins/ tests/ 脚本/ ...        面板、插件、测试、运维脚本
├── .plugin-src/                                插件仓库（含未推送的提交）
├── template_instance/                          模板实例（插件/表情包/配置，无 venv/napcat）
├── data/                                       共享资产（cookies、状态图）
├── dev/                                        初始化/启动/停止/状态脚本 + 本手册
└── private/                                    含密钥的参考文件（勿外传）
```

没有带的东西（到了本地按需重建，见 §10）：

| 内容 | 服务器体积 | 处理 |
|---|---|---|
| 各实例 `venv/` | 116M×3 | 本地重建（§4） |
| NapCat 图片缓存 `napcat/` | 4.0G | 不带，新登录态重新下载 |
| `data/msgstore.db` | 367M | 不带，本地新建空库 |
| `data/jm_downloads`、`jm_pdf` | 1.4G | 不带 |
| `tts-venv/` + TTS 模型 | 275M | 不带，默认关语音（§10.2） |
| `.git/` | 1.3G | 不带；本地要版本管理就自己 `git init` |
| `.scratch/`、`.ssh-keys/`、`.npm-*` | 1.4G+ | 不带（SSH 密钥不带，本地不需要推服务器仓库） |

---

## 1. 装 WSL2 + Ubuntu 24.04（Windows 11）

在 **PowerShell（管理员）**：

```powershell
wsl --install -d Ubuntu-24.04
wsl --set-default-version 2
```

装完重启，首次启动按提示设 Linux 用户名/密码。之后所有命令都在 **Ubuntu 终端**里执行（不是 PowerShell）。

确认版本：

```bash
cat /etc/os-release | head -2        # 应为 Ubuntu 24.04
python3 --version                    # 应为 3.12.x（和服务器一致）
```

> WSL2 默认把 Linux 文件放在 `\\wsl$\Ubuntu-24.04\home\<你>\...`。
> **把代码放在 WSL 自己的文件系统里**（`~/botnest`），不要放在 `/mnt/c/...`，否则文件 IO 极慢、权限也容易出问题。

---

## 2. 装基础工具

```bash
sudo apt update
sudo apt install -y python3-venv python3-pip screen curl ffmpeg unzip
```

- `screen`：面板通过 screen 会话启动/停止 bot，必须有。
- `ffmpeg`：视频解析插件要用。
- `python3-venv`：建虚拟环境。

---

## 3. 装 Docker + NapCat 运行环境

### 3.1 推荐：在 WSL 里直接装 Docker Engine

bot 和 NapCat 都在同一个 Linux 网络里，`127.0.0.1:3000/3001` 直接通，这是最省事、最接近服务器的做法。

```bash
curl -fsSL https://get.docker.com | sudo sh
sudo usermod -aG docker $USER
```

**关掉这个终端重开**（让 docker 组生效），然后：

```bash
sudo service docker start
docker run --rm hello-world
```

> WSL 没开 systemd 时用 `sudo service docker start`；开了 systemd 就用 `sudo systemctl start docker`。
> 每次重启电脑后 Docker 不会自动起，先执行一次 `sudo service docker start`。

### 3.2 如果你已经装了 Docker Desktop（备选，不推荐）

Docker Desktop 的容器跑在单独的 `docker-desktop` 发行版里，端口发布在 **Windows 侧**。
WSL 里的 bot 用 `127.0.0.1:3000` **连不到**容器，需要改成 Windows 主机 IP：

```bash
HOST_IP=$(ip route show default | awk '{print $3}')
echo $HOST_IP        # 例如 172.29.240.1
```

然后：

1. 容器不要绑 `127.0.0.1`，改成 `-p 3000:3000 -p 3001:3001 -p 6099:6099`（setup.sh 里可改）；
2. 把实例 `config.json` 的 `NAPCAT_HTTP` 改成 `http://$HOST_IP:3000`，
   `WS_URL` 改成 `ws://$HOST_IP:3001/?access_token=...`；
3. `脚本/registry/<QQ>.sh` 的 `INST_HTTP` / `INST_WS` 同步改。

如果 `$HOST_IP` 连不通，就退回 3.1 装 WSL 内 Docker Engine——**不要在这上面耗时间**。

### 3.3 拉 NapCat 镜像

`setup.sh` 默认用国内镜像源：

```
docker.1ms.run/mlikiowa/napcat-docker:latest
```

拉不动就换：

```bash
NAPCAT_IMAGE=docker.xuanyuan.me/mlikiowa/napcat-docker:latest bash dev/setup.sh ...
```

---

## 4. 解压 + 初始化

把 tar 包传到 WSL（在 **Windows PowerShell** 里）：

```powershell
# 假设包在 D:\下载\botnest-dev-xxxx.tar.gz
wsl -d Ubuntu-24.04 -- bash -lc "mkdir -p ~ && tar -xzf /mnt/d/下载/botnest-dev-xxxx.tar.gz -C ~"
```

或者先 `explorer.exe .` 打开目录再拖进 WSL 的 `\\wsl$\...`（不推荐，慢）。

初始化一个测试实例：

```bash
cd ~/botnest
bash dev/setup.sh <测试QQ> <机器人昵称> <主人QQ>
# 例：bash dev/setup.sh 100012345 测试机 2840771765
```

它会做这些事：

1. 检查 Python/screen/docker；
2. 从 `template_instance/` 复制出 `~/botnest/<测试QQ>/`，并从代码根同步 `main.py`、`core/`、`delivery/`、`transports/`、`platforms/`、`db/`、`utils/`；
3. 生成 `config.json` 和 NapCat 的 `onebot11_<QQ>.json`（HTTP/WS 令牌随机，两边自动对齐）；
4. 写 `脚本/registry/<QQ>.sh`（面板靠它发现实例）；
5. 建 `~/botnest/.venv` 并安装依赖（首次约 1~3 分钟）；
6. 写 `/etc/mybot-panel/config.json`（面板密码，默认 `botnest`，可用 `PANEL_PASSWORD=xxx` 改）；
7. `docker run` 起 NapCat 容器 `napcat-dev`，端口 `127.0.0.1:3000/3001/6099`。

可选参数：`--skip-docker`、`--skip-pip`、`--skip-panel-auth`。

---

## 5. 启动

```bash
bash dev/dev-up.sh
```

输出里会给你：

- 面板：<http://localhost:8080>
- 面板密码：`botnest`（或你设置的）
- NapCat WebUI：<http://localhost:6099>（平时不用开）

想看状态：`bash dev/status.sh`

---

## 6. 扫码登录 NapCat（首次必须）

1. 浏览器打开 <http://localhost:8080>，用密码登录；
2. 进入实例（卡片上会显示你的测试 QQ / 昵称）；
3. 仪表盘找「查看二维码」（或 NapCat 状态卡里的按钮）——面板会 `docker exec` 读出容器里的二维码；
4. 用**测试 QQ 的手机客户端**扫码，确认登录；
5. 面板显示 NapCat 在线、bot 日志出现 `WebSocket 连接成功` 即成功。

> 二维码不显示时：
> ```bash
> docker logs --tail 50 napcat-dev
> docker exec napcat-dev ls -l /app/napcat/cache/qrcode.png
> ```
> 二维码 2 分钟过期，过期后刷新面板重新取。

> 扫码前 bot 可能反复重连报错，属正常；登录成功后自动恢复。

---

## 7. 日常使用

```bash
bash dev/dev-up.sh        # 启动（NapCat + bot + 面板）
bash dev/status.sh        # 看状态
bash dev/dev-down.sh      # 停面板和 bot，保留 NapCat（登录态不丢）
bash dev/dev-down.sh --all  # 连 NapCat 一起停
```

面板上也可以直接「启动 / 停止 / 重启」bot——它和 `dev-up.sh` 用的是同一个 screen 会话，不会重复起进程。

---

## 8. 改代码 → 生效

代码根（`~/botnest/main.py`、`core/` 等）是**源码**；实例目录里是**运行副本**。
和服务器一样，改完要同步再重启：

```bash
cd ~/botnest
python3 脚本/deploy_code.py          # 把核心代码同步到实例
```

然后面板里点「重启」，或：

```bash
bash dev/dev-down.sh && bash dev/dev-up.sh
```

只改 `web/`（面板）不用同步实例，重启面板即可：

```bash
bash dev/dev-down.sh && bash dev/dev-up.sh
```

> 注意：`utils/group_status.py`、`utils/textcmd.py` 现在会被 `deploy_code.py` 同步；
> 但 `plugins/` 不在同步范围——插件改动直接改实例目录（或从 `.plugin-src` 拷），
> 这是服务器上的既有约定，别指望 `deploy_code.py` 帮你带插件。

---

## 9. 跑测试

```bash
cd ~/botnest
.venv/bin/python -m unittest discover -s tests -v
```

服务器上是 284 项全过；本地如果个别用例依赖服务器路径/外部网络，会失败或跳过，属预期。
重点看 `test_transports`、`test_p2_core`、`test_delivery`、`test_store` 这几组。

---

## 10. 可选组件（先不装也能跑）

### 10.1 联网搜索（SearXNG）

AI 对话的本地搜索后端，不装则 `web_search_enabled` 保持关闭即可。

```bash
cd ~/botnest
docker run -d --name searxng --restart unless-stopped \
  -p 127.0.0.1:8888:8080 \
  -v "$PWD/searxng/config:/etc/searxng" \
  ghcr.io/searxng/searxng:latest
```

### 10.2 语音（piper / edge）

模板实例里已把 `persona_config.json` 的 `tts_enabled` 设为 `false`，避免启动报错。
要开语音：

- edge 后端：在实例 venv 里装 `edge-tts`（或按插件配置说明）；
- piper 后端：重建 `tts-venv`、下载 `zh_CN-huayan-medium.onnx`，再把 `tts_python` / `tts_model` 指到本地路径。

服务器上的 `tts-venv` 和模型没打进包，别直接拷（shebang 和路径都是旧机器的）。

### 10.3 Node 解析服务（可选）

`template_instance/server/` 只带了 `package.json` 和 `parse_server.js`，没带 25M 的 `node_modules`：

```bash
cd ~/botnest/<QQ>/server && npm ci
```

不用这个功能可以完全忽略。

### 10.4 systemd 托管（可选）

WSL 默认没开 systemd。想要和服务器一样用 systemd 管 bot：
在 `/etc/wsl.conf` 加 `[boot]\nsystemd=true`，`wsl --shutdown` 后重进，
再参考 `ops/systemd/` 里的单元自己改路径（本地实例名、`ASTERCORE_HOME`）。
**一般不需要**，screen 方式足够开发用。

---

## 11. 和服务器共存的红线

| 事项 | 规则 |
|---|---|
| QQ 账号 | 本地只能用**测试 QQ**。生产 QQ（740979632 / 2551736206 / 1831879435）绝对不能本地登录 |
| 官方机器人 AppID | 本地 `TRANSPORTS=["napcat"]`，**不接官方通道**。同一个 AppID 两边同时连会互相抢会话/重复收消息 |
| 域名/反代 | 本地 `PANEL_PUBLIC_URL=http://127.0.0.1:8080`。服务器上的 nginx/Cloudflare/证书**不在这个包里**，也不需要 |
| 数据库 | 本地是空库；不要 rsync 服务器的 `msgstore.db`（367M 且会与本地写入冲突） |
| 配置 | 本地 `config.json` 是 setup 新生成的（随机令牌）。`private/config.server-740979632.json` 只作参考，直接拷会连到服务器 NapCat 端口/生产账号 |

---

## 12. 从服务器再拿一次 / 同步回去

**再打一个包**（服务器上）：

```bash
cd /root/botnest
bash ops/migrate-dev/pack.sh
# 输出 /root/botnest/botnest-dev-<日期>.tar.gz
```

**只同步代码改动**（服务器 → 本地，反向同理），rsync 白名单：

```bash
rsync -av --exclude='__pycache__' --exclude='*.pyc' \
  user@server:/root/botnest/{main.py,core,delivery,transports,platforms,utils,web,plugins,tests,脚本} \
  ~/botnest/
```

不要把 `config.json`、`data/`、`venv/`、`napcat/` 放进 rsync。

---

## 13. 常见问题

**面板打不开 / HTTP 000**
```bash
tail -30 ~/botnest/logs/panel.log
ss -ltnp | grep 8080
```
多半是 8080 被 Windows 其他程序占了：`bash dev/dev-up.sh` 里改 `--port 8081`。

**bot 日志 `WebSocket 连接失败` / 一直重连**
- NapCat 没起来：`docker ps` 看 `napcat-dev`；
- 令牌不一致：对比实例 `config.json` 的 `ACCESS_TOKEN` / `WS_URL` 与 `<QQ>/napcat/config/onebot11_<QQ>.json`；
- Docker Desktop 端口问题：见 §3.2。

**面板里 NapCat 显示离线**
- 没扫码登录（正常，先扫码）；
- `docker logs --tail 100 napcat-dev` 看协议端报错；
- 测试 QQ 被风控/冻结，换号。

**`screen: command not found`** → `sudo apt install -y screen`。

**`ModuleNotFoundError: No module named 'core'`**
实例目录不完整：重新跑 `python3 脚本/deploy_code.py`，或从模板重建实例。

**二维码一直不更新**
NapCat 容器时钟/网络异常：`docker restart napcat-dev`，再重新取二维码。

**改了插件不生效**
插件是实例目录里的副本；改完必须重启 bot（`bash dev/dev-down.sh && bash dev/dev-up.sh`）。
面板保存配置走 SIGUSR1 热重载，不需要重启。

**WSL 占内存太大**
在 Windows 用户目录建 `C:\Users\<你>\.wslconfig`：
```ini
[wsl2]
memory=4GB
processors=4
```
然后 PowerShell `wsl --shutdown` 重进。
