"""
Async SQLite database layer with persistent connection.

Tables:
  players      – Telegram user profiles & score / rank info
  games        – one row per completed game
  game_log     – per-player per-game detail (score, answers)
  group_scores – per-group per-player scores
"""

from __future__ import annotations

import os
import aiosqlite
from typing import Optional

DB_PATH = os.environ.get("DB_PATH", "game.db")

_SCHEMA = """
CREATE TABLE IF NOT EXISTS players (
    user_id    INTEGER PRIMARY KEY,
    username   TEXT,
    first_name TEXT,
    score      INTEGER DEFAULT 0,
    coins      INTEGER DEFAULT 0,
    games_played INTEGER DEFAULT 0,
    wins       INTEGER DEFAULT 0,
    correct_answers INTEGER DEFAULT 0,
    total_questions_answered INTEGER DEFAULT 0,
    streak     INTEGER DEFAULT 0,
    best_streak INTEGER DEFAULT 0,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS games (
    game_id    INTEGER PRIMARY KEY AUTOINCREMENT,
    chat_id    INTEGER NOT NULL,
    word       TEXT NOT NULL,
    difficulty TEXT NOT NULL,
    started_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    winner_id  INTEGER
);

CREATE TABLE IF NOT EXISTS game_log (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    game_id    INTEGER NOT NULL,
    user_id    INTEGER NOT NULL,
    score_awarded INTEGER DEFAULT 0,
    position   INTEGER,
    FOREIGN KEY (game_id) REFERENCES games(game_id),
    FOREIGN KEY (user_id) REFERENCES players(user_id)
);

CREATE TABLE IF NOT EXISTS group_scores (
    chat_id    INTEGER NOT NULL,
    user_id    INTEGER NOT NULL,
    score      INTEGER DEFAULT 0,
    games_played INTEGER DEFAULT 0,
    wins       INTEGER DEFAULT 0,
    correct_answers INTEGER DEFAULT 0,
    PRIMARY KEY (chat_id, user_id),
    FOREIGN KEY (user_id) REFERENCES players(user_id)
);

CREATE TABLE IF NOT EXISTS word_reports (
    report_id  INTEGER PRIMARY KEY AUTOINCREMENT,
    reporter_id INTEGER NOT NULL,
    chat_id    INTEGER NOT NULL,
    word       TEXT NOT NULL,
    game_token TEXT NOT NULL,
    report_kind TEXT NOT NULL DEFAULT 'wordle',
    details    TEXT NOT NULL DEFAULT '',
    status     TEXT NOT NULL DEFAULT 'open',
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    resolved_at TIMESTAMP
);

CREATE TABLE IF NOT EXISTS bot_settings (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS channel_join_rewards (
    user_id INTEGER PRIMARY KEY,
    is_new_user INTEGER NOT NULL DEFAULT 1,
    rewarded_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS game_join_referrals (
    referred_id INTEGER PRIMARY KEY,
    referrer_id INTEGER NOT NULL,
    chat_id INTEGER,
    rewarded_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS pending_referrals (
    referred_id INTEGER PRIMARY KEY,
    referrer_id INTEGER NOT NULL,
    chat_id INTEGER
);

CREATE TABLE IF NOT EXISTS private_starts (
    user_id INTEGER PRIMARY KEY,
    started_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS channel_verified_users (
    user_id INTEGER PRIMARY KEY,
    verified_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS channel_gate_prompts (
    user_id INTEGER NOT NULL,
    chat_id INTEGER NOT NULL,
    message_id INTEGER NOT NULL,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY(user_id, chat_id, message_id)
);

"""

# Persistent connection
_db: Optional[aiosqlite.Connection] = None


async def _get_db() -> aiosqlite.Connection:
    global _db
    if _db is None:
        _db = await aiosqlite.connect(DB_PATH)
        _db.row_factory = aiosqlite.Row
    return _db


def _row_to_dict(row) -> dict:
    if row is None:
        return {}
    return {row.keys()[i]: row[i] for i in range(len(row.keys()))}


