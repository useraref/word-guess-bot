import unittest
from unittest.mock import AsyncMock, patch

import partner_mode as partner
from word_db import verify_guess


class GuessTests(unittest.TestCase):
    def test_persian_variants_and_common_phrasing(self):
        for text in ("آینه؟", "جواب: آینه", "فکر کنم آینه است", "✨ آینه 😊"):
            self.assertTrue(verify_guess(text, "آینه"), text)
        self.assertTrue(verify_guess("انعكاس صدا", "پژواک"))
        self.assertFalse(verify_guess("آینه و پنجره", "آینه"))
        self.assertFalse(verify_guess("این آینه نیست", "آینه"))


class PartnerFlowTests(unittest.IsolatedAsyncioTestCase):
    async def test_round_and_only_submitted_votes_count(self):
        manager = partner.PartnerManager()
        manager.on_update = AsyncMock()
        manager.on_kb = AsyncMock(return_value=1)
        manager.on_dm = AsyncMock(return_value=True)
        manager.on_score = AsyncMock()
        with patch.object(partner, "ROUNDS", 1):
            await manager.start_join(1, 1, "A")
            for uid in (2, 3, 4):
                await manager.join(1, uid, str(uid))
            self.assertTrue((await manager.begin(1, 1))[0])
            game = manager.games[1]
            self.assertEqual(len({p.word for p in game.players.values()}), 3)
            self.assertEqual(sum(p.is_pair for p in game.players.values()), 2)
            clues = ["روشن گرم", "سرد تاریک", "نرم سنگین", "تند آرام"]
            for clue in clues:
                uid = game.current_turn
                self.assertIsNotNone(uid)
                self.assertTrue(await manager.handle_message(1, uid, str(uid), clue))
            self.assertEqual(game.phase, partner.PPhase.VOTE)
            for voter in (1, 2, 3, 4):
                for target in [uid for uid in (1, 2, 3, 4) if uid != voter][:2]:
                    self.assertTrue((await manager.vote(1, voter, target))[0])
            self.assertTrue((await manager.submit_vote(1, 1))[0])
            self.assertFalse((await manager.vote(1, 1, 2))[0])
            self.assertEqual(game.phase, partner.PPhase.VOTE)
            await manager._reveal(game)
            self.assertEqual(sum(p.received for p in game.players.values()), 2)
            self.assertFalse(manager.is_active(1))
