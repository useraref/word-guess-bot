"""
Async SQLite database layer with persistent connection.

Tables:
  players      – Telegram user profiles & score / rank info
  games        – one row per completed game
  game_log     – per-player per-game detail (score, answers)
  group_scores – per-group per-player scores
  inventory    – player items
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

CREATE TABLE IF NOT EXISTS inventory (
    user_id    INTEGER NOT NULL,
    item_id    TEXT NOT NULL,
    quantity   INTEGER DEFAULT 1,
    PRIMARY KEY (user_id, item_id)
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
    ]
    for col, sql in migrations:
        if col not in existing_cols:
            await db.execute(sql)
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
        "INSERT INTO players (user_id, username, first_name) VALUES (?, ?, ?)",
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


# ── Inventory ─────────────────────────────────────────────

async def buy_item(user_id: int, item_id: str, price: int) -> bool:
    db = await _get_db()
    # Check score
    row = await db.execute_fetchall("SELECT score FROM players WHERE user_id = ?", (user_id,))
    if not row or row[0][0] < price:
        return False
    # Deduct score
    await db.execute("UPDATE players SET score = score - ? WHERE user_id = ?", (price, user_id))
    # Add to inventory
    await db.execute(
        """INSERT INTO inventory (user_id, item_id, quantity)
           VALUES (?, ?, 1)
           ON CONFLICT(user_id, item_id) DO UPDATE SET
             quantity = inventory.quantity + 1""",
        (user_id, item_id),
    )
    await db.commit()
    return True


async def get_inventory(user_id: int) -> dict[str, int]:
    db = await _get_db()
    rows = await db.execute_fetchall(
        "SELECT item_id, quantity FROM inventory WHERE user_id = ? AND quantity > 0",
        (user_id,),
    )
    return {r[0]: r[1] for r in rows}


async def use_item(user_id: int, item_id: str) -> bool:
    db = await _get_db()
    row = await db.execute_fetchall(
        "SELECT quantity FROM inventory WHERE user_id = ? AND item_id = ? AND quantity > 0",
        (user_id, item_id),
    )
    if not row or row[0][0] <= 0:
        return False
    await db.execute(
        "UPDATE inventory SET quantity = quantity - 1 WHERE user_id = ? AND item_id = ?",
        (user_id, item_id),
    )
    await db.commit()
    return True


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
