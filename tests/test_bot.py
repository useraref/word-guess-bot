import asyncio
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

import database as db
import game_engine as game
import partner_mode as partner
from bot import _mode_keyboard, _difficulty_keyboard, _private_main_menu
from telegram.ext import Application, ChatMemberHandler
from bot import setup_handlers


class MenuTests(unittest.TestCase):
    def test_styles_and_callback_limits(self):
        for keyboard in (_mode_keyboard(), _difficulty_keyboard(), _private_main_menu()):
            for row in keyboard.inline_keyboard:
                for button in row:
                    self.assertLessEqual(len(button.callback_data.encode()), 64)
            self.assertTrue(any(b.style for row in keyboard.inline_keyboard for b in row))

    def test_member_handler_registered(self):
        app = Application.builder().token("123:TEST").build()
        setup_handlers(app)
        self.assertTrue(any(isinstance(h, ChatMemberHandler) and
                            h.chat_member_types == ChatMemberHandler.MY_CHAT_MEMBER
                            for h in app.handlers[0]))


class GameTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.engine = game.GameEngine()
        self.engine.on_update = AsyncMock(return_value=1)
        self.engine.on_game_end = AsyncMock()

    async def asyncTearDown(self):
        for session in self.engine.sessions.values():
            for task in (session.question_task, session.hint_task, session.inactivity_task):
                if task:
                    task.cancel()
        await asyncio.sleep(0)

    async def test_correct_guess_returns_before_next_question(self):
        with patch.object(game, "QUESTION_DELAY_SECONDS", 60), patch.object(game, "verify_guess", return_value=True):
            await self.engine.start_game(1, started_by=2)
            result = await asyncio.wait_for(self.engine.handle_guess(1, 2, "", "Player", "answer"), 2)
            self.assertTrue(result[0])
            self.assertGreater(result[2], 0)
            self.assertEqual(self.engine.sessions[1].question_number, 1)
            await self.engine.stop_game(1)
            self.assertEqual(self.engine.sessions[1].phase, game.GamePhase.FINISHED)

    async def test_timeout_advances_and_finishes(self):
        with patch.object(game, "QUESTION_DELAY_SECONDS", 0):
            await self.engine.start_game(1)
            session = self.engine.sessions[1]
            session.total_questions = 1
            session.question_task.cancel()
            await self.engine._question_timeout(1, 0)
            self.assertEqual(session.phase, game.GamePhase.FINISHED)
            self.engine.on_game_end.assert_awaited_once()

    async def test_stealth_timeout(self):
        session = game.GameSession(chat_id=1, mode=game.GameMode.STEALTH)
        self.assertEqual(self.engine._get_timeout(session), game.STEALTH_TIMEOUT_SECONDS)


class DatabaseTests(unittest.IsolatedAsyncioTestCase):
    async def test_player_and_group_scores(self):
        with tempfile.TemporaryDirectory() as directory:
            with patch.object(db, "DB_PATH", str(Path(directory) / "test.db")):
                await db.init_db()
                try:
                    await db.get_or_create_player(1, "player", "Player")
                    await db.add_score(1, 12)
                    await db.update_group_score(5, 1, 12, correct=True)
                    self.assertEqual((await db.get_player_stats(1))["score"], 12)
                    self.assertEqual((await db.get_group_leaderboard(5))[0]["score"], 12)
                finally:
                    await db.close()


class PartnerTests(unittest.IsolatedAsyncioTestCase):
    async def test_join_timeout_can_start_game(self):
        manager = partner.PartnerManager()
        manager.on_update = AsyncMock()
        manager.on_kb = AsyncMock(return_value=1)
        manager._assign_words = AsyncMock(return_value=True)
        manager._start_round = AsyncMock()
        with patch.object(partner, "JOIN_SECONDS", 0):
            await manager.start_join(1, 1, "A")
            for uid in range(2, partner.MIN_PLAYERS + 1):
                await manager.join(1, uid, str(uid))
            task = manager.games[1].tasks[0]
            await task
            self.assertEqual(manager.games[1].phase, partner.PPhase.CLUE)
            manager._start_round.assert_awaited_once()
