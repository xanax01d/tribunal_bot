"""Async SQLite persistence for chat history, criminal records, curses, and court cases."""

from __future__ import annotations

import datetime
from array import array
import json
import math
import re
import time
from dataclasses import dataclass
from typing import Optional

import aiosqlite


@dataclass
class UserProfile:
    chat_id: int
    user_id: int
    username: str
    full_name: str
    points: int
    convictions: int
    bs_caught: int
    title: str
    active_curse: Optional[str]
    curse_until: float
    last_article: str


@dataclass
class CourtCase:
    case_id: int
    chat_id: int
    plaintiff_id: int
    defendant_id: int
    defendant_name: str
    article: str
    accusation: str
    status: str  # 'open', 'closed', 'bribed_reversed', 'bribed_dismissed'
    message_id: Optional[int]


class Database:
    """Thin async wrapper around SQLite for Tribunal state."""

    def __init__(self, path: str, starting_points: int = 100) -> None:
        self.path = path
        self.starting_points = starting_points
        self._conn: Optional[aiosqlite.Connection] = None

    async def connect(self) -> None:
        self._conn = await aiosqlite.connect(self.path)
        self._conn.row_factory = aiosqlite.Row
        await self._init_schema()

    async def close(self) -> None:
        if self._conn is not None:
            await self._conn.close()
            self._conn = None

    @property
    def conn(self) -> aiosqlite.Connection:
        if self._conn is None:
            raise RuntimeError("Database is not connected")
        return self._conn

    async def _init_schema(self) -> None:
        await self.conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS users (
                chat_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                username TEXT DEFAULT '',
                full_name TEXT DEFAULT '',
                points INTEGER NOT NULL DEFAULT 100,
                convictions INTEGER NOT NULL DEFAULT 0,
                bs_caught INTEGER NOT NULL DEFAULT 0,
                title TEXT DEFAULT '',
                prev_tag TEXT DEFAULT NULL,
                title_until REAL DEFAULT 0,
                active_curse TEXT DEFAULT NULL,
                curse_until REAL DEFAULT 0,
                last_article TEXT DEFAULT '',
                last_daily REAL DEFAULT 0,
                daily_streak INTEGER DEFAULT 0,
                reverse_cards INTEGER NOT NULL DEFAULT 0,
                is_ignored INTEGER NOT NULL DEFAULT 0,
                kindness INTEGER DEFAULT NULL,
                PRIMARY KEY (chat_id, user_id)
            );

            CREATE TABLE IF NOT EXISTS messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                chat_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                username TEXT NOT NULL,
                text TEXT NOT NULL,
                created_at REAL NOT NULL
            );

            CREATE INDEX IF NOT EXISTS idx_messages_chat_time
                ON messages (chat_id, created_at DESC);

            CREATE INDEX IF NOT EXISTS idx_messages_chat_user
                ON messages (chat_id, user_id);

            CREATE TABLE IF NOT EXISTS message_embeddings (
                msg_id INTEGER PRIMARY KEY,
                chat_id INTEGER NOT NULL,
                vec BLOB NOT NULL,
                created_at REAL NOT NULL
            );

            CREATE INDEX IF NOT EXISTS idx_msg_emb_chat
                ON message_embeddings (chat_id, msg_id DESC);

            CREATE TABLE IF NOT EXISTS kv_store (
                k TEXT PRIMARY KEY,
                v TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS user_relations (
                chat_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                relations TEXT NOT NULL DEFAULT '',
                updated_at REAL NOT NULL,
                PRIMARY KEY (chat_id, user_id)
            );

            CREATE TABLE IF NOT EXISTS user_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                chat_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                event_text TEXT NOT NULL,
                due_at REAL NOT NULL,
                asked INTEGER NOT NULL DEFAULT 0,
                created_at REAL NOT NULL
            );

            CREATE INDEX IF NOT EXISTS idx_user_events_due
                ON user_events (chat_id, user_id, asked, due_at);

            CREATE TABLE IF NOT EXISTS user_perks (
                chat_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                perk_type TEXT NOT NULL,
                charges INTEGER NOT NULL DEFAULT 1,
                expires_at REAL NOT NULL DEFAULT 0,
                PRIMARY KEY (chat_id, user_id, perk_type)
            );

            CREATE TABLE IF NOT EXISTS daily_chat_earnings (
                chat_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                day_key TEXT NOT NULL,
                earned_pts INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (chat_id, user_id)
            );

            CREATE TABLE IF NOT EXISTS economy_log (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                chat_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                delta INTEGER NOT NULL,
                reason TEXT NOT NULL DEFAULT '',
                balance_after INTEGER NOT NULL,
                created_at REAL NOT NULL
            );

            CREATE INDEX IF NOT EXISTS idx_econ_log_user
                ON economy_log (chat_id, user_id, created_at DESC);

            CREATE TABLE IF NOT EXISTS user_fact_archive (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                chat_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                fact_text TEXT NOT NULL,
                vec BLOB,
                created_at REAL NOT NULL
            );

            CREATE INDEX IF NOT EXISTS idx_fact_arch_user
                ON user_fact_archive (chat_id, user_id, id DESC);

            CREATE TABLE IF NOT EXISTS cases (
                case_id INTEGER PRIMARY KEY AUTOINCREMENT,
                chat_id INTEGER NOT NULL,
                plaintiff_id INTEGER NOT NULL,
                defendant_id INTEGER NOT NULL,
                defendant_name TEXT NOT NULL,
                article TEXT NOT NULL,
                accusation TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'open',
                message_id INTEGER DEFAULT NULL,
                created_at REAL NOT NULL
            );

            CREATE TABLE IF NOT EXISTS votes (
                case_id INTEGER NOT NULL,
                voter_id INTEGER NOT NULL,
                choice TEXT NOT NULL,
                PRIMARY KEY (case_id, voter_id)
            );

            CREATE TABLE IF NOT EXISTS case_boosts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                case_id INTEGER NOT NULL,
                choice TEXT NOT NULL,
                weight INTEGER NOT NULL DEFAULT 2
            );

            CREATE TABLE IF NOT EXISTS promises (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                chat_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                username TEXT NOT NULL,
                text TEXT NOT NULL,
                created_at REAL NOT NULL
            );

            CREATE TABLE IF NOT EXISTS saved_quotes (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                chat_id INTEGER NOT NULL,
                author_id INTEGER NOT NULL,
                author_name TEXT NOT NULL,
                text TEXT NOT NULL,
                file_id TEXT NOT NULL,
                saved_by INTEGER NOT NULL DEFAULT 0,
                is_saved INTEGER NOT NULL DEFAULT 0,
                sticker_added INTEGER NOT NULL DEFAULT 0,
                created_at REAL NOT NULL
            );

            CREATE INDEX IF NOT EXISTS idx_saved_quotes_chat_author
                ON saved_quotes (chat_id, author_id, is_saved, id DESC);

            CREATE TABLE IF NOT EXISTS chat_sticker_packs (
                chat_id INTEGER NOT NULL,
                pack_index INTEGER NOT NULL DEFAULT 1,
                pack_name TEXT NOT NULL,
                owner_id INTEGER NOT NULL,
                sticker_count INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (chat_id, pack_index)
            );

            CREATE TABLE IF NOT EXISTS bets (
                bet_id INTEGER PRIMARY KEY AUTOINCREMENT,
                chat_id INTEGER NOT NULL,
                creator_id INTEGER NOT NULL,
                creator_name TEXT NOT NULL,
                topic TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'open',
                message_id INTEGER DEFAULT NULL,
                created_at REAL NOT NULL
            );

            CREATE TABLE IF NOT EXISTS bet_wagers (
                bet_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                user_name TEXT NOT NULL,
                side TEXT NOT NULL,
                amount INTEGER NOT NULL,
                PRIMARY KEY (bet_id, user_id)
            );

            CREATE TABLE IF NOT EXISTS chat_treasury (
                chat_id INTEGER PRIMARY KEY,
                balance INTEGER NOT NULL DEFAULT 100
            );

            CREATE TABLE IF NOT EXISTS chat_settings (
                chat_id INTEGER PRIMARY KEY,
                auto_reply INTEGER NOT NULL DEFAULT 0,
                kindness INTEGER NOT NULL DEFAULT 0,
                quiet_hours TEXT NOT NULL DEFAULT '',
                admin_log_chat_id INTEGER DEFAULT NULL,
                games_stopped INTEGER NOT NULL DEFAULT 0
            );

            CREATE TABLE IF NOT EXISTS bounties (
                bounty_id INTEGER PRIMARY KEY AUTOINCREMENT,
                chat_id INTEGER NOT NULL,
                target_id INTEGER NOT NULL,
                target_name TEXT NOT NULL,
                reward INTEGER NOT NULL,
                placed_by INTEGER NOT NULL,
                status TEXT NOT NULL DEFAULT 'open',
                winner_id INTEGER DEFAULT NULL,
                created_at REAL NOT NULL
            );

            CREATE TABLE IF NOT EXISTS saved_admin_perms (
                chat_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                perms_json TEXT NOT NULL,
                custom_title TEXT DEFAULT NULL,
                saved_at REAL NOT NULL,
                PRIMARY KEY (chat_id, user_id)
            );

            CREATE TABLE IF NOT EXISTS council_proposals (
                proposal_id INTEGER PRIMARY KEY AUTOINCREMENT,
                chat_id INTEGER NOT NULL,
                chat_title TEXT NOT NULL,
                initiator_id INTEGER NOT NULL,
                initiator_name TEXT NOT NULL,
                target_id INTEGER NOT NULL,
                target_name TEXT NOT NULL,
                action TEXT NOT NULL,
                reason TEXT NOT NULL,
                quorum INTEGER NOT NULL,
                total_admins INTEGER NOT NULL,
                status TEXT NOT NULL DEFAULT 'open',
                created_at REAL NOT NULL
            );

            CREATE TABLE IF NOT EXISTS council_ballots (
                proposal_id INTEGER NOT NULL,
                admin_id INTEGER NOT NULL,
                choice TEXT NOT NULL,
                PRIMARY KEY (proposal_id, admin_id)
            );

            CREATE TABLE IF NOT EXISTS council_dm_messages (
                proposal_id INTEGER NOT NULL,
                admin_id INTEGER NOT NULL,
                message_id INTEGER NOT NULL,
                PRIMARY KEY (proposal_id, admin_id)
            );

            CREATE TABLE IF NOT EXISTS chat_reports (
                report_id INTEGER PRIMARY KEY AUTOINCREMENT,
                chat_id INTEGER NOT NULL,
                chat_title TEXT NOT NULL,
                reporter_id INTEGER NOT NULL,
                reporter_name TEXT NOT NULL,
                target_id INTEGER NOT NULL,
                target_name TEXT NOT NULL,
                target_msg_id INTEGER NOT NULL,
                snippet TEXT NOT NULL,
                reason TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'open',
                handled_by TEXT DEFAULT '',
                created_at REAL NOT NULL
            );

            CREATE TABLE IF NOT EXISTS user_slowmode (
                chat_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                interval_sec INTEGER NOT NULL,
                set_by INTEGER NOT NULL,
                created_at REAL NOT NULL,
                PRIMARY KEY (chat_id, user_id)
            );

            CREATE TABLE IF NOT EXISTS command_cooldowns (
                chat_id INTEGER NOT NULL,
                command TEXT NOT NULL,
                cooldown_sec INTEGER NOT NULL,
                PRIMARY KEY (chat_id, command)
            );

            CREATE TABLE IF NOT EXISTS user_memory (
                chat_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                facts_text TEXT NOT NULL DEFAULT '',
                msg_count_since_update INTEGER NOT NULL DEFAULT 0,
                updated_at REAL NOT NULL DEFAULT 0,
                PRIMARY KEY (chat_id, user_id)
            );

            CREATE TABLE IF NOT EXISTS chat_rolling_summary (
                chat_id INTEGER PRIMARY KEY,
                summary_text TEXT NOT NULL DEFAULT '',
                msg_count_since_update INTEGER NOT NULL DEFAULT 0,
                updated_at REAL NOT NULL DEFAULT 0
            );
            """
        )
        # Safe migrations for existing SQLite databases.
        for alter_sql in (
            "ALTER TABLE users ADD COLUMN prev_tag TEXT DEFAULT NULL",
            "ALTER TABLE users ADD COLUMN title_until REAL DEFAULT 0",
            "ALTER TABLE users ADD COLUMN last_daily REAL DEFAULT 0",
            "ALTER TABLE users ADD COLUMN daily_streak INTEGER DEFAULT 0",
            "ALTER TABLE users ADD COLUMN reverse_cards INTEGER NOT NULL DEFAULT 0",
            "ALTER TABLE users ADD COLUMN is_ignored INTEGER NOT NULL DEFAULT 0",
            "ALTER TABLE users ADD COLUMN kindness INTEGER DEFAULT NULL",
            "ALTER TABLE chat_settings ADD COLUMN kindness INTEGER NOT NULL DEFAULT 0",
            "ALTER TABLE chat_settings ADD COLUMN quiet_hours TEXT NOT NULL DEFAULT ''",
            "ALTER TABLE chat_settings ADD COLUMN admin_log_chat_id INTEGER DEFAULT NULL",
            "ALTER TABLE chat_settings ADD COLUMN games_stopped INTEGER NOT NULL DEFAULT 0",
            "ALTER TABLE messages ADD COLUMN tg_message_id INTEGER DEFAULT NULL",
            "ALTER TABLE messages ADD COLUMN reply_to_message_id INTEGER DEFAULT NULL",
        ):
            try:
                await self.conn.execute(alter_sql)
            except Exception:
                pass
        await self.conn.execute("CREATE INDEX IF NOT EXISTS idx_messages_chat_tgid ON messages (chat_id, tg_message_id)")
        await self.conn.commit()

    async def upsert_user(
        self, chat_id: int, user_id: int, username: str, full_name: str
    ) -> None:
        await self.conn.execute(
            """
            INSERT INTO users (chat_id, user_id, username, full_name, points)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(chat_id, user_id) DO UPDATE SET
                username = excluded.username,
                full_name = excluded.full_name
            """,
            (chat_id, user_id, username or "", full_name or "", self.starting_points),
        )
        await self.conn.commit()

    async def save_message(
        self,
        chat_id: int,
        user_id: int,
        username: str,
        full_name: str,
        text: str,
        tg_message_id: Optional[int] = None,
        reply_to_message_id: Optional[int] = None,
    ) -> int:
        await self.upsert_user(chat_id, user_id, username, full_name)
        display = f"@{username}" if username else full_name
        cur = await self.conn.execute(
            """
            INSERT INTO messages (
                chat_id, user_id, username, text, created_at, tg_message_id, reply_to_message_id
            )
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (chat_id, user_id, display, text[:500], time.time(), tg_message_id, reply_to_message_id),
        )
        msg_id = int(cur.lastrowid or 0)
        # Keep per-chat history bounded at 50k messages (~5-8 MB in SQLite).
        await self.conn.execute(
            """
            DELETE FROM messages
            WHERE chat_id = ?
              AND id NOT IN (
                  SELECT id FROM messages WHERE chat_id = ? ORDER BY id DESC LIMIT 50000
              )
            """,
            (chat_id, chat_id),
        )
        await self.conn.execute(
            """
            DELETE FROM message_embeddings
            WHERE chat_id = ?
              AND msg_id NOT IN (SELECT id FROM messages WHERE chat_id = ?)
            """,
            (chat_id, chat_id),
        )
        await self.conn.commit()
        return msg_id

    async def get_reply_thread(
        self, chat_id: int, start_tg_msg_id: int, max_depth: int = 8
    ) -> list[dict[str, str]]:
        """Walk reply_to_message_id chain backwards and return chronological thread."""
        if not start_tg_msg_id:
            return []
        chain: list[dict[str, str]] = []
        seen: set[int] = set()
        curr_id: Optional[int] = start_tg_msg_id
        for _ in range(max_depth):
            if not curr_id or curr_id in seen:
                break
            seen.add(curr_id)
            cur = await self.conn.execute(
                """
                SELECT m.username, m.text, m.reply_to_message_id, m.user_id,
                       u.username AS u_username, u.full_name AS u_full_name
                FROM messages m
                LEFT JOIN users u ON u.chat_id = m.chat_id AND u.user_id = m.user_id
                WHERE m.chat_id = ? AND m.tg_message_id = ?
                ORDER BY m.id DESC
                LIMIT 1
                """,
                (chat_id, curr_id),
            )
            row = await cur.fetchone()
            if not row:
                break
            chain.append(
                {
                    "username": self._format_ctx_author(row),
                    "text": str(row["text"] or ""),
                }
            )
            nxt = row["reply_to_message_id"]
            curr_id = int(nxt) if nxt is not None else None
        chain.reverse()
        return chain

    async def save_message_embedding(
        self, msg_id: int, chat_id: int, vec: list[float]
    ) -> None:
        if not msg_id or not vec:
            return
        blob = array("f", vec).tobytes()
        await self.conn.execute(
            """
            INSERT OR REPLACE INTO message_embeddings (msg_id, chat_id, vec, created_at)
            VALUES (?, ?, ?, ?)
            """,
            (msg_id, chat_id, blob, time.time()),
        )
        await self.conn.commit()

    async def search_semantic_archive(
        self,
        chat_id: int,
        query_vec: list[float],
        exclude_texts: Optional[set[str]] = None,
        limit: int = 4,
        scan_limit: int = 1000,
        min_sim: float = 0.42,
        user_id: Optional[int] = None,
        query_text: str = "",
        include_window: int = 0,
    ) -> list[dict[str, str]]:
        """Cosine-similarity search with lexical rerank, time-decay, and optional +-N context window."""
        if not query_vec:
            return []
        q_norm = math.sqrt(sum(x * x for x in query_vec))
        if q_norm <= 1e-9:
            return []
        if user_id is not None:
            cur = await self.conn.execute(
                """
                SELECT m.id AS msg_id, m.username, m.text, e.vec, e.created_at
                FROM message_embeddings e
                JOIN messages m ON m.id = e.msg_id
                WHERE e.chat_id = ? AND m.user_id = ?
                ORDER BY e.msg_id DESC
                LIMIT ?
                """,
                (chat_id, user_id, scan_limit),
            )
        else:
            cur = await self.conn.execute(
                """
                SELECT m.id AS msg_id, m.username, m.text, e.vec, e.created_at
                FROM message_embeddings e
                JOIN messages m ON m.id = e.msg_id
                WHERE e.chat_id = ?
                ORDER BY e.msg_id DESC
                LIMIT ?
                """,
                (chat_id, scan_limit),
            )
        rows = await cur.fetchall()
        excluded = exclude_texts or set()
        q_len = len(query_vec)
        q_tokens = {
            tok
            for tok in re.findall(r"[a-zа-яё0-9_]{4,}", (query_text or "").lower())
        }
        now_ts = time.time()
        scored: list[tuple[float, int, str, str]] = []
        for r in rows:
            txt = str(r["text"] or "").strip()
            if len(txt) < 10 or txt in excluded:
                continue
            raw_blob = r["vec"]
            if not raw_blob:
                continue
            vec = array("f")
            vec.frombytes(raw_blob)
            if len(vec) != q_len:
                continue
            v_norm = math.sqrt(sum(x * x for x in vec))
            if v_norm <= 1e-9:
                continue
            dot = sum(a * b for a, b in zip(query_vec, vec))
            sim = dot / (q_norm * v_norm)
            if sim < min_sim:
                continue
            created_at = float(r["created_at"] or 0.0)
            age_days = max(0.0, (now_ts - created_at) / 86400.0) if created_at > 0 else 30.0
            recency = 1.0 / (1.0 + age_days / 30.0)
            lex_boost = 0.0
            if q_tokens:
                txt_low = txt.lower()
                hits = sum(1 for tok in q_tokens if tok in txt_low)
                lex_boost = min(0.18, hits * 0.06)
            final_score = sim * (0.82 + 0.18 * recency) + lex_boost
            scored.append((final_score, int(r["msg_id"]), str(r["username"] or "Аноним"), txt))

        scored.sort(key=lambda it: it[0], reverse=True)
        top_hits = scored[:limit]
        if include_window <= 0 or not top_hits:
            return [{"username": it[2], "text": it[3]} for it in top_hits]

        results: list[dict[str, str]] = []
        for _, msg_id, uname, txt in top_hits:
            w_cur = await self.conn.execute(
                """
                SELECT m.id, m.username, m.text, u.username AS u_username, u.full_name AS u_full_name, m.user_id
                FROM messages m
                LEFT JOIN users u ON m.chat_id = u.chat_id AND m.user_id = u.user_id
                WHERE m.chat_id = ? AND m.id BETWEEN ? AND ?
                ORDER BY m.id ASC
                """,
                (chat_id, msg_id - include_window, msg_id + include_window),
            )
            w_rows = await w_cur.fetchall()
            if len(w_rows) > 1:
                ctx_lines = [
                    f"{self._format_ctx_author(wr)}: {str(wr['text'] or '').strip()[:160]}"
                    for wr in w_rows
                    if (wr["text"] or "").strip()
                ]
                results.append({"username": uname, "text": txt, "window": " | ".join(ctx_lines)})
            else:
                results.append({"username": uname, "text": txt})
        return results

    USER_NAME_ALIASES: dict[int, str] = {8536515385: "Хесоям"}

    @classmethod
    def _format_ctx_author(cls, row: aiosqlite.Row) -> str:
        uid = int(row["user_id"]) if "user_id" in row.keys() else 0
        uname = (row["u_username"] or "").strip()
        fname = cls.USER_NAME_ALIASES.get(uid) or (row["u_full_name"] or "").strip()
        if uname and fname and fname != uname:
            return f"@{uname} ({fname})"
        if uname:
            return f"@{uname}"
        if fname:
            return fname
        return str(row["username"] or "user")

    async def get_recent_context(self, chat_id: int, limit: int = 15) -> list[dict[str, object]]:
        cursor = await self.conn.execute(
            """
            SELECT m.user_id, m.username, m.text, m.tg_message_id, m.reply_to_message_id, m.created_at,
                   u.username AS u_username, u.full_name AS u_full_name
            FROM messages m
            LEFT JOIN users u ON m.chat_id = u.chat_id AND m.user_id = u.user_id
            WHERE m.chat_id = ?
            ORDER BY m.id DESC
            LIMIT ?
            """,
            (chat_id, limit),
        )
        rows = await cursor.fetchall()
        return [
            {
                "username": self._format_ctx_author(r),
                "text": r["text"],
                "tg_msg_id": int(r["tg_message_id"]) if r["tg_message_id"] is not None else 0,
                "reply_to_id": int(r["reply_to_message_id"]) if r["reply_to_message_id"] is not None else 0,
                "created_at": float(r["created_at"] or 0.0),
            }
            for r in reversed(rows)
        ]

    async def get_user_context(
        self, chat_id: int, *user_ids: int, limit: int = 20
    ) -> list[dict[str, str]]:
        """Return recent messages authored ONLY by the given user_ids."""
        ids = [int(uid) for uid in user_ids if uid]
        if not ids:
            return []
        placeholders = ",".join("?" for _ in ids)
        cursor = await self.conn.execute(
            f"""
            SELECT m.user_id, m.username, m.text, u.username AS u_username, u.full_name AS u_full_name
            FROM messages m
            LEFT JOIN users u ON m.chat_id = u.chat_id AND m.user_id = u.user_id
            WHERE m.chat_id = ? AND m.user_id IN ({placeholders})
            ORDER BY m.id DESC
            LIMIT ?
            """,
            (chat_id, *ids, limit),
        )
        rows = await cursor.fetchall()
        return [{"username": self._format_ctx_author(r), "text": r["text"]} for r in reversed(rows)]

    async def get_context_since(
        self, chat_id: int, seconds_ago: int, limit: int = 220
    ) -> list[dict[str, str]]:
        since_ts = time.time() - seconds_ago
        cursor = await self.conn.execute(
            """
            SELECT m.user_id, m.username, m.text, u.username AS u_username, u.full_name AS u_full_name
            FROM messages m
            LEFT JOIN users u ON m.chat_id = u.chat_id AND m.user_id = u.user_id
            WHERE m.chat_id = ? AND m.created_at >= ?
            ORDER BY m.id ASC
            """,
            (chat_id, since_ts),
        )
        rows = await cursor.fetchall()
        if len(rows) > limit:
            step = len(rows) / limit
            rows = [rows[int(i * step)] for i in range(limit)]
        return [{"username": self._format_ctx_author(r), "text": r["text"]} for r in rows]

    async def get_recent_context_with_ids(
        self, chat_id: int, limit: int = 15
    ) -> list[dict[str, object]]:
        cursor = await self.conn.execute(
            """
            SELECT m.user_id, m.username, m.text, u.username AS u_username, u.full_name AS u_full_name
            FROM messages m
            LEFT JOIN users u ON m.chat_id = u.chat_id AND m.user_id = u.user_id
            WHERE m.chat_id = ?
            ORDER BY m.id DESC
            LIMIT ?
            """,
            (chat_id, limit),
        )
        rows = await cursor.fetchall()
        return [
            {"user_id": int(r["user_id"]), "username": self._format_ctx_author(r), "text": str(r["text"])}
            for r in reversed(rows)
        ]

    async def get_user_old_quotes(
        self, chat_id: int, user_id: int, exclude_text: str = "", limit: int = 3
    ) -> list[str]:
        cursor = await self.conn.execute(
            """
            SELECT text FROM messages
            WHERE chat_id = ? AND user_id = ? AND text != ? AND length(text) >= 8
            ORDER BY RANDOM()
            LIMIT ?
            """,
            (chat_id, user_id, exclude_text, limit),
        )
        rows = await cursor.fetchall()
        return [r["text"] for r in rows]

    async def get_random_quote_entry(
        self, chat_id: int, user_id: Optional[int] = None
    ) -> Optional[tuple[int, str, str]]:
        for min_len in (12, 6):
            if user_id is not None:
                cursor = await self.conn.execute(
                    """
                    SELECT user_id, username, text FROM messages
                    WHERE chat_id = ? AND user_id = ? AND length(text) >= ?
                    ORDER BY RANDOM()
                    LIMIT 1
                    """,
                    (chat_id, user_id, min_len),
                )
            else:
                cursor = await self.conn.execute(
                    """
                    SELECT user_id, username, text FROM messages
                    WHERE chat_id = ? AND length(text) >= ?
                    ORDER BY RANDOM()
                    LIMIT 1
                    """,
                    (chat_id, min_len),
                )
            row = await cursor.fetchone()
            if row:
                return int(row["user_id"]), str(row["username"]), str(row["text"])
        return None

    async def get_user_message_archive(
        self, chat_id: int, user_id: int, exclude_text: str = "", limit: int = 35
    ) -> list[str]:
        cursor = await self.conn.execute(
            """
            SELECT text FROM messages
            WHERE chat_id = ? AND user_id = ? AND text != ? AND length(text) >= 6
            ORDER BY id DESC
            LIMIT ?
            """,
            (chat_id, user_id, exclude_text, limit),
        )
        rows = await cursor.fetchall()
        return [r["text"] for r in rows]

    async def get_random_chat_witness(
        self, chat_id: int, exclude_ids: tuple[int, ...]
    ) -> Optional[tuple[int, str]]:
        placeholders = ",".join("?" for _ in exclude_ids) if exclude_ids else "-1"
        query = f"""
            SELECT user_id, username, full_name FROM users
            WHERE chat_id = ? AND user_id NOT IN ({placeholders})
            ORDER BY RANDOM()
            LIMIT 1
        """
        cursor = await self.conn.execute(query, (chat_id, *exclude_ids))
        row = await cursor.fetchone()
        if not row:
            return None
        name = f"@{row['username']}" if row["username"] else row["full_name"]
        return int(row["user_id"]), name

    async def get_user_by_username(
        self, chat_id: int, username: str
    ) -> Optional[tuple[int, str]]:
        clean = username.lstrip("@").strip().lower()
        if not clean:
            return None
        cursor = await self.conn.execute(
            "SELECT user_id, username, full_name FROM users WHERE chat_id = ? AND LOWER(username) = ? LIMIT 1",
            (chat_id, clean),
        )
        row = await cursor.fetchone()
        if not row:
            return None
        name = f"@{row['username']}" if row["username"] else (row["full_name"] or clean)
        return int(row["user_id"]), name

    async def find_user_by_name_or_nick(
        self, chat_id: int, query: str
    ) -> Optional[UserProfile]:
        """Find a chat member by @username, full_name, alias, or stored nickname."""
        q = (query or "").strip().lstrip("@").lower()
        if not q:
            return None
        for uid, alias in self.USER_NAME_ALIASES.items():
            if q in alias.lower():
                prof = await self.get_user_profile(chat_id, uid)
                if prof is not None:
                    return prof
        cur = await self.conn.execute(
            "SELECT user_id, username, full_name FROM users WHERE chat_id = ?",
            (chat_id,),
        )
        rows = await cur.fetchall()
        # 1. Exact username / full_name match, then substring match
        best_uid = 0
        for r in rows:
            un = str(r["username"] or "").lower()
            fn = str(r["full_name"] or "").lower()
            if q == un or q == fn:
                best_uid = int(r["user_id"])
                break
        if not best_uid:
            for r in rows:
                un = str(r["username"] or "").lower()
                fn = str(r["full_name"] or "").lower()
                if (un and q in un) or (fn and q in fn):
                    best_uid = int(r["user_id"])
                    break
        if not best_uid:
            nick_cur = await self.conn.execute(
                "SELECT k, v FROM kv_store WHERE k LIKE ?",
                (f"nick:{chat_id}:%",),
            )
            for nr in await nick_cur.fetchall():
                if q in str(nr["v"] or "").lower():
                    try:
                        best_uid = int(str(nr["k"]).split(":")[-1])
                        break
                    except ValueError:
                        continue
        if not best_uid:
            return None
        return await self.get_user_profile(chat_id, best_uid)

    async def get_user_group_chats(self, user_id: int) -> list[int]:
        cursor = await self.conn.execute(
            """
            SELECT DISTINCT chat_id FROM users
            WHERE user_id = ? AND chat_id < 0
            ORDER BY chat_id DESC
            """,
            (user_id,),
        )
        rows = await cursor.fetchall()
        return [int(r["chat_id"]) for r in rows]

    async def get_tax_targets(
        self, chat_id: int, exclude_ids: tuple[int, ...] = ()
    ) -> tuple[Optional[tuple[int, str, int]], list[tuple[int, str, int]]]:
        placeholders = ",".join("?" for _ in exclude_ids) if exclude_ids else "-1"
        rows = await (
            await self.conn.execute(
                f"""
                SELECT user_id, username, full_name, points FROM users
                WHERE chat_id = ? AND user_id NOT IN ({placeholders})
                ORDER BY points DESC
                """,
                (chat_id, *exclude_ids),
            )
        ).fetchall()
        if not rows:
            return None, []
        def _fmt(r: aiosqlite.Row) -> tuple[int, str, int]:
            n = f"@{r['username']}" if r["username"] else (r["full_name"] or str(r["user_id"]))
            return int(r["user_id"]), n, int(r["points"])
        richest = _fmt(rows[0])
        poorest = [_fmt(r) for r in reversed(rows[1:])][:3]
        return richest, poorest

    async def get_two_random_users(
        self, chat_id: int, exclude_ids: tuple[int, ...] = ()
    ) -> list[tuple[int, str]]:
        placeholders = ",".join("?" for _ in exclude_ids) if exclude_ids else "-1"
        query = f"""
            SELECT user_id, username, full_name FROM users
            WHERE chat_id = ? AND user_id NOT IN ({placeholders})
            ORDER BY RANDOM()
            LIMIT 2
        """
        cursor = await self.conn.execute(query, (chat_id, *exclude_ids))
        rows = await cursor.fetchall()
        out: list[tuple[int, str]] = []
        for r in rows:
            name = f"@{r['username']}" if r["username"] else (r["full_name"] or str(r["user_id"]))
            out.append((int(r["user_id"]), name))
        return out

    async def get_chat_leaderboard(
        self, chat_id: int
    ) -> dict[str, list[tuple[str, int]]]:
        def _fmt(r: aiosqlite.Row) -> str:
            return f"@{r['username']}" if r["username"] else (r["full_name"] or str(r["user_id"]))

        top_conv: list[tuple[str, int]] = []
        for r in await (
            await self.conn.execute(
                "SELECT user_id, username, full_name, convictions FROM users WHERE chat_id = ? AND convictions > 0 ORDER BY convictions DESC LIMIT 3",
                (chat_id,),
            )
        ).fetchall():
            top_conv.append((_fmt(r), int(r["convictions"])))

        top_bs: list[tuple[str, int]] = []
        for r in await (
            await self.conn.execute(
                "SELECT user_id, username, full_name, bs_caught FROM users WHERE chat_id = ? AND bs_caught > 0 ORDER BY bs_caught DESC LIMIT 3",
                (chat_id,),
            )
        ).fetchall():
            top_bs.append((_fmt(r), int(r["bs_caught"])))

        top_pts: list[tuple[str, int]] = []
        for r in await (
            await self.conn.execute(
                "SELECT user_id, username, full_name, points FROM users WHERE chat_id = ? ORDER BY points DESC LIMIT 3",
                (chat_id,),
            )
        ).fetchall():
            top_pts.append((_fmt(r), int(r["points"])))

        top_quotes: list[tuple[str, int]] = []
        for r in await (
            await self.conn.execute(
                """
                SELECT author_name, COUNT(*) as cnt
                FROM saved_quotes
                WHERE chat_id = ? AND is_saved = 1
                GROUP BY author_id
                ORDER BY cnt DESC
                LIMIT 3
                """,
                (chat_id,),
            )
        ).fetchall():
            top_quotes.append((str(r["author_name"]), int(r["cnt"])))

        return {
            "convictions": top_conv,
            "bs": top_bs,
            "points": top_pts,
            "quotes": top_quotes,
        }

    async def get_chat_summary_stats(self, chat_id: int) -> tuple[int, int]:
        c_cur = await self.conn.execute(
            "SELECT COUNT(*) as cnt FROM cases WHERE chat_id = ?", (chat_id,)
        )
        c_row = await c_cur.fetchone()
        q_cur = await self.conn.execute(
            "SELECT COUNT(*) as cnt FROM saved_quotes WHERE chat_id = ? AND is_saved = 1",
            (chat_id,),
        )
        q_row = await q_cur.fetchone()
        return (
            int(c_row["cnt"]) if c_row else 0,
            int(q_row["cnt"]) if q_row else 0,
        )

    async def get_user_profile(self, chat_id: int, user_id: int) -> Optional[UserProfile]:
        cursor = await self.conn.execute(
            "SELECT * FROM users WHERE chat_id = ? AND user_id = ?",
            (chat_id, user_id),
        )
        row = await cursor.fetchone()
        if not row:
            return None
        return UserProfile(
            chat_id=row["chat_id"],
            user_id=row["user_id"],
            username=row["username"],
            full_name=row["full_name"],
            points=row["points"],
            convictions=row["convictions"],
            bs_caught=row["bs_caught"],
            title=row["title"],
            active_curse=row["active_curse"],
            curse_until=row["curse_until"],
            last_article=row["last_article"],
        )

    async def set_curse(
        self, chat_id: int, user_id: int, curse_type: str, minutes: int
    ) -> float:
        until = time.time() + minutes * 60
        await self.conn.execute(
            """
            UPDATE users SET active_curse = ?, curse_until = ?
            WHERE chat_id = ? AND user_id = ?
            """,
            (curse_type, until, chat_id, user_id),
        )
        await self.conn.commit()
        return until

    async def clear_curse(self, chat_id: int, user_id: int) -> None:
        await self.conn.execute(
            """
            UPDATE users SET active_curse = NULL, curse_until = 0
            WHERE chat_id = ? AND user_id = ?
            """,
            (chat_id, user_id),
        )
        await self.conn.commit()

    async def set_temp_title(
        self,
        chat_id: int,
        user_id: int,
        shame_title: str,
        prev_tag: Optional[str],
        minutes: int,
    ) -> float:
        now = time.time()
        until = now + minutes * 60
        cursor = await self.conn.execute(
            "SELECT prev_tag, title_until FROM users WHERE chat_id = ? AND user_id = ?",
            (chat_id, user_id),
        )
        row = await cursor.fetchone()
        # Preserve original tag if a temporary shame tag is already active.
        keep_prev = (
            row["prev_tag"]
            if row and row["title_until"] and row["title_until"] > now
            else prev_tag
        )
        await self.conn.execute(
            """
            UPDATE users
            SET title = ?, prev_tag = ?, title_until = ?
            WHERE chat_id = ? AND user_id = ?
            """,
            (shame_title, keep_prev, until, chat_id, user_id),
        )
        await self.conn.commit()
        return until

    async def clear_title_and_get_prev(
        self, chat_id: int, user_id: int
    ) -> tuple[bool, Optional[str]]:
        cursor = await self.conn.execute(
            "SELECT title, prev_tag, title_until FROM users WHERE chat_id = ? AND user_id = ?",
            (chat_id, user_id),
        )
        row = await cursor.fetchone()
        if not row:
            return False, None
        had_title = bool(row["title"]) or bool(row["title_until"])
        prev_tag = row["prev_tag"]
        await self.conn.execute(
            """
            UPDATE users SET title = '', prev_tag = NULL, title_until = 0
            WHERE chat_id = ? AND user_id = ?
            """,
            (chat_id, user_id),
        )
        await self.conn.commit()
        return had_title, prev_tag

    async def get_expired_titles(self) -> list[tuple[int, int, str, Optional[str]]]:
        now = time.time()
        cursor = await self.conn.execute(
            """
            SELECT chat_id, user_id, username, full_name, prev_tag
            FROM users
            WHERE title_until > 0 AND title_until <= ?
            """,
            (now,),
        )
        rows = await cursor.fetchall()
        result: list[tuple[int, int, str, Optional[str]]] = []
        for r in rows:
            name = f"@{r['username']}" if r["username"] else (r["full_name"] or str(r["user_id"]))
            result.append((int(r["chat_id"]), int(r["user_id"]), name, r["prev_tag"]))
        return result

    async def get_active_curse(self, chat_id: int, user_id: int) -> Optional[str]:
        cursor = await self.conn.execute(
            "SELECT active_curse, curse_until FROM users WHERE chat_id = ? AND user_id = ?",
            (chat_id, user_id),
        )
        row = await cursor.fetchone()
        if not row or not row["active_curse"]:
            return None
        if row["curse_until"] <= time.time():
            await self.conn.execute(
                "UPDATE users SET active_curse = NULL, curse_until = 0 WHERE chat_id = ? AND user_id = ?",
                (chat_id, user_id),
            )
            await self.conn.commit()
            return None
        return str(row["active_curse"])

    async def add_conviction(
        self, chat_id: int, user_id: int, article: str, title: Optional[str] = None
    ) -> None:
        if title:
            await self.conn.execute(
                """
                UPDATE users
                SET convictions = convictions + 1, last_article = ?, title = ?
                WHERE chat_id = ? AND user_id = ?
                """,
                (article, title, chat_id, user_id),
            )
        else:
            await self.conn.execute(
                """
                UPDATE users
                SET convictions = convictions + 1, last_article = ?
                WHERE chat_id = ? AND user_id = ?
                """,
                (article, chat_id, user_id),
            )
        await self.conn.commit()

    async def increment_bs(self, chat_id: int, user_id: int) -> None:
        await self.conn.execute(
            "UPDATE users SET bs_caught = bs_caught + 1 WHERE chat_id = ? AND user_id = ?",
            (chat_id, user_id),
        )
        await self.conn.commit()

    async def adjust_points(
        self, chat_id: int, user_id: int, delta: int, reason: str = ""
    ) -> int:
        await self.conn.execute(
            """
            UPDATE users
            SET points = MAX(0, points + ?)
            WHERE chat_id = ? AND user_id = ?
            """,
            (delta, chat_id, user_id),
        )
        cursor = await self.conn.execute(
            "SELECT points FROM users WHERE chat_id = ? AND user_id = ?",
            (chat_id, user_id),
        )
        row = await cursor.fetchone()
        new_bal = int(row["points"]) if row else 0
        if delta != 0 and row is not None:
            lbl = (reason or ("Начисление" if delta > 0 else "Списание")).strip()[:80]
            await self.conn.execute(
                """
                INSERT INTO economy_log (chat_id, user_id, delta, reason, balance_after, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (chat_id, user_id, delta, lbl, new_bal, time.time()),
            )
        await self.conn.commit()
        return new_bal

    @staticmethod
    def _today_msk_key() -> str:
        from datetime import datetime, timedelta, timezone
        return (datetime.now(timezone.utc) + timedelta(hours=3)).strftime("%Y-%m-%d")

    async def get_daily_chat_earned(self, chat_id: int, user_id: int) -> int:
        day_key = self._today_msk_key()
        cur = await self.conn.execute(
            "SELECT day_key, earned_pts FROM daily_chat_earnings WHERE chat_id = ? AND user_id = ?",
            (chat_id, user_id),
        )
        row = await cur.fetchone()
        if not row or str(row["day_key"]) != day_key:
            return 0
        return int(row["earned_pts"] or 0)

    async def try_award_chat_points(
        self, chat_id: int, user_id: int, raw_points: int, daily_cap: int = 120
    ) -> int:
        """Award chat activity points up to daily_cap; returns actually awarded points."""
        if raw_points <= 0 or daily_cap <= 0:
            return 0
        day_key = self._today_msk_key()
        cur = await self.conn.execute(
            "SELECT day_key, earned_pts FROM daily_chat_earnings WHERE chat_id = ? AND user_id = ?",
            (chat_id, user_id),
        )
        row = await cur.fetchone()
        already = int(row["earned_pts"] or 0) if (row and str(row["day_key"]) == day_key) else 0
        room = max(0, daily_cap - already)
        granted = min(raw_points, room)
        if granted <= 0:
            return 0
        new_total = already + granted
        await self.conn.execute(
            """
            INSERT INTO daily_chat_earnings (chat_id, user_id, day_key, earned_pts)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(chat_id, user_id) DO UPDATE SET
                day_key = excluded.day_key,
                earned_pts = excluded.earned_pts
            """,
            (chat_id, user_id, day_key, new_total),
        )
        await self.conn.execute(
            "UPDATE users SET points = MAX(0, points + ?) WHERE chat_id = ? AND user_id = ?",
            (granted, chat_id, user_id),
        )
        await self.conn.commit()
        return granted

    async def grant_perk(
        self,
        chat_id: int,
        user_id: int,
        perk_type: str,
        *,
        minutes: int = 0,
        charges: int = 0,
    ) -> int:
        """Grant a timed perk (minutes > 0) or charge-based perk (charges > 0) in SQLite."""
        now = time.time()
        cur = await self.conn.execute(
            "SELECT charges, expires_at FROM user_perks WHERE chat_id = ? AND user_id = ? AND perk_type = ?",
            (chat_id, user_id, perk_type),
        )
        row = await cur.fetchone()
        if minutes > 0:
            base = max(now, float(row["expires_at"])) if row else now
            new_exp = base + minutes * 60
            await self.conn.execute(
                """
                INSERT INTO user_perks (chat_id, user_id, perk_type, charges, expires_at)
                VALUES (?, ?, ?, 1, ?)
                ON CONFLICT(chat_id, user_id, perk_type) DO UPDATE SET
                    expires_at = excluded.expires_at
                """,
                (chat_id, user_id, perk_type, new_exp),
            )
            await self.conn.commit()
            return int(max(1, new_exp - now))
        add_c = max(1, charges)
        new_c = (int(row["charges"]) if row else 0) + add_c
        await self.conn.execute(
            """
            INSERT INTO user_perks (chat_id, user_id, perk_type, charges, expires_at)
            VALUES (?, ?, ?, ?, 0)
            ON CONFLICT(chat_id, user_id, perk_type) DO UPDATE SET
                charges = excluded.charges,
                expires_at = 0
            """,
            (chat_id, user_id, perk_type, new_c),
        )
        await self.conn.commit()
        return new_c

    async def get_perk_remaining(
        self, chat_id: int, user_id: int, perk_type: str
    ) -> int:
        """Return remaining seconds (timed) or charges (charge-based), pruning expired rows."""
        cur = await self.conn.execute(
            "SELECT charges, expires_at FROM user_perks WHERE chat_id = ? AND user_id = ? AND perk_type = ?",
            (chat_id, user_id, perk_type),
        )
        row = await cur.fetchone()
        if not row:
            return 0
        exp = float(row["expires_at"] or 0)
        if exp > 0:
            rem = int(exp - time.time())
            if rem <= 0:
                await self.conn.execute(
                    "DELETE FROM user_perks WHERE chat_id = ? AND user_id = ? AND perk_type = ?",
                    (chat_id, user_id, perk_type),
                )
                await self.conn.commit()
                return 0
            return rem
        return max(0, int(row["charges"] or 0))

    async def consume_perk(
        self, chat_id: int, user_id: int, perk_type: str
    ) -> bool:
        """Consume 1 charge or remove an active timed perk; returns True if consumed."""
        cur = await self.conn.execute(
            "SELECT charges, expires_at FROM user_perks WHERE chat_id = ? AND user_id = ? AND perk_type = ?",
            (chat_id, user_id, perk_type),
        )
        row = await cur.fetchone()
        if not row:
            return False
        exp = float(row["expires_at"] or 0)
        if exp > 0:
            if exp <= time.time():
                await self.conn.execute(
                    "DELETE FROM user_perks WHERE chat_id = ? AND user_id = ? AND perk_type = ?",
                    (chat_id, user_id, perk_type),
                )
                await self.conn.commit()
                return False
            await self.conn.execute(
                "DELETE FROM user_perks WHERE chat_id = ? AND user_id = ? AND perk_type = ?",
                (chat_id, user_id, perk_type),
            )
            await self.conn.commit()
            return True
        ch = int(row["charges"] or 0)
        if ch <= 0:
            await self.conn.execute(
                "DELETE FROM user_perks WHERE chat_id = ? AND user_id = ? AND perk_type = ?",
                (chat_id, user_id, perk_type),
            )
            await self.conn.commit()
            return False
        if ch > 1:
            await self.conn.execute(
                "UPDATE user_perks SET charges = ? WHERE chat_id = ? AND user_id = ? AND perk_type = ?",
                (ch - 1, chat_id, user_id, perk_type),
            )
        else:
            await self.conn.execute(
                "DELETE FROM user_perks WHERE chat_id = ? AND user_id = ? AND perk_type = ?",
                (chat_id, user_id, perk_type),
            )
        await self.conn.commit()
        return True

    async def list_active_perks(self, chat_id: int, user_id: int) -> dict[str, int]:
        """Return {perk_type: remaining_seconds_or_charges} for user."""
        now = time.time()
        await self.conn.execute(
            "DELETE FROM user_perks WHERE chat_id = ? AND user_id = ? AND expires_at > 0 AND expires_at <= ?",
            (chat_id, user_id, now),
        )
        await self.conn.commit()
        cur = await self.conn.execute(
            "SELECT perk_type, charges, expires_at FROM user_perks WHERE chat_id = ? AND user_id = ?",
            (chat_id, user_id),
        )
        rows = await cur.fetchall()
        out: dict[str, int] = {}
        for r in rows:
            exp = float(r["expires_at"] or 0)
            val = int(max(1, exp - now)) if exp > 0 else int(r["charges"] or 0)
            if val > 0:
                out[str(r["perk_type"])] = val
        return out

    async def list_chat_perk_holders(
        self, chat_id: int, perk_types: tuple[str, ...], exclude_user_id: int = 0
    ) -> list[tuple[int, str, int]]:
        """Return [(user_id, perk_type, val)] for active perks in chat."""
        if not perk_types:
            return []
        now = time.time()
        await self.conn.execute(
            "DELETE FROM user_perks WHERE chat_id = ? AND expires_at > 0 AND expires_at <= ?",
            (chat_id, now),
        )
        await self.conn.commit()
        placeholders = ",".join("?" for _ in perk_types)
        cur = await self.conn.execute(
            f"""
            SELECT user_id, perk_type, charges, expires_at
            FROM user_perks
            WHERE chat_id = ? AND user_id != ? AND perk_type IN ({placeholders})
            """,
            (chat_id, exclude_user_id, *perk_types),
        )
        rows = await cur.fetchall()
        res: list[tuple[int, str, int]] = []
        for r in rows:
            exp = float(r["expires_at"] or 0)
            val = int(max(1, exp - now)) if exp > 0 else int(r["charges"] or 0)
            if val > 0:
                res.append((int(r["user_id"]), str(r["perk_type"]), val))
        return res

    async def create_case(
        self,
        chat_id: int,
        plaintiff_id: int,
        defendant_id: int,
        defendant_name: str,
        article: str,
        accusation: str,
    ) -> int:
        cursor = await self.conn.execute(
            """
            INSERT INTO cases (
                chat_id, plaintiff_id, defendant_id, defendant_name,
                article, accusation, status, created_at
            )
            VALUES (?, ?, ?, ?, ?, ?, 'open', ?)
            """,
            (
                chat_id,
                plaintiff_id,
                defendant_id,
                defendant_name,
                article,
                accusation,
                time.time(),
            ),
        )
        await self.conn.commit()
        return int(cursor.lastrowid)

    async def set_case_message_id(self, case_id: int, message_id: int) -> None:
        await self.conn.execute(
            "UPDATE cases SET message_id = ? WHERE case_id = ?",
            (message_id, case_id),
        )
        await self.conn.commit()

    async def get_case(self, case_id: int) -> Optional[CourtCase]:
        cursor = await self.conn.execute(
            "SELECT * FROM cases WHERE case_id = ?", (case_id,)
        )
        row = await cursor.fetchone()
        if not row:
            return None
        return CourtCase(
            case_id=row["case_id"],
            chat_id=row["chat_id"],
            plaintiff_id=row["plaintiff_id"],
            defendant_id=row["defendant_id"],
            defendant_name=row["defendant_name"],
            article=row["article"],
            accusation=row["accusation"],
            status=row["status"],
            message_id=row["message_id"],
        )

    async def cast_vote(self, case_id: int, voter_id: int, choice: str) -> bool:
        cur = await self.conn.execute(
            "SELECT 1 FROM votes WHERE case_id = ? AND voter_id = ?",
            (case_id, voter_id),
        )
        is_first = (await cur.fetchone()) is None
        await self.conn.execute(
            """
            INSERT INTO votes (case_id, voter_id, choice)
            VALUES (?, ?, ?)
            ON CONFLICT(case_id, voter_id) DO UPDATE SET choice = excluded.choice
            """,
            (case_id, voter_id, choice),
        )
        await self.conn.commit()
        return is_first

    async def add_vote_boost(self, case_id: int, choice: str, weight: int = 2) -> None:
        await self.conn.execute(
            "INSERT INTO case_boosts (case_id, choice, weight) VALUES (?, ?, ?)",
            (case_id, choice, weight),
        )
        await self.conn.commit()

    async def get_vote_counts(self, case_id: int) -> dict[str, int]:
        counts: dict[str, int] = {}
        cursor = await self.conn.execute(
            "SELECT choice, COUNT(*) as cnt FROM votes WHERE case_id = ? GROUP BY choice",
            (case_id,),
        )
        for r in await cursor.fetchall():
            counts[str(r["choice"])] = counts.get(str(r["choice"]), 0) + int(r["cnt"])

        cursor2 = await self.conn.execute(
            "SELECT choice, COALESCE(SUM(weight), 0) as cnt FROM case_boosts WHERE case_id = ? GROUP BY choice",
            (case_id,),
        )
        for r in await cursor2.fetchall():
            counts[str(r["choice"])] = counts.get(str(r["choice"]), 0) + int(r["cnt"])
        return counts

    async def close_case(self, case_id: int, status: str) -> None:
        await self.conn.execute(
            "UPDATE cases SET status = ? WHERE case_id = ?",
            (status, case_id),
        )
        await self.conn.commit()

    async def add_promise(
        self, chat_id: int, user_id: int, username: str, text: str
    ) -> int:
        cursor = await self.conn.execute(
            """
            INSERT INTO promises (chat_id, user_id, username, text, created_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            (chat_id, user_id, username, text[:300], time.time()),
        )
        await self.conn.commit()
        return int(cursor.lastrowid)

    async def get_promises(self, chat_id: int, limit: int = 10) -> list[dict[str, object]]:
        cursor = await self.conn.execute(
            """
            SELECT id, username, text, created_at FROM promises
            WHERE chat_id = ?
            ORDER BY id DESC
            LIMIT ?
            """,
            (chat_id, limit),
        )
        rows = await cursor.fetchall()
        return [
            {
                "id": int(r["id"]),
                "username": str(r["username"]),
                "text": str(r["text"]),
                "created_at": float(r["created_at"]),
            }
            for r in rows
        ]

    async def prune_old_messages(self, max_age_seconds: int = 86400) -> int:
        """Delete messages older than max_age_seconds (default 24h) and reclaim space."""
        cutoff = time.time() - max_age_seconds
        cursor = await self.conn.execute(
            "DELETE FROM messages WHERE created_at < ?",
            (cutoff,),
        )
        await self.conn.execute(
            "DELETE FROM message_embeddings WHERE created_at < ? OR msg_id NOT IN (SELECT id FROM messages)",
            (cutoff,),
        )
        await self.conn.commit()
        deleted = int(cursor.rowcount or 0)
        if deleted > 0:
            await self.conn.execute("VACUUM")
        return deleted

    async def save_quote_cache(
        self,
        chat_id: int,
        author_id: int,
        author_name: str,
        text: str,
        file_id: str,
        saved_by: int = 0,
        is_saved: bool = False,
    ) -> int:
        cursor = await self.conn.execute(
            """
            INSERT INTO saved_quotes (
                chat_id, author_id, author_name, text, file_id,
                saved_by, is_saved, sticker_added, created_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, 0, ?)
            """,
            (
                chat_id,
                author_id,
                author_name,
                text[:400],
                file_id,
                saved_by,
                1 if is_saved else 0,
                time.time(),
            ),
        )
        await self.conn.commit()
        return int(cursor.lastrowid)

    async def get_quote_by_id(self, quote_id: int) -> Optional[dict[str, object]]:
        cursor = await self.conn.execute(
            """
            SELECT id, chat_id, author_id, author_name, text, file_id,
                   saved_by, is_saved, sticker_added, created_at
            FROM saved_quotes
            WHERE id = ?
            """,
            (quote_id,),
        )
        row = await cursor.fetchone()
        if not row:
            return None
        return {
            "id": int(row["id"]),
            "chat_id": int(row["chat_id"]),
            "author_id": int(row["author_id"]),
            "author_name": str(row["author_name"]),
            "text": str(row["text"]),
            "file_id": str(row["file_id"]),
            "saved_by": int(row["saved_by"]),
            "is_saved": bool(row["is_saved"]),
            "sticker_added": bool(row["sticker_added"]),
            "created_at": float(row["created_at"]),
        }

    async def mark_quote_saved(
        self, quote_id: int, saved_by: int
    ) -> tuple[bool, bool, Optional[dict[str, object]]]:
        """Mark quote as saved. Returns (found, already_saved, quote_dict)."""
        q = await self.get_quote_by_id(quote_id)
        if not q:
            return False, False, None
        if q["is_saved"]:
            return True, True, q
        await self.conn.execute(
            "UPDATE saved_quotes SET is_saved = 1, saved_by = ? WHERE id = ?",
            (saved_by, quote_id),
        )
        await self.conn.commit()
        q["is_saved"] = True
        q["saved_by"] = saved_by
        return True, False, q

    async def mark_quote_sticker_added(self, quote_id: int) -> None:
        await self.conn.execute(
            "UPDATE saved_quotes SET sticker_added = 1 WHERE id = ?",
            (quote_id,),
        )
        await self.conn.commit()

    async def try_claim_quote_sticker(self, quote_id: int) -> bool:
        q = await self.get_quote_by_id(quote_id)
        if not q or q["sticker_added"]:
            return False
        text = str(q["text"] or "")
        if text and not text.startswith("["):
            dup = await self.conn.execute(
                """
                SELECT 1 FROM saved_quotes
                WHERE chat_id = ? AND author_id = ? AND text = ? AND sticker_added = 1
                LIMIT 1
                """,
                (int(q["chat_id"]), int(q["author_id"]), text),
            )
            if await dup.fetchone():
                return False
        cur = await self.conn.execute(
            "UPDATE saved_quotes SET sticker_added = 1 WHERE id = ? AND sticker_added = 0",
            (quote_id,),
        )
        await self.conn.commit()
        return cur.rowcount > 0

    async def unclaim_quote_sticker(self, quote_id: int) -> None:
        await self.conn.execute(
            "UPDATE saved_quotes SET sticker_added = 0 WHERE id = ?",
            (quote_id,),
        )
        await self.conn.commit()

    async def get_saved_quotes(
        self, chat_id: int, author_id: Optional[int] = None, limit: int = 50
    ) -> list[dict[str, object]]:
        if author_id is not None:
            cursor = await self.conn.execute(
                """
                SELECT id, chat_id, author_id, author_name, text, file_id,
                       saved_by, is_saved, sticker_added, created_at
                FROM saved_quotes
                WHERE chat_id = ? AND author_id = ? AND is_saved = 1
                ORDER BY id DESC
                LIMIT ?
                """,
                (chat_id, author_id, limit),
            )
        else:
            cursor = await self.conn.execute(
                """
                SELECT id, chat_id, author_id, author_name, text, file_id,
                       saved_by, is_saved, sticker_added, created_at
                FROM saved_quotes
                WHERE chat_id = ? AND is_saved = 1
                ORDER BY id DESC
                LIMIT ?
                """,
                (chat_id, limit),
            )
        rows = await cursor.fetchall()
        return [
            {
                "id": int(r["id"]),
                "chat_id": int(r["chat_id"]),
                "author_id": int(r["author_id"]),
                "author_name": str(r["author_name"]),
                "text": str(r["text"]),
                "file_id": str(r["file_id"]),
                "saved_by": int(r["saved_by"]),
                "is_saved": bool(r["is_saved"]),
                "sticker_added": bool(r["sticker_added"]),
                "created_at": float(r["created_at"]),
            }
            for r in rows
        ]

    async def get_latest_sticker_pack(self, chat_id: int) -> Optional[dict[str, object]]:
        cursor = await self.conn.execute(
            """
            SELECT chat_id, pack_index, pack_name, owner_id, sticker_count
            FROM chat_sticker_packs
            WHERE chat_id = ?
            ORDER BY pack_index DESC
            LIMIT 1
            """,
            (chat_id,),
        )
        row = await cursor.fetchone()
        if not row:
            return None
        return {
            "chat_id": int(row["chat_id"]),
            "pack_index": int(row["pack_index"]),
            "pack_name": str(row["pack_name"]),
            "owner_id": int(row["owner_id"]),
            "sticker_count": int(row["sticker_count"]),
        }

    async def delete_saved_quote(self, quote_id: int) -> None:
        await self.conn.execute(
            "UPDATE saved_quotes SET is_saved = 0 WHERE id = ?",
            (quote_id,),
        )
        await self.conn.commit()

    async def get_user_saved_quote_texts(
        self, chat_id: int, user_id: int, exclude_text: str = "", limit: int = 15
    ) -> list[str]:
        cursor = await self.conn.execute(
            """
            SELECT text FROM saved_quotes
            WHERE chat_id = ? AND author_id = ? AND is_saved = 1 AND text != ?
            ORDER BY id DESC
            LIMIT ?
            """,
            (chat_id, user_id, exclude_text, limit),
        )
        rows = await cursor.fetchall()
        return [str(r["text"]) for r in rows]

    async def get_user_dossier_extras(self, chat_id: int, user_id: int) -> dict[str, object]:
        now = time.time()
        cursor = await self.conn.execute(
            """
            SELECT active_curse, curse_until, title_until
            FROM users
            WHERE chat_id = ? AND user_id = ?
            """,
            (chat_id, user_id),
        )
        u_row = await cursor.fetchone()

        q_cur = await self.conn.execute(
            "SELECT COUNT(*) as cnt FROM saved_quotes WHERE chat_id = ? AND author_id = ? AND is_saved = 1",
            (chat_id, user_id),
        )
        q_row = await q_cur.fetchone()

        p_cur = await self.conn.execute(
            "SELECT COUNT(*) as cnt FROM promises WHERE chat_id = ? AND user_id = ?",
            (chat_id, user_id),
        )
        p_row = await p_cur.fetchone()

        active_curse = None
        curse_left_min = 0
        title_left_min = 0
        if u_row:
            c_until = float(u_row["curse_until"] or 0)
            if u_row["active_curse"] and c_until > now:
                active_curse = str(u_row["active_curse"])
                curse_left_min = max(1, int((c_until - now + 59) // 60))
            t_until = float(u_row["title_until"] or 0)
            if t_until > now:
                title_left_min = max(1, int((t_until - now + 59) // 60))

        return {
            "active_curse": active_curse,
            "curse_left_min": curse_left_min,
            "title_left_min": title_left_min,
            "saved_quotes_count": int(q_row["cnt"]) if q_row else 0,
            "promises_count": int(p_row["cnt"]) if p_row else 0,
        }

    async def get_daily_status(
        self, chat_id: int, user_id: int, now: Optional[float] = None
    ) -> tuple[bool, int, int]:
        """Return (can_claim, seconds_left, current_streak)."""
        now_ts = time.time() if now is None else now
        cooldown = 20 * 3600
        cur = await self.conn.execute(
            "SELECT last_daily, daily_streak FROM users WHERE chat_id = ? AND user_id = ?",
            (chat_id, user_id),
        )
        row = await cur.fetchone()
        if not row:
            return True, 0, 0
        last_daily = float(row["last_daily"] or 0)
        streak = int(row["daily_streak"] or 0)
        elapsed = now_ts - last_daily
        if last_daily > 0 and elapsed < cooldown:
            return False, int(cooldown - elapsed), streak
        return True, 0, streak

    async def claim_daily_bonus(
        self, chat_id: int, user_id: int, now: Optional[float] = None
    ) -> tuple[bool, int, int, int, int, int]:
        """Claim daily bonus.

        Returns (claimed, seconds_left, reward, streak, new_balance, poverty_bonus).
        """
        now_ts = time.time() if now is None else now
        cooldown = 20 * 3600
        streak_window = 48 * 3600
        cur = await self.conn.execute(
            "SELECT points, last_daily, daily_streak FROM users WHERE chat_id = ? AND user_id = ?",
            (chat_id, user_id),
        )
        row = await cur.fetchone()
        points = int(row["points"]) if row else self.starting_points
        last_daily = float(row["last_daily"] or 0) if row else 0.0
        old_streak = int(row["daily_streak"] or 0) if row else 0

        if last_daily > 0 and (now_ts - last_daily) < cooldown:
            return False, int(cooldown - (now_ts - last_daily)), 0, old_streak, points, 0

        if last_daily > 0 and (now_ts - last_daily) <= streak_window:
            streak = old_streak + 1
        else:
            streak = 1

        base = 40
        streak_bonus = min(40, (streak - 1) * 5)
        poverty_bonus = 20 if points < 15 else 0
        reward = base + streak_bonus + poverty_bonus
        new_balance = points + reward

        await self.conn.execute(
            """
            UPDATE users
            SET points = ?, last_daily = ?, daily_streak = ?
            WHERE chat_id = ? AND user_id = ?
            """,
            (new_balance, now_ts, streak, chat_id, user_id),
        )
        await self.conn.execute(
            """
            INSERT INTO economy_log (chat_id, user_id, delta, reason, balance_after, created_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (chat_id, user_id, reward, f"Ежедневный бонус (стрик {streak}д)", new_balance, now_ts),
        )
        await self.conn.commit()
        return True, 0, reward, streak, new_balance, poverty_bonus

    async def create_bet(
        self, chat_id: int, creator_id: int, creator_name: str, topic: str
    ) -> int:
        cursor = await self.conn.execute(
            """
            INSERT INTO bets (chat_id, creator_id, creator_name, topic, status, created_at)
            VALUES (?, ?, ?, ?, 'open', ?)
            """,
            (chat_id, creator_id, creator_name, topic[:250], time.time()),
        )
        await self.conn.commit()
        return int(cursor.lastrowid)

    async def set_bet_message_id(self, bet_id: int, message_id: int) -> None:
        await self.conn.execute(
            "UPDATE bets SET message_id = ? WHERE bet_id = ?",
            (message_id, bet_id),
        )
        await self.conn.commit()

    async def get_bet(self, bet_id: int) -> Optional[dict[str, object]]:
        cur = await self.conn.execute(
            """
            SELECT bet_id, chat_id, creator_id, creator_name, topic, status, message_id, created_at
            FROM bets WHERE bet_id = ?
            """,
            (bet_id,),
        )
        r = await cur.fetchone()
        if not r:
            return None
        return {
            "bet_id": int(r["bet_id"]),
            "chat_id": int(r["chat_id"]),
            "creator_id": int(r["creator_id"]),
            "creator_name": str(r["creator_name"]),
            "topic": str(r["topic"]),
            "status": str(r["status"]),
            "message_id": int(r["message_id"]) if r["message_id"] is not None else None,
            "created_at": float(r["created_at"]),
        }

    async def place_bet_wager(
        self, bet_id: int, user_id: int, user_name: str, side: str, amount: int
    ) -> tuple[bool, str]:
        """Place or add to a wager. Returns (ok, error_msg)."""
        cur = await self.conn.execute(
            "SELECT side, amount FROM bet_wagers WHERE bet_id = ? AND user_id = ?",
            (bet_id, user_id),
        )
        row = await cur.fetchone()
        if row and str(row["side"]) != side:
            old_label = "ДА" if str(row["side"]) == "yes" else "НЕТ"
            return False, f"Ты уже поставил на «{old_label}»! Переобуваться нельзя."

        if row:
            await self.conn.execute(
                "UPDATE bet_wagers SET amount = amount + ?, user_name = ? WHERE bet_id = ? AND user_id = ?",
                (amount, user_name, bet_id, user_id),
            )
        else:
            await self.conn.execute(
                "INSERT INTO bet_wagers (bet_id, user_id, user_name, side, amount) VALUES (?, ?, ?, ?, ?)",
                (bet_id, user_id, user_name, side, amount),
            )
        await self.conn.commit()
        return True, ""

    async def get_bet_wagers(self, bet_id: int) -> list[dict[str, object]]:
        cur = await self.conn.execute(
            "SELECT user_id, user_name, side, amount FROM bet_wagers WHERE bet_id = ?",
            (bet_id,),
        )
        rows = await cur.fetchall()
        return [
            {
                "user_id": int(r["user_id"]),
                "user_name": str(r["user_name"]),
                "side": str(r["side"]),
                "amount": int(r["amount"]),
            }
            for r in rows
        ]

    async def close_bet(self, bet_id: int, status: str) -> None:
        await self.conn.execute(
            "UPDATE bets SET status = ? WHERE bet_id = ?",
            (status, bet_id),
        )
        await self.conn.commit()

    async def get_treasury(self, chat_id: int) -> int:
        cur = await self.conn.execute(
            "SELECT balance FROM chat_treasury WHERE chat_id = ?",
            (chat_id,),
        )
        row = await cur.fetchone()
        if row:
            return int(row["balance"])
        await self.conn.execute(
            "INSERT OR IGNORE INTO chat_treasury (chat_id, balance) VALUES (?, 100)",
            (chat_id,),
        )
        await self.conn.commit()
        return 100

    async def adjust_treasury(self, chat_id: int, delta: int) -> int:
        current = await self.get_treasury(chat_id)
        new_bal = max(0, current + delta)
        await self.conn.execute(
            """
            INSERT INTO chat_treasury (chat_id, balance) VALUES (?, ?)
            ON CONFLICT(chat_id) DO UPDATE SET balance = excluded.balance
            """,
            (chat_id, new_bal),
        )
        await self.conn.commit()
        return new_bal

    async def get_user_achievements(
        self, chat_id: int, user_id: int
    ) -> tuple[list[tuple[str, str]], list[tuple[str, str]]]:
        """Compute (unlocked, locked) achievements as lists of (title, description)."""
        u_cur = await self.conn.execute(
            """
            SELECT points, convictions, bs_caught, daily_streak
            FROM users WHERE chat_id = ? AND user_id = ?
            """,
            (chat_id, user_id),
        )
        u_row = await u_cur.fetchone()
        points = int(u_row["points"]) if u_row else 0
        convictions = int(u_row["convictions"]) if u_row else 0
        bs_caught = int(u_row["bs_caught"]) if u_row else 0
        streak = int(u_row["daily_streak"]) if u_row else 0

        q_row = await (
            await self.conn.execute(
                "SELECT COUNT(*) as cnt FROM saved_quotes WHERE chat_id = ? AND author_id = ? AND is_saved = 1",
                (chat_id, user_id),
            )
        ).fetchone()
        quotes_cnt = int(q_row["cnt"]) if q_row else 0

        p_row = await (
            await self.conn.execute(
                "SELECT COUNT(*) as cnt FROM promises WHERE chat_id = ? AND user_id = ?",
                (chat_id, user_id),
            )
        ).fetchone()
        prom_cnt = int(p_row["cnt"]) if p_row else 0

        b_row = await (
            await self.conn.execute(
                """
                SELECT COUNT(*) as cnt FROM bet_wagers bw
                JOIN bets b ON b.bet_id = bw.bet_id
                WHERE b.chat_id = ? AND bw.user_id = ?
                """,
                (chat_id, user_id),
            )
        ).fetchone()
        bets_cnt = int(b_row["cnt"]) if b_row else 0

        v_row = await (
            await self.conn.execute(
                """
                SELECT COUNT(*) as cnt FROM votes v
                JOIN cases c ON c.case_id = v.case_id
                WHERE c.chat_id = ? AND v.voter_id = ?
                """,
                (chat_id, user_id),
            )
        ).fetchone()
        votes_cnt = int(v_row["cnt"]) if v_row else 0

        rules: list[tuple[bool, str, str]] = [
            (convictions >= 1, "⚖️ Первая ходка", "Попасть под обвинительный приговор суда"),
            (convictions >= 5, "⛓ Рецидивист", "Набрать 5+ судимостей"),
            (bs_caught >= 3, "🤡 Штатный пиздабол", "Быть пойманным на пиздеже 3+ раза"),
            (points >= 500, "💰 Олигарх", "Накопить 500+ баллов на балансе"),
            (streak >= 3, "🔥 Завсегдатай", "Забирать /бонус 3 дня подряд"),
            (streak >= 7, "💎 Легенда стрика", "Забирать /бонус 7 дней подряд"),
            (quotes_cnt >= 3, "💬 Мем-генератор", "Иметь 3+ сохранённые цитаты в /цитаты"),
            (prom_cnt >= 3, "🤝 Хозяин слова", "Дать 3+ обещания через /обещание"),
            (bets_cnt >= 3, "📈 Игрок на бирже", "Сделать 3+ ставки в тотализаторе"),
            (votes_cnt >= 5, "🗳 Присяжный заседатель", "Проголосовать в 5+ судах"),
        ]
        unlocked = [(t, d) for ok, t, d in rules if ok]
        locked = [(t, d) for ok, t, d in rules if not ok]
        return unlocked, locked

    async def is_auto_reply_enabled(self, chat_id: int) -> bool:
        cache: dict[int, bool] = getattr(self, "_auto_reply_cache", {})
        if chat_id in cache:
            return cache[chat_id]
        cur = await self.conn.execute(
            "SELECT auto_reply FROM chat_settings WHERE chat_id = ?",
            (chat_id,),
        )
        row = await cur.fetchone()
        val = bool(row["auto_reply"]) if row else False
        cache[chat_id] = val
        self._auto_reply_cache = cache
        return val

    async def set_auto_reply(self, chat_id: int, enabled: bool) -> None:
        await self.conn.execute(
            """
            INSERT INTO chat_settings (chat_id, auto_reply) VALUES (?, ?)
            ON CONFLICT(chat_id) DO UPDATE SET auto_reply = excluded.auto_reply
            """,
            (chat_id, 1 if enabled else 0),
        )
        await self.conn.commit()
        cache: dict[int, bool] = getattr(self, "_auto_reply_cache", {})
        cache[chat_id] = enabled
        self._auto_reply_cache = cache

    async def get_kindness(self, chat_id: int) -> int:
        cache: dict[int, int] = getattr(self, "_kindness_cache", {})
        if chat_id in cache:
            return cache[chat_id]
        cur = await self.conn.execute(
            "SELECT kindness FROM chat_settings WHERE chat_id = ?",
            (chat_id,),
        )
        row = await cur.fetchone()
        val = max(0, min(100, int(row["kindness"]))) if row and row["kindness"] is not None else 0
        cache[chat_id] = val
        self._kindness_cache = cache
        return val

    async def set_kindness(self, chat_id: int, value: int) -> int:
        clamped = max(0, min(100, int(value)))
        await self.conn.execute(
            """
            INSERT INTO chat_settings (chat_id, kindness) VALUES (?, ?)
            ON CONFLICT(chat_id) DO UPDATE SET kindness = excluded.kindness
            """,
            (chat_id, clamped),
        )
        await self.conn.commit()
        cache: dict[int, int] = getattr(self, "_kindness_cache", {})
        cache[chat_id] = clamped
        self._kindness_cache = cache
        return clamped

    async def get_user_kindness(self, chat_id: int, user_id: int) -> Optional[int]:
        cache: dict[tuple[int, int], Optional[int]] = getattr(self, "_user_kindness_cache", {})
        key = (chat_id, user_id)
        if key in cache:
            return cache[key]
        cur = await self.conn.execute(
            "SELECT kindness FROM users WHERE chat_id = ? AND user_id = ?",
            (chat_id, user_id),
        )
        row = await cur.fetchone()
        val: Optional[int] = (
            max(0, min(100, int(row["kindness"])))
            if row and row["kindness"] is not None
            else None
        )
        cache[key] = val
        self._user_kindness_cache = cache
        return val

    async def set_user_kindness(
        self, chat_id: int, user_id: int, value: Optional[int]
    ) -> Optional[int]:
        clamped: Optional[int] = None if value is None else max(0, min(100, int(value)))
        await self.conn.execute(
            """
            INSERT INTO users (chat_id, user_id, kindness) VALUES (?, ?, ?)
            ON CONFLICT(chat_id, user_id) DO UPDATE SET kindness = excluded.kindness
            """,
            (chat_id, user_id, clamped),
        )
        await self.conn.commit()
        cache: dict[tuple[int, int], Optional[int]] = getattr(self, "_user_kindness_cache", {})
        cache[(chat_id, user_id)] = clamped
        self._user_kindness_cache = cache
        return clamped

    async def get_effective_kindness(self, chat_id: int, user_id: int) -> int:
        user_val = await self.get_user_kindness(chat_id, user_id)
        if user_val is not None:
            return user_val
        return await self.get_kindness(chat_id)

    async def get_quiet_hours(self, chat_id: int) -> str:
        cache: dict[int, str] = getattr(self, "_quiet_cache", {})
        if chat_id in cache:
            return cache[chat_id]
        cur = await self.conn.execute(
            "SELECT quiet_hours FROM chat_settings WHERE chat_id = ?",
            (chat_id,),
        )
        row = await cur.fetchone()
        val = str(row["quiet_hours"] or "") if row else ""
        cache[chat_id] = val
        self._quiet_cache = cache
        return val

    async def set_quiet_hours(self, chat_id: int, spec: str) -> str:
        clean = spec.strip()
        await self.conn.execute(
            """
            INSERT INTO chat_settings (chat_id, quiet_hours) VALUES (?, ?)
            ON CONFLICT(chat_id) DO UPDATE SET quiet_hours = excluded.quiet_hours
            """,
            (chat_id, clean),
        )
        await self.conn.commit()
        cache: dict[int, str] = getattr(self, "_quiet_cache", {})
        cache[chat_id] = clean
        self._quiet_cache = cache
        return clean

    async def is_quiet_now(
        self, chat_id: int, now_dt: Optional[datetime.datetime] = None
    ) -> bool:
        spec = await self.get_quiet_hours(chat_id)
        if not spec or "-" not in spec:
            return False
        try:
            start_s, end_s = spec.split("-", 1)
            sh, sm = (int(x) for x in start_s.strip().split(":", 1))
            eh, em = (int(x) for x in end_s.strip().split(":", 1))
            dt = now_dt or datetime.datetime.now()
            cur_min = dt.hour * 60 + dt.minute
            start_min = sh * 60 + sm
            end_min = eh * 60 + em
        except Exception:
            return False
        if start_min == end_min:
            return False
        if start_min < end_min:
            return start_min <= cur_min < end_min
        return cur_min >= start_min or cur_min < end_min

    async def get_admin_log_target(self, chat_id: int) -> Optional[int]:
        cache: dict[int, Optional[int]] = getattr(self, "_admin_log_cache", {})
        if chat_id in cache:
            return cache[chat_id]
        cur = await self.conn.execute(
            "SELECT admin_log_chat_id FROM chat_settings WHERE chat_id = ?",
            (chat_id,),
        )
        row = await cur.fetchone()
        val = int(row["admin_log_chat_id"]) if row and row["admin_log_chat_id"] is not None else None
        cache[chat_id] = val
        self._admin_log_cache = cache
        return val

    async def set_admin_log_target(self, chat_id: int, target_id: Optional[int]) -> None:
        await self.conn.execute(
            """
            INSERT INTO chat_settings (chat_id, admin_log_chat_id) VALUES (?, ?)
            ON CONFLICT(chat_id) DO UPDATE SET admin_log_chat_id = excluded.admin_log_chat_id
            """,
            (chat_id, target_id),
        )
        await self.conn.commit()
        cache: dict[int, Optional[int]] = getattr(self, "_admin_log_cache", {})
        cache[chat_id] = target_id
        self._admin_log_cache = cache

    async def is_games_stopped(self, chat_id: int) -> bool:
        cache: dict[int, bool] = getattr(self, "_games_stopped_cache", {})
        if chat_id in cache:
            return cache[chat_id]
        cur = await self.conn.execute(
            "SELECT games_stopped FROM chat_settings WHERE chat_id = ?",
            (chat_id,),
        )
        row = await cur.fetchone()
        val = bool(row["games_stopped"]) if row and row["games_stopped"] is not None else False
        cache[chat_id] = val
        self._games_stopped_cache = cache
        return val

    async def set_games_stopped(self, chat_id: int, stopped: bool) -> None:
        await self.conn.execute(
            """
            INSERT INTO chat_settings (chat_id, games_stopped) VALUES (?, ?)
            ON CONFLICT(chat_id) DO UPDATE SET games_stopped = excluded.games_stopped
            """,
            (chat_id, 1 if stopped else 0),
        )
        await self.conn.commit()
        cache: dict[int, bool] = getattr(self, "_games_stopped_cache", {})
        cache[chat_id] = stopped
        self._games_stopped_cache = cache

    async def get_chat_members_known(
        self, chat_id: int, exclude_ids: tuple[int, ...] = ()
    ) -> list[tuple[int, str, str]]:
        cur = await self.conn.execute(
            "SELECT user_id, username, full_name FROM users WHERE chat_id = ? ORDER BY rowid DESC",
            (chat_id,),
        )
        excl = set(exclude_ids)
        out: list[tuple[int, str, str]] = []
        for r in await cur.fetchall():
            uid = int(r["user_id"])
            if uid in excl:
                continue
            out.append((uid, str(r["username"] or ""), str(r["full_name"] or "")))
        return out

    async def search_messages(
        self,
        chat_id: int,
        user_id: Optional[int] = None,
        query: str = "",
        limit: int = 20,
        scan_limit: int = 1500,
    ) -> list[dict[str, object]]:
        if user_id is not None:
            cur = await self.conn.execute(
                """
                SELECT user_id, username, text, created_at FROM messages
                WHERE chat_id = ? AND user_id = ?
                ORDER BY id DESC
                LIMIT ?
                """,
                (chat_id, user_id, scan_limit),
            )
        else:
            cur = await self.conn.execute(
                """
                SELECT user_id, username, text, created_at FROM messages
                WHERE chat_id = ?
                ORDER BY id DESC
                LIMIT ?
                """,
                (chat_id, scan_limit),
            )
        rows = await cur.fetchall()
        q = query.strip().lower()
        results: list[dict[str, object]] = []
        for r in rows:
            txt = str(r["text"] or "")
            if q and q not in txt.lower():
                continue
            results.append(
                {
                    "user_id": int(r["user_id"]),
                    "username": str(r["username"] or ""),
                    "text": txt,
                    "created_at": float(r["created_at"] or 0.0),
                }
            )
            if len(results) >= limit:
                break
        return results

    async def search_relevant_archive(
        self,
        chat_id: int,
        keywords: list[str],
        exclude_texts: Optional[set[str]] = None,
        limit: int = 4,
        scan_limit: int = 1500,
        user_id: Optional[int] = None,
    ) -> list[dict[str, str]]:
        """Return older messages matching any of the given keywords, optionally scoped to user_id."""
        clean_kw = [k.strip().lower() for k in keywords if k and len(k.strip()) >= 3]
        if not clean_kw:
            return []
        if user_id is not None:
            cur = await self.conn.execute(
                """
                SELECT username, text FROM messages
                WHERE chat_id = ? AND user_id = ?
                ORDER BY id DESC
                LIMIT ?
                """,
                (chat_id, user_id, scan_limit),
            )
        else:
            cur = await self.conn.execute(
                """
                SELECT username, text FROM messages
                WHERE chat_id = ?
                ORDER BY id DESC
                LIMIT ?
                """,
                (chat_id, scan_limit),
            )
        rows = await cur.fetchall()
        excluded = exclude_texts or set()
        scored: list[tuple[int, int, dict[str, str]]] = []
        for idx, r in enumerate(rows):
            txt = str(r["text"] or "").strip()
            if len(txt) < 10 or txt.startswith("/") or txt in excluded:
                continue
            low = txt.lower()
            hits = sum(1 for kw in clean_kw if kw in low)
            if hits > 0:
                scored.append((hits, -idx, {"username": str(r["username"] or "Аноним"), "text": txt}))
        scored.sort(key=lambda item: (item[0], item[1]), reverse=True)
        return [item[2] for item in scored[:limit]]

    async def get_unembedded_messages(self, limit: int = 20) -> list[tuple[int, int, str]]:
        """Return recent indexable messages missing from message_embeddings."""
        cur = await self.conn.execute(
            """
            SELECT m.id, m.chat_id, m.text
            FROM messages m
            LEFT JOIN message_embeddings e ON e.msg_id = m.id
            WHERE e.msg_id IS NULL
              AND length(m.text) >= 15
              AND m.text NOT LIKE '/%'
            ORDER BY m.id DESC
            LIMIT ?
            """,
            (limit,),
        )
        rows = await cur.fetchall()
        return [(int(r["id"]), int(r["chat_id"]), str(r["text"])) for r in rows]

    async def get_embedding_stats(self, chat_id: Optional[int] = None) -> tuple[int, int]:
        """Return (indexed_count, total_indexable_count) for semantic RAG."""
        if chat_id is not None:
            cur1 = await self.conn.execute(
                "SELECT COUNT(*) AS cnt FROM message_embeddings WHERE chat_id = ?",
                (chat_id,),
            )
            cur2 = await self.conn.execute(
                "SELECT COUNT(*) AS cnt FROM messages WHERE chat_id = ? AND length(text) >= 15 AND text NOT LIKE '/%'",
                (chat_id,),
            )
        else:
            cur1 = await self.conn.execute("SELECT COUNT(*) AS cnt FROM message_embeddings")
            cur2 = await self.conn.execute(
                "SELECT COUNT(*) AS cnt FROM messages WHERE length(text) >= 15 AND text NOT LIKE '/%'"
            )
        r1 = await cur1.fetchone()
        r2 = await cur2.fetchone()
        return int(r1["cnt"] if r1 else 0), int(r2["cnt"] if r2 else 0)

    async def get_kv(self, key: str) -> Optional[str]:
        cur = await self.conn.execute("SELECT v FROM kv_store WHERE k = ?", (key,))
        row = await cur.fetchone()
        return str(row["v"]) if row else None

    async def set_kv(self, key: str, value: str) -> None:
        await self.conn.execute(
            "INSERT OR REPLACE INTO kv_store (k, v) VALUES (?, ?)",
            (key, value),
        )
        await self.conn.commit()

    # --- Long-term user memory ---

    async def get_user_active_nickname(self, chat_id: int, user_id: int) -> str:
        """Return active shame title or stored nickname for a user in chat."""
        custom = (await self.get_kv(f"nick:{chat_id}:{user_id}")) or ""
        if custom:
            return custom
        cur = await self.conn.execute(
            "SELECT title, title_until FROM users WHERE chat_id = ? AND user_id = ?",
            (chat_id, user_id),
        )
        row = await cur.fetchone()
        if not row:
            return ""
        title = str(row["title"] or "").strip()
        until = float(row["title_until"] or 0.0)
        if title and (until <= 0.0 or until > time.time()):
            return title
        return ""

    async def set_user_nickname(self, chat_id: int, user_id: int, nickname: str) -> None:
        await self.set_kv(f"nick:{chat_id}:{user_id}", (nickname or "").strip()[:48])

    async def save_user_event(
        self, chat_id: int, user_id: int, event_text: str, due_at: float
    ) -> None:
        await self.conn.execute(
            """
            INSERT INTO user_events (chat_id, user_id, event_text, due_at, asked, created_at)
            VALUES (?, ?, ?, ?, 0, ?)
            """,
            (chat_id, user_id, (event_text or "")[:240], float(due_at), time.time()),
        )
        await self.conn.commit()

    async def pop_due_user_events(
        self,
        chat_id: int,
        user_id: int,
        now_ts: Optional[float] = None,
        limit: int = 2,
    ) -> list[str]:
        """Return due follow-up events for a user and mark them asked."""
        ts = time.time() if now_ts is None else float(now_ts)
        min_due = ts - 7 * 86400
        cur = await self.conn.execute(
            """
            SELECT id, event_text
            FROM user_events
            WHERE chat_id = ? AND user_id = ? AND asked = 0
              AND due_at <= ? AND due_at >= ?
            ORDER BY due_at ASC
            LIMIT ?
            """,
            (chat_id, user_id, ts, min_due, limit),
        )
        rows = await cur.fetchall()
        if not rows:
            return []
        ids = [int(r["id"]) for r in rows]
        placeholders = ",".join("?" for _ in ids)
        await self.conn.execute(
            f"UPDATE user_events SET asked = 1 WHERE id IN ({placeholders})",
            ids,
        )
        await self.conn.commit()
        return [str(r["event_text"]) for r in rows]

    async def get_user_relations(self, chat_id: int, user_id: int) -> str:
        cur = await self.conn.execute(
            "SELECT relations FROM user_relations WHERE chat_id = ? AND user_id = ?",
            (chat_id, user_id),
        )
        row = await cur.fetchone()
        return str(row["relations"] or "") if row else ""

    async def set_user_relations(self, chat_id: int, user_id: int, relations: str) -> None:
        await self.conn.execute(
            """
            INSERT INTO user_relations (chat_id, user_id, relations, updated_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(chat_id, user_id) DO UPDATE SET
                relations = excluded.relations,
                updated_at = excluded.updated_at
            """,
            (chat_id, user_id, relations[:500], time.time()),
        )
        await self.conn.commit()

    async def get_chat_glossary(self, chat_id: int) -> str:
        return (await self.get_kv(f"chat_glossary:{chat_id}")) or ""

    async def set_chat_glossary(self, chat_id: int, glossary: str) -> None:
        await self.set_kv(f"chat_glossary:{chat_id}", (glossary or "")[:650])

    async def get_stale_user_relations(
        self, min_age_seconds: int = 259200, min_length: int = 150, limit: int = 10
    ) -> list[dict[str, object]]:
        """Return user_relations rows eligible for periodic TTL consolidation."""
        cutoff = time.time() - min_age_seconds
        cur = await self.conn.execute(
            """
            SELECT ur.chat_id, ur.user_id, ur.relations,
                   COALESCE(NULLIF(u.full_name, ''), NULLIF(u.username, ''), 'Участник') AS display_name
            FROM user_relations ur
            LEFT JOIN users u ON u.chat_id = ur.chat_id AND u.user_id = ur.user_id
            WHERE length(ur.relations) >= ? AND ur.updated_at > 0 AND ur.updated_at < ?
            ORDER BY ur.updated_at ASC
            LIMIT ?
            """,
            (min_length, cutoff, limit),
        )
        rows = await cur.fetchall()
        return [
            {
                "chat_id": int(r["chat_id"]),
                "user_id": int(r["user_id"]),
                "relations": str(r["relations"] or ""),
                "display_name": str(r["display_name"] or "Участник"),
            }
            for r in rows
        ]

    async def list_chat_glossaries(self, min_length: int = 180) -> list[tuple[int, str]]:
        """Return [(chat_id, glossary_text)] for chats with non-trivial glossaries."""
        cur = await self.conn.execute(
            "SELECT k, v FROM kv_store WHERE k LIKE 'chat_glossary:%' AND length(v) >= ?",
            (min_length,),
        )
        out: list[tuple[int, str]] = []
        for r in await cur.fetchall():
            k = str(r["k"])
            try:
                cid = int(k.split(":", 1)[1])
                out.append((cid, str(r["v"] or "")))
            except Exception:
                continue
        return out

    async def get_all_chat_memories(
        self, chat_id: int, exclude_user_id: Optional[int] = None, limit: int = 8
    ) -> list[tuple[str, str]]:
        """Return (display_name, facts_text) for active chat members with saved memory."""
        cur = await self.conn.execute(
            """
            SELECT m.user_id, m.facts_text, u.username AS u_username, u.full_name AS u_full_name
            FROM user_memory m
            LEFT JOIN users u ON u.chat_id = m.chat_id AND u.user_id = m.user_id
            WHERE m.chat_id = ? AND m.facts_text != ''
            ORDER BY m.updated_at DESC
            LIMIT ?
            """,
            (chat_id, limit + 3),
        )
        rows = await cur.fetchall()
        out: list[tuple[str, str]] = []
        for r in rows:
            uid = int(r["user_id"])
            if exclude_user_id is not None and uid == exclude_user_id:
                continue
            uname = (r["u_username"] or "").strip()
            fname = self.USER_NAME_ALIASES.get(uid) or (r["u_full_name"] or "").strip()
            label = (
                f"@{uname} ({fname})"
                if uname and fname and fname != uname
                else (f"@{uname}" if uname else (fname or f"user_{uid}"))
            )
            out.append((label, str(r["facts_text"])))
            if len(out) >= limit:
                break
        return out

    async def get_user_memory(self, chat_id: int, user_id: int) -> str:
        cache: dict[tuple[int, int], str] = getattr(self, "_user_memory_cache", {})
        key = (chat_id, user_id)
        if key in cache:
            return cache[key]
        cur = await self.conn.execute(
            "SELECT facts_text FROM user_memory WHERE chat_id = ? AND user_id = ?",
            (chat_id, user_id),
        )
        row = await cur.fetchone()
        val = str(row["facts_text"] or "") if row else ""
        cache[key] = val
        self._user_memory_cache = cache
        return val

    async def set_user_memory(self, chat_id: int, user_id: int, facts_text: str) -> None:
        clean = facts_text.strip()[:700]
        now = time.time()
        await self.conn.execute(
            """
            INSERT INTO user_memory (chat_id, user_id, facts_text, msg_count_since_update, updated_at)
            VALUES (?, ?, ?, 0, ?)
            ON CONFLICT(chat_id, user_id) DO UPDATE SET
                facts_text = excluded.facts_text,
                msg_count_since_update = 0,
                updated_at = excluded.updated_at
            """,
            (chat_id, user_id, clean, now),
        )
        await self.conn.commit()
        cache: dict[tuple[int, int], str] = getattr(self, "_user_memory_cache", {})
        cache[(chat_id, user_id)] = clean
        self._user_memory_cache = cache

    async def bump_memory_counter(
        self, chat_id: int, user_id: int, threshold: int = 25
    ) -> bool:
        await self.conn.execute(
            """
            INSERT INTO user_memory (chat_id, user_id, facts_text, msg_count_since_update, updated_at)
            VALUES (?, ?, '', 1, 0)
            ON CONFLICT(chat_id, user_id) DO UPDATE SET
                msg_count_since_update = user_memory.msg_count_since_update + 1
            """,
            (chat_id, user_id),
        )
        cur = await self.conn.execute(
            "SELECT msg_count_since_update FROM user_memory WHERE chat_id = ? AND user_id = ?",
            (chat_id, user_id),
        )
        row = await cur.fetchone()
        cnt = int(row["msg_count_since_update"]) if row else 0
        if cnt >= threshold:
            await self.conn.execute(
                "UPDATE user_memory SET msg_count_since_update = 0 WHERE chat_id = ? AND user_id = ?",
                (chat_id, user_id),
            )
            await self.conn.commit()
            return True
        await self.conn.commit()
        return False

    async def get_stale_user_memories(
        self, min_age_seconds: int = 259200, min_length: int = 220, limit: int = 10
    ) -> list[dict[str, object]]:
        """Return user_memory rows eligible for periodic TTL consolidation."""
        cutoff = time.time() - min_age_seconds
        cur = await self.conn.execute(
            """
            SELECT um.chat_id, um.user_id, um.facts_text, um.updated_at,
                   COALESCE(NULLIF(u.full_name, ''), NULLIF(u.username, ''), 'Участник') AS display_name
            FROM user_memory um
            LEFT JOIN users u ON u.chat_id = um.chat_id AND u.user_id = um.user_id
            WHERE length(um.facts_text) >= ? AND um.updated_at > 0 AND um.updated_at < ?
            ORDER BY um.updated_at ASC
            LIMIT ?
            """,
            (min_length, cutoff, limit),
        )
        rows = await cur.fetchall()
        return [
            {
                "chat_id": int(r["chat_id"]),
                "user_id": int(r["user_id"]),
                "facts_text": str(r["facts_text"] or ""),
                "updated_at": float(r["updated_at"] or 0.0),
                "display_name": str(r["display_name"] or "Участник"),
            }
            for r in rows
        ]

    async def update_consolidated_user_memory(
        self, chat_id: int, user_id: int, facts_text: str
    ) -> None:
        """Persist consolidated/TTL-pruned user facts and refresh cache."""
        clean = facts_text.strip()[:700]
        now = time.time()
        await self.conn.execute(
            """
            UPDATE user_memory
            SET facts_text = ?, updated_at = ?
            WHERE chat_id = ? AND user_id = ?
            """,
            (clean, now, chat_id, user_id),
        )
        await self.conn.commit()
        cache: dict[tuple[int, int], str] = getattr(self, "_user_memory_cache", {})
        cache[(chat_id, user_id)] = clean
        self._user_memory_cache = cache

    async def get_weekly_summary(self, chat_id: int) -> dict[str, object]:
        since = time.time() - 7 * 86400
        cur_cnt = await self.conn.execute(
            "SELECT COUNT(*) AS cnt FROM messages WHERE chat_id = ? AND created_at >= ?",
            (chat_id, since),
        )
        msg_count = int((await cur_cnt.fetchone())["cnt"])

        cur_fl = await self.conn.execute(
            """
            SELECT m.user_id, COALESCE(NULLIF(u.username, ''), NULLIF(m.username, ''), NULLIF(u.full_name, ''), CAST(m.user_id AS TEXT)) AS name,
                   COUNT(*) AS cnt
            FROM messages m
            LEFT JOIN users u ON u.chat_id = m.chat_id AND u.user_id = m.user_id
            WHERE m.chat_id = ? AND m.created_at >= ?
            GROUP BY m.user_id
            ORDER BY cnt DESC
            LIMIT 3
            """,
            (chat_id, since),
        )
        top_flooders = [(str(r["name"]), int(r["cnt"])) for r in await cur_fl.fetchall()]

        cur_cases = await self.conn.execute(
            "SELECT COUNT(*) AS cnt FROM cases WHERE chat_id = ? AND created_at >= ?",
            (chat_id, since),
        )
        cases_count = int((await cur_cases.fetchone())["cnt"])

        cur_def = await self.conn.execute(
            """
            SELECT defendant_name, COUNT(*) AS cnt
            FROM cases
            WHERE chat_id = ? AND created_at >= ?
            GROUP BY defendant_id
            ORDER BY cnt DESC
            LIMIT 3
            """,
            (chat_id, since),
        )
        top_defendants = [(str(r["defendant_name"]), int(r["cnt"])) for r in await cur_def.fetchall()]

        cur_q = await self.conn.execute(
            """
            SELECT author_name, text FROM saved_quotes
            WHERE chat_id = ? AND created_at >= ?
            ORDER BY id DESC LIMIT 1
            """,
            (chat_id, since),
        )
        q_row = await cur_q.fetchone()
        quote = (str(q_row["author_name"]), str(q_row["text"])) if q_row else None

        cur_msgs = await self.conn.execute(
            """
            SELECT username, text FROM messages
            WHERE chat_id = ? AND created_at >= ?
            ORDER BY id DESC LIMIT 100
            """,
            (chat_id, since),
        )
        sample_messages = [
            {"username": str(r["username"]), "text": str(r["text"])}
            for r in reversed(await cur_msgs.fetchall())
        ]
        treasury = await self.get_treasury(chat_id)
        return {
            "msg_count": msg_count,
            "top_flooders": top_flooders,
            "cases_count": cases_count,
            "top_defendants": top_defendants,
            "quote": quote,
            "sample_messages": sample_messages,
            "treasury": treasury,
        }

    async def get_reverse_cards(self, chat_id: int, user_id: int) -> int:
        cur = await self.conn.execute(
            "SELECT reverse_cards FROM users WHERE chat_id = ? AND user_id = ?",
            (chat_id, user_id),
        )
        row = await cur.fetchone()
        return int(row["reverse_cards"]) if row else 0

    async def add_reverse_card(self, chat_id: int, user_id: int, delta: int = 1) -> int:
        current = await self.get_reverse_cards(chat_id, user_id)
        new_val = max(0, current + delta)
        await self.conn.execute(
            "UPDATE users SET reverse_cards = ? WHERE chat_id = ? AND user_id = ?",
            (new_val, chat_id, user_id),
        )
        await self.conn.commit()
        return new_val

    async def consume_reverse_card(self, chat_id: int, user_id: int) -> bool:
        current = await self.get_reverse_cards(chat_id, user_id)
        if current <= 0:
            return False
        await self.conn.execute(
            "UPDATE users SET reverse_cards = reverse_cards - 1 WHERE chat_id = ? AND user_id = ? AND reverse_cards > 0",
            (chat_id, user_id),
        )
        await self.conn.commit()
        return True

    async def is_user_ignored(self, chat_id: int, user_id: int) -> bool:
        cache: dict[tuple[int, int], bool] = getattr(self, "_ignored_cache", {})
        key = (chat_id, user_id)
        if key in cache:
            return cache[key]
        cur = await self.conn.execute(
            "SELECT is_ignored FROM users WHERE chat_id = ? AND user_id = ?",
            (chat_id, user_id),
        )
        row = await cur.fetchone()
        val = bool(row["is_ignored"]) if row else False
        cache[key] = val
        self._ignored_cache = cache
        return val

    async def set_user_ignored(self, chat_id: int, user_id: int, ignored: bool) -> None:
        await self.conn.execute(
            "UPDATE users SET is_ignored = ? WHERE chat_id = ? AND user_id = ?",
            (1 if ignored else 0, chat_id, user_id),
        )
        await self.conn.commit()
        cache: dict[tuple[int, int], bool] = getattr(self, "_ignored_cache", {})
        cache[(chat_id, user_id)] = ignored
        self._ignored_cache = cache

    async def get_ignored_users(self, chat_id: int) -> list[str]:
        cur = await self.conn.execute(
            "SELECT user_id, username, full_name FROM users WHERE chat_id = ? AND is_ignored = 1",
            (chat_id,),
        )
        rows = await cur.fetchall()
        return [
            f"@{r['username']}" if r["username"] else (r["full_name"] or str(r["user_id"]))
            for r in rows
        ]

    async def get_punished_users(self, chat_id: int) -> list[dict[str, object]]:
        now = time.time()
        cur = await self.conn.execute(
            """
            SELECT user_id, username, full_name, active_curse, curse_until, title, title_until, is_ignored
            FROM users
            WHERE chat_id = ?
              AND (
                (active_curse IS NOT NULL AND curse_until > ?)
                OR (title != '' AND title_until > ?)
                OR is_ignored = 1
              )
            """,
            (chat_id, now, now),
        )
        rows = await cur.fetchall()
        res: list[dict[str, object]] = []
        for r in rows:
            name = f"@{r['username']}" if r["username"] else (r["full_name"] or str(r["user_id"]))
            res.append(
                {
                    "user_id": int(r["user_id"]),
                    "name": name,
                    "curse": str(r["active_curse"]) if (r["active_curse"] and float(r["curse_until"] or 0) > now) else None,
                    "title": str(r["title"]) if (r["title"] and float(r["title_until"] or 0) > now) else None,
                    "ignored": bool(r["is_ignored"]),
                }
            )
        return res

    async def amnesty_chat(self, chat_id: int) -> tuple[int, list[tuple[int, Optional[str]]]]:
        """Clear all active curses and temporary tags in chat_id.

        Returns (affected_users_count, [(user_id, prev_tag), ...]) for tag restoration.
        """
        now = time.time()
        cur = await self.conn.execute(
            """
            SELECT user_id, prev_tag, title, active_curse, curse_until, title_until
            FROM users
            WHERE chat_id = ?
              AND (
                (active_curse IS NOT NULL AND curse_until > ?)
                OR title != ''
              )
            """,
            (chat_id, now),
        )
        rows = await cur.fetchall()
        to_restore: list[tuple[int, Optional[str]]] = []
        for r in rows:
            if r["title"]:
                to_restore.append((int(r["user_id"]), r["prev_tag"]))

        await self.conn.execute(
            """
            UPDATE users
            SET active_curse = NULL,
                curse_until = 0,
                title = '',
                prev_tag = NULL,
                title_until = 0
            WHERE chat_id = ?
              AND (active_curse IS NOT NULL OR title != '')
            """,
            (chat_id,),
        )
        await self.conn.commit()
        return len(rows), to_restore

    async def create_bounty(
        self, chat_id: int, target_id: int, target_name: str, reward: int, placed_by: int
    ) -> int:
        cur = await self.conn.execute(
            """
            INSERT INTO bounties (chat_id, target_id, target_name, reward, placed_by, status, created_at)
            VALUES (?, ?, ?, ?, ?, 'open', ?)
            """,
            (chat_id, target_id, target_name, reward, placed_by, time.time()),
        )
        await self.conn.commit()
        return int(cur.lastrowid)

    async def get_open_bounty_for_target(
        self, chat_id: int, target_id: int
    ) -> Optional[dict[str, object]]:
        cur = await self.conn.execute(
            """
            SELECT bounty_id, chat_id, target_id, target_name, reward, placed_by
            FROM bounties
            WHERE chat_id = ? AND target_id = ? AND status = 'open'
            ORDER BY bounty_id DESC LIMIT 1
            """,
            (chat_id, target_id),
        )
        r = await cur.fetchone()
        if not r:
            return None
        return {
            "bounty_id": int(r["bounty_id"]),
            "chat_id": int(r["chat_id"]),
            "target_id": int(r["target_id"]),
            "target_name": str(r["target_name"]),
            "reward": int(r["reward"]),
            "placed_by": int(r["placed_by"]),
        }

    async def get_open_bounties(self, chat_id: int) -> list[dict[str, object]]:
        cur = await self.conn.execute(
            """
            SELECT bounty_id, target_id, target_name, reward
            FROM bounties
            WHERE chat_id = ? AND status = 'open'
            ORDER BY bounty_id DESC
            """,
            (chat_id,),
        )
        rows = await cur.fetchall()
        return [
            {
                "bounty_id": int(r["bounty_id"]),
                "target_id": int(r["target_id"]),
                "target_name": str(r["target_name"]),
                "reward": int(r["reward"]),
            }
            for r in rows
        ]

    async def get_active_chat_users(
        self, chat_id: int, exclude_id: int = 0
    ) -> list[tuple[int, str]]:
        """Return distinct users who sent messages in chat_id in the last 24h."""
        since = time.time() - 86400
        cur = await self.conn.execute(
            """
            SELECT user_id, MAX(username) as username
            FROM messages
            WHERE chat_id = ? AND user_id != ? AND created_at >= ?
            GROUP BY user_id
            """,
            (chat_id, exclude_id, since),
        )
        rows = await cur.fetchall()
        return [(int(r["user_id"]), str(r["username"])) for r in rows]

    async def claim_bounty(
        self, chat_id: int, target_id: int, winner_id: int
    ) -> Optional[dict[str, object]]:
        bounty = await self.get_open_bounty_for_target(chat_id, target_id)
        if not bounty:
            return None
        await self.conn.execute(
            "UPDATE bounties SET status = 'claimed', winner_id = ? WHERE bounty_id = ? AND status = 'open'",
            (winner_id, bounty["bounty_id"]),
        )
        await self.conn.commit()
        return bounty

    async def upsert_sticker_pack(
        self, chat_id: int, pack_index: int, pack_name: str, owner_id: int, sticker_count: int
    ) -> None:
        await self.conn.execute(
            """
            INSERT INTO chat_sticker_packs (chat_id, pack_index, pack_name, owner_id, sticker_count)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(chat_id, pack_index) DO UPDATE SET
                pack_name = excluded.pack_name,
                owner_id = excluded.owner_id,
                sticker_count = excluded.sticker_count
            """,
            (chat_id, pack_index, pack_name, owner_id, sticker_count),
        )
        await self.conn.commit()

    async def save_admin_perms(
        self,
        chat_id: int,
        user_id: int,
        perms: dict[str, bool],
        custom_title: Optional[str] = None,
    ) -> None:
        await self.conn.execute(
            """
            INSERT INTO saved_admin_perms (chat_id, user_id, perms_json, custom_title, saved_at)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(chat_id, user_id) DO UPDATE SET
                perms_json = excluded.perms_json,
                custom_title = excluded.custom_title,
                saved_at = excluded.saved_at
            """,
            (chat_id, user_id, json.dumps(perms), custom_title, time.time()),
        )
        await self.conn.commit()

    async def get_saved_admin_perms(
        self, chat_id: int, user_id: int
    ) -> Optional[tuple[dict[str, bool], Optional[str]]]:
        cur = await self.conn.execute(
            "SELECT perms_json, custom_title FROM saved_admin_perms WHERE chat_id = ? AND user_id = ?",
            (chat_id, user_id),
        )
        row = await cur.fetchone()
        if not row:
            return None
        try:
            raw = json.loads(str(row["perms_json"]))
            perms = {str(k): bool(v) for k, v in raw.items()}
        except Exception:
            return None
        title = str(row["custom_title"]) if row["custom_title"] is not None else None
        return perms, title

    async def get_shame_summary(self, chat_id: int) -> dict[str, object]:
        def _fmt_user(row: aiosqlite.Row) -> str:
            u = str(row["username"] or "").strip()
            fn = str(row["full_name"] or "").strip()
            return f"@{u}" if u else (fn or f"id{row['user_id']}")

        summary: dict[str, object] = {
            "treasury": await self.get_treasury(chat_id),
            "criminal": None,
            "liar": None,
            "snitch": None,
            "flooder": None,
            "broke": None,
            "rich": None,
            "quote": None,
        }

        cur = await self.conn.execute(
            "SELECT user_id, username, full_name, convictions FROM users WHERE chat_id = ? AND convictions > 0 ORDER BY convictions DESC LIMIT 1",
            (chat_id,),
        )
        if r := await cur.fetchone():
            summary["criminal"] = (_fmt_user(r), int(r["convictions"]))

        cur = await self.conn.execute(
            "SELECT user_id, username, full_name, bs_caught FROM users WHERE chat_id = ? AND bs_caught > 0 ORDER BY bs_caught DESC LIMIT 1",
            (chat_id,),
        )
        if r := await cur.fetchone():
            summary["liar"] = (_fmt_user(r), int(r["bs_caught"]))

        cur = await self.conn.execute(
            """
            SELECT u.user_id, u.username, u.full_name, COUNT(*) AS cnt
            FROM cases c
            JOIN users u ON u.chat_id = c.chat_id AND u.user_id = c.plaintiff_id
            WHERE c.chat_id = ?
            GROUP BY c.plaintiff_id
            ORDER BY cnt DESC
            LIMIT 1
            """,
            (chat_id,),
        )
        if r := await cur.fetchone():
            summary["snitch"] = (_fmt_user(r), int(r["cnt"]))

        cur = await self.conn.execute(
            """
            SELECT u.user_id, u.username, u.full_name, COUNT(*) AS cnt
            FROM messages m
            JOIN users u ON u.chat_id = m.chat_id AND u.user_id = m.user_id
            WHERE m.chat_id = ?
            GROUP BY m.user_id
            ORDER BY cnt DESC
            LIMIT 1
            """,
            (chat_id,),
        )
        if r := await cur.fetchone():
            summary["flooder"] = (_fmt_user(r), int(r["cnt"]))

        cur = await self.conn.execute(
            "SELECT user_id, username, full_name, points FROM users WHERE chat_id = ? ORDER BY points ASC LIMIT 1",
            (chat_id,),
        )
        if r := await cur.fetchone():
            summary["broke"] = (_fmt_user(r), int(r["points"]))

        cur = await self.conn.execute(
            "SELECT user_id, username, full_name, points FROM users WHERE chat_id = ? ORDER BY points DESC LIMIT 1",
            (chat_id,),
        )
        if r := await cur.fetchone():
            summary["rich"] = (_fmt_user(r), int(r["points"]))

        cur = await self.conn.execute(
            "SELECT author_name, text FROM saved_quotes WHERE chat_id = ? AND is_saved = 1 ORDER BY id DESC LIMIT 1",
            (chat_id,),
        )
        if r := await cur.fetchone():
            summary["quote"] = (str(r["author_name"]), str(r["text"]))

        return summary

    async def create_council_proposal(
        self,
        chat_id: int,
        chat_title: str,
        initiator_id: int,
        initiator_name: str,
        target_id: int,
        target_name: str,
        action: str,
        reason: str,
        quorum: int,
        total_admins: int,
    ) -> int:
        cur = await self.conn.execute(
            """
            INSERT INTO council_proposals (
                chat_id, chat_title, initiator_id, initiator_name,
                target_id, target_name, action, reason, quorum, total_admins, status, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'open', ?)
            """,
            (
                chat_id,
                chat_title,
                initiator_id,
                initiator_name,
                target_id,
                target_name,
                action,
                reason,
                quorum,
                total_admins,
                time.time(),
            ),
        )
        await self.conn.commit()
        return int(cur.lastrowid)

    async def save_council_dm_message(
        self, proposal_id: int, admin_id: int, message_id: int
    ) -> None:
        await self.conn.execute(
            """
            INSERT INTO council_dm_messages (proposal_id, admin_id, message_id)
            VALUES (?, ?, ?)
            ON CONFLICT(proposal_id, admin_id) DO UPDATE SET message_id = excluded.message_id
            """,
            (proposal_id, admin_id, message_id),
        )
        await self.conn.commit()

    async def get_council_dm_messages(self, proposal_id: int) -> list[tuple[int, int]]:
        cur = await self.conn.execute(
            "SELECT admin_id, message_id FROM council_dm_messages WHERE proposal_id = ?",
            (proposal_id,),
        )
        rows = await cur.fetchall()
        return [(int(r["admin_id"]), int(r["message_id"])) for r in rows]

    async def get_council_proposal(self, proposal_id: int) -> Optional[dict[str, object]]:
        cur = await self.conn.execute(
            "SELECT * FROM council_proposals WHERE proposal_id = ?",
            (proposal_id,),
        )
        row = await cur.fetchone()
        return dict(row) if row else None

    async def cast_council_vote(
        self, proposal_id: int, admin_id: int, choice: str
    ) -> tuple[bool, int, int]:
        cur = await self.conn.execute(
            "SELECT choice FROM council_ballots WHERE proposal_id = ? AND admin_id = ?",
            (proposal_id, admin_id),
        )
        existing = await cur.fetchone()
        inserted = existing is None
        if inserted:
            await self.conn.execute(
                "INSERT INTO council_ballots (proposal_id, admin_id, choice) VALUES (?, ?, ?)",
                (proposal_id, admin_id, choice),
            )
            await self.conn.commit()
        cur_y = await self.conn.execute(
            "SELECT COUNT(*) AS c FROM council_ballots WHERE proposal_id = ? AND choice = 'yes'",
            (proposal_id,),
        )
        yes_c = int((await cur_y.fetchone())["c"])
        cur_n = await self.conn.execute(
            "SELECT COUNT(*) AS c FROM council_ballots WHERE proposal_id = ? AND choice = 'no'",
            (proposal_id,),
        )
        no_c = int((await cur_n.fetchone())["c"])
        return inserted, yes_c, no_c

    async def close_council_proposal(self, proposal_id: int, status: str) -> None:
        await self.conn.execute(
            "UPDATE council_proposals SET status = ? WHERE proposal_id = ?",
            (status, proposal_id),
        )
        await self.conn.commit()

    async def create_report(
        self,
        chat_id: int,
        chat_title: str,
        reporter_id: int,
        reporter_name: str,
        target_id: int,
        target_name: str,
        target_msg_id: int,
        snippet: str,
        reason: str,
    ) -> int:
        cur = await self.conn.execute(
            """
            INSERT INTO chat_reports (
                chat_id, chat_title, reporter_id, reporter_name,
                target_id, target_name, target_msg_id, snippet, reason, status, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'open', ?)
            """,
            (
                chat_id,
                chat_title,
                reporter_id,
                reporter_name,
                target_id,
                target_name,
                target_msg_id,
                snippet,
                reason,
                time.time(),
            ),
        )
        await self.conn.commit()
        return int(cur.lastrowid)

    async def get_report(self, report_id: int) -> Optional[dict[str, object]]:
        cur = await self.conn.execute(
            "SELECT * FROM chat_reports WHERE report_id = ?",
            (report_id,),
        )
        row = await cur.fetchone()
        return dict(row) if row else None

    async def mark_report_handled(self, report_id: int, handled_by: str) -> bool:
        cur = await self.conn.execute(
            "UPDATE chat_reports SET status = 'handled', handled_by = ? WHERE report_id = ? AND status = 'open'",
            (handled_by, report_id),
        )
        await self.conn.commit()
        return cur.rowcount > 0

    async def set_user_slowmode(
        self, chat_id: int, user_id: int, interval_sec: int, set_by: int
    ) -> None:
        if interval_sec <= 0:
            await self.conn.execute(
                "DELETE FROM user_slowmode WHERE chat_id = ? AND user_id = ?",
                (chat_id, user_id),
            )
        else:
            await self.conn.execute(
                """
                INSERT INTO user_slowmode (chat_id, user_id, interval_sec, set_by, created_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(chat_id, user_id) DO UPDATE SET
                    interval_sec = excluded.interval_sec,
                    set_by = excluded.set_by,
                    created_at = excluded.created_at
                """,
                (chat_id, user_id, interval_sec, set_by, time.time()),
            )
        await self.conn.commit()

    async def get_user_slowmode(self, chat_id: int, user_id: int) -> int:
        cur = await self.conn.execute(
            "SELECT interval_sec FROM user_slowmode WHERE chat_id = ? AND user_id = ?",
            (chat_id, user_id),
        )
        row = await cur.fetchone()
        return int(row["interval_sec"]) if row else 0

    async def get_last_message_times(
        self, chat_id: int, user_ids: list[int]
    ) -> dict[int, float]:
        ids = [int(uid) for uid in user_ids if uid]
        if not ids:
            return {}
        placeholders = ",".join("?" for _ in ids)
        cur = await self.conn.execute(
            f"SELECT user_id, MAX(created_at) AS ts FROM messages WHERE chat_id = ? AND user_id IN ({placeholders}) GROUP BY user_id",
            (chat_id, *ids),
        )
        rows = await cur.fetchall()
        return {int(r["user_id"]): float(r["ts"]) for r in rows if r["ts"] is not None}

    async def get_open_case_for_defendant(
        self, chat_id: int, defendant_id: int
    ) -> Optional[CourtCase]:
        cur = await self.conn.execute(
            "SELECT * FROM cases WHERE chat_id = ? AND defendant_id = ? AND status = 'open' ORDER BY case_id DESC LIMIT 1",
            (chat_id, defendant_id),
        )
        row = await cur.fetchone()
        if not row:
            return None
        return CourtCase(
            case_id=int(row["case_id"]),
            chat_id=int(row["chat_id"]),
            plaintiff_id=int(row["plaintiff_id"]),
            defendant_id=int(row["defendant_id"]),
            defendant_name=str(row["defendant_name"]),
            article=str(row["article"]),
            accusation=str(row["accusation"]),
            status=str(row["status"]),
            message_id=int(row["message_id"]) if row["message_id"] is not None else None,
        )

    async def clear_convictions(self, chat_id: int, user_id: int) -> None:
        await self.conn.execute(
            "UPDATE users SET convictions = 0, last_article = '' WHERE chat_id = ? AND user_id = ?",
            (chat_id, user_id),
        )
        await self.conn.commit()

    async def get_chat_rivalries(self, chat_id: int) -> dict[str, object]:
        def _uname(row: aiosqlite.Row, prefix: str, id_col: str) -> str:
            u = str(row[f"{prefix}_u"] or "").strip()
            fn = str(row[f"{prefix}_f"] or "").strip()
            return f"@{u.lstrip('@')}" if u else (fn or f"id{row[id_col]}")

        pair_counts: dict[tuple[str, str], int] = {}
        hunter_counts: dict[str, int] = {}
        victim_counts: dict[str, int] = {}

        cur = await self.conn.execute(
            """
            SELECT c.plaintiff_id AS aid, c.defendant_id AS tid,
                   pa.username AS a_u, pa.full_name AS a_f,
                   td.username AS t_u, td.full_name AS t_f,
                   COUNT(*) AS cnt
            FROM cases c
            LEFT JOIN users pa ON pa.chat_id = c.chat_id AND pa.user_id = c.plaintiff_id
            LEFT JOIN users td ON td.chat_id = c.chat_id AND td.user_id = c.defendant_id
            WHERE c.chat_id = ? AND c.plaintiff_id != c.defendant_id
            GROUP BY c.plaintiff_id, c.defendant_id
            """,
            (chat_id,),
        )
        for r in await cur.fetchall():
            an = _uname(r, "a", "aid")
            tn = _uname(r, "t", "tid")
            cnt = int(r["cnt"])
            pair_counts[(an, tn)] = pair_counts.get((an, tn), 0) + cnt
            hunter_counts[an] = hunter_counts.get(an, 0) + cnt
            victim_counts[tn] = victim_counts.get(tn, 0) + cnt

        cur_b = await self.conn.execute(
            """
            SELECT b.placed_by AS aid, b.target_id AS tid,
                   pa.username AS a_u, pa.full_name AS a_f,
                   td.username AS t_u, td.full_name AS t_f,
                   COUNT(*) AS cnt
            FROM bounties b
            LEFT JOIN users pa ON pa.chat_id = b.chat_id AND pa.user_id = b.placed_by
            LEFT JOIN users td ON td.chat_id = b.chat_id AND td.user_id = b.target_id
            WHERE b.chat_id = ? AND b.placed_by != b.target_id
            GROUP BY b.placed_by, b.target_id
            """,
            (chat_id,),
        )
        for r in await cur_b.fetchall():
            an = _uname(r, "a", "aid")
            tn = _uname(r, "t", "tid")
            cnt = int(r["cnt"])
            pair_counts[(an, tn)] = pair_counts.get((an, tn), 0) + cnt
            hunter_counts[an] = hunter_counts.get(an, 0) + cnt
            victim_counts[tn] = victim_counts.get(tn, 0) + cnt

        top_pairs = sorted(
            ((a, t, c) for (a, t), c in pair_counts.items()),
            key=lambda x: x[2],
            reverse=True,
        )[:5]
        top_hunters = sorted(hunter_counts.items(), key=lambda x: x[1], reverse=True)[:3]
        top_victims = sorted(victim_counts.items(), key=lambda x: x[1], reverse=True)[:3]
        return {
            "rivalries": top_pairs,
            "hunters": top_hunters,
            "victims": top_victims,
        }

    # --- Per-chat command cooldowns ---

    async def set_command_cooldown(self, chat_id: int, command: str, cooldown_sec: int) -> None:
        cmd = command.strip().lstrip("/").lower()
        await self.conn.execute(
            """
            INSERT INTO command_cooldowns (chat_id, command, cooldown_sec)
            VALUES (?, ?, ?)
            ON CONFLICT(chat_id, command) DO UPDATE SET cooldown_sec = excluded.cooldown_sec
            """,
            (chat_id, cmd, max(0, int(cooldown_sec))),
        )
        await self.conn.commit()

    async def delete_command_cooldown(self, chat_id: int, command: str) -> bool:
        cmd = command.strip().lstrip("/").lower()
        cur = await self.conn.execute(
            "DELETE FROM command_cooldowns WHERE chat_id = ? AND command = ?",
            (chat_id, cmd),
        )
        await self.conn.commit()
        return cur.rowcount > 0

    async def get_command_cooldown(self, chat_id: int, command: str) -> Optional[int]:
        cmd = command.strip().lstrip("/").lower()
        cur = await self.conn.execute(
            "SELECT cooldown_sec FROM command_cooldowns WHERE chat_id = ? AND command = ?",
            (chat_id, cmd),
        )
        row = await cur.fetchone()
        return int(row["cooldown_sec"]) if row else None

    async def get_all_command_cooldowns(self, chat_id: int) -> dict[str, int]:
        cur = await self.conn.execute(
            "SELECT command, cooldown_sec FROM command_cooldowns WHERE chat_id = ? ORDER BY command ASC",
            (chat_id,),
        )
        rows = await cur.fetchall()
        return {str(r["command"]): int(r["cooldown_sec"]) for r in rows}

    async def get_chat_rolling_summary(self, chat_id: int) -> str:
        cache: dict[int, str] = getattr(self, "_rolling_summary_cache", {})
        if chat_id in cache:
            return cache[chat_id]
        cur = await self.conn.execute(
            "SELECT summary_text FROM chat_rolling_summary WHERE chat_id = ?",
            (chat_id,),
        )
        row = await cur.fetchone()
        val = str(row["summary_text"] or "") if row else ""
        cache[chat_id] = val
        self._rolling_summary_cache = cache
        return val

    async def set_chat_rolling_summary(self, chat_id: int, summary_text: str) -> None:
        clean = summary_text.strip()[:600]
        now = time.time()
        await self.conn.execute(
            """
            INSERT INTO chat_rolling_summary (chat_id, summary_text, msg_count_since_update, updated_at)
            VALUES (?, ?, 0, ?)
            ON CONFLICT(chat_id) DO UPDATE SET
                summary_text = excluded.summary_text,
                msg_count_since_update = 0,
                updated_at = excluded.updated_at
            """,
            (chat_id, clean, now),
        )
        await self.conn.commit()
        cache: dict[int, str] = getattr(self, "_rolling_summary_cache", {})
        cache[chat_id] = clean
        self._rolling_summary_cache = cache

    async def bump_chat_summary_counter(self, chat_id: int, threshold: int = 30) -> bool:
        await self.conn.execute(
            """
            INSERT INTO chat_rolling_summary (chat_id, summary_text, msg_count_since_update, updated_at)
            VALUES (?, '', 1, 0)
            ON CONFLICT(chat_id) DO UPDATE SET
                msg_count_since_update = chat_rolling_summary.msg_count_since_update + 1
            """,
            (chat_id,),
        )
        cur = await self.conn.execute(
            "SELECT msg_count_since_update FROM chat_rolling_summary WHERE chat_id = ?",
            (chat_id,),
        )
        row = await cur.fetchone()
        cnt = int(row["msg_count_since_update"]) if row else 0
        if cnt >= threshold:
            await self.conn.execute(
                "UPDATE chat_rolling_summary SET msg_count_since_update = 0 WHERE chat_id = ?",
                (chat_id,),
            )
            await self.conn.commit()
            return True
        await self.conn.commit()
        return False

    async def remove_chat_user(self, chat_id: int, user_id: int) -> None:
        """Remove a user who left or was kicked from chat-scoped tables and caches."""
        await self.conn.execute(
            """
            DELETE FROM message_embeddings
            WHERE chat_id = ? AND msg_id IN (
                SELECT id FROM messages WHERE chat_id = ? AND user_id = ?
            )
            """,
            (chat_id, chat_id, user_id),
        )
        for table in (
            "messages",
            "user_perks",
            "daily_chat_earnings",
            "economy_log",
            "user_fact_archive",
            "user_memory",
            "user_relations",
            "user_events",
            "users",
        ):
            await self.conn.execute(
                f"DELETE FROM {table} WHERE chat_id = ? AND user_id = ?",
                (chat_id, user_id),
            )
        await self.conn.execute(
            "DELETE FROM kv_store WHERE k = ?",
            (f"nick:{chat_id}:{user_id}",),
        )
        await self.conn.commit()
        cache: dict[tuple[int, int], str] = getattr(self, "_user_memory_cache", {})
        cache.pop((chat_id, user_id), None)
        self._user_memory_cache = cache

    async def get_diagnostics_stats(self, chat_id: Optional[int] = None) -> dict[str, int]:
        """Collect compact DB & RAG health metrics for /health diagnostics."""
        import os

        now = time.time()
        if chat_id is not None:
            u_cnt = int((await (await self.conn.execute("SELECT COUNT(*) FROM users WHERE chat_id = ?", (chat_id,))).fetchone())[0])
            m_cnt = int((await (await self.conn.execute("SELECT COUNT(*) FROM messages WHERE chat_id = ?", (chat_id,))).fetchone())[0])
            mem_cnt = int((await (await self.conn.execute("SELECT COUNT(*) FROM user_memory WHERE chat_id = ? AND length(facts_text) > 0", (chat_id,))).fetchone())[0])
            p_cnt = int((await (await self.conn.execute("SELECT COUNT(*) FROM user_perks WHERE chat_id = ? AND (expires_at = 0 OR expires_at > ?)", (chat_id, now))).fetchone())[0])
        else:
            u_cnt = int((await (await self.conn.execute("SELECT COUNT(*) FROM users")).fetchone())[0])
            m_cnt = int((await (await self.conn.execute("SELECT COUNT(*) FROM messages")).fetchone())[0])
            mem_cnt = int((await (await self.conn.execute("SELECT COUNT(*) FROM user_memory WHERE length(facts_text) > 0")).fetchone())[0])
            p_cnt = int((await (await self.conn.execute("SELECT COUNT(*) FROM user_perks WHERE expires_at = 0 OR expires_at > ?", (now,))).fetchone())[0])

        emb_done, emb_total = await self.get_embedding_stats(chat_id)
        db_size = 0
        try:
            if self.path and self.path != ":memory:" and os.path.exists(self.path):
                db_size = os.path.getsize(self.path)
        except OSError:
            pass
        return {
            "users_count": u_cnt,
            "messages_count": m_cnt,
            "memories_count": mem_cnt,
            "active_perks_count": p_cnt,
            "emb_done": emb_done,
            "emb_total": emb_total,
            "db_size_bytes": db_size,
        }

    async def get_economy_log(
        self, chat_id: int, user_id: int, limit: int = 15
    ) -> list[dict[str, object]]:
        """Return recent point transactions for a user in chat."""
        cur = await self.conn.execute(
            """
            SELECT delta, reason, balance_after, created_at
            FROM economy_log
            WHERE chat_id = ? AND user_id = ?
            ORDER BY id DESC
            LIMIT ?
            """,
            (chat_id, user_id, max(1, min(30, limit))),
        )
        rows = await cur.fetchall()
        return [
            {
                "delta": int(r["delta"]),
                "reason": str(r["reason"] or ""),
                "balance_after": int(r["balance_after"]),
                "created_at": float(r["created_at"]),
            }
            for r in rows
        ]

    async def create_gzip_backup(self, backup_dir: str = "backups", keep: int = 7) -> str:
        """Create a safe online SQLite backup compressed with gzip and rotate old files."""
        import asyncio
        import glob
        import gzip
        import os
        import shutil
        import sqlite3
        from datetime import datetime, timedelta, timezone

        if not self.path or self.path == ":memory:":
            return ""

        def _do_backup() -> str:
            os.makedirs(backup_dir, exist_ok=True)
            ts = (datetime.now(timezone.utc) + timedelta(hours=3)).strftime("%Y%m%d_%H%M%S")
            tmp_db = os.path.join(backup_dir, f"tribunal_{ts}.db")
            gz_path = f"{tmp_db}.gz"
            src = sqlite3.connect(self.path)
            dst = sqlite3.connect(tmp_db)
            try:
                src.backup(dst)
            finally:
                dst.close()
                src.close()
            with open(tmp_db, "rb") as f_in, gzip.open(gz_path, "wb", compresslevel=6) as f_out:
                shutil.copyfileobj(f_in, f_out)
            os.remove(tmp_db)

            existing = sorted(glob.glob(os.path.join(backup_dir, "tribunal_*.db.gz")))
            while len(existing) > max(1, keep):
                old = existing.pop(0)
                try:
                    os.remove(old)
                except OSError:
                    pass
            return gz_path

        return await asyncio.to_thread(_do_backup)

    async def list_all_chat_users(self) -> list[tuple[int, int, str]]:
        """Return [(chat_id, user_id, display_name)] across all chats for leaver reconciliation."""
        cur = await self.conn.execute(
            """
            SELECT chat_id, user_id, COALESCE(NULLIF(username, ''), NULLIF(full_name, ''), '') AS lbl
            FROM users
            """
        )
        rows = await cur.fetchall()
        return [(int(r["chat_id"]), int(r["user_id"]), str(r["lbl"] or r["user_id"])) for r in rows]

    async def save_fact_archive(
        self,
        chat_id: int,
        user_id: int,
        fact_text: str,
        vec: Optional[list[float]] = None,
    ) -> bool:
        """Archive a durable user fact with optional embedding vector, deduplicating exact matches."""
        raw_clean = (fact_text or "").strip().lstrip("•-* ").strip()
        if len(raw_clean) > 600:
            cut = raw_clean[:600].rsplit(" ", 1)[0].rstrip(" ,;:-")
            clean = (cut or raw_clean[:600]) + "…"
        else:
            clean = raw_clean
        if len(clean) < 5:
            return False
        cur = await self.conn.execute(
            "SELECT 1 FROM user_fact_archive WHERE chat_id = ? AND user_id = ? AND LOWER(fact_text) = LOWER(?) LIMIT 1",
            (chat_id, user_id, clean),
        )
        if await cur.fetchone():
            return False
        blob = array("f", vec).tobytes() if vec else None
        await self.conn.execute(
            """
            INSERT INTO user_fact_archive (chat_id, user_id, fact_text, vec, created_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            (chat_id, user_id, clean, blob, time.time()),
        )
        await self.conn.commit()
        return True

    async def search_fact_archive(
        self,
        chat_id: int,
        user_id: int,
        query_vec: Optional[list[float]] = None,
        limit: int = 3,
        min_sim: float = 0.40,
    ) -> list[str]:
        """Search deep user fact archive semantically, or return recent facts when query_vec is None."""
        cur = await self.conn.execute(
            """
            SELECT fact_text, vec, created_at
            FROM user_fact_archive
            WHERE chat_id = ? AND user_id = ?
            ORDER BY id DESC
            LIMIT 120
            """,
            (chat_id, user_id),
        )
        rows = await cur.fetchall()
        if not rows:
            return []
        if not query_vec:
            return [str(r["fact_text"]) for r in rows[:limit]]
        q_norm = math.sqrt(sum(x * x for x in query_vec))
        if q_norm <= 1e-9:
            return [str(r["fact_text"]) for r in rows[:limit]]
        q_len = len(query_vec)
        scored: list[tuple[float, str]] = []
        for r in rows:
            raw_blob = r["vec"]
            if not raw_blob:
                continue
            v = array("f")
            v.frombytes(raw_blob)
            if len(v) != q_len:
                continue
            v_norm = math.sqrt(sum(x * x for x in v))
            if v_norm <= 1e-9:
                continue
            sim = sum(a * b for a, b in zip(query_vec, v)) / (q_norm * v_norm)
            if sim >= min_sim:
                scored.append((sim, str(r["fact_text"])))
        scored.sort(key=lambda x: x[0], reverse=True)
        return [t for _, t in scored[:limit]]

    async def get_fact_archive_list(
        self, chat_id: int, user_id: int, limit: int = 20
    ) -> list[str]:
        cur = await self.conn.execute(
            "SELECT fact_text FROM user_fact_archive WHERE chat_id = ? AND user_id = ? ORDER BY id DESC LIMIT ?",
            (chat_id, user_id, limit),
        )
        return [str(r["fact_text"]) for r in await cur.fetchall()]

    async def delete_fact_matching(
        self, chat_id: int, user_id: int, keyword: str
    ) -> int:
        """Delete matching facts from both user_fact_archive and user_memory hot profile."""
        kw = (keyword or "").strip().lower()
        if not kw:
            return 0
        cur = await self.conn.execute(
            "SELECT id, fact_text FROM user_fact_archive WHERE chat_id = ? AND user_id = ?",
            (chat_id, user_id),
        )
        del_ids = [int(r["id"]) for r in await cur.fetchall() if kw in str(r["fact_text"] or "").lower()]
        if del_ids:
            ph = ",".join("?" for _ in del_ids)
            await self.conn.execute(f"DELETE FROM user_fact_archive WHERE id IN ({ph})", del_ids)

        removed = len(del_ids)
        hot = await self.get_user_memory(chat_id, user_id)
        if hot:
            lines = [ln for ln in hot.splitlines() if ln.strip()]
            kept = [ln for ln in lines if kw not in ln.lower()]
            if len(kept) < len(lines):
                removed += len(lines) - len(kept)
                await self.set_user_memory(chat_id, user_id, "\n".join(kept))
        await self.conn.commit()
        return removed

    async def upsert_media_context_to_message(
        self,
        chat_id: int,
        tg_message_id: int,
        note: str,
        *,
        user_id: int = 0,
        username: str = "",
        full_name: str = "",
        reply_to_message_id: Optional[int] = None,
    ) -> Optional[tuple[int, str]]:
        """Attach recognized image/voice text to an existing message row or insert a new one for RAG."""
        clean_note = (note or "").strip()[:500]
        if not clean_note or not tg_message_id:
            return None
        cur = await self.conn.execute(
            "SELECT id, text FROM messages WHERE chat_id = ? AND tg_message_id = ? ORDER BY id DESC LIMIT 1",
            (chat_id, tg_message_id),
        )
        row = await cur.fetchone()
        if row:
            msg_id = int(row["id"])
            old_txt = str(row["text"] or "").strip()
            if clean_note.lower() in old_txt.lower():
                return None
            new_txt = f"{old_txt}\n{clean_note}".strip()[:2000] if old_txt else clean_note
            await self.conn.execute(
                "UPDATE messages SET text = ? WHERE id = ?",
                (new_txt, msg_id),
            )
            await self.conn.commit()
            return msg_id, new_txt
        if user_id <= 0:
            return None
        msg_id = await self.save_message(
            chat_id,
            user_id,
            username,
            full_name,
            clean_note,
            tg_message_id=tg_message_id,
            reply_to_message_id=reply_to_message_id,
        )
        return (msg_id, clean_note) if msg_id > 0 else None
