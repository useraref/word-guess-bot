import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock

from arcade_game import ArcadeManager, ROUNDS
from bot import _mode_keyboard, _private_main_menu
from wordle_game import WordleGame, keyboard_letter_states


def query(game, uid, action):
    return SimpleNamespace(
        message=SimpleNamespace(chat=SimpleNamespace(id=game.chat_id), message_id=game.message_id),
        from_user=SimpleNamespace(id=uid, first_name=f"Player {uid}"),
        data=f"arc:{game.token}:{action}",
        get_bot=lambda: None,
        answer=AsyncMock(),
    )


class ArcadeTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.manager = ArcadeManager()
        self.manager._edit = AsyncMock()
        self.manager.on_complete = AsyncMock()
        self.manager.on_join = AsyncMock()
        self.created = []

    async def asyncTearDown(self):
        tasks = []
        for game in self.created:
            if game.timer:
                tasks.append(game.timer)
                self.manager._cancel(game)
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    async def group_game(self, mode):
        await self.manager.open(None, -1, 42, 1, "Owner", mode, True)
        game = next(iter(self.manager.pending.values()))
        self.created.append(game)
        await self.manager.callback(query(game, 2, "join"))
        await self.manager.callback(query(game, 1, "start"))
        return game

    async def test_reaction_owner_and_first_correct(self):
        game = await self.group_game("reaction")
        self.manager.on_join.assert_awaited_once_with(game, 2)
        self.assertTrue(self.manager.is_active(-1))
        await self.manager.callback(query(game, 2, "stop"))
        self.assertEqual(game.phase, "wait")
        self.manager._cancel(game)
        await self.manager._show_reaction(None, game)
        index = game.choices.index(game.sequence[0])
        await self.manager.callback(query(game, 99, f"s{index}"))
        self.assertFalse(game.scores)
        await self.manager.callback(query(game, 2, f"s{index}"))
        self.assertFalse(game.scores)
        await self.manager.callback(query(game, 1, f"s{index}"))
        self.assertEqual(game.scores[1], 50)
        self.assertEqual(game.phase, "between_turn")
        self.assertEqual(game.turn_user, 2)
        self.manager._cancel(game)
        await self.manager._next_turn(None, game)
        self.manager._cancel(game)
        await self.manager._show_reaction(None, game)
        index = game.choices.index(game.sequence[0])
        await self.manager.callback(query(game, 2, f"s{index}"))
        self.assertEqual(game.scores[2], 50)
        self.assertEqual(game.phase, "between")

    async def test_memory_scoring_end_and_replay(self):
        await self.manager.open(None, 1, 42, 1, "Owner", "memory", False)
        game = self.manager.games[1]
        self.created.append(game)
        self.manager._cancel(game)
        await self.manager._show_memory(None, game)
        game.round = ROUNDS
        for symbol in game.sequence:
            index = game.choices.index(symbol)
            await self.manager.callback(query(game, 1, f"s{index}"))
        self.assertGreaterEqual(game.scores[1], 10 * len(game.sequence) + 20)
        self.assertEqual(game.phase, "end")
        self.assertFalse(self.manager.is_active(1))
        self.manager.on_complete.assert_awaited_once()
        await self.manager.callback(query(game, 2, "replay"))
        self.assertFalse(self.manager.is_active(1))
        await self.manager.callback(query(game, 1, "replay"))
        self.created.append(self.manager.games[1])
        self.assertEqual(self.manager.games[1].round, 1)

    async def test_lobby_cannot_start_alone(self):
        await self.manager.open(None, -1, 42, 1, "Owner", "memory", True)
        game = next(iter(self.manager.pending.values()))
        self.created.append(game)
        await self.manager.callback(query(game, 1, "start"))
        self.assertEqual(game.phase, "lobby")
        await self.manager.callback(query(game, 1, "stop"))
        self.assertEqual(game.phase, "stopped")
        self.assertFalse(self.manager.pending)


class KeyboardTests(unittest.TestCase):
    def test_menu_and_callback_sizes(self):
        for keyboard in (_mode_keyboard(), _private_main_menu()):
            data = [button.callback_data for row in keyboard.inline_keyboard for button in row]
            self.assertIn("arc:open:reaction", data)
            self.assertIn("arc:open:memory", data)
            self.assertTrue(all(len(item.encode()) <= 64 for item in data))

    def test_wordle_letter_evidence(self):
        guesses = [(1, "باب", ("correct", "absent", "absent")),
                   (2, "اب", ("present", "absent"))]
        self.assertEqual(keyboard_letter_states(guesses), {"ب": "correct", "ا": "present"})
        game = WordleGame(chat_id=1, owner=1, group=False, phase="play", guesses=guesses)
        buttons = {button.text: button for row in game.keyboard().inline_keyboard for button in row}
        self.assertEqual(buttons["ب"].api_kwargs.get("style"), "success")
        self.assertEqual(buttons["ا"].api_kwargs.get("style"), "primary")
