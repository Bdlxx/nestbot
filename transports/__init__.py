"""transport 层：消息从哪来、往哪发。

对应《主程序改造计划书》§10 P0：主程序（`main.py`）只做组装，
接入协议各自封装成 Transport；插件链与 `utils.*` 契约不变。

- `transports.napcat`：OneBot v11 WebSocket（NapCat / go-cqhttp）
- `transports.official`：QQ 开放平台官方机器人（协议实现见 `platforms/qq_official.py`）

本包**故意保持轻量**：导入它不会连网、不会读配置。
"""
