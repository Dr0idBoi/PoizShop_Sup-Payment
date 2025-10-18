PRAGMA journal_mode=WAL;
PRAGMA synchronous=NORMAL;
PRAGMA busy_timeout=5000;

CREATE TABLE IF NOT EXISTS conversations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    internal_id INTEGER UNIQUE NOT NULL,
    user_tg_id INTEGER NOT NULL,
    status TEXT CHECK(status IN ('waiting','assigned','closed')) DEFAULT 'waiting',
    assigned_admin_id INTEGER,
    last_msg_at INTEGER NOT NULL,
    last_msg_from TEXT CHECK(last_msg_from IN ('user','admin')),
    awaiting_admin_reply INTEGER DEFAULT 1
);
CREATE INDEX idx_conv_status ON conversations(status, awaiting_admin_reply);
CREATE INDEX idx_conv_time ON conversations(last_msg_at);
CREATE INDEX idx_conv_user ON conversations(user_tg_id);

CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    conversation_id INTEGER NOT NULL,
    direction TEXT CHECK(direction IN ('user','admin')),
    tg_chat_id INTEGER NOT NULL,
    tg_message_id INTEGER NOT NULL,
    media_group_id TEXT,
    kind TEXT,
    created_at INTEGER NOT NULL,
    answered INTEGER DEFAULT 0,
    deleted INTEGER DEFAULT 0,
    FOREIGN KEY(conversation_id) REFERENCES conversations(id)
);
CREATE INDEX idx_msg_conv ON messages(conversation_id, created_at);
CREATE INDEX idx_msg_media_group ON messages(media_group_id);

CREATE TABLE IF NOT EXISTS message_map (
    src_chat_id INTEGER,
    src_msg_id INTEGER,
    dst_chat_id INTEGER,
    dst_msg_id INTEGER,
    kind TEXT,
    PRIMARY KEY(src_chat_id, src_msg_id)
);
CREATE INDEX idx_map_dst ON message_map(dst_chat_id, dst_msg_id);
