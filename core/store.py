"""本地消息库（P1：只写不读，仅镜像记录）。

对应《主程序改造计划书》§10 P1：

- **入站**：transport 收到 OneBot 事件 → `record_inbound()` →
  `events`（唯一事实）/ `messages`（物化）/ `message_observations`（谁收到的）/
  `sessions` / `identities`。
- **出站**：`wrap_ws()` 包在 `utils.ws.ws` 外面 → 所有 `send_group_msg` /
  `send_private_msg` / `*_forward_msg` 镜像进 `sends`（不改发送语义，代理只转发）。
- **单写者线程 + WAL**：事件线程只做轻量规范化 + `put_nowait`，任何异常只记日志，
  绝不影响消息处理；队列满时丢弃并计数（`stats()["dropped"]`）。
- **回退**：实例 `config.json` 里 `"STORE": {"enabled": false}`（不写 STORE 段则默认开启）。

P1 不参与分发、不做去重合并（那是 P2），也不被插件读取（`utils.store` 是 P4）。
"""

from __future__ import annotations

import json
import os
import queue
import sqlite3
import threading
import time
import uuid
from typing import Optional

from core.canonical import text_norm_of

ADAPTER_VER = "p1"

# 只镜像这些动作；delete_msg / get_* / set_* 等不算 outbound 消息
SEND_ACTIONS = {
    "send_group_msg",
    "send_private_msg",
    "send_group_forward_msg",
    "send_private_forward_msg",
}

def _now() -> int:
    return int(time.time())


def _j(obj, limit: int = 20000) -> str:
    """JSON 序列化 + 截断（base64 图片/超长引用不把库撑爆）。"""
    try:
        s = json.dumps(obj, ensure_ascii=False, default=str)
    except Exception:
        s = json.dumps(str(obj), ensure_ascii=False)
    if len(s) > limit:
        s = s[:limit] + "…(truncated)"
    return s


# P2：入站规范化统一在 core/canonical.py（store 只负责落库）
from core.canonical import canonicalize as _canonicalize


def _canonical(transport: str, event: dict) -> dict:
    return _canonicalize(transport, event)


def _send_info(transport: str, action: str, params: dict, echo=None) -> Optional[dict]:
    if action not in SEND_ACTIONS:
        return None
    params = params or {}
    target = str(params.get("group_id") or params.get("user_id") or "")
    if not target:
        return None
    if action.endswith("forward_msg"):
        segments = params.get("messages") or []
    else:
        segments = params.get("message")
    return {
        "transport": transport,
        "target": target,
        "segments": segments,
        "echo": "" if echo is None else str(echo),
    }


