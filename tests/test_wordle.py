import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from wordle_game import WordleManager, evaluate
from wordle_words import ALPHABET, GROUP_TARGETS, SOLO_TARGETS
from bot import _mode_keyboard


class EvaluationTests(unittest.TestCase):
    def test_play_menu_offers_wordle(self):
        buttons = [b.callback_data for row in _mode_keyboard().inline_keyboard for b in row]
        self.assertIn("wdl:open", buttons)
        self.assertFalse(any("partner" in (data or "") for data in buttons))

    def test_positions_and_duplicates(self):
        self.assertEqual(evaluate("چتر", "ببر"), ("absent", "absent", "correct"))
        self.assertEqual(evaluate("کتاب", "کباب"), ("correct", "absent", "correct", "correct"))
        self.assertEqual(evaluate("مارک", "کارم"), ("present", "correct", "correct", "present"))
        with self.assertRaises(ValueError):
            evaluate("چتر", "چتره")

    def test_target_lengths(self):
        self.assertTrue(SOLO_TARGETS and GROUP_TARGETS)
        self.assertTrue(all(3 <= len(w) <= 5 for w in SOLO_TARGETS))
        self.assertTrue(all(6 <= len(w) <= 7 for w in GROUP_TARGETS))


class WordleFlowTests(unittest.IsolatedAsyncioTestCase):
    def query(self, game, uid, action):
        return SimpleNamespace(
            message=SimpleNamespace(chat=SimpleNamespace(id=game.chat_id), message_id=game.message_id),
            data=f"wdl:{game.token}:{action}",
            from_user=SimpleNamespace(id=uid, first_name=f"Player {uid}"),
            answer=AsyncMock(), get_bot=lambda: None,
        )

    async def test_group_turns_and_single_message(self):
        manager = WordleManager()
        with patch("wordle_game.send_rich_card", AsyncMock(return_value=42)), \
             patch.object(manager, "_edit", AsyncMock()) as edit, \
             patch("wordle_game.random.choice", return_value="دوچرخه"):
            await manager.open(None, -1, 1, "A", True)
            game = next(iter(manager.pending.values()))
            await manager.callback(self.query(game, 2, "start"))
            self.assertEqual(game.phase, "lobby")
            await manager.callback(self.query(game, 2, "join"))
            await manager.callback(self.query(game, 1, "round1"))
            await manager.callback(self.query(game, 1, "start"))
            self.assertEqual(game.turn, 1)
            await manager.callback(self.query(game, 2, "l0"))
            self.assertEqual(game.draft, "")
            for letter in "دوچرخه":
                await manager.callback(self.query(game, 1, f"l{ALPHABET.index(letter)}"))
            await manager.callback(self.query(game, 1, "submit"))
            self.assertEqual(game.phase, "end")
            self.assertFalse(manager.is_active(-1))
            self.assertTrue(all(call.args[1].message_id == 42 for call in edit.await_args_list))

    async def test_solo_and_guess_limit(self):
        manager = WordleManager()
        with patch("wordle_game.send_rich_card", AsyncMock(return_value=7)), \
             patch.object(manager, "_edit", AsyncMock()), \
             patch("wordle_game.random.choice", return_value="چتر"):
            await manager.open(None, 1, 1, "A", False)
            game = next(iter(manager.pending.values()))
            await manager.callback(self.query(game, 1, "round1"))
            await manager.callback(self.query(game, 1, "start"))
            self.assertEqual(game.phase, "play")
            for letter in "ببر":
                await manager.callback(self.query(game, 1, f"l{ALPHABET.index(letter)}"))
            await manager.callback(self.query(game, 1, "submit"))
            self.assertEqual(game.guesses[0][2][-1], "correct")
            self.assertEqual(game.turn, 1)
            await manager.stop(None, 1, 1)
            self.assertFalse(manager.is_active(1))

    async def test_six_wrong_guesses_end_game(self):
        manager = WordleManager()
        with patch("wordle_game.send_rich_card", AsyncMock(return_value=7)), \
             patch.object(manager, "_edit", AsyncMock()), \
             patch("wordle_game.random.choice", return_value="چتر"):
            await manager.open(None, 1, 1, "A", False)
            game = next(iter(manager.pending.values()))
            await manager.callback(self.query(game, 1, "round1"))
            await manager.callback(self.query(game, 1, "start"))
            for word in ("ببر", "نان", "ابر", "موش", "برف", "قلم"):
                for letter in word:
                    await manager.callback(self.query(game, 1, f"l{ALPHABET.index(letter)}"))
                await manager.callback(self.query(game, 1, "submit"))
            self.assertEqual(len(game.guesses), 6)
            self.assertEqual(game.phase, "end")
            self.assertFalse(manager.is_active(1))
