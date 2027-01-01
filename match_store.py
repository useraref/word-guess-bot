"""Atomic, repeat-safe storage for completed matches."""
import aiosqlite

import database


async def record_match(match_id: str, chat_id: int, players: dict[int, str],
                       scores: dict[int, int]) -> bool:
    if not players:
        return False
    async with aiosqlite.connect(database.DB_PATH) as connection:
        await connection.execute("CREATE TABLE IF NOT EXISTS recorded_matches "
                                 "(match_id TEXT PRIMARY KEY, recorded_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP)")
        await connection.execute("BEGIN IMMEDIATE")
        try:
            cursor = await connection.execute(
                "INSERT OR IGNORE INTO recorded_matches(match_id) VALUES (?)", (match_id,))
            if not cursor.rowcount:
                await connection.rollback()
                return False
            best = max(scores.get(uid, 0) for uid in players)
            for uid, name in players.items():
                points = scores.get(uid, 0)
                won = int(best > 0 and points == best)
                coin_reward = 5 + min(15, max(0, points) // 40)
                await connection.execute(
                    "INSERT OR IGNORE INTO players(user_id, username, first_name) VALUES (?, '', ?)",
                    (uid, name))
                await connection.execute(
                    "UPDATE players SET score=score+?, games_played=games_played+1, wins=wins+?, "
                    "coins=coins+? WHERE user_id=?", (points, won, coin_reward, uid))
                if chat_id < 0:
                    await connection.execute(
                        "INSERT INTO group_scores(chat_id,user_id,score,games_played,wins,correct_answers) "
                        "VALUES(?,?,?,1,?,0) ON CONFLICT(chat_id,user_id) DO UPDATE SET "
                        "score=group_scores.score+excluded.score, games_played=group_scores.games_played+1, "
                        "wins=group_scores.wins+excluded.wins", (chat_id, uid, points, won))
            await connection.commit()
            return True
        except BaseException:
            await connection.rollback()
            raise
