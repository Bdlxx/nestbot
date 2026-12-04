"""平台接入层：一个实例对应一种消息平台。

目前：
- `onebot_v11`：老的 NapCat / OneBot v11 WebSocket 通道（实例入口 `main.py`）
- `qq_official`：QQ 开放平台官方机器人（实例入口 `qqbot_main.py`，见 `qq_official.py`）

约定：平台层只负责「收消息 / 发消息 / 平台 API」，插件链与 `utils.*` 契约保持不变。
"""
