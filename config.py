import os
from dotenv import load_dotenv

load_dotenv()

# ── Telegram ──────────────────────────────────────────────
BOT_TOKEN = os.environ.get("BOT_TOKEN", "")

# ── Proxy ─────────────────────────────────────────────────
PROXY_URL = os.environ.get("PROXY_URL", "")

# ── Game Settings ─────────────────────────────────────────
TOTAL_QUESTIONS = int(os.environ.get("TOTAL_QUESTIONS", "10"))
QUESTION_DELAY_SECONDS = int(os.environ.get("QUESTION_DELAY_SECONDS", "3"))
QUESTION_TIMEOUT_SECONDS = int(os.environ.get("QUESTION_TIMEOUT_SECONDS", "30"))
HINT_AFTER_SECONDS = int(os.environ.get("HINT_AFTER_SECONDS", "10"))
INACTIVITY_TIMEOUT_SECONDS = int(os.environ.get("INACTIVITY_TIMEOUT_SECONDS", "60"))

# ── Blitz Mode ────────────────────────────────────────────
BLITZ_TIMEOUT_SECONDS = 10
BLITZ_HINT_AFTER_SECONDS = 0
BLITZ_MULTIPLIER = 3

# ── Stealth Mode ──────────────────────────────────────────
STEALTH_TIMEOUT_SECONDS = 45
STEALTH_HINT_AFTER_SECONDS = 20
STEALTH_MULTIPLIER = 2

# ── Scoring ───────────────────────────────────────────────
CORRECT_POINTS = int(os.environ.get("CORRECT_POINTS", "10"))
SPEED_BONUS_PER_SECOND = int(os.environ.get("SPEED_BONUS_PER_SECOND", "1"))
STREAK_BONUS = int(os.environ.get("STREAK_BONUS", "3"))
SPEED_BONUS_MAX = int(os.environ.get("SPEED_BONUS_MAX", "10"))

# ── Rank Titles ───────────────────────────────────────────
RANK_TITLES = {
    0:    ("برنزی 🥉", 0),
    100:  ("نقره‌ای 🥈", 100),
    300:  ("طلایی 🥇", 300),
    700:  ("الماسی 💎", 700),
    1500: ("ارباب کلمات 👑", 1500),
}

# ── Items (buyable in private chat) ───────────────────────
ITEMS = {
    "shield": {
        "name": "🛡 محافظ",
        "description": "اگر جواب غلط بدهی، برد پیاپی حذف نمی‌شود",
        "price": 50,
    },
    "bomb": {
        "name": "💣 بمب",
        "description": "۵ ثانیه از وقت سؤال بیشتر کن",
        "price": 80,
    },
    "hint_plus": {
        "name": "🎯 راهنمای+",
        "description": "راهنما ۵ ثانیه زودتر نمایش داده شود",
        "price": 30,
    },
    "double_points": {
        "name": "🔥 دوبل امتیاز",
        "description": "امتیاز سؤال بعدی ۲ برابر شود",
        "price": 100,
    },
    "extra_time": {
        "name": "⏰ وقت اضافی",
        "description": "۱۰ ثانیه وقت اضافی به سؤال بعدی اضافه کن",
        "price": 60,
    },
}

# ── Admins ────────────────────────────────────────────────
ADMIN_IDS: list[int] = [
    int(x) for x in os.environ.get("ADMIN_IDS", "").split(",") if x.strip()
]
