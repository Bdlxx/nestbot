-- P1 本地消息库（只写不读）初始化
-- 设计见 docs/主程序改造计划书.md §4；P1 只落 events / messages /
-- message_observations / sends / sessions / identities，不参与分发。
-- 迁移规则：文件名 NNNN_*.sql，启动时按编号顺序执行，执行过的记进 schema_version。

CREATE TABLE IF NOT EXISTS sessions (
    sid               TEXT PRIMARY KEY,          -- 优先 qq:<群号> / qq:<QQ>；官方未绑定时 qqo:<openid>
    transport         TEXT NOT NULL,
    transport_sid     TEXT NOT NULL,
    name              TEXT NOT NULL DEFAULT '',
    kind              TEXT NOT NULL,             -- group / private
    primary_transport TEXT NOT NULL DEFAULT '',
    lease_at          INTEGER NOT NULL DEFAULT 0,
    lease_epoch       INTEGER NOT NULL DEFAULT 0,
    created_at        INTEGER NOT NULL,
    updated_at        INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS identities (
    uid           TEXT PRIMARY KEY,              -- 优先 qq:<QQ>；官方未绑定时 o:<openid>
    transport     TEXT NOT NULL,
    transport_uid TEXT NOT NULL,
    display       TEXT NOT NULL DEFAULT '',
    linked_at     INTEGER,
    UNIQUE (transport, transport_uid)
);

CREATE TABLE IF NOT EXISTS events (
    eid                INTEGER PRIMARY KEY AUTOINCREMENT,
    transport          TEXT NOT NULL,
    transport_event_id TEXT NOT NULL,
    sid                TEXT,
    uid                TEXT,
    direction          TEXT NOT NULL,            -- in / out
    kind               TEXT NOT NULL,            -- chat / system / control / interaction
    payload            TEXT NOT NULL,            -- OneBot v11 事件（JSON）
    raw                TEXT,                     -- 原始事件裁剪（排错用）
    ts                 INTEGER NOT NULL,
    adapter_ver        TEXT NOT NULL DEFAULT 'p1',
    UNIQUE (transport, transport_event_id)
);

CREATE TABLE IF NOT EXISTS messages (
    cid               TEXT PRIMARY KEY,          -- 本地消息 id
    sid               TEXT NOT NULL,
    uid               TEXT,
    kind              TEXT NOT NULL,
    modality          TEXT NOT NULL,
    segments          TEXT NOT NULL,             -- JSON 消息段
    text_norm         TEXT NOT NULL DEFAULT '',
    reply_to          TEXT,
    dedupe_key        TEXT,
    primary_transport TEXT NOT NULL,
    created_at        INTEGER NOT NULL,
    deleted_at        INTEGER
);

CREATE TABLE IF NOT EXISTS message_observations (
    cid              TEXT NOT NULL,
    transport        TEXT NOT NULL,
    transport_msg_id TEXT NOT NULL,
    observed_at      INTEGER NOT NULL,
    role             TEXT NOT NULL,              -- primary / shadow
    raw_ref          INTEGER,
    UNIQUE (transport, transport_msg_id)
);

CREATE TABLE IF NOT EXISTS sends (
    out_id           TEXT PRIMARY KEY,
    cid              TEXT,
    seq              INTEGER NOT NULL DEFAULT 0,
    transport        TEXT NOT NULL,
    target           TEXT NOT NULL,
    segments         TEXT NOT NULL,
    status           TEXT NOT NULL,              -- queued / sent / failed / degraded / skipped
    attempts         INTEGER NOT NULL DEFAULT 0,
    error            TEXT NOT NULL DEFAULT '',
    transport_msg_id TEXT NOT NULL DEFAULT '',
    echo             TEXT NOT NULL DEFAULT '',
    created_at       INTEGER NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_events_sid_ts       ON events(sid, ts);
CREATE INDEX IF NOT EXISTS idx_events_created      ON events(ts);
CREATE INDEX IF NOT EXISTS idx_messages_sid_time   ON messages(sid, created_at);
CREATE INDEX IF NOT EXISTS idx_messages_uid_time   ON messages(uid, created_at);
CREATE INDEX IF NOT EXISTS idx_obs_cid             ON message_observations(cid);
CREATE INDEX IF NOT EXISTS idx_sends_status        ON sends(transport, status);
CREATE INDEX IF NOT EXISTS idx_sends_created       ON sends(created_at);
