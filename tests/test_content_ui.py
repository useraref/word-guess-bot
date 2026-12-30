import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock
from telegram.error import BadRequest, EndPointNotFound
from telegram import Bot
from telegram.request import BaseRequest
import json

from word_content import CONTENT, BY_WORD
from word_db import Difficulty, get_clue, get_stealth_word, get_word, normalise_word, scramble
from game_ui import question_rich_html, send_rich_card, welcome_html


class ContentTests(unittest.TestCase):
    def test_curated_entries(self):
        entries = [entry for group in CONTENT.values() for entry in group]
        self.assertEqual(len(entries), len(BY_WORD))
        for word, first, second, riddle in entries:
            self.assertTrue(first and second and riddle)
            self.assertNotEqual(first, second)
            self.assertNotIn(word, riddle)
            self.assertEqual(get_clue(word), first)

    def test_levels_and_scramble(self):
        for level in Difficulty:
            word, letters, actual = get_word(level)
            self.assertEqual(actual, level)
            self.assertCountEqual(letters.split(" • "), normalise_word(word))
            self.assertNotEqual(letters, " • ".join(normalise_word(word)))
            self.assertEqual(get_stealth_word(level)[2], level)

    def test_html_escapes_user_text(self):
        self.assertIn("&lt;", welcome_html("<name>"))
        self.assertIn("واژه‌لند", welcome_html("<name>"))
        q = SimpleNamespace(is_stealth=True, description="<example>", timeout=30)
        html = question_rich_html(q, 1, 10, "easy")
        self.assertIn("<h2>", html)
        self.assertIn("&lt;example&gt;", html)


class RichTests(unittest.IsolatedAsyncioTestCase):
    async def test_send_and_fallback(self):
        bot = SimpleNamespace(do_api_request=AsyncMock(return_value={"message_id": 42}))
        self.assertEqual(await send_rich_card(bot, 1, "<p>hello</p>"), 42)
        for error in (BadRequest("unsupported"), EndPointNotFound("unsupported")):
            bot.do_api_request.side_effect = error
            self.assertIsNone(await send_rich_card(bot, 1, "<p>hello</p>"))

    async def test_request_serialization(self):
        class RecordingRequest(BaseRequest):
            @property
            def read_timeout(self):
                return 5

            async def initialize(self):
                pass

            async def shutdown(self):
                pass

            async def do_request(self, url, method, request_data=None, **kwargs):
                self.endpoint = url.rsplit("/", 1)[-1]
                self.params = request_data.json_parameters
                return 200, b'{"ok":true,"result":{"message_id":42}}'

        request = RecordingRequest()
        bot = Bot("123:TEST", request=request)
        self.assertEqual(await send_rich_card(bot, 1, "<h2>Test</h2>"), 42)
        self.assertEqual(request.endpoint, "sendRichMessage")
        rich = json.loads(request.params["rich_message"])
        self.assertTrue(rich["is_rtl"])
        self.assertEqual(rich["html"], "<h2>Test</h2>")
