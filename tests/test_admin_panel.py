import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import bot
import config
import database as db


class AdminPanelTests(unittest.IsolatedAsyncioTestCase):
    async def test_admin_can_persistently_toggle_maintenance(self):
        with tempfile.TemporaryDirectory() as directory, \
             patch.object(db, "DB_PATH", str(Path(directory) / "admin.db")), \
             patch.object(config, "ADMIN_IDS", [111]), \
             patch.object(bot, "_edit_status", AsyncMock()):
            await db.init_db()
            try:
                query = SimpleNamespace(
                    data="adm:maintenance",
                    from_user=SimpleNamespace(id=111),
                    message=SimpleNamespace(chat=SimpleNamespace(type="private"), reply_text=AsyncMock()),
                    answer=AsyncMock(),
                )
                app = SimpleNamespace(bot_data={})
                context = SimpleNamespace(application=app, user_data={})
                await bot.admin_callback(SimpleNamespace(callback_query=query), context)
                self.assertTrue(app.bot_data["maintenance"])
                self.assertEqual(await db.get_setting("maintenance"), "on")
            finally:
                await db.close()

    async def test_non_admin_cannot_open_admin_actions(self):
        with patch.object(config, "ADMIN_IDS", [111]):
            query = SimpleNamespace(
                data="adm:status", from_user=SimpleNamespace(id=222),
                answer=AsyncMock(),
            )
            await bot.admin_callback(SimpleNamespace(callback_query=query), SimpleNamespace())
            query.answer.assert_awaited_once_with("⛔ دسترسی ندارید.", show_alert=True)

    async def test_private_report_form_saves_category_word_and_details(self):
        with tempfile.TemporaryDirectory() as directory, \
             patch.object(db, "DB_PATH", str(Path(directory) / "reports.db")), \
             patch.object(config, "ADMIN_IDS", []):
            await db.init_db()
            try:
                context = SimpleNamespace(user_data={"word_report_state": "word", "word_report_kind": "missing"},
                                          bot=AsyncMock())
                user = SimpleNamespace(id=22, first_name="Mina", username=None)
                chat = SimpleNamespace(id=22, type="private")
                word_message = SimpleNamespace(text="قلمدان", reply_text=AsyncMock())
                word_update = SimpleNamespace(effective_chat=chat, effective_user=user, effective_message=word_message)
                self.assertTrue(await bot.handle_private_word_report(word_update, context))
                details_message = SimpleNamespace(text="املای کلمه در سطح سخت نادرست است", reply_text=AsyncMock())
                details_update = SimpleNamespace(effective_chat=chat, effective_user=user,
                                                 effective_message=details_message)
                self.assertTrue(await bot.handle_private_word_report(details_update, context))
                report = (await db.get_word_reports())[0]
                self.assertEqual((report["word"], report["report_kind"], report["details"]),
                                 ("قلمدان", "missing", "املای کلمه در سطح سخت نادرست است"))
            finally:
                await db.close()

    async def test_channel_membership_check_accepts_member_and_rejects_left(self):
        with patch.object(config, "REQUIRED_CHANNEL", "@test_channel"), \
             patch.object(config, "ADMIN_IDS", []):
            bot_api = SimpleNamespace(get_chat_member=AsyncMock(return_value=SimpleNamespace(status="member")))
            context = SimpleNamespace(bot=bot_api)
            bot._CHANNEL_CACHE.clear()
            self.assertTrue(await bot._channel_member(context, 22))
            bot_api.get_chat_member.return_value = SimpleNamespace(status="left")
            bot._CHANNEL_CACHE.clear()
            self.assertFalse(await bot._channel_member(context, 23))
