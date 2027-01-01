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
