#!/usr/bin/env python3
"""QQ 官方机器人实例入口（不使用 NapCat）

与老实例的 `main.py` 平级；区别只在「消息从哪来、往哪发」：
- `main.py`：OneBot v11 WebSocket（NapCat / go-cqhttp）
- `qqbot_main.py`：QQ 开放平台官方 WebSocket 网关 + REST（本文件）

插件、`utils.*`、`data/` 布局与老实例完全一致，所以词库/AI 对话等插件不用改。
运行方式（工作目录必须是实例目录）：

    python3 qqbot_main.py
    python3 qqbot_main.py --bot-name 小助手
"""

import argparse
import os
import sys

# 实例目录 = 本文件所在目录（脚本启动时 sys.path[0] 就是它）
INSTANCE_DIR = os.path.dirname(os.path.abspath(__file__))
if INSTANCE_DIR not in sys.path:
    sys.path.insert(0, INSTANCE_DIR)

# 仓库根：video_parser_core 的共享 cookie 池（<根>/data/cookies）按它定位；
# 不依赖 systemd 的 Environment（沙箱里改 /etc 要审批，放这里更稳）。
os.environ.setdefault("ASTERCORE_HOME", os.path.dirname(INSTANCE_DIR))


def _setup_log():
    """stdout/stderr tee 到实例 runtime.log（与 main.py 保持一致）。"""
    log_path = os.path.join(INSTANCE_DIR, "runtime.log")
    log_file = open(log_path, "a", encoding="utf-8", buffering=1)

    class Tee:
        def write(self, msg):
            log_file.write(msg)
            sys.__stdout__.write(msg)

        def flush(self):
            log_file.flush()
            sys.__stdout__.flush()

    sys.stdout = Tee()
    sys.stderr = Tee()


def main():
    parser = argparse.ArgumentParser(description="QQ 官方机器人（QQ 开放平台）")
    parser.add_argument("--bot-name", default=None, help="机器人昵称（覆盖 config.json 的 BOT_NAME）")
    parser.add_argument("--bot-qq", default=None,
                        help="实例标识（官方机器人没有 QQ 号；面板兼容用，可填 AppID）")
    args = parser.parse_args()

    _setup_log()

    from utils.config import set_cli_params
    set_cli_params(bot_name=args.bot_name, bot_qq=args.bot_qq)

    # P0：进程装配在 transports/official.py（协议实现仍是 platforms/qq_official.py）
    from transports.official import main as run_official
    run_official(INSTANCE_DIR)


if __name__ == "__main__":
    main()
