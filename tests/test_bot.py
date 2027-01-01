import asyncio
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

import database as db
import game_engine as game
from bot import _mode_keyboard, _difficulty_keyboard, _private_main_menu
from bot import _is_admin
import config
from telegram.ext import Application, ChatMemberHandler
from bot import setup_handlers


class MenuTests(unittest.TestCase):
    def test_styles_and_callback_limits(self):
        private_callbacks = {b.callback_data for row in _private_main_menu().inline_keyboard for b in row}
        self.assertIn("pm_coins", private_callbacks)
        for keyboard in (_mode_keyboard(), _difficulty_keyboard(), _private_main_menu()):
            for row in keyboard.inline_keyboard:
                for button in row:
                    if button.callback_data is not None:
                        self.assertLessEqual(len(button.callback_data.encode()), 64)
                    else:
                        self.assertIsNotNone(button.web_app)
            self.assertTrue(any((getattr(b, "style", None) or b.api_kwargs.get("style"))
                                for row in keyboard.inline_keyboard for b in row))

    def test_member_handler_registered(self):
        app = Application.builder().token("123:TEST").build()
        setup_handlers(app)
        self.assertTrue(any(isinstance(h, ChatMemberHandler) and
                            h.chat_member_types == ChatMemberHandler.MY_CHAT_MEMBER
                            for h in app.handlers[0]))
        commands = {h.commands for h in app.handlers[0] if hasattr(h, "commands")}
        self.assertIn(frozenset({"admin"}), commands)
        self.assertIn(frozenset({"coins"}), commands)

    def test_admin_ids_are_the_access_control(self):
        with patch.object(config, "ADMIN_IDS", [42]):
            self.assertTrue(_is_admin(42))
            self.assertFalse(_is_admin(41))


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
                    self.assertEqual((await db.get_player_stats(1))["coins"], 0)
                    self.assertTrue(await db.reward_channel_join(1, "player", "Player"))
                    self.assertEqual((await db.get_player_stats(1))["coins"], 50)
                    self.assertTrue((await db.spend_coins(1, 15))[0])
                    self.assertEqual((await db.get_player_stats(1))["coins"], 35)
                    self.assertFalse((await db.spend_coins(1, 40))[0])
                    report_id, created = await db.create_word_report(1, -5, "واژه", "token")
                    self.assertTrue(created)
                    duplicate_id, duplicate_created = await db.create_word_report(1, -5, "واژه", "token2")
                    self.assertEqual(report_id, duplicate_id)
                    self.assertFalse(duplicate_created)
                    self.assertTrue(await db.resolve_word_report(report_id))
                    other_id, _ = await db.create_word_report(2, -5, "واژه دوم", "token3")
                    self.assertEqual((await db.get_word_reports(limit=1, offset=0))[0]["report_id"], other_id)
                    self.assertTrue(await db.resolve_word_report(other_id, "fixed"))
                    self.assertEqual((await db.get_word_reports(status="fixed"))[0]["word"], "واژه دوم")
                    await db.set_setting("maintenance", "on")
                    self.assertEqual(await db.get_setting("maintenance"), "on")
                    await db.update_group_score(5, 1, 12, correct=True)
                    self.assertEqual((await db.get_player_stats(1))["score"], 12)
                    self.assertEqual((await db.get_group_leaderboard(5))[0]["score"], 12)
                finally:
                    await db.close()
