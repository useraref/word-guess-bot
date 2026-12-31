import unittest
from unittest.mock import AsyncMock

from arcade_game import ArcadeManager
from wordle_game import WordleGame
from test_arcade import query


class TurnTests(unittest.IsolatedAsyncioTestCase):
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

    def test_wordle_mentions_and_turn(self):
        game = WordleGame(-1, 1, True, players={1: "علی", 2: "مریم"}, phase="play", target="انار")
        self.assertIn('tg://user?id=1', game.render())
        self.assertIn('tg://user?id=2', game.render())
        game.guesses.append((1, "انار", ("correct",) * 4))
        self.assertEqual(game.turn, 2)
