import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from persian_lexicon import load_words
from recent_words import RecentWords
from word_content import CONTENT
from word_db import Difficulty, get_clue, get_stealth_word, get_word
from wordle_game import WordleManager, evaluate
from wordle_words import ALPHABET, WORDS


class LexiconTests(unittest.TestCase):
    def test_dictionary_size_and_common_word(self):
        words = set().union(*(load_words(name) for name in ("common", "dehkhoda", "upc")))
        self.assertGreater(len(words), 200_000)
        self.assertGreater(len(WORDS), 150_000)
        self.assertIn("گلاب", WORDS)
        self.assertIn("گلاب", load_words("common") | load_words("dehkhoda") | load_words("upc"))

    def test_recent_and_session_exclusions(self):
        recent = RecentWords(per_chat=2, max_chats=2)
        recent.remember(1, "الف")
        recent.remember(1, "ب")
        recent.remember(1, "ج")
        self.assertEqual(recent.get(1), {"ب", "ج"})
        recent.remember(2, "د")
        recent.remember(3, "ه")
        self.assertEqual(recent.get(1), set())
        pool = {row[0] for row in CONTENT["hard"]}
        only = next(iter(pool))
        word, _, _ = get_stealth_word(Difficulty.HARD, exclude=pool - {only}, recent={only})
        self.assertEqual(word, only)
        word, _, _ = get_word(Difficulty.MEDIUM, exclude={"کتاب"})
        self.assertNotEqual(word, "کتاب")
        self.assertIsNotNone(get_clue("واژه"))

    def test_persian_positions(self):
        self.assertEqual(evaluate("کتاب", "گلاب"), ("absent", "absent", "correct", "correct"))
        self.assertEqual(evaluate("چتر", "ابر"), ("absent", "absent", "correct"))


class InvalidGuessTests(unittest.IsolatedAsyncioTestCase):
    async def test_invalid_is_red_and_does_not_consume_turn(self):
        manager = WordleManager()
        with patch("wordle_game.send_rich_card", AsyncMock(return_value=7)), \
             patch.object(manager, "_edit", AsyncMock()) as edit, \
             patch("wordle_game.random.choice", return_value="چتر"):
            await manager.open(None, 1, 1, "A", False)
            game = next(iter(manager.pending.values()))
            await manager.callback(SimpleNamespace(
                message=SimpleNamespace(chat=SimpleNamespace(id=1), message_id=7),
                data=f"wdl:{game.token}:start", from_user=SimpleNamespace(id=1),
                answer=AsyncMock(), get_bot=lambda: None))
            invalid = next(w for w in ("ژژژ", "ضظض", "ثثث") if w not in WORDS)
            game.draft = invalid
            def query(action):
                return SimpleNamespace(
                    message=SimpleNamespace(chat=SimpleNamespace(id=1), message_id=7),
                    data=f"wdl:{game.token}:{action}", from_user=SimpleNamespace(id=1),
                    answer=AsyncMock(), get_bot=lambda: None)
            await manager.callback(query("submit"))
            self.assertTrue(game.invalid_draft)
            self.assertEqual(game.render().count("🔴"), len(game.target))
            self.assertEqual(game.guesses, [])
            self.assertEqual(game.draft, invalid)
            self.assertTrue(edit.await_count)
            await manager.callback(query("back"))
            self.assertFalse(game.invalid_draft)
            await manager.stop(None, 1, 1)