class MessageStore:
    """单写者 SQLite 镜像库。构造后必须 `start()`；`enabled=False` 时是安全空壳。"""

    def __init__(self, instance_dir: str, *, enabled: bool = True,
                 db_path: Optional[str] = None, retain_days: int = 30,
                 migrations_dir: Optional[str] = None,
                 queue_size: int = 2000, log=print) -> None:
        self.instance_dir = os.path.abspath(instance_dir)
        self.enabled = bool(enabled)
        self.db_path = db_path or os.path.join(self.instance_dir, "data", "msgstore.db")
        self.retain_days = retain_days
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        self.migrations_dir = migrations_dir or os.path.join(root, "db", "migrations")
        self._log = log
        self._queue: "queue.Queue" = queue.Queue(maxsize=queue_size)
        self._ready = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._running = False
        self._ok = False
        self._error = ""
        self._errors = 0
        self.dropped = 0
        self._closed = False

    # ---- 构造 ----
    @classmethod
    def from_instance(cls, instance_dir: str, *, log=print) -> Optional["MessageStore"]:
        """按实例 config.json 的 STORE 段构造；`enabled=false` 返回 None（完全旁路）。"""
        cfg = {}
        try:
            with open(os.path.join(instance_dir, "config.json"), encoding="utf-8") as f:
                cfg = (json.load(f) or {}).get("STORE") or {}
        except Exception:
            cfg = {}
        return cls.from_config(instance_dir, cfg, log=log)

    @classmethod
    def from_config(cls, instance_dir: str, cfg, *, log=print) -> Optional["MessageStore"]:
        if not isinstance(cfg, dict):
            cfg = {}
        if cfg.get("enabled") is False:
            return None
        path = str(cfg.get("path") or "data/msgstore.db")
        if not os.path.isabs(path):
            path = os.path.normpath(os.path.join(instance_dir, path))
        try:
            retain = int(cfg.get("retain_days") or 30)
        except Exception:
            retain = 30
        return cls(instance_dir, enabled=True, db_path=path, retain_days=retain, log=log)

    # ---- 生命周期 ----
    def start(self) -> bool:
        if not self.enabled:
            return False
        try:
            os.makedirs(os.path.dirname(self.db_path), exist_ok=True)
        except Exception as e:
            self.enabled = False
            self._error = f"mkdir: {type(e).__name__}: {e}"
            self._log(f"[消息库] 目录不可写，已关闭：{self._error}")
            return False
        self._thread = threading.Thread(target=self._run, name="msgstore", daemon=True)
        self._thread.start()
        if not self._ready.wait(timeout=10):
            self._error = "启动超时"
            self.enabled = False
            self._log("[消息库] 启动超时，已旁路（不影响消息处理）")
            return False
        if not self._ok:
            self.enabled = False
            self._log(f"[消息库] 启动失败，已旁路：{self._error}")
            return False
        self._log(f"[消息库] 已启动：{self.db_path}")
        return True

    def close(self, timeout: float = 5.0) -> None:
        if self._closed:
            return
        self._closed = True
        self._running = False
        if self._thread is not None and self._thread.is_alive():
            try:
                self._queue.put(None, timeout=2)
            except Exception:
                pass
            self._thread.join(timeout)
            if self._thread.is_alive():
                self._log("[消息库] 关闭超时，剩余写入可能丢失（WAL 里已有的不受影响）")

    def _run(self) -> None:
        conn = None
        try:
            conn = sqlite3.connect(self.db_path, timeout=10)
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA synchronous=NORMAL")
            conn.execute("PRAGMA busy_timeout=5000")
            self._migrate(conn)
            self._prune(conn)
        except Exception as e:
            self._error = f"{type(e).__name__}: {e}"
            self._ready.set()
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass
            return
        self._ok = True
        self._running = True
        self._ready.set()
        while True:
            try:
                item = self._queue.get()
            except Exception:
                break
            try:
                if item is None:
                    break
                fn, desc = item
                try:
                    fn(conn)
                    conn.commit()
                except Exception as e:
                    try:
                        conn.rollback()
                    except Exception:
                        pass
                    self._errors += 1
                    if self._errors <= 5 or self._errors % 50 == 0:
                        self._log(f"[消息库] 写入失败（{desc}，累计 {self._errors}）："
                                  f"{type(e).__name__}: {e}")
            finally:
                try:
                    self._queue.task_done()
                except Exception:
                    pass
        try:
            conn.close()
        except Exception:
            pass

    def _migrate(self, conn: sqlite3.Connection) -> None:
        conn.execute(
            "CREATE TABLE IF NOT EXISTS schema_version ("
            " version INTEGER PRIMARY KEY, applied_at INTEGER NOT NULL)")
        conn.commit()
        applied = {row[0] for row in conn.execute("SELECT version FROM schema_version")}
        if not os.path.isdir(self.migrations_dir):
            raise RuntimeError(f"迁移目录不存在: {self.migrations_dir}")
        for name in sorted(os.listdir(self.migrations_dir)):
            if not name.endswith(".sql"):
                continue
            try:
                version = int(name.split("_", 1)[0])
            except Exception:
                continue
            if version in applied:
                continue
            with open(os.path.join(self.migrations_dir, name), encoding="utf-8") as f:
                sql = f.read()
            conn.executescript(sql)
            conn.execute("INSERT INTO schema_version(version, applied_at) VALUES(?, ?)",
                         (version, _now()))
            conn.commit()

    def _prune(self, conn: sqlite3.Connection) -> None:
        if self.retain_days <= 0:
            return
        cutoff = _now() - self.retain_days * 86400
        try:
            conn.execute("DELETE FROM events WHERE ts < ?", (cutoff,))
            conn.execute("DELETE FROM sends WHERE created_at < ?", (cutoff,))
            conn.commit()
        except Exception as e:
            self._log(f"[消息库] 清理旧数据失败（不影响使用）：{type(e).__name__}: {e}")

    # ---- 入站 ----
    def record_inbound(self, transport: str, event) -> None:
        if not self._running or not isinstance(event, dict):
            return
        if event.get("post_type") == "meta_event":
            return      # 心跳/生命周期不进消息库（否则每 30 秒一行，纯噪音）
        try:
            data = _canonical(transport, event)
        except Exception as e:
            self._errors += 1
            if self._errors <= 5:
                self._log(f"[消息库] 规范化失败：{type(e).__name__}: {e}")
            return
        self._submit(lambda conn: self._insert_inbound(conn, data), "inbound")

    def _insert_inbound(self, conn: sqlite3.Connection, d: dict) -> None:
        # P1 兼容：一条事件一条消息（P2 的 dispatcher 走 merge_canonical 做双源合并）
        self._merge_canonical(conn, d, "primary", uuid.uuid4().hex, d["transport"])

    def merge_canonical(self, ce: dict, *, role: str = "primary",
                        cid: Optional[str] = None,
                        primary_transport: Optional[str] = None) -> Optional[str]:
        """P2：主源/影子事件合并落库（同一 cid 可有多条 observation）。

        `role=shadow` 只追加 observation（并保证 cid/message 存在），不参与分发。
        """
        if not self._running or not isinstance(ce, dict):
            return cid
        if not cid:
            cid = uuid.uuid4().hex
        self._submit(
            lambda conn: self._merge_canonical(conn, ce, role, cid, primary_transport),
            f"merge-{role}",
        )
        return cid

    def _merge_canonical(self, conn: sqlite3.Connection, d: dict, role: str,
                         cid: str, primary_transport: Optional[str]) -> None:
        now = _now()
        cur = conn.execute(
            "INSERT OR IGNORE INTO events"
            " (transport, transport_event_id, sid, uid, direction, kind, payload, raw, ts, adapter_ver)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (d["transport"], d["event_id"], d["sid"], d["uid"], d["direction"], d["kind"],
             _j(d["payload"]), _j(d["payload"], 8000), d["ts"], ADAPTER_VER),
        )
        if cur.rowcount == 0:
            return
        eid = cur.lastrowid

        if d["sid"]:
            conn.execute(
                "INSERT INTO sessions"
                " (sid, transport, transport_sid, name, kind, primary_transport, created_at, updated_at)"
                " VALUES (?, ?, ?, '', ?, ?, ?, ?)"
                " ON CONFLICT(sid) DO UPDATE SET"
                "   updated_at=excluded.updated_at, transport_sid=excluded.transport_sid",
                (d["sid"], d["transport"], d["transport_sid"], d["session_kind"],
                 primary_transport or d["transport"], now, now),
            )
        if d["uid"]:
            conn.execute(
                "INSERT INTO identities (uid, transport, transport_uid, display, linked_at)"
                " VALUES (?, ?, ?, ?, ?)"
                " ON CONFLICT(uid) DO UPDATE SET"
                "   display=CASE WHEN excluded.display<>'' THEN excluded.display ELSE identities.display END",
                (d["uid"], d["transport"], str(d["uid"]).split(":", 1)[-1],
                 d["display"], now),
            )

        if d["kind"] != "chat" or not d["sid"]:
            return

        conn.execute(
            "INSERT OR IGNORE INTO messages"
            " (cid, sid, uid, kind, modality, segments, text_norm, reply_to, dedupe_key,"
            "  primary_transport, created_at)"
            " VALUES (?, ?, ?, 'chat', ?, ?, ?, ?, ?, ?, ?)",
            (cid, d["sid"], d["uid"], d["modality"], _j(d["segments"]),
             d["text_norm"], d["reply_to"], d.get("dedupe_key"),
             primary_transport or d["transport"], d["ts"]),
        )
        conn.execute(
            "INSERT INTO message_observations"
            " (cid, transport, transport_msg_id, observed_at, role, raw_ref)"
            " VALUES (?, ?, ?, ?, ?, ?)"
            " ON CONFLICT(transport, transport_msg_id) DO UPDATE SET"
            "   cid=excluded.cid,"
            "   role=CASE WHEN excluded.role='primary' THEN 'primary'"
            "             ELSE message_observations.role END",
            (cid, d["transport"], d["transport_msg_id"] or d["event_id"], now, role, eid),
        )

    # ---- 出站 ----
    def record_outbound(self, transport: str, action: str, params: dict,
                        echo=None) -> Optional[str]:
        if not self._running:
            return None
        try:
            info = _send_info(transport, action, params, echo)
        except Exception:
            return None
        if info is None:
            return None
        out_id = uuid.uuid4().hex
        now = _now()
        self._submit(
            lambda conn: conn.execute(
                "INSERT INTO sends"
                " (out_id, cid, seq, transport, target, segments, status, attempts,"
                "  error, transport_msg_id, echo, created_at)"
                " VALUES (?, NULL, 0, ?, ?, ?, 'queued', 0, '', '', ?, ?)",
                (out_id, info["transport"], info["target"], _j(info["segments"]),
                 info["echo"], now),
            ),
            "outbound",
        )
        return out_id

    def finish_outbound(self, out_id: Optional[str], ok: bool, error: str = "") -> None:
        if not self._running or not out_id:
            return
        status = "sent" if ok else "failed"
        self._submit(
            lambda conn: conn.execute(
                "UPDATE sends SET status=?, attempts=attempts+1, error=? WHERE out_id=?",
                (status, str(error or "")[:500], out_id),
            ),
            "outbound-result",
        )

    # ---- utils.ws.ws 代理（所有发送都经这里，不改 utils.api）----
    def wrap_ws(self, ws, transport: str):
        return WsMirror(ws, self, transport)

    # ---- 写入队列 ----
    def _submit(self, fn, desc: str) -> None:
        try:
            self._queue.put_nowait((fn, desc))
        except queue.Full:
            self.dropped += 1
            if self.dropped == 1 or self.dropped % 100 == 0:
                self._log(f"[消息库] 写入队列已满，丢弃 {self.dropped} 条（消息处理不受影响）")
        except Exception:
            pass

    def find_peer_event(self, transport: str, sid: str, text: str,
                        ts: int, window: int = 10) -> Optional[dict]:
        """在本地消息库里找另一条通道、同会话、同文本、发送时间相近的事件。"""
        try:
            sid = str(sid or "")
            text = str(text or "").strip()
            if not sid or not text:
                return None
            other = "napcat" if str(transport) == "official" else "official"
            conn = sqlite3.connect(self.db_path, timeout=2)
            try:
                rows = conn.execute(
                    "SELECT uid, payload, ts FROM events"
                    " WHERE transport=? AND sid=? AND direction='in' AND kind='chat'"
                    "   AND ts BETWEEN ? AND ?"
                    " ORDER BY ABS(ts-?) ASC LIMIT 20",
                    (other, sid, int(ts) - int(window), int(ts) + int(window), int(ts)),
                ).fetchall()
            finally:
                conn.close()
            for uid, payload, ets in rows:
                try:
                    ev = json.loads(payload)
                    if text_norm_of(ev.get("message") or []) == text:
                        return {"uid": uid, "transport": other, "payload": ev,
                                "ts": ets}
                except Exception:
                    continue
        except Exception:
            return None
        return None

    def find_event_by_text(self, transport: str, text: str, ts: int,
                           window: int = 15) -> Optional[dict]:
        """按发送时间 + 文本查某条通道最近的事件（不要求 sid，用于反查群号）。"""
        try:
            text = str(text or "").strip()
            if not text:
                return None
            conn = sqlite3.connect(self.db_path, timeout=2)
            try:
                rows = conn.execute(
                    "SELECT uid, sid, payload, ts FROM events"
                    " WHERE transport=? AND direction='in' AND kind='chat'"
                    "   AND ts BETWEEN ? AND ? ORDER BY ABS(ts-?) ASC LIMIT 30",
                    (str(transport), int(ts) - int(window), int(ts) + int(window), int(ts)),
                ).fetchall()
            finally:
                conn.close()
            for uid, sid, payload, ets in rows:
                try:
                    ev = json.loads(payload)
                    if text_norm_of(ev.get("message") or []) == text:
                        return {"uid": uid, "sid": sid, "payload": ev, "ts": ets}
                except Exception:
                    continue
        except Exception:
            return None
        return None

    def find_peer_uid(self, transport: str, sid: str, text: str,
                      ts: int, window: int = 10) -> str:
        hit = self.find_peer_event(transport, sid, text, ts, window)
        return str((hit or {}).get("uid") or "")

    def flush(self, timeout: float = 5.0) -> bool:
        """等队列写完（测试 / 运维用；正常运行时不需要）。"""
        if not self._running:
            return True
        done = threading.Event()

        def _wait():
            try:
                self._queue.join()
            finally:
                done.set()

        threading.Thread(target=_wait, name="msgstore-flush", daemon=True).start()
        return done.wait(timeout)

    # ---- 只读（P1 仅排错/对账用）----
    def _read_conn(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=5)
        conn.row_factory = sqlite3.Row
        return conn

    def stats(self) -> dict:
        out = {"enabled": self.enabled, "path": self.db_path,
               "errors": self._errors, "dropped": self.dropped}
        if not os.path.isfile(self.db_path):
            return out
        conn = None
        try:
            conn = self._read_conn()
            for table in ("events", "messages", "message_observations",
                          "sends", "sessions", "identities"):
                out[table] = conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            out["schema_version"] = [
                r[0] for r in conn.execute("SELECT version FROM schema_version ORDER BY version")]
        except Exception as e:
            out["error"] = f"{type(e).__name__}: {e}"
        finally:
            if conn is not None:
                conn.close()
        return out

    def recent(self, limit: int = 20, sid: Optional[str] = None) -> list:
        """最近消息（对账用；返回 dict 列表，segments 已解析）。"""
        limit = max(1, min(int(limit or 20), 200))
        conn = None
        try:
            conn = self._read_conn()
            if sid:
                rows = conn.execute(
                    "SELECT * FROM messages WHERE sid=? ORDER BY created_at DESC LIMIT ?",
                    (sid, limit)).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM messages ORDER BY created_at DESC LIMIT ?",
                    (limit,)).fetchall()
        except Exception:
            return []
        finally:
            if conn is not None:
                conn.close()
        out = []
        for r in rows:
            item = dict(r)
            try:
                item["segments"] = json.loads(item.get("segments") or "[]")
            except Exception:
                pass
            out.append(item)
        return out