async def init_db() -> None:
    db = await _get_db()
    await db.executescript(_SCHEMA)
    # Migration: add missing columns
    cursor = await db.execute("PRAGMA table_info(players)")
    existing_cols = {row[1] for row in await cursor.fetchall()}
    migrations = [
        ("total_questions_answered", "ALTER TABLE players ADD COLUMN total_questions_answered INTEGER DEFAULT 0"),
        ("best_streak", "ALTER TABLE players ADD COLUMN best_streak INTEGER DEFAULT 0"),
        ("correct_answers", "ALTER TABLE players ADD COLUMN correct_answers INTEGER DEFAULT 0"),
        ("wins", "ALTER TABLE players ADD COLUMN wins INTEGER DEFAULT 0"),
        ("coins", "ALTER TABLE players ADD COLUMN coins INTEGER DEFAULT 0"),
    ]
    for col, sql in migrations:
        if col not in existing_cols:
            await db.execute(sql)
    cursor = await db.execute("PRAGMA table_info(word_reports)")
    report_cols = {row[1] for row in await cursor.fetchall()}
    if "report_kind" not in report_cols:
        await db.execute("ALTER TABLE word_reports ADD COLUMN report_kind TEXT NOT NULL DEFAULT 'wordle'")
    if "details" not in report_cols:
        await db.execute("ALTER TABLE word_reports ADD COLUMN details TEXT NOT NULL DEFAULT ''")
    reward_cols = {row[1] for row in await (await db.execute("PRAGMA table_info(channel_join_rewards)")).fetchall()}
    if "is_new_user" not in reward_cols:
        await db.execute("ALTER TABLE channel_join_rewards ADD COLUMN is_new_user INTEGER NOT NULL DEFAULT 0")
    # Baseline accounts keep their balances and do not receive the new-user grant.
    baseline = await db.execute_fetchall(
        "SELECT value FROM bot_settings WHERE key='channel_join_reward_baseline_done'"
    )
    if not baseline:
        await db.execute(
            "INSERT OR IGNORE INTO channel_join_rewards(user_id, is_new_user) SELECT user_id, 0 FROM players"
        )
        await db.execute(
            "INSERT INTO bot_settings(key, value) VALUES ('channel_join_reward_baseline_done', 'yes')"
        )
    pending_cols = {row[1] for row in await (await db.execute("PRAGMA table_info(pending_referrals)")).fetchall()}
    if "chat_id" not in pending_cols:
        await db.execute("ALTER TABLE pending_referrals ADD COLUMN chat_id INTEGER")
    await db.commit()


async def close() -> None:
    global _db
    if _db is not None:
        await _db.close()
        _db = None


# ── Player helpers ────────────────────────────────────────

async def get_or_create_player(user_id: int, username: str = "", first_name: str = "") -> dict:
    db = await _get_db()
    row = await db.execute_fetchall(
        "SELECT * FROM players WHERE user_id = ?", (user_id,)
    )
    if row:
        return _row_to_dict(row[0])
    await db.execute(
        "INSERT INTO players (user_id, username, first_name, coins) VALUES (?, ?, ?, 0)",
        (user_id, username, first_name),
    )
    await db.commit()
    row = await db.execute_fetchall(
        "SELECT * FROM players WHERE user_id = ?", (user_id,)
    )
    return _row_to_dict(row[0]) if row else {}


async def update_player(user_id: int, **fields) -> None:
    if not fields:
        return
    db = await _get_db()
    set_clause = ", ".join(f"{k} = ?" for k in fields)
    values = list(fields.values()) + [user_id]
    await db.execute(f"UPDATE players SET {set_clause} WHERE user_id = ?", values)
    await db.commit()


async def add_score(user_id: int, points: int) -> int:
    db = await _get_db()
    await db.execute(
        "UPDATE players SET score = score + ? WHERE user_id = ?",
        (points, user_id),
    )
    await db.commit()
    row = await db.execute_fetchall(
        "SELECT score FROM players WHERE user_id = ?", (user_id,)
    )
    return row[0][0] if row else 0


async def spend_coins(user_id: int, amount: int) -> tuple[bool, int]:
    db = await _get_db()
    cursor = await db.execute(
        "UPDATE players SET coins = coins - ? WHERE user_id = ? AND coins >= ?",
        (amount, user_id, amount),
    )
    await db.commit()
    row = await db.execute_fetchall("SELECT coins FROM players WHERE user_id = ?", (user_id,))
    return cursor.rowcount == 1, int(row[0][0]) if row else 0


async def get_user_ids() -> list[int]:
    db = await _get_db()
    rows = await db.execute_fetchall("SELECT user_id FROM players ORDER BY user_id")
    return [int(row[0]) for row in rows]


async def get_bot_stats() -> dict:
    db = await _get_db()
    users = await db.execute_fetchall("SELECT COUNT(*), COALESCE(SUM(coins), 0) FROM players")
    reports = await db.execute_fetchall("SELECT COUNT(*) FROM word_reports WHERE status = 'open'")
    games = await db.execute_fetchall("SELECT COUNT(*) FROM games")
    return {"users": int(users[0][0]), "coins": int(users[0][1]),
            "open_reports": int(reports[0][0]), "games": int(games[0][0])}


