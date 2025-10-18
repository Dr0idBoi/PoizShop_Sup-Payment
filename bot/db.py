"""Database layer for the support bot."""

import aiosqlite
import logging
from typing import List, Optional, Tuple, Dict, Any
from pathlib import Path
import time
logger = logging.getLogger(__name__)
SCHEMA = """
PRAGMA journal_mode=WAL;
PRAGMA synchronous=NORMAL;
PRAGMA foreign_keys=ON;
PRAGMA busy_timeout=5000;

CREATE TABLE IF NOT EXISTS conversations (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  internal_id INTEGER UNIQUE NOT NULL,
  user_tg_id INTEGER UNIQUE NOT NULL,
  status TEXT NOT NULL DEFAULT 'waiting',         -- waiting | assigned | closed | blocked
  assigned_admin_id INTEGER,
  last_msg_at INTEGER,
  last_msg_from TEXT,                             -- 'user' | 'admin'
  awaiting_admin_reply INTEGER NOT NULL DEFAULT 1
);
CREATE INDEX IF NOT EXISTS idx_conv_internal ON conversations(internal_id);
CREATE INDEX IF NOT EXISTS idx_conv_awaiting ON conversations(awaiting_admin_reply, last_msg_at);

CREATE TABLE IF NOT EXISTS messages (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  conversation_id INTEGER NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
  direction TEXT NOT NULL,                        -- 'user' | 'admin'
  tg_chat_id INTEGER NOT NULL,
  tg_message_id INTEGER NOT NULL,
  media_group_id TEXT,
  kind TEXT NOT NULL,
  answered INTEGER NOT NULL DEFAULT 0,
  deleted INTEGER NOT NULL DEFAULT 0,
  created_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_messages_conv ON messages(conversation_id, created_at);
CREATE INDEX IF NOT EXISTS idx_messages_unanswered ON messages(conversation_id, direction, answered);

CREATE TABLE IF NOT EXISTS message_map (
  src_chat_id INTEGER NOT NULL,
  src_msg_id INTEGER NOT NULL,
  dst_chat_id INTEGER NOT NULL,
  dst_msg_id INTEGER NOT NULL,
  kind TEXT NOT NULL,
  PRIMARY KEY (src_chat_id, src_msg_id)
);
"""

