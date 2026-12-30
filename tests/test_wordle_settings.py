import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from wordle_game import WordleManager
from wordle_words import difficulty_targets


class SettingsTests(unittest.IsolatedAsyncioTestCase):
    def query(self, game, uid, action):
        return SimpleNamespace(
            message=SimpleNamespace(chat=SimpleNamespace(id=game.chat_id), message_id=game.message_id),
            data=f"wdl:{game.token}:{action}", from_user=SimpleNamespace(id=uid, first_name=str(uid)),
            answer=AsyncMock(), get_bot=lambda: None)

    async def test_pending_settings_do_not_block_and_only_owner_can_finish(self):
        manager = WordleManager()
        with patch("wordle_game.send_rich_card", AsyncMock(return_value=42)), \
             patch.object(manager, "_edit", AsyncMock()):
            await manager.open(None, -1, 1, "A", False)
            first = next(iter(manager.pending.values()))
            self.assertFalse(manager.is_active(-1))
            await manager.open(None, -1, 2, "B", False)
            second = next(g for g in manager.pending.values() if g.owner == 2)
            await manager.callback(self.query(second, 2, "diffhard"))
            for _ in range(20):
                await manager.callback(self.query(second, 2, "guessmore"))
            self.assertEqual(second.max_guesses, 10)
            await manager.callback(self.query(second, 2, "start"))
            self.assertTrue(manager.is_active(-1))
            await manager.callback(self.query(first, 1, "start"))
            self.assertIs(manager.games[-1], second)
            await manager.callback(self.query(second, 1, "finish"))
            self.assertTrue(manager.is_active(-1))
            await manager.callback(self.query(second, 2, "finish"))
            self.assertFalse(manager.is_active(-1))
            await manager.callback(self.query(first, 1, "finish"))

    async def test_abandoned_setup_expires(self):
        manager = WordleManager()
        with patch("wordle_game.send_rich_card", AsyncMock(return_value=42)), \
             patch.object(manager, "_edit", AsyncMock()), patch("wordle_game.SETUP_TIMEOUT", 0):
            await manager.open(None, -1, 1, "A", True)
            await asyncio.sleep(0.02)
            self.assertFalse(manager.pending)
            self.assertFalse(manager.is_active(-1))

    def test_difficulty_pools(self):
        for group, lengths in ((False, (3, 7)), (True, (5, 9))):
            for difficulty in ("easy", "medium", "hard"):
                words = difficulty_targets(group, difficulty)
                self.assertTrue(words)
                self.assertTrue(all(lengths[0] <= len(w) <= lengths[1] for w in words))