async def create_word_report(reporter_id: int, chat_id: int, word: str, game_token: str,
                             report_kind: str = "wordle", details: str = "") -> tuple[int, bool]:
    db = await _get_db()
    cursor = await db.execute(
        """INSERT INTO word_reports (reporter_id, chat_id, word, game_token, report_kind, details)
           SELECT ?, ?, ?, ?, ?, ? WHERE NOT EXISTS (
             SELECT 1 FROM word_reports
             WHERE reporter_id = ? AND word = ? AND status = 'open'
           )""",
        (reporter_id, chat_id, word, game_token, report_kind, details, reporter_id, word),
    )
    await db.commit()
    if cursor.rowcount == 1:
        return int(cursor.lastrowid), True
    row = await db.execute_fetchall(
        "SELECT report_id FROM word_reports WHERE reporter_id = ? AND word = ? AND status = 'open' "
        "ORDER BY report_id DESC LIMIT 1", (reporter_id, word),
    )
    return int(row[0][0]), False


async def remember_pending_referral(referred_id: int, referrer_id: int, chat_id: int | None = None) -> bool:
    if referred_id == referrer_id:
        return False
    db = await _get_db()
    cursor = await db.execute(
        "INSERT INTO pending_referrals(referred_id, referrer_id, chat_id) VALUES (?, ?, ?) "
        "ON CONFLICT(referred_id) DO UPDATE SET referrer_id=excluded.referrer_id, chat_id=excluded.chat_id "
        "WHERE NOT EXISTS (SELECT 1 FROM game_join_referrals WHERE referred_id=excluded.referred_id)",
        (referred_id, referrer_id, chat_id),
    )
    await db.commit()
    return cursor.rowcount == 1


async def mark_private_started(user_id: int) -> None:
    db = await _get_db()
    await db.execute("INSERT OR IGNORE INTO private_starts(user_id) VALUES (?)", (user_id,))
    await db.commit()


async def has_private_started(user_id: int) -> bool:
    db = await _get_db()
    rows = await db.execute_fetchall("SELECT 1 FROM private_starts WHERE user_id=?", (user_id,))
    return bool(rows)


async def has_channel_verified(user_id: int) -> bool:
    db = await _get_db()
    rows = await db.execute_fetchall("SELECT 1 FROM channel_verified_users WHERE user_id=?", (user_id,))
    return bool(rows)


async def mark_channel_verified(user_id: int) -> None:
    db = await _get_db()
    await db.execute("INSERT OR IGNORE INTO channel_verified_users(user_id) VALUES (?)", (user_id,))
    await db.commit()


async def save_channel_gate_prompt(user_id: int, chat_id: int, message_id: int) -> None:
    db = await _get_db()
    await db.execute(
        "INSERT OR IGNORE INTO channel_gate_prompts(user_id, chat_id, message_id) VALUES (?, ?, ?)",
        (user_id, chat_id, message_id),
    )
    await db.commit()


async def get_channel_gate_prompts(user_id: int) -> list[tuple[int, int]]:
    db = await _get_db()
    rows = await db.execute_fetchall(
        "SELECT chat_id, message_id FROM channel_gate_prompts WHERE user_id=?", (user_id,),
    )
    return [(int(row[0]), int(row[1])) for row in rows]


async def clear_channel_gate_prompts(user_id: int) -> None:
    db = await _get_db()
    await db.execute("DELETE FROM channel_gate_prompts WHERE user_id=?", (user_id,))
    await db.commit()


async def reward_channel_join(user_id: int, username: str = "", first_name: str = "") -> bool:
    """Give a new verified channel member 50 coins once."""
    async with aiosqlite.connect(DB_PATH) as connection:
        await connection.execute("BEGIN IMMEDIATE")
        try:
            await connection.execute(
                "INSERT OR IGNORE INTO players(user_id, username, first_name, coins) VALUES (?, ?, ?, 0)",
                (user_id, username, first_name),
            )
            await connection.execute(
                "UPDATE players SET username=?, first_name=? WHERE user_id=?",
                (username, first_name, user_id),
            )
            cursor = await connection.execute(
                "INSERT OR IGNORE INTO channel_join_rewards(user_id, is_new_user) VALUES (?, 1)",
                (user_id,),
            )
            if not cursor.rowcount:
                await connection.commit()
                return False
            await connection.execute("UPDATE players SET coins=coins+50 WHERE user_id=?", (user_id,))
            await connection.commit()
            return True
        except BaseException:
            await connection.rollback()
            raise


