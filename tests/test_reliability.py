import asyncio
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import AsyncMock, patch

from telegram.error import NetworkError

import database
import history_store
from arcade_game import ArcadeManager, ArcadeGame
from wordle_words import difficulty_targets
from daily_words import DAILY_WORDS
from match_store import record_match
from recent_words import RecentWords
from tools.sqlite_snapshot import snapshot
from wordle_game import WordleGame, WordleManager


class ReliabilityTests(unittest.IsolatedAsyncioTestCase):
    async def test_wordle_stop_survives_edit_failure(self):
        manager = WordleManager()
        game = WordleGame(1, 7, False, players={7: "A"}, phase="play", target="چتر")
        manager.games[1] = game
        with patch.object(manager, "_edit", AsyncMock(side_effect=NetworkError("offline"))):
            self.assertTrue(await manager.stop(None, 1, 7))
        self.assertFalse(manager.is_active(1))
        self.assertIn(game.token, manager.results)

    async def test_arcade_timer_survives_edit_failure(self):
        manager = ArcadeManager()
        game = ArcadeGame(1, 42, 7, "reaction", False, {7: "A"})
        manager.games[1] = game
        with patch.object(manager, "_edit", AsyncMock(side_effect=NetworkError("offline"))):
            await manager._show_reaction(None, game)
        self.assertIsNotNone(game.timer)
        manager._cancel(game)
        await asyncio.sleep(0)

    async def test_match_is_atomic_and_only_recorded_once(self):
        with tempfile.TemporaryDirectory() as directory:
            path = str(Path(directory) / "game.db")
            with patch.object(database, "DB_PATH", path):
                await database.init_db()
                try:
                    self.assertTrue(await record_match("wordle:1", -1, {1: "A", 2: "B"}, {1: 20}))
                    self.assertFalse(await record_match("wordle:1", -1, {1: "A", 2: "B"}, {1: 20}))
                    stats = await database.get_player_stats(1)
                    self.assertEqual((stats["score"], stats["games_played"]), (20, 1))
                    self.assertEqual(stats["coins"], 0)
                    copy = str(Path(directory) / "copy.db")
                    snapshot(path, copy)
                    with closing(sqlite3.connect(copy)) as connection:
                        self.assertEqual(connection.execute("SELECT score FROM players WHERE user_id=1").fetchone()[0], 20)
                finally:
                    await database.close()

    async def test_channel_membership_pays_new_user_and_inviter_once(self):
        with tempfile.TemporaryDirectory() as directory:
            with patch.object(database, "DB_PATH", str(Path(directory) / "referrals.db")):
                await database.init_db()
                try:
                    await database.get_or_create_player(1, "ali", "Ali")
                    self.assertTrue(await database.remember_pending_referral(2, 1))
                    self.assertTrue(await database.reward_channel_join(2, "new", "New"))
                    self.assertEqual((await database.get_player_stats(2))["coins"], 50)
                    self.assertEqual((await database.get_player_stats(1))["coins"], 0)
                    self.assertEqual(await database.claim_game_join_referral(2), (1, None))
                    self.assertEqual((await database.get_player_stats(1))["coins"], 10)
                    self.assertFalse(await database.reward_channel_join(2, "new", "New"))
                    self.assertIsNone(await database.claim_game_join_referral(2))
                    self.assertEqual((await database.get_player_stats(2))["coins"], 50)
                    self.assertEqual((await database.get_player_stats(1))["coins"], 10)
                finally:
                    await database.close()

    async def test_channel_gate_prompts_can_be_removed_after_private_verification(self):
        with tempfile.TemporaryDirectory() as directory:
            with patch.object(database, "DB_PATH", str(Path(directory) / "gate.db")):
                await database.init_db()
                try:
                    await database.save_channel_gate_prompt(22, -1001, 501)
                    await database.save_channel_gate_prompt(22, -1002, 502)
                    self.assertEqual(set(await database.get_channel_gate_prompts(22)), {(-1001, 501), (-1002, 502)})
                    await database.clear_channel_gate_prompts(22)
                    self.assertEqual(await database.get_channel_gate_prompts(22), [])
                finally:
                    await database.close()

    def test_curated_answers_include_golab(self):
        self.assertIn("گلاب", DAILY_WORDS)

    def test_hard_group_word_pool_is_expanded(self):
        self.assertGreater(len(difficulty_targets(True, "hard")), 34)

    async def test_recent_answers_survive_new_manager(self):
        with tempfile.TemporaryDirectory() as directory:
            with patch.object(database, "DB_PATH", str(Path(directory) / "history.db")):
                await history_store.initialize()
                first = RecentWords(per_chat=2)
                first.attach(history_store, "wordle")
                for word in ("چتر", "گلاب", "باران"):
                    await first.remember_saved(1, word)
                second = RecentWords(per_chat=2)
                second.attach(history_store, "wordle")
                await second.hydrate(1)
                self.assertEqual(second.get(1), {"گلاب", "باران"})
