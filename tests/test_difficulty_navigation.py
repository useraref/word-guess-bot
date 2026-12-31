import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import bot
from arcade_game import ArcadeManager, ArcadeGame, LEVELS
from game_engine import Question
from game_ui import question_rich_html, hint_line_html
from wordle_game import WordleGame


class ArcadeNavigationTests(unittest.IsolatedAsyncioTestCase):
    def update(self, data, uid=1, private=False):
        chat = SimpleNamespace(id=uid if private else -99, type="private" if private else "group")
        query = SimpleNamespace(data=data, from_user=SimpleNamespace(id=uid, first_name="Player"),
                                message=SimpleNamespace(message_id=42), answer=AsyncMock())
        return SimpleNamespace(effective_chat=chat, callback_query=query)

    async def test_solo_and_multi_levels(self):
        ctx = SimpleNamespace(bot=SimpleNamespace(username="ExampleBot"))
        for mode in ("reaction", "memory"):
            for kind in ("solo", "multi"):
                with patch.object(bot, "_edit_status", AsyncMock()) as edit:
                    await bot.arcade_callback(self.update(f"arc:choose:{mode}:1:{kind}"), ctx)
                    buttons = [b for row in edit.await_args.args[2].inline_keyboard for b in row]
                    self.assertTrue(all(len(b.callback_data.encode()) <= 64 for b in buttons))
                    self.assertIn(f"arc:level:{mode}:1:{kind}:expert", [b.callback_data for b in buttons])
                with patch.object(bot.arcade, "open", AsyncMock()) as start:
                    await bot.arcade_callback(self.update(f"arc:level:{mode}:1:{kind}:expert"), ctx)
                    start.assert_awaited_once_with(ctx.bot, -99, 42, 1, "Player", mode, kind == "multi", "expert")

    async def test_private_multi_and_wrong_owner(self):
        ctx = SimpleNamespace(bot=SimpleNamespace(username="ExampleBot"))
        with patch.object(bot, "_edit_status", AsyncMock()) as edit:
            await bot.arcade_callback(self.update("arc:choose:memory:1:multi", private=True), ctx)
            self.assertIn("startgroup=", edit.await_args.args[2].inline_keyboard[0][0].url)
        with patch.object(bot.arcade, "open", AsyncMock()) as start:
            await bot.arcade_callback(self.update("arc:level:memory:1:solo:hard", uid=2), ctx)
            start.assert_not_awaited()

    async def test_difficulty_controls_symbols_and_time(self):
        manager = ArcadeManager()
        for mode in ("reaction", "memory"):
            for level, settings in LEVELS.items():
                game = ArcadeGame(1, 42, 1, mode, False, {1: "Player"}, level)
                with patch.object(manager, "_later") as later:
                    manager._begin_round(None, game)
                self.assertEqual(len(game.choices), settings[1])
                self.assertTrue(set(game.sequence) <= set(game.choices))
                if mode == "memory":
                    self.assertEqual(later.call_args.args[2], settings[4])
                else:
                    with patch.object(manager, "_edit", AsyncMock()), patch.object(manager, "_later") as later:
                        await manager._show_reaction(None, game)
                    self.assertEqual(later.call_args.args[2], settings[2])

    async def test_normal_difficulty_starts_without_lobby(self):
        chat = SimpleNamespace(id=-99, type="group")
        query = SimpleNamespace(data="pick_diff_easy_normal", from_user=SimpleNamespace(
            id=1, first_name="Player", username=None), message=SimpleNamespace(chat=chat, message_id=42),
            answer=AsyncMock(), edit_message_text=AsyncMock())
        update = SimpleNamespace(callback_query=query, effective_chat=chat)
        session = SimpleNamespace(keyboard_owner=1, phase=bot.GamePhase.IDLE)
        with patch.dict(bot.engine.sessions, {-99: session}, clear=True), \
             patch.object(bot.engine, "start_game", AsyncMock(return_value=(True, ""))) as start, \
             patch.object(bot.db, "get_or_create_player", AsyncMock()):
            await bot.handle_callback_query(update, SimpleNamespace())
        start.assert_awaited_once_with(-99, difficulty="easy", started_by=1, mode="normal", word_length=None)


class HintAndEndTests(unittest.TestCase):
    def test_hint_preserves_timeout_and_revealed_positions(self):
        question = Question(1, "باران", "ا • ن • ب • ا • ر", "easy",
                            fallback_text="🎯 سؤال\n📝 ۵ حرف\n🔤 ا • ن • ب • ا • ر\n📝 ▫️ ▫️ ▫️ ▫️ ▫️\n⏱ ۳۰ ثانیه")
        question.revealed = {0, 2}
        fallback = question.revealed_fallback()
        self.assertIn("ب — ر — —", fallback)
        self.assertTrue(fallback.endswith("⏱ ۳۰ ثانیه"))
        self.assertIn("راهنمای جای حروف", question_rich_html(question, 1, 5, "آسان"))
        line = hint_line_html(question)
        self.assertIn("<b>ب</b> — <b>ر</b>", line)
        self.assertNotIn("<b>ا</b>", line)

    def test_hint_keeps_long_word_positions(self):
        question = Question(1, "بارانباران", "", "hard", revealed={8})
        self.assertEqual(len(question.hint_slots()), 10)
        self.assertEqual(question.hint_slots()[8], "ا")
        self.assertEqual(hint_line_html(question).count("<b>"), 1)

    def test_scrambled_letters_use_theme_aware_text_quote(self):
        question = Question(1, "باران", "ا • ن • ب • ا • ر", "easy")
        html = question_rich_html(question, 1, 5, "آسان")
        self.assertNotIn("<mark>", html)
        self.assertNotIn("<code>", html)
        self.assertIn("<blockquote><b>ا</b>　•　<b>ن</b>", html)

    def test_finished_menus(self):
        arcade = ArcadeGame(1, 42, 1, "memory", False, {1: "Player"}, phase="end")
        wordle = WordleGame(1, 1, False, phase="end", target="انار")
        for game in (arcade, wordle):
            self.assertIn("game:home", [b.callback_data for row in game.keyboard().inline_keyboard for b in row])