async def claim_game_join_referral(referred_id: int) -> tuple[int, int | None] | None:
    """Pay a game creator 10 coins once for a new member who verified the channel."""
    async with aiosqlite.connect(DB_PATH) as connection:
        await connection.execute("BEGIN IMMEDIATE")
        try:
            cursor = await connection.execute(
                "SELECT referrer_id, chat_id FROM pending_referrals WHERE referred_id=?",
                (referred_id,),
            )
            pending = await cursor.fetchone()
            if not pending or int(pending[0]) == referred_id:
                await connection.rollback()
                return None
            referrer_id = int(pending[0])
            cursor = await connection.execute(
                "SELECT is_new_user FROM channel_join_rewards WHERE user_id=?", (referred_id,),
            )
            eligibility = await cursor.fetchone()
            if not eligibility or not eligibility[0]:
                await connection.execute("DELETE FROM pending_referrals WHERE referred_id=?", (referred_id,))
                await connection.commit()
                return None
            cursor = await connection.execute(
                "SELECT 1 FROM players WHERE user_id=?", (referrer_id,),
            )
            if not await cursor.fetchone():
                await connection.execute("DELETE FROM pending_referrals WHERE referred_id=?", (referred_id,))
                await connection.commit()
                return None
            cursor = await connection.execute(
                "INSERT OR IGNORE INTO game_join_referrals(referred_id, referrer_id, chat_id) VALUES (?, ?, ?)",
                (referred_id, referrer_id, pending[1]),
            )
            if not cursor.rowcount:
                await connection.commit()
                return None
            await connection.execute("UPDATE players SET coins=coins+10 WHERE user_id=?", (referrer_id,))
            await connection.execute("DELETE FROM pending_referrals WHERE referred_id=?", (referred_id,))
            await connection.commit()
            return referrer_id, int(pending[1]) if pending[1] is not None else None
        except BaseException:
            await connection.rollback()
            raise


async def get_word_reports(limit: int = 10, status: str = "open", offset: int = 0) -> list[dict]:
    db = await _get_db()
    rows = await db.execute_fetchall(
        "SELECT * FROM word_reports WHERE status = ? ORDER BY report_id DESC LIMIT ? OFFSET ?",
        (status, limit, max(0, offset)),
    )
    return [_row_to_dict(row) for row in rows]


async def resolve_word_report(report_id: int, resolution: str = "reviewed") -> bool:
    if resolution not in {"reviewed", "fixed", "valid"}:
        raise ValueError("Unsupported report resolution")
    db = await _get_db()
    cursor = await db.execute(
        "UPDATE word_reports SET status = ?, resolved_at = CURRENT_TIMESTAMP "
        "WHERE report_id = ? AND status = 'open'", (resolution, report_id),
    )
    await db.commit()
    return cursor.rowcount == 1


async def get_setting(key: str, default: str = "") -> str:
    db = await _get_db()
    rows = await db.execute_fetchall("SELECT value FROM bot_settings WHERE key = ?", (key,))
    return str(rows[0][0]) if rows else default


async def set_setting(key: str, value: str) -> None:
    db = await _get_db()
    await db.execute(
        "INSERT INTO bot_settings (key, value) VALUES (?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value", (key, value),
    )
    await db.commit()


async def increment_stat(user_id: int, stat: str) -> None:
    allowed = {
        "games_played", "wins", "streak", "best_streak",
        "correct_answers", "total_questions_answered"
    }
    if stat not in allowed:
        return
    db = await _get_db()
    await db.execute(
        f"UPDATE players SET {stat} = {stat} + 1 WHERE user_id = ?", (user_id,)
    )
    await db.commit()


async def increment_games_played_bulk(user_ids: list[int]) -> None:
    if not user_ids:
        return
    db = await _get_db()
    placeholders = ",".join("?" * len(user_ids))
    await db.execute(
        f"UPDATE players SET games_played = games_played + 1 WHERE user_id IN ({placeholders})",
        user_ids,
    )
    await db.commit()


async def reset_streak(user_id: int) -> None:
    db = await _get_db()
    await db.execute(
        "UPDATE players SET streak = 0 WHERE user_id = ?", (user_id,)
    )
    await db.commit()


async def get_leaderboard(limit: int = 10) -> list[dict]:
    db = await _get_db()
    rows = await db.execute_fetchall(
        "SELECT * FROM players ORDER BY score DESC LIMIT ?", (limit,)
    )
    return [_row_to_dict(r) for r in rows]