class Database:
    """Database manager for the support bot."""
    async def get_recent_messages_by_internal_id(self, internal_id: int, limit: int = 10):
        async with aiosqlite.connect(self.db_path) as db:
            cur = await db.execute(
                """
                SELECT m.direction, m.kind, m.created_at, COALESCE(m.content, '')
                FROM messages m
                JOIN conversations c ON c.id = m.conversation_id
                WHERE c.internal_id = ?
                ORDER BY m.created_at DESC
                LIMIT ?
                """,
                (internal_id, limit)
            )
            rows = await cur.fetchall()
            rows.reverse()
            return [
                {"direction": r[0], "kind": r[1], "created_at": int(r[2]) if r[2] else None, "content": r[3] or ""}
                for r in rows
            ]


    async def release_conversation_for_admin(self, admin_id: int) -> Optional[int]:
        """
        Снимает назначение у диалога, который сейчас за этим админом.
        Возвращает internal_id диалога, если был; иначе None.
        """
        async with aiosqlite.connect(self.db_path) as db:
            cur = await db.execute(
                "SELECT internal_id FROM conversations WHERE assigned_admin_id = ? AND status = 'assigned' LIMIT 1",
                (admin_id,)
            )
            row = await cur.fetchone()
            if not row:
                return None

            internal_id = row[0]
            await db.execute(
                "UPDATE conversations SET assigned_admin_id = NULL, status = 'waiting' WHERE internal_id = ?",
                (internal_id,)
            )
            await db.commit()
            logger.info(f"Released conversation {internal_id:04d} from admin {admin_id}")
            return internal_id

    def __init__(self, db_path: str):
        self.db_path = db_path
        self._ensure_data_dir()
    
    def _ensure_data_dir(self) -> None:
        """Ensure the data directory exists."""
        Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
    
    async def init_db(self) -> None:
        """Initialize SQLite (schema + PRAGMA) safely."""
        Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        schema = None
        # пробуем schema.sql рядом с исполняемым файлом, иначе — встроенная схема
        candidate = Path(__file__).with_name("schema.sql")
        if candidate.exists():
            schema = candidate.read_text(encoding="utf-8")
        else:
            schema = SCHEMA

        async with aiosqlite.connect(self.db_path) as db:
            await db.executescript(schema)
            await db.commit()
            logger.info("Database initialized successfully (WAL + PRAGMA)")
        try:
    # одноразовая миграция: добавить колонку content, если её ещё нет
            async with aiosqlite.connect(self.db_path) as db2:
                await db2.execute("ALTER TABLE messages ADD COLUMN content TEXT")
                await db2.commit()
                logger.info("DB migration: added messages.content")
        except Exception:
            # колонка уже есть — ок
            pass
    
    async def get_or_create_conversation(self, user_id: int) -> Tuple[int, int]:
        """
        Возвращает (conversation_id, internal_id). При реактивации
        помечает ожидание ответа и обновляет last_msg_*.
        """
        now = int(time.time())
        async with aiosqlite.connect(self.db_path) as db:
            cur = await db.execute(
                "SELECT id, internal_id, status FROM conversations WHERE user_tg_id = ?",
                (user_id,)
            )
            row = await cur.fetchone()
            if row:
                conv_id, internal_id, status = row
                if status == 'closed':
                    await db.execute(
                        "UPDATE conversations SET status='waiting', awaiting_admin_reply=1, "
                        "last_msg_at=?, last_msg_from='user' WHERE id=?",
                        (now, conv_id)
                    )
                    await db.commit()
                    logger.info(f"Reactivated conversation {internal_id:04d} for user {user_id}")
                return conv_id, internal_id

            # создаём новый internal_id
            cur = await db.execute("SELECT COALESCE(MAX(internal_id), 0) + 1 FROM conversations")
            new_internal_id = (await cur.fetchone())[0]

            cur = await db.execute(
                "INSERT INTO conversations (internal_id, user_tg_id, status, last_msg_at, last_msg_from, awaiting_admin_reply) "
                "VALUES (?, ?, 'waiting', ?, 'user', 1)",
                (new_internal_id, user_id, now)
            )
            conv_id = cur.lastrowid
            await db.commit()
            logger.info(f"Created new conversation {new_internal_id:04d} for user {user_id}")
            return conv_id, new_internal_id
    
    async def assign_conversation(self, internal_id: int, admin_id: int) -> bool:
        """
        Атомарно назначает диалог админу, только если он в статусе 'waiting'
        и у админа нет другого активного диалога.
        """
        async with aiosqlite.connect(self.db_path) as db:
            try:
                await db.execute("BEGIN IMMEDIATE")  # блокируем на запись без эксклюзива
                   # у админа уже есть активный?
                cur = await db.execute(
                    "SELECT 1 FROM conversations WHERE assigned_admin_id = ? AND status = 'assigned' LIMIT 1",
                    (admin_id,)
                )
                if await cur.fetchone():
                    await db.rollback()
                    return False

                cur = await db.execute(
                    "UPDATE conversations SET assigned_admin_id = ?, status = 'assigned' "
                    "WHERE internal_id = ? AND status = 'waiting'",
                    (admin_id, internal_id)
                )
                if cur.rowcount == 0:
                    await db.rollback()
                    return False

                await db.commit()
                logger.info(f"Assigned conversation {internal_id:04d} to admin {admin_id}")
                return True
            except Exception:
                await db.rollback()
                raise
    
    async def end_conversation(self, admin_id: int) -> Optional[int]:
        """
        End the admin's active conversation.
        Returns internal_id if successful, None if no active conversation.
        """
        async with aiosqlite.connect(self.db_path) as db:
            cursor = await db.execute(
                "SELECT internal_id FROM conversations WHERE assigned_admin_id = ? AND status = 'assigned'",
                (admin_id,)
            )
            result = await cursor.fetchone()
            
            if not result:
                return None
            
            internal_id = result[0]
            await db.execute(
                "UPDATE conversations SET status = 'waiting', assigned_admin_id = NULL WHERE internal_id = ?",
                (internal_id,)
            )
            await db.commit()
            
            logger.info(f"Ended conversation {internal_id:04d} for admin {admin_id}")
            return internal_id
    
    async def get_conversations_list(self, unread_only: bool = False) -> List[Dict[str, Any]]:
        """Get list of conversations, optionally filtered by unread status."""
        async with aiosqlite.connect(self.db_path) as db:
            if unread_only:
                query = """
                    SELECT internal_id, user_tg_id, status, assigned_admin_id, 
                           last_msg_at, last_msg_from, awaiting_admin_reply
                    FROM conversations 
                    WHERE awaiting_admin_reply = 1
                    ORDER BY awaiting_admin_reply DESC, last_msg_at DESC
                """
            else:
                query = """
                    SELECT internal_id, user_tg_id, status, assigned_admin_id, 
                           last_msg_at, last_msg_from, awaiting_admin_reply
                    FROM conversations 
                    ORDER BY awaiting_admin_reply DESC, last_msg_at DESC
                """
            
            cursor = await db.execute(query)
            rows = await cursor.fetchall()
            
            return [
                {
                    'internal_id': row[0],
                    'user_tg_id': row[1],
                    'status': row[2],
                    'assigned_admin_id': row[3],
                    'last_msg_at': row[4],
                    'last_msg_from': row[5],
                    'awaiting_admin_reply': row[6]
                }
                for row in rows
            ]
    
    async def add_message(
        self,
        conv_id: int,
        direction: str,           # 'user' | 'admin'
        chat_id: int,
        msg_id: int,
        media_group_id: str | None,
        kind: str,
        content: str | None = None
    ) -> int:
        now = int(time.time())
        async with aiosqlite.connect(self.db_path) as db:
            cur = await db.execute(
                """
                INSERT INTO messages (
                    conversation_id, direction, tg_chat_id, tg_message_id,
                    media_group_id, kind, answered, deleted, created_at, content
                )
                VALUES (?, ?, ?, ?, ?, ?, 0, 0, ?, ?)
                """,
                (conv_id, direction, chat_id, msg_id, media_group_id, kind, now, content)
            )
            await db.commit()
            return cur.lastrowid
    
    async def add_message_map(self, src_chat: int, src_msg: int, 
                             dst_chat: int, dst_msg: int, kind: str) -> None:
        """Add bidirectional message mapping for edits."""
        async with aiosqlite.connect(self.db_path) as db:
            await db.execute(
                """INSERT OR REPLACE INTO message_map 
                   (src_chat_id, src_msg_id, dst_chat_id, dst_msg_id, kind)
                   VALUES (?, ?, ?, ?, ?)""",
                (src_chat, src_msg, dst_chat, dst_msg, kind)
            )
            await db.commit()
    
    async def get_message_map(self, chat_id: int, msg_id: int) -> Optional[Tuple[int, int, str]]:
        """Find mirror message for edits. Returns (dst_chat_id, dst_msg_id, kind)."""
        async with aiosqlite.connect(self.db_path) as db:
            cursor = await db.execute(
                "SELECT dst_chat_id, dst_msg_id, kind FROM message_map WHERE src_chat_id = ? AND src_msg_id = ?",
                (chat_id, msg_id)
            )
            result = await cursor.fetchone()
            return result if result else None
    
    async def mark_messages_answered(self, conv_id: int) -> None:
        """Mark all user messages in conversation as answered."""
        async with aiosqlite.connect(self.db_path) as db:
            await db.execute(
                "UPDATE messages SET answered = 1 WHERE conversation_id = ? AND direction = 'user' AND answered = 0",
                (conv_id,)
            )
            await db.commit()
    
    async def update_conversation_state(self, conv_id: int, last_msg_from: str, 
                                       awaiting_admin_reply: int) -> None:
        """Update conversation state after message exchange."""
        async with aiosqlite.connect(self.db_path) as db:
            await db.execute(
                """UPDATE conversations 
                   SET last_msg_from = ?, awaiting_admin_reply = ?, last_msg_at = ?
                   WHERE id = ?""",
                (last_msg_from, awaiting_admin_reply, int(__import__('time').time()), conv_id)
            )
            await db.commit()
    
    async def get_digest_stats(self) -> Tuple[int, int]:
        """Get digest statistics. Returns (unread_messages, unread_dialogs)."""
        async with aiosqlite.connect(self.db_path) as db:
            # Count unread messages
            cursor = await db.execute(
                "SELECT COUNT(*) FROM messages WHERE direction = 'user' AND answered = 0"
            )
            unread_messages = (await cursor.fetchone())[0]
            
            # Count dialogs awaiting admin reply
            cursor = await db.execute(
                "SELECT COUNT(*) FROM conversations WHERE awaiting_admin_reply = 1"
            )
            unread_dialogs = (await cursor.fetchone())[0]
            
            return unread_messages, unread_dialogs
    
    async def get_last_messages(self, conv_id: int, limit: int = 50) -> List[Dict[str, Any]]:
        """Get last messages from a conversation for history display."""
        async with aiosqlite.connect(self.db_path) as db:
            cursor = await db.execute(
                """SELECT direction, created_at, kind, tg_message_id
                   FROM messages 
                   WHERE conversation_id = ? AND deleted = 0
                   ORDER BY created_at DESC 
                   LIMIT ?""",
                (conv_id, limit)
            )
            rows = await cursor.fetchall()
            
            return [
                {
                    'direction': row[0],
                    'created_at': row[1],
                    'kind': row[2],
                    'tg_message_id': row[3]
                }
                for row in rows
            ]
    async def get_conversation_id_by_user(self, user_tg_id: int) -> int | None:
        async with aiosqlite.connect(self.db_path) as db:
            cur = await db.execute(
                "SELECT id FROM conversations WHERE user_tg_id = ? LIMIT 1",
                (user_tg_id,)
            )
            row = await cur.fetchone()
            return row[0] if row else None
    async def get_conversation_by_internal_id(self, internal_id: int) -> Optional[Dict[str, Any]]:
        async with aiosqlite.connect(self.db_path) as db:
            cur = await db.execute(
                "SELECT id, user_tg_id, status, assigned_admin_id, awaiting_admin_reply "
                "FROM conversations WHERE internal_id = ?",
                (internal_id,)
            )
            row = await cur.fetchone()
            if not row:
                return None
            return {
                'id': row[0],
                'user_tg_id': row[1],
                'status': row[2],
                'assigned_admin_id': row[3],
                'awaiting_admin_reply': row[4],
            }
    
    async def get_admin_active_conversation(self, admin_id: int) -> Optional[Dict[str, Any]]:
        """Get admin's active conversation."""
        async with aiosqlite.connect(self.db_path) as db:
            cursor = await db.execute(
                """SELECT id, internal_id, user_tg_id 
                   FROM conversations 
                   WHERE assigned_admin_id = ? AND status = 'assigned'""",
                (admin_id,)
            )
            result = await cursor.fetchone()
            
            if not result:
                return None
            
            return {
                'id': result[0],
                'internal_id': result[1],
                'user_tg_id': result[2]
            }
