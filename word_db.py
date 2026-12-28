"""Persian word selection, clues and answer normalization."""

import random
import unicodedata
from functools import lru_cache
from enum import Enum

from word_content import CONTENT, BY_WORD


class Difficulty(str, Enum):
    EASY = "easy"
    MEDIUM = "medium"
    HARD = "hard"


_ARABIC_MAP = str.maketrans({"ي": "ی", "ك": "ک", "ۀ": "ه", "ة": "ه"})


def normalise_word(text: str) -> str:
    text = unicodedata.normalize("NFKC", text).strip().translate(_ARABIC_MAP)
    return "".join(ch for ch in text if not ch.isspace() and ch not in "\u200c\u200d\u200e\u200f\ufeff"
                   and not ("\u064b" <= ch <= "\u0652"))


ALIASES = {
    "اسم": ("نام",),
    "سکوت": ("خاموشی",),
    "چاله": ("گودال",),
    "پژواک": ("اکو", "انعکاس صدا"),
    "دماسنج": ("ترمومتر",),
    "چرتکه": ("چرتکه حساب",),
    "اثر انگشت": ("جای انگشت",),
    "زیردریایی": ("زیر دریایی",),
    "آبکش": ("صافی برنج",),
    "بادبادک": ("بادبادک کاغذی",),
    "سایه‌بان": ("سایبان",),
    "شانه": ("شانه مو",),
}
_EDGE_PUNCT = " \t\r\n.!?؟،,؛:؛«»\"'()[]"


def _trim_guess(text: str) -> str:
    text = text.strip()
    while text and (text[0] in _EDGE_PUNCT or unicodedata.category(text[0])[0] in "PS"):
        text = text[1:].lstrip()
    while text and (text[-1] in _EDGE_PUNCT or unicodedata.category(text[-1])[0] in "PS"):
        text = text[:-1].rstrip()
    return text


@lru_cache(maxsize=256)
def _accepted(original: str) -> frozenset[str]:
    return frozenset(normalise_word(word) for word in (original, *ALIASES.get(original, ())))


def verify_guess(guess: str, original: str) -> bool:
    if len(guess) > 120:
        return False
    candidate = _trim_guess(guess)
    for prefix in ("جوابش", "پاسخش", "جواب", "پاسخ", "فکر کنم", "به نظرم"):
        if candidate.startswith(prefix):
            rest = candidate[len(prefix):]
            if rest and (rest[0].isspace() or rest[0] in ":،"):
                candidate = _trim_guess(rest)
                break
    for suffix in (" است", " هست", "‌ست"):
        if candidate.endswith(suffix):
            candidate = _trim_guess(candidate[:-len(suffix)])
            break
    return bool(candidate) and normalise_word(candidate) in _accepted(original)


def scramble(word: str, *, rng: random.Random | None = None) -> str:
    rng = rng or random
    original = list(normalise_word(word))
    chars = original.copy()
    for _ in range(12):
        rng.shuffle(chars)
        if chars != original:
            break
    if chars == original and len(set(chars)) > 1:
        chars = chars[1:] + chars[:1]
    return " • ".join(chars)


def _choose(difficulty: Difficulty | None, exclude: set[str] | None):
    pool = [(entry, d) for d in Difficulty if difficulty is None or d == difficulty
            for entry in CONTENT[d.value]]
    fresh = [(entry, d) for entry, d in pool if entry[0] not in (exclude or set())]
    return random.choice(fresh or pool)


def get_word(difficulty: Difficulty | None = None, exclude: set[str] | None = None):
    entry, level = _choose(difficulty, exclude)
    return entry[0], scramble(entry[0]), level


def get_stealth_word(difficulty: Difficulty | None = None, exclude: set[str] | None = None):
    entry, level = _choose(difficulty, exclude)
    return entry[0], entry[3], level


def get_clue(word: str, number: int = 0) -> str | None:
    entry = BY_WORD.get(word)
    return entry[1 + min(max(number, 0), 1)] if entry else None


CATEGORIES = {
    "میوه": ["سیب", "انار", "هلو", "انگور", "هندوانه", "خربزه", "گلابی", "آلو", "گیلاس", "توت", "خرما", "لیمو", "پرتقال", "زردآلو"],
    "حیوان": ["شیر", "فیل", "ببر", "خرگوش", "روباه", "گرگ", "خرس", "اسب", "گاو", "گوسفند", "میمون", "شتر", "پلنگ", "گوزن"],
    "شهر": ["تهران", "شیراز", "اصفهان", "تبریز", "مشهد", "رشت", "یزد", "کرمان", "اهواز", "همدان", "قم", "بوشهر", "ساری", "زنجان"],
    "شغل": ["پزشک", "معلم", "راننده", "خباز", "نجار", "آشپز", "خلبان", "نگهبان", "کشاورز", "آهنگر", "نقاش", "بازیگر", "مهندس", "دندانپزشک"],
    "غذا": ["قرمه‌سبزی", "کباب", "آش", "پلو", "کوکو", "املت", "عدسی", "سوپ", "ماکارونی", "کتلت", "دلمه", "ماهی‌پلو", "آبگوشت", "شله‌زرد"],
    "ورزش": ["فوتبال", "کشتی", "والیبال", "بسکتبال", "شنا", "دوومیدانی", "تنیس", "بوکس", "تکواندو", "اسکی", "دوچرخه‌سواری", "ژیمناستیک", "هندبال", "قایقرانی"],
    "وسیله خانه": ["یخچال", "ماشین لباسشویی", "مایکروویو", "جارو", "اتو", "پنکه", "تلویزیون", "مبل", "پرده", "آینه", "قابلمه", "کتری", "چراغ", "پتو"],
    "پوشاک": ["پیراهن", "شلوار", "کاپشن", "کلاه", "کفش", "جوراب", "شال", "دستکش", "کمربند", "مانتو", "تی‌شرت", "روسری", "چکمه", "کت"],
}


def get_category_round(count: int) -> tuple[str, list[str]]:
    eligible = [(name, words) for name, words in CATEGORIES.items() if len(words) >= count]
    if count < 1 or not eligible:
        raise ValueError("Unsupported player count")
    name, words = random.choice(eligible)
    return name, random.sample(words, count)