async def get_player_stats(user_id: int) -> Optional[dict]:
    db = await _get_db()
    rows = await db.execute_fetchall(
        "SELECT * FROM players WHERE user_id = ?", (user_id,)
    )
    return _row_to_dict(rows[0]) if rows else None


# ── Group leaderboard ─────────────────────────────────────

async def upsert_group_score(chat_id: int, user_id: int, score: int, won: bool = False, correct: bool = False) -> None:
    db = await _get_db()
    await db.execute(
        """INSERT INTO group_scores (chat_id, user_id, score, games_played, wins, correct_answers)
           VALUES (?, ?, ?, 1, ?, ?)
           ON CONFLICT(chat_id, user_id) DO UPDATE SET
             score = score + excluded.score,
             games_played = group_scores.games_played + 1,
             wins = group_scores.wins + excluded.wins,
             correct_answers = group_scores.correct_answers + excluded.correct_answers""",
        (chat_id, user_id, score, 1 if won else 0, 1 if correct else 0),
    )
    await db.commit()


async def update_group_score(chat_id: int, user_id: int, points: int, won: bool = False, correct: bool = False) -> None:
    db = await _get_db()
    await db.execute(
        """INSERT INTO group_scores (chat_id, user_id, score, games_played, wins, correct_answers)
           VALUES (?, ?, ?, 0, ?, ?)
           ON CONFLICT(chat_id, user_id) DO UPDATE SET
             score = group_scores.score + excluded.score,
             wins = group_scores.wins + excluded.wins,
             correct_answers = group_scores.correct_answers + excluded.correct_answers""",
        (chat_id, user_id, points, 1 if won else 0, 1 if correct else 0),
    )
    await db.commit()


async def increment_group_games_played(chat_id: int, user_ids: list[int]) -> None:
    if not user_ids:
        return
    db = await _get_db()
    for uid in user_ids:
        await db.execute(
            """INSERT INTO group_scores (chat_id, user_id, score, games_played, wins, correct_answers)
               VALUES (?, ?, 0, 1, 0, 0)
               ON CONFLICT(chat_id, user_id) DO UPDATE SET
                 games_played = group_scores.games_played + 1""",
            (chat_id, uid),
        )
    await db.commit()


async def get_group_leaderboard(chat_id: int, limit: int = 10) -> list[dict]:
    db = await _get_db()
    rows = await db.execute_fetchall(
        """SELECT gs.*, p.first_name, p.username
           FROM group_scores gs
           JOIN players p ON gs.user_id = p.user_id
           WHERE gs.chat_id = ?
           ORDER BY gs.score DESC LIMIT ?""",
        (chat_id, limit),
    )
    return [_row_to_dict(r) for r in rows]


async def get_group_player_rank(chat_id: int, user_id: int) -> int:
    db = await _get_db()
    row = await db.execute_fetchall(
        """SELECT COUNT(*) + 1 FROM group_scores
           WHERE chat_id = ? AND score > (
             SELECT COALESCE(score, 0) FROM group_scores
             WHERE chat_id = ? AND user_id = ?
           )""",
        (chat_id, chat_id, user_id),
    )
    return row[0][0] if row else 1


# ── Game helpers ──────────────────────────────────────────

async def create_game(chat_id: int, word: str, difficulty: str) -> int:
    db = await _get_db()
    cursor = await db.execute(
        "INSERT INTO games (chat_id, word, difficulty) VALUES (?, ?, ?)",
        (chat_id, word, difficulty),
    )
    await db.commit()
    return cursor.lastrowid


async def finish_game(game_id: int, winner_id: int | None) -> None:
    db = await _get_db()
    await db.execute(
        "UPDATE games SET winner_id = ? WHERE game_id = ?",
        (winner_id, game_id),
    )
    await db.commit()


async def log_game_result(game_id: int, user_id: int, score: int, position: int) -> None:
    db = await _get_db()
    await db.execute(
        "INSERT INTO game_log (game_id, user_id, score_awarded, position) VALUES (?, ?, ?, ?)",
        (game_id, user_id, score, position),
    )
    await db.commit()


async def get_player_rank(user_id: int) -> int:
    db = await _get_db()
    # Ensure player exists
    exists = await db.execute_fetchall("SELECT user_id FROM players WHERE user_id = ?", (user_id,))
    if not exists:
        return 1
    row = await db.execute_fetchall(
        "SELECT COUNT(*) + 1 FROM players WHERE score > (SELECT COALESCE(score, 0) FROM players WHERE user_id = ?)",
        (user_id,),
    )
    return row[0][0] if row else 1
