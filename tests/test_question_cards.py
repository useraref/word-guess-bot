import unittest
from io import BytesIO

from PIL import Image

from game_engine import Question
from question_cards import WIDTH, question_caption, render_question_card


class QuestionCardTests(unittest.TestCase):
    def test_card_is_valid_png_and_updates_on_reveal(self):
        question = Question(2, "باران", "ن • ا • ر • ب • ا", "easy")
        before = render_question_card(question).getvalue()
        with Image.open(BytesIO(before)) as image:
            self.assertEqual(image.format, "PNG")
            self.assertEqual(image.width, WIDTH)
        question.revealed.add(0)
        self.assertNotEqual(before, render_question_card(question).getvalue())
        self.assertIn("سؤال 2", question_caption(question, 10, "آسان"))

    def test_hidden_letters_do_not_affect_card(self):
        first = Question(1, "باران", "ن • ا • ر • ب • ا", "easy")
        second = Question(1, "ناراب", "ن • ا • ر • ب • ا", "easy")
        self.assertEqual(render_question_card(first).getvalue(), render_question_card(second).getvalue())

    def test_long_words_wrap(self):
        short = Question(1, "سیب", "ب • ی • س", "easy")
        long = Question(1, "بارانباران", " • ".join("بارانباران"), "hard")
        with Image.open(render_question_card(short)) as a, Image.open(render_question_card(long)) as b:
            self.assertGreater(b.height, a.height)
