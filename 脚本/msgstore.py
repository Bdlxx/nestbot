#!/usr/bin/env python3
"""消息库排查（P1）：只读，不启动写入线程。

用法：
    python3 脚本/msgstore.py stats            # 所有实例的计数/体积
    python3 脚本/msgstore.py stats 740979632
    python3 脚本/msgstore.py recent 740979632 --limit 10
    python3 脚本/msgstore.py recent 740979632 --sid qq:315471269
"""

import argparse
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from core.store import MessageStore  # noqa: E402

INSTANCE_CANDIDATES = ("740979632", "2551736206", "1831879435", "qqbot")


def _instances(names):
    out = []
    for name in names or INSTANCE_CANDIDATES:
        d = os.path.join(ROOT, name)
        if os.path.isdir(d) and os.path.isfile(os.path.join(d, "data", "msgstore.db")):
            out.append((name, d))
    return out


def _store(d):
    return MessageStore(d, db_path=os.path.join(d, "data", "msgstore.db"),
                        migrations_dir=os.path.join(ROOT, "db", "migrations"), log=lambda _m: None)


def cmd_stats(names):
    for name, d in _instances(names):
        s = _store(d)
        st = s.stats()
        size = sum(os.path.getsize(p) for p in
                   (s.db_path, s.db_path + "-wal", s.db_path + "-shm") if os.path.isfile(p))
        print(f"{name:12s} size={size/1024/1024:6.2f}MB "
              + " ".join(f"{k}={st.get(k, '-')}"
                         for k in ("events", "messages", "message_observations",
                                   "sends", "sessions", "identities"))
              + f" errors={st.get('errors', 0)} dropped={st.get('dropped', 0)}"
              + f" schema={st.get('schema_version')}")


def cmd_recent(names, limit, sid):
    for name, d in _instances(names):
        print(f"== {name} (最近 {limit} 条消息)")
        for m in _store(d).recent(limit, sid=sid):
            print(f"  {m['created_at']} {m['sid']:24s} {m['modality']:7s} "
                  f"{m['text_norm'][:60]!r}")


def main():
    p = argparse.ArgumentParser(description="消息库排查（只读）")
    sub = p.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("stats")
    a.add_argument("instances", nargs="*")
    b = sub.add_parser("recent")
    b.add_argument("instances", nargs="*")
    b.add_argument("--limit", type=int, default=20)
    b.add_argument("--sid", default=None)
    args = p.parse_args()
    if args.cmd == "stats":
        cmd_stats(args.instances)
    else:
        cmd_recent(args.instances, args.limit, args.sid)


if __name__ == "__main__":
    main()