def read_overview(db_path: str, *, limit: int = 30) -> dict:
    """只读概览：计数 / 体积 / 最近消息与发送（面板「消息库」用）。"""
    out = {"enabled": False, "path": db_path, "size": 0, "counts": {},
           "schema": [], "messages": [], "sends": []}
    if not os.path.isfile(db_path):
        return out
    out["enabled"] = True
    out["size"] = sum(os.path.getsize(p) for p in
                      (db_path, db_path + "-wal", db_path + "-shm") if os.path.isfile(p))
    conn = None
    try:
        conn = sqlite3.connect(db_path, timeout=5)
        conn.row_factory = sqlite3.Row
        for table in ("events", "messages", "message_observations", "sends",
                      "sessions", "identities"):
            try:
                out["counts"][table] = conn.execute(
                    f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            except Exception:
                out["counts"][table] = 0
        try:
            out["schema"] = [r[0] for r in conn.execute(
                "SELECT version FROM schema_version ORDER BY version")]
        except Exception:
            pass
        try:
            out["messages"] = [dict(r) for r in conn.execute(
                "SELECT cid, sid, uid, modality, text_norm, primary_transport, created_at "
                "FROM messages ORDER BY created_at DESC LIMIT ?", (int(limit),))]
        except Exception:
            pass
        try:
            out["sends"] = [dict(r) for r in conn.execute(
                "SELECT out_id, transport, target, status, error, created_at, "
                "substr(segments,1,120) AS segments FROM sends "
                "ORDER BY created_at DESC LIMIT ?", (int(limit),))]
        except Exception:
            pass
        # 按会话的消息数（面板「消息库」的会话筛选下拉）
        try:
            out["sessions_top"] = [dict(r) for r in conn.execute(
                "SELECT sid, COUNT(*) AS n FROM messages GROUP BY sid ORDER BY n DESC LIMIT 80")]
        except Exception:
            out["sessions_top"] = []
        # 投递状态分布（失败优先看）
        try:
            out["send_status"] = {str(r[0]): int(r[1]) for r in conn.execute(
                "SELECT status, COUNT(*) FROM sends GROUP BY status")}
        except Exception:
            out["send_status"] = {}
    except Exception:
        pass
    finally:
        if conn is not None:
            conn.close()
    return out


class WsMirror:
    """`utils.ws.ws` 的透明代理：转发 `send(raw)`，顺带把发送动作镜像进 `sends`。"""

    def __init__(self, inner, store: MessageStore, transport: str) -> None:
        self._inner = inner
        self._store = store
        self._transport = transport

    def send(self, raw):
        out_id = None
        try:
            req = json.loads(raw)
            out_id = self._store.record_outbound(
                self._transport, str(req.get("action") or ""),
                req.get("params") or {}, req.get("echo"))
        except Exception:
            out_id = None
        ok = False
        err = ""
        try:
            res = self._inner.send(raw)
            ok = res is not False
            return res
        except Exception as e:
            err = f"{type(e).__name__}: {e}"
            raise
        finally:
            if out_id:
                self._store.finish_outbound(out_id, ok, err)

    def close(self):
        fn = getattr(self._inner, "close", None)
        if callable(fn):
            return fn()
        return None

    def __getattr__(self, name):
        return getattr(self._inner, name)


# ---------------------------------------------------------------- 面板只读分页
def _open_ro(db_path):
    conn = sqlite3.connect(db_path, timeout=5)
    conn.row_factory = sqlite3.Row
    return conn


def read_messages(db_path: str, *, before: int = 0, limit: int = 50,
                  sid: str = "", kind: str = "", q: str = "") -> dict:
    """按时间倒序游标分页读消息：before=上一页最后一条的 created_at（不含）。

    返回 {'rows': [...], 'has_more': bool, 'error': ''}。
    """
    out = {"rows": [], "has_more": False, "error": ""}
    if not os.path.isfile(db_path):
        out["error"] = "消息库文件不存在"
        return out
    where, params = [], []
    try:
        if before:
            where.append("created_at < ?")
            params.append(int(before))
        if sid:
            where.append("sid = ?")
            params.append(str(sid))
        if kind:
            where.append("modality = ?")
            params.append(str(kind))
        if q:
            where.append("text_norm LIKE ?")
            params.append("%" + str(q) + "%")
        sql = ("SELECT cid, sid, uid, modality, text_norm, primary_transport, created_at "
               "FROM messages")
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY created_at DESC LIMIT ?"
        params.append(int(limit) + 1)
        conn = _open_ro(db_path)
        try:
            rows = [dict(r) for r in conn.execute(sql, params)]
        finally:
            conn.close()
        out["has_more"] = len(rows) > int(limit)
        out["rows"] = rows[:int(limit)]
    except Exception as e:
        out["error"] = f"{type(e).__name__}: {e}"
    return out


def read_sends(db_path: str, *, before: int = 0, limit: int = 50,
               status: str = "") -> dict:
    """按时间倒序游标分页读投递记录；status='failed' 时只看失败。"""
    out = {"rows": [], "has_more": False, "error": ""}
    if not os.path.isfile(db_path):
        out["error"] = "消息库文件不存在"
        return out
    where, params = [], []
    try:
        if before:
            where.append("created_at < ?")
            params.append(int(before))
        if status:
            where.append("status = ?")
            params.append(str(status))
        sql = ("SELECT out_id, transport, target, status, error, created_at, "
               "substr(segments,1,160) AS segments FROM sends")
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY created_at DESC LIMIT ?"
        params.append(int(limit) + 1)
        conn = _open_ro(db_path)
        try:
            rows = [dict(r) for r in conn.execute(sql, params)]
        finally:
            conn.close()
        out["has_more"] = len(rows) > int(limit)
        out["rows"] = rows[:int(limit)]
    except Exception as e:
        out["error"] = f"{type(e).__name__}: {e}"
    return out
