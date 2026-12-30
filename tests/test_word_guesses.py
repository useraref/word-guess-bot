import unittest
from word_db import verify_guess

class GuessTests(unittest.TestCase):
    def test_persian_variants_and_common_phrasing(self):
        for text in ("آینه؟", "جواب: آینه", "فکر کنم آینه است", "✨ آینه 😊"):
            self.assertTrue(verify_guess(text, "آینه"), text)
        self.assertTrue(verify_guess("انعكاس صدا", "پژواک"))
        self.assertFalse(verify_guess("آینه و پنجره", "آینه"))
        self.assertFalse(verify_guess("این آینه نیست", "آینه"))


