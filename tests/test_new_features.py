import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from daily_words import DAILY_WORDS, CATEGORY_BY_WORD
from game_engine import GameEngine, GameSession, GamePhase, Question
from word_db import Difficulty, available_lengths, get_word, get_stealth_word
from wordle_game import WordleManager
from wordle_words import difficulty_targets


class VocabularyTests(unittest.TestCase):
    def test_daily_targets_and_lengths(self):
        self.assertGreater(len(DAILY_WORDS), 200)
        for level in Difficulty:
            for length in available_lengths(level):
                word, _, actual = get_word(level, length=length)
                self.assertEqual(len(word), length)
                self.assertEqual(actual, level)
            for length in available_lengths(level, stealth=True):
                word, _, _ = get_stealth_word(level, length=length)
                self.assertEqual(len(word.replace("\u200c", "").replace(" ", "")), length)
        for group in (False, True):
            targets = difficulty_targets(group, "easy")
            self.assertTrue(targets)
            self.assertTrue(all(w in CATEGORY_BY_WORD for w in targets))


class RevealTests(unittest.IsolatedAsyncioTestCase):
    async def test_reveals_two_distinct_positions_on_schedule(self):
        engine = GameEngine()
        question = Question(1, "باران", "ا • ن • ب • ا • ر", "easy")
        engine.sessions[1] = GameSession(1, phase=GamePhase.PLAYING, current_question=question)
        engine.on_reveal = AsyncMock()
        with patch("game_engine.asyncio.sleep", AsyncMock()) as sleep:
            await engine._reveal_letters(1, question)
        self.assertEqual(len(question.revealed), 2)
        self.assertEqual(engine.on_reveal.await_count, 2)
        self.assertEqual([c.args[0] for c in sleep.await_args_list], [10, 10])

    async def test_replay_and_easy_category(self):
        manager = WordleManager()
        with patch("wordle_game.send_rich_card", AsyncMock(return_value=42)), \
             patch.object(manager, "_edit", AsyncMock()), \
             patch("wordle_game.random.choice", return_value="انار"):
            await manager.open(None, 1, 1, "A", False)
            game = next(iter(manager.pending.values()))
            def query(g, action):
                return SimpleNamespace(message=SimpleNamespace(chat=SimpleNamespace(id=1), message_id=42),
                                       data=f"wdl:{g.token}:{action}", from_user=SimpleNamespace(id=1),
                                       answer=AsyncMock(), get_bot=lambda: None)
            await manager.callback(query(game, "diffeasy"))
            await manager.callback(query(game, "lengthmore"))
            self.assertEqual(game.word_length, 3)
            game.word_length = None
            await manager.callback(query(game, "round1"))
            await manager.callback(query(game, "start"))
            self.assertIn("دسته‌بندی · میوه", game.render())
            game.draft = "انار"
            await manager.callback(query(game, "submit"))
            await manager.callback(query(game, "replay"))
            fresh = next(iter(manager.pending.values()))
            self.assertNotEqual(fresh.token, game.token)
            self.assertEqual(fresh.message_id, 42)
            self.assertEqual(fresh.difficulty, "easy")
            await manager.callback(query(fresh, "finish"))
