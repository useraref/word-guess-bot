import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import bot
from arcade_game import ArcadeManager
from game_engine import GameEngine, GameSession, GamePhase, Question
from wordle_game import WordleGame
from test_arcade import query


class TurnTests(unittest.IsolatedAsyncioTestCase):
    async def test_word_game_rejects_other_players(self):
        engine = GameEngine()
        question = Question(1, "باران", "ن • ب • ا • ا • ر", "easy",
                            turn_user_id=1, turn_name="علی", participants=[(1, "علی"), (2, "مریم")])
        engine.sessions[-1] = GameSession(-1, phase=GamePhase.PLAYING, current_question=question,
                                         turn_order=[1, 2])
        with patch("game_engine.verify_guess", return_value=True) as verify:
            self.assertEqual(await engine.handle_guess(-1, 2, "", "مریم", "باران"), (False, "", 0))
            verify.assert_not_called()
        self.assertIn('tg://user?id=1', question.turn_html())
        self.assertIn('tg://user?id=2', question.turn_html())

    async def test_memory_turn_and_timeout(self):
        manager = ArcadeManager()
        manager._edit = AsyncMock()
        await manager.open(None, -1, 42, 1, "علی", "memory", True)
        game = next(iter(manager.pending.values()))
        await manager.callback(query(game, 2, "join"))
        await manager.callback(query(game, 1, "start"))
        try:
            manager._cancel(game)
            await manager._show_memory(None, game)
            index = game.choices.index(game.sequence[0])
            await manager.callback(query(game, 2, f"s{index}"))
            self.assertFalse(game.scores)
            self.assertIn('tg://user?id=2', game.render())
            manager._cancel(game)
            await manager._round_timeout(None, game)
            self.assertEqual(game.phase, "between_turn")
            self.assertEqual(game.turn_user, 2)
            manager._cancel(game)
            await manager._next_turn(None, game)
            self.assertEqual(game.phase, "show")
            self.assertEqual(game.turn_user, 2)
        finally:
            manager._cancel(game)

    async def test_normal_lobby_join_and_start(self):
        chat = SimpleNamespace(id=-1)
        def update(uid, action):
            q = SimpleNamespace(data=f"nl:test:{action}", from_user=SimpleNamespace(id=uid, first_name=str(uid),
                                username=None), message=SimpleNamespace(chat=chat, message_id=42), answer=AsyncMock())
            return SimpleNamespace(callback_query=q)
        bot.normal_lobbies["test"] = {"chat": -1, "message": 42, "owner": 1, "players": {1: "علی"},
                                      "mode": "normal", "difficulty": "easy", "created": bot.time.monotonic()}
        try:
            with patch.object(bot, "_show_normal_lobby", AsyncMock()), patch.object(bot, "_edit_status", AsyncMock()), \
                 patch.object(bot.db, "get_or_create_player", AsyncMock()), \
                 patch.object(bot.engine, "start_game", AsyncMock(return_value=(True, ""))) as start:
                await bot.normal_lobby_callback(update(2, "join"), None)
                await bot.normal_lobby_callback(update(2, "start"), None)
                start.assert_not_awaited()
                await bot.normal_lobby_callback(update(1, "start"), None)
                self.assertEqual(start.await_args.kwargs["participants"], [(1, "علی"), (2, "2")])
        finally:
            bot.normal_lobbies.pop("test", None)

    def test_wordle_mentions_and_turn(self):
        game = WordleGame(-1, 1, True, players={1: "علی", 2: "مریم"}, phase="play", target="انار")
        self.assertIn('tg://user?id=1', game.render())
        self.assertIn('tg://user?id=2', game.render())
        game.guesses.append((1, "انار", ("correct",) * 4))
        self.assertEqual(game.turn, 2)
