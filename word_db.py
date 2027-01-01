"""Persian word selection, clues and answer normalization."""

import random
import unicodedata
from functools import lru_cache
from enum import Enum

from word_content import CONTENT, BY_WORD
from daily_words import DAILY_WORDS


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


def _choose(difficulty: Difficulty | None, exclude: set[str] | None, recent=None, length=None):
    pool = [(entry, d) for d in Difficulty if difficulty is None or d == difficulty
            for entry in CONTENT[d.value]
            if length is None or len(normalise_word(entry[0])) == length]
    if not pool:
        raise ValueError("No riddles for this length and difficulty")
    fresh = [(entry, d) for entry, d in pool if entry[0] not in (exclude or set())]
    unseen = [(entry, d) for entry, d in fresh if entry[0] not in (recent or ())]
    return random.choice(unseen or fresh or pool)


def get_word(difficulty: Difficulty | None = None, exclude: set[str] | None = None, recent=None, length=None):
    level = difficulty or random.choice(tuple(Difficulty))
    pool = list(_scramble_pool(level, length))
    if level == Difficulty.HARD:
        pool.extend(w for w in _hard_word_pool(length) if w not in pool)
    fresh = [word for word in pool if word not in (exclude or ()) and word not in (recent or ())]
    if not fresh:
        fresh = [word for word in pool if word not in (exclude or ())]
    word = random.choice(fresh or pool)
    return word, scramble(word), level


@lru_cache(maxsize=24)
def _scramble_pool(level: Difficulty, length=None) -> tuple[str, ...]:
    low, high = {Difficulty.EASY: (3, 4), Difficulty.MEDIUM: (5, 6),
                 Difficulty.HARD: (7, 9)}[level]
    return tuple(sorted(w for w in DAILY_WORDS
                        if (len(w) == length if length else low <= len(w) <= high)
                        and len(set(w)) > 1))


@lru_cache(maxsize=4)
def _hard_word_pool(length=None) -> tuple[str, ...]:
    from persian_lexicon import load_words
    words = load_words("common")
    return tuple(sorted(w for w in words if (len(w) == length if length else 7 <= len(w) <= 9)
                        and len(set(w)) > 1 and set(w) <= set("آابپتثجچحخدذرزژسشصضطظعغفقکگلمنوهی")))


def get_stealth_word(difficulty: Difficulty | None = None, exclude: set[str] | None = None, recent=None, length=None):
    entry, level = _choose(difficulty, exclude, recent, length)
    return entry[0], entry[3], level


def available_lengths(difficulty: Difficulty | None, stealth=False) -> tuple[int, ...]:
    if stealth:
        return tuple(sorted({len(normalise_word(entry[0]))
                             for level in Difficulty if difficulty is None or level == difficulty
                             for entry in CONTENT[level.value]
                             if 3 <= len(normalise_word(entry[0])) <= 9}))
    return tuple(sorted({len(word) for word in DAILY_WORDS}))


def count_answers(difficulty: Difficulty | None, length: int, stealth=False) -> int:
    if stealth:
        return len({normalise_word(entry[0])
                    for level in Difficulty if difficulty is None or level == difficulty
                    for entry in CONTENT[level.value] if len(normalise_word(entry[0])) == length})
    return sum(len(word) == length for word in DAILY_WORDS)


def get_clue(word: str, number: int = 0) -> str | None:
    entry = BY_WORD.get(word)
    if entry:
        return entry[1 + min(max(number, 0), 1)]
    letters = normalise_word(word)
    if not letters:
        return None
    return f"کلمه با «{letters[0]}» شروع می‌شود و {len(letters)} حرف دارد."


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
