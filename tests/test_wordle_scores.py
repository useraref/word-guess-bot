import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from wordle_game import WordleGame, WordleManager, evaluate


class ScoreTests(unittest.IsolatedAsyncioTestCase):
    def test_guess_display_is_word_and_circles(self):
        game = WordleGame(1, 1, True, players={1: "Alice", 2: "Bob"}, phase="play", target="چتر")
        game.guesses.append((1, "چرب", evaluate("چتر", "چرب")))
        game.scores[1] = 15
        rendered = game.render()
        self.assertIn("🔤 3 حرف", rendered)
        self.assertIn("🎯 فرصت حدس باقی‌مانده 5 از 6", rendered)
        self.assertIn("<b>چرب</b>  🟢🟡⚫", rendered)
        self.assertNotIn("+15", rendered)
        self.assertNotIn("سه نفر برتر", rendered)

    def query(self, game, uid, action):
        return SimpleNamespace(
            message=SimpleNamespace(chat=SimpleNamespace(id=game.chat_id), message_id=game.message_id),
            data=f"wdl:{game.token}:{action}", from_user=SimpleNamespace(id=uid, first_name=str(uid)),
            answer=AsyncMock(), get_bot=lambda: None)

    async def test_top_pages_private_score_and_finished_message(self):
        manager = WordleManager()
        with patch("wordle_game.send_rich_card", AsyncMock(return_value=42)), \
             patch.object(manager, "_edit", AsyncMock()) as edit, \
             patch("wordle_game.random.choice", return_value="چتر"):
            await manager.open(None, -1, 1, "A", True)
            game = next(iter(manager.pending.values()))
            async def act(uid, action):
                query = self.query(game, uid, action)
                await manager.callback(query)
                return query
            for uid in range(2, 7):
                await act(uid, "join")
            await act(1, "round1")
            await act(1, "start")
            game.scores = {uid: 70 - uid * 10 for uid in game.players}
            self.assertEqual(len(game.standings(top=3)), 3)
            buttons = [b.callback_data for row in game.keyboard().inline_keyboard for b in row]
            self.assertFalse(any(data.endswith(":scores") for data in buttons))
            query = await act(1, "scores")
            query.answer.assert_awaited_once_with("جدول کامل پس از پایان بازی در دسترس است.", show_alert=True)
            self.assertIsNone(game.score_page)
            before = edit.await_count
            query = await act(6, "mine")
            query.answer.assert_awaited_once_with("رتبه شما: 6\nامتیاز شما: 10", show_alert=True)
            self.assertEqual(edit.await_count, before)
            game.draft = "چتر"
            await act(1, "submit")
            self.assertFalse(manager.is_active(-1))
            await act(2, "scores")
            self.assertEqual(len(game.standings(page=0)), 5)
            await act(2, "nextpage")
            self.assertEqual(game.score_page, 1)
            self.assertIn("صفحه 2 از 2", game.render())
            self.assertEqual(len(game.standings(page=1)), 1)
            query = await act(99, "mine")
            query.answer.assert_awaited_once_with("شما در این بازی شرکت نکرده‌اید.", show_alert=True)
            await act(2, "backscore")
            self.assertIn("کلمه پیدا شد", game.render())

    async def test_ties_share_rank(self):
        manager = WordleManager()
        with patch("wordle_game.send_rich_card", AsyncMock(return_value=42)):
            await manager.open(None, -1, 1, "A", True)
        game = next(iter(manager.pending.values()))
        game.players.update({2: "B", 3: "C"})
        game.scores = {1: 20, 2: 20, 3: 5}
        self.assertEqual([rank for rank, _, _ in game.ranked_scores()], [1, 1, 3])
