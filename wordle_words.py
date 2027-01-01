"""Persian Wordle vocabulary. Words are stored without spaces or diacritics."""

from functools import lru_cache
from word_db import normalise_word
from word_content import BY_WORD
from persian_lexicon import load_words
from daily_words import DAILY_WORDS

EXTRA = """
آبشار آتش آسمان آفتاب آینه آلاله آچار آرد آلو آهو
ابر اردک انار انگور باد بادام باران باربر بازار بازی
برف برنج برگ بره ببر بهار بهانه بهشت بید بیابان
تابستان تابلو تاریخ ترازو تبر تپه تندر تندیس
چادر چاله چتر چسب چوب چرخ چشمه چهره
خانه خواب خرما خرگوش خنده خورشید خواهر خیال
درخت دریا دریاچه دیوار دفتر دانه دامن دندان
دوست دوچرخه دوربین دیگ دیگچه دشت دشتبان
راه راهرو روباه رودخانه رنگینک روزنامه
زنبور زرافه زمستان زمین زردآلو
سبزی ستاره سرما سبد سنگ سنگر سنجاب سنجاق
شانه شمع شیشه شیر شیرین شب شبنم شبانه شلوار
صندلی صابون صدف
غروب غذا غنچه
فرش فندق فیل فنجان فرودگاه فروشگاه فرهنگ
قلم قاشق قوری قابلمه قناری
کتاب کباب کبوتر کلید کلاه کفش کاغذ کبوتر
کتابخانه کتابفروش کتابفروشی
گلابی گلخانه گلستان گلدان گنجشک
لباس لیوان لیمو
ماشین ماهی ماهتاب مادر مدرسه مداد موش موز
نان نارنج نارنگی نانوا
پنجره پنکه پرنده پروانه پتو پسته
هواپیما هندوانه هلو هویج هفتاد
یخچال یاس
بادبادک بادکنک بارانی بارانی بهمن ماهیگیر
پادشاه پایتخت پاییز پلکان
چراغان چمدان
خوشحال خورجین خوراکی
دستکش داستان دلفین
روزگار روستایی
سبدها سبزیجات
شکوفه شکوفان
فرشته
کتری کفشدوزک
گنجینه گلابدان
مهمانی مهربان
""".split()

ALPHABET = tuple("آابپتثجچحخدذرزژسشصضطظعغفقکگلمنوهی")
LETTER_SET = frozenset(ALPHABET)
_CURATED = frozenset(
    normalise_word(w) for w in (*BY_WORD.keys(), *EXTRA, "گلاب")
    if not any(ch.isspace() for ch in w)
    and 3 <= len(normalise_word(w)) <= 7 and set(normalise_word(w)) <= LETTER_SET
)
WORDS = _CURATED | DAILY_WORDS | frozenset(
    w for name in ("common", "dehkhoda", "upc") for w in load_words(name)
    if 3 <= len(w) <= 9 and set(w) <= LETTER_SET
)
# Use familiar words as answers, while accepting the larger dictionary for guesses.
_TARGETS = _CURATED | load_words("common") | DAILY_WORDS
SOLO_TARGETS = tuple(sorted(w for w in _TARGETS if 3 <= len(w) <= 5))
GROUP_TARGETS = tuple(sorted(w for w in _TARGETS if 6 <= len(w) <= 7))


@lru_cache(maxsize=48)
def difficulty_targets(group: bool, difficulty: str, length: int | None = None) -> tuple[str, ...]:
    lengths = {
        (False, "easy"): (3, 4), (False, "medium"): (4, 5), (False, "hard"): (6, 7),
        (True, "easy"): (5, 6), (True, "medium"): (6, 7), (True, "hard"): (8, 9),
    }
    low, high = lengths[group, difficulty]
    source = DAILY_WORDS
    if group and difficulty == "hard" and len(source) < 500:
        source = _TARGETS
    return tuple(sorted(w for w in source
                        if (len(w) == length if length else low <= len(w) <= high)))
