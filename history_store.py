"""Persistent recent answers for each game family and chat."""
import aiosqlite

import database


async def initialize():
    async with aiosqlite.connect(database.DB_PATH) as db:
        await db.execute("CREATE TABLE IF NOT EXISTS recent_answers "
                         "(id INTEGER PRIMARY KEY AUTOINCREMENT, family TEXT NOT NULL, "
                         "chat_id INTEGER NOT NULL, word TEXT NOT NULL)")
        await db.execute("CREATE INDEX IF NOT EXISTS recent_answers_chat "
                         "ON recent_answers(family, chat_id, id)")
        await db.commit()


async def load(family, chat_id, limit):
    async with aiosqlite.connect(database.DB_PATH) as db:
        rows = await db.execute_fetchall(
            "SELECT word FROM recent_answers WHERE family=? AND chat_id=? ORDER BY id DESC LIMIT ?",
            (family, chat_id, limit))
        return [row[0] for row in reversed(rows)]


async def save(family, chat_id, word, limit):
    async with aiosqlite.connect(database.DB_PATH) as db:
        await db.execute("INSERT INTO recent_answers(family,chat_id,word) VALUES(?,?,?)",
                         (family, chat_id, word))
        await db.execute("DELETE FROM recent_answers WHERE family=? AND chat_id=? AND id NOT IN "
                         "(SELECT id FROM recent_answers WHERE family=? AND chat_id=? ORDER BY id DESC LIMIT ?)",
                         (family, chat_id, family, chat_id, limit))
        await db.commit()
