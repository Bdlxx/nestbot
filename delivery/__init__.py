"""delivery：出站投递器（P3）。

- `planner`：按 transport 能力把一条消息拆成若干段（谁发、降级还是拒绝）
- `render_napcat` / `render_official`：把本地消息段渲染成各平台能发的形态
- `router`：按计划逐段发送，负责跨账号间隔与失败统计

P3 核心模块；线上接线等 P2 的承载进程/数据归属拍板后由组装器安装到
`utils.api.set_send_router()`。
"""
