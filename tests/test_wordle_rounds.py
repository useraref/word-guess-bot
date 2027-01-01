import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from wordle_game import WordleManager, evaluate, score_guess


class RoundTests(unittest.IsolatedAsyncioTestCase):
    def query(self, game, uid, action):
        return SimpleNamespace(
            message=SimpleNamespace(chat=SimpleNamespace(id=game.chat_id), message_id=game.message_id),
            data=f"wdl:{game.token}:{action}", from_user=SimpleNamespace(id=uid, first_name=str(uid)),
            answer=AsyncMock(), get_bot=lambda: None)

    def test_scoring_counts_each_letter_once(self):
        result = evaluate("کتاب", "کباب")
        self.assertEqual(score_guess(result), 30)
        self.assertEqual(score_guess(evaluate("چتر", "رچت")), 15)
        self.assertEqual(score_guess(evaluate("چتر", "چتر"), True), 80)

    async def test_group_rounds_and_final_ranking(self):
        manager = WordleManager()
        with patch("wordle_game.send_rich_card", AsyncMock(return_value=42)), \
             patch.object(manager, "_edit", AsyncMock()) as edit, \
             patch("wordle_game.random.choice", side_effect=["گلاب", "چتر", "گلاب"]):
            await manager.open(None, -1, 1, "A", True)
            game = next(iter(manager.pending.values()))
            async def act(uid, action):
                await manager.callback(self.query(game, uid, action))
            await act(2, "join")
            await act(2, "round1")
            self.assertEqual(game.rounds, 3)
            await act(1, "round1")
            await act(1, "round3")
            await act(1, "guessless")
            await act(1, "start")
            game.draft = "کتاب"
            await act(1, "submit")
            game.draft = "گلاب"
            await act(2, "submit")
            self.assertEqual(game.phase, "between")
            self.assertEqual(game.scores, {1: 20, 2: 90})
            await act(2, "next")
            self.assertEqual(game.phase, "between")
            await act(1, "next")
            self.assertEqual(game.turn, 2)
            game.draft = "چتر"
            await act(2, "submit")
            self.assertEqual(game.phase, "between")
            await act(1, "next")
            game.draft = game.target
            await act(1, "submit")
            self.assertEqual(game.phase, "end")
            self.assertEqual(game.scores, {1: 110, 2: 170})
            self.assertTrue(any("2</a> · 170" in line for line in game.standings()))
            self.assertIn("170 امتیاز", game.render())
            self.assertIn("کلمه پیدا شد", game.render())
            self.assertFalse(manager.is_active(-1))
            self.assertTrue(all(call.args[1].message_id == 42 for call in edit.await_args_list))

    async def test_solo_total_survives_round_change(self):
        manager = WordleManager()
        with patch("wordle_game.send_rich_card", AsyncMock(return_value=7)), \
             patch.object(manager, "_edit", AsyncMock()), \
             patch("wordle_game.random.choice", side_effect=["چتر", "گلاب", "چتر"]):
            await manager.open(None, 1, 1, "A", False)
            game = next(iter(manager.pending.values()))
            self.assertEqual(game.phase, "setup")
            async def act(action):
                await manager.callback(self.query(game, 1, action))
            await act("round3")
            await act("start")
            game.draft = "چتر"
            await act("submit")
            await act("next")
            game.draft = "گلاب"
            await act("submit")
            self.assertEqual(game.phase, "between")
            await act("next")
            game.draft = game.target
            await act("submit")
            self.assertEqual(game.scores[1], 250)
            self.assertEqual(game.phase, "end")

    async def test_wordle_hint_costs_once_per_round_and_reports(self):
        manager = WordleManager()
        with patch("wordle_game.send_rich_card", AsyncMock(return_value=7)), \
             patch.object(manager, "_edit", AsyncMock()):
            await manager.open(None, 1, 1, "A", False)
            game = next(iter(manager.pending.values()))
            manager.on_hint = AsyncMock(return_value=True)
            manager.on_report = AsyncMock(return_value=True)
            await manager.callback(self.query(game, 1, "round1"))
            await manager.callback(self.query(game, 1, "start"))
            await manager.callback(self.query(game, 1, "hint"))
            self.assertEqual(len(game.revealed_positions), 1)
            manager.on_hint.assert_awaited_once_with(game, 1)
            await manager.callback(self.query(game, 1, "hint"))
            manager.on_hint.assert_awaited_once()
            await manager.stop(None, 1, 1)
            await manager.callback(self.query(game, 1, "report"))
            manager.on_report.assert_awaited_once_with(game, 1)
