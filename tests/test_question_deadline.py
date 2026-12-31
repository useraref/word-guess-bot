import asyncio
import unittest
from unittest.mock import AsyncMock, patch

from game_engine import GameEngine, GamePhase, GameSession, Question


class DeadlineTests(unittest.IsolatedAsyncioTestCase):
    async def test_exact_deadline_rejects_even_before_timeout_task_runs(self):
        engine = GameEngine()
        question = Question(1, "باران", "", "easy", deadline=130)
        engine.sessions[1] = GameSession(1, phase=GamePhase.PLAYING, current_question=question)
        with patch("game_engine.time.monotonic", return_value=129.999):
            self.assertTrue(question.accepts_guess())
        with patch("game_engine.time.monotonic", return_value=130), patch("game_engine.verify_guess") as verify:
            self.assertEqual(await engine.handle_guess(1, 1, "", "Player", "باران"), (False, "", 0))
            verify.assert_not_called()
        self.assertFalse(engine.sessions[1].players)

    async def test_timeout_closes_before_slow_telegram_request(self):
        engine = GameEngine()
        question = Question(1, "باران", "", "easy")
        session = GameSession(1, phase=GamePhase.PLAYING, current_question=question)
        engine.sessions[1] = session
        entered, release = asyncio.Event(), asyncio.Event()

        async def slow_update(*args):
            entered.set()
            await release.wait()

        engine.on_update = slow_update
        task = asyncio.create_task(engine._question_timeout(1, 0, question))
        try:
            await asyncio.wait_for(entered.wait(), 1)
            self.assertTrue(question.closed)
            with patch("game_engine.verify_guess", return_value=True):
                self.assertEqual(await engine.handle_guess(1, 1, "", "Player", "باران"), (False, "", 0))
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def test_answer_window_starts_after_question_delivery(self):
        engine = GameEngine()
        engine.on_question = AsyncMock(return_value=42)
        try:
            await engine.start_game(1)
            question = engine.sessions[1].current_question
            self.assertIsNotNone(question.deadline)
            self.assertGreater(question.deadline, 0)
            self.assertTrue(question.accepts_guess())
            engine.on_question.assert_awaited_once()
        finally:
            session = engine.sessions[1]
            tasks = [t for t in (session.question_task, session.hint_task, session.inactivity_task) if t]
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
