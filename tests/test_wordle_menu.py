import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import bot


class WordleMenuTests(unittest.IsolatedAsyncioTestCase):
    def update(self, data, chat_type="group", uid=1):
        chat = SimpleNamespace(id=-99 if chat_type == "group" else uid, type=chat_type)
        user = SimpleNamespace(id=uid, first_name="Player", username=None)
        query = SimpleNamespace(data=data, from_user=user, message=SimpleNamespace(message_id=42),
                                answer=AsyncMock())
        return SimpleNamespace(effective_chat=chat, callback_query=query)

    async def test_wordle_opens_mode_menu_first(self):
        update = self.update("wdl:open")
        ctx = SimpleNamespace(bot=SimpleNamespace(username="ExampleBot"))
        with patch.object(bot, "_show_wordle_modes", AsyncMock()) as show, \
             patch.object(bot.wordle, "open", AsyncMock()) as start:
            await bot.wordle_callback(update, ctx)
            show.assert_awaited_once_with(ctx.bot, -99, 1, 42)
            start.assert_not_awaited()

    async def test_selected_mode_starts_in_same_message(self):
        ctx = SimpleNamespace(bot=SimpleNamespace(username="ExampleBot"))
        for mode, group in (("solo", False), ("multi", True)):
            update = self.update(f"wdl:mode:1:{mode}")
            with patch.object(bot.wordle, "open", AsyncMock()) as start:
                await bot.wordle_callback(update, ctx)
                start.assert_awaited_once_with(ctx.bot, -99, 1, "Player", group, 42)

    async def test_other_user_cannot_select(self):
        update = self.update("wdl:mode:1:multi", uid=2)
        with patch.object(bot.wordle, "open", AsyncMock()) as start:
            await bot.wordle_callback(update, SimpleNamespace(bot=None))
            start.assert_not_awaited()

    async def test_private_multiplayer_offers_group_link(self):
        update = self.update("wdl:mode:1:multi", chat_type="private")
        ctx = SimpleNamespace(bot=SimpleNamespace(username="ExampleBot"))
        with patch.object(bot, "_edit_status", AsyncMock()) as edit, \
             patch.object(bot.wordle, "open", AsyncMock()) as start:
            await bot.wordle_callback(update, ctx)
            start.assert_not_awaited()
            keyboard = edit.await_args.args[2]
            self.assertIn("startgroup=wordle", keyboard.inline_keyboard[0][0].url)
