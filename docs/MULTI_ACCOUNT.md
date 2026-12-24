# 单进程多账号（`accounts/<QQ>` 布局）

> `main_multi.py` 一个进程同时跑多个 QQ 账号 —— 当前线上部署（`mybot-all.service`）就是这个布局。
> 旧的「一个账号一个实例目录」（`instances/<QQ>`，`main.py` + `install.sh`）仍保留，两种布局不混用。

## 目录

```
<root>/
├── main_multi.py                 # 单进程多账号入口
├── accounts/<QQ>/
│   ├── config.json               # 该账号的配置
│   ├── data/                     # 该账号的数据（插件配置、消息库…）
│   └── venv/                     # （可选）该账号的独立 venv
├── plugins/                      # 共享插件（所有账号共用一份代码）
├── data/account_ctl.sock         # 账号级控制口（Windows 自动改 127.0.0.1 端口 + .port 文件）
└── ops/systemd/mybot-all.service
```

## 配置

`accounts/<QQ>/config.json` 与旧版字段一致（`BOT_QQ` / `BOT_NAME` / `MASTER_QQ` / `NAPCAT_HTTP` /
`ACCESS_TOKEN` / `WS_URL` / `NAPCAT_CACHE_HOST` …），另有：

- **`PLUGINS`**：该账号加载哪些插件（字符串列表，按 `plugins/<name>.py` 的模块名）。
  **缺省 = `plugins/` 下全部 `.py`**。线上三账号各自的白名单不同（依星 dual 带 haruka 等）。
- **`RETIRED: true`**：面板跳过这个账号。
- 插件的数据按账号分目录：`accounts/<QQ>/data/`（插件里用 `utils.paths.data_dir()`，不要裸写相对 `data/`）。

## 启动

```bash
python3 main_multi.py                        # 用默认 root（= 代码根）
python3 main_multi.py --root /root/botnest   # 指定数据根
python3 main_multi.py --accounts 740979632 2551736206   # 只起这几个
python3 main_multi.py --no-ctl               # 不起账号控制口
```

systemd：`ops/systemd/mybot-all.service`（`ExecStart=/usr/bin/python3 /root/botnest/main_multi.py`）。

## 账号级控制

```bash
python3 脚本/accountctl.py list
python3 脚本/accountctl.py status  740979632
python3 脚本/accountctl.py start|stop|restart|reload  740979632
python3 脚本/accountctl.py reload_all
```

控制口是 `<root>/data/account_ctl.sock`（JSON 行协议）。**Windows** 没有 AF_UNIX 时自动改用
127.0.0.1 临时端口，端口号写到 `<root>/data/account_ctl.sock.port`。

## 从旧布局迁移

```bash
python3 脚本/migrate_multi_accounts.py                  # dry-run：只打印计划
python3 脚本/migrate_multi_accounts.py --apply          # 执行迁移
python3 脚本/migrate_multi_accounts.py --apply --cleanup  # 再删掉 accounts/<QQ>/ 里剩下的旧代码副本
```

- `config.json` / `data/` / `venv/` 搬到 `accounts/<QQ>/`；插件合入共享 `plugins/`（union），
  并把该账号原来 `plugins/` 下的插件名写进 `config.json` 的 `PLUGINS` 白名单
- `napcat/` **不搬**（docker 按绝对路径挂载）；`NAPCAT_CACHE_HOST` 不动
- 不改 systemd：按 `ops/systemd/mybot-all.service` 手动切换（旧 `mybot-bot-<QQ>` 单元保留可回滚）

## 面板

- **账号总览**（`page=portal`）：每个账号一张卡，可启停/重启/全部重启，并带 群聊/日志/配置 快捷链接。
- 每个插件配置页的字段来自 `__config_schema__`，顶部按大类 Tab（基础设置 / 指令 / 文案模板 / 语音与表情 / 其它）；
  「📖 插件详情」读 `plugins/docs/plugins/<name>.md`。
- 面板的 `INSTANCES_ROOT` 默认是代码根；`NESTBOT_INSTANCES_ROOT` 可以把它指向别的数据根
  （Windows 测试根 `.tools/wintest` 就是这么跑的）。

## 注意

- 共享 `plugins/` 一份代码 → 插件**必须**用账号上下文（`utils.paths.data_dir()` / `utils.account`）取数据；
  不要模块级写死 `data/...` 相对路径。
- 改插件 / `utils/` 后要重启 bot（`SIGUSR1` 只热更配置，不重载代码）。
- 测试/联调统一用**测试群 315471269**（正式群别刷测试消息）。
