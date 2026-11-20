"""Async SQLite persistence for chat history, criminal records, curses, and court cases."""

from __future__ import annotations

import json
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
                auto_reply INTEGER NOT NULL DEFAULT 0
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
        ):
            try:
                await self.conn.execute(alter_sql)
            except Exception:
                pass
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
        self, chat_id: int, user_id: int, username: str, full_name: str, text: str
    ) -> None:
        await self.upsert_user(chat_id, user_id, username, full_name)
        display = f"@{username}" if username else full_name
        await self.conn.execute(
            """
            INSERT INTO messages (chat_id, user_id, username, text, created_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            (chat_id, user_id, display, text[:500], time.time()),
        )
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
        await self.conn.commit()

    async def get_recent_context(self, chat_id: int, limit: int = 15) -> list[dict[str, str]]:
        cursor = await self.conn.execute(
            """
            SELECT username, text FROM messages
            WHERE chat_id = ?
            ORDER BY id DESC
            LIMIT ?
            """,
            (chat_id, limit),
        )
        rows = await cursor.fetchall()
        return [{"username": r["username"], "text": r["text"]} for r in reversed(rows)]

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
            SELECT username, text FROM messages
            WHERE chat_id = ? AND user_id IN ({placeholders})
            ORDER BY id DESC
            LIMIT ?
            """,
            (chat_id, *ids, limit),
        )
        rows = await cursor.fetchall()
        return [{"username": r["username"], "text": r["text"]} for r in reversed(rows)]

    async def get_context_since(
        self, chat_id: int, seconds_ago: int, limit: int = 220
    ) -> list[dict[str, str]]:
        since_ts = time.time() - seconds_ago
        cursor = await self.conn.execute(
            """
            SELECT username, text FROM messages
            WHERE chat_id = ? AND created_at >= ?
            ORDER BY id ASC
            """,
            (chat_id, since_ts),
        )
        rows = await cursor.fetchall()
        if len(rows) > limit:
            step = len(rows) / limit
            rows = [rows[int(i * step)] for i in range(limit)]
        return [{"username": r["username"], "text": r["text"]} for r in rows]

    async def get_recent_context_with_ids(
        self, chat_id: int, limit: int = 15
    ) -> list[dict[str, object]]:
        cursor = await self.conn.execute(
            """
            SELECT user_id, username, text FROM messages
            WHERE chat_id = ?
            ORDER BY id DESC
            LIMIT ?
            """,
            (chat_id, limit),
        )
        rows = await cursor.fetchall()
        return [
            {"user_id": int(r["user_id"]), "username": str(r["username"]), "text": str(r["text"])}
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

    async def adjust_points(self, chat_id: int, user_id: int, delta: int) -> int:
        await self.conn.execute(
            """
            UPDATE users
            SET points = MAX(0, points + ?)
            WHERE chat_id = ? AND user_id = ?
            """,
            (delta, chat_id, user_id),
        )
        await self.conn.commit()
        cursor = await self.conn.execute(
            "SELECT points FROM users WHERE chat_id = ? AND user_id = ?",
            (chat_id, user_id),
        )
        row = await cursor.fetchone()
        return int(row["points"]) if row else 0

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
