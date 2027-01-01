import os
from pathlib import Path
from urllib.parse import urlsplit
from dotenv import load_dotenv

load_dotenv(Path(__file__).resolve().with_name(".env"))

# ── Telegram ──────────────────────────────────────────────
BOT_TOKEN = os.environ.get("BOT_TOKEN", "")

# ── Proxy ─────────────────────────────────────────────────
PROXY_URL = os.environ.get("PROXY_URL", "").strip()


def validate_proxy_url(value: str) -> None:
    if not value:
        return
    try:
        parsed = urlsplit(value)
        port = parsed.port
        if parsed.scheme not in ("http", "https", "socks5", "socks5h") or not parsed.hostname:
            raise ValueError
        if port is not None and not 1 <= port <= 65535:
            raise ValueError
    except ValueError:
        raise ValueError(
            "PROXY_URL is invalid. Use a valid URL with a numeric port, "
            "or leave it empty if no proxy is required."
        ) from None

# ── Game Settings ─────────────────────────────────────────
TOTAL_QUESTIONS = int(os.environ.get("TOTAL_QUESTIONS", "10"))
QUESTION_DELAY_SECONDS = int(os.environ.get("QUESTION_DELAY_SECONDS", "3"))
QUESTION_TIMEOUT_SECONDS = int(os.environ.get("QUESTION_TIMEOUT_SECONDS", "30"))
HINT_AFTER_SECONDS = int(os.environ.get("HINT_AFTER_SECONDS", "10"))
INACTIVITY_TIMEOUT_SECONDS = int(os.environ.get("INACTIVITY_TIMEOUT_SECONDS", "60"))

# ── Blitz Mode ────────────────────────────────────────────
BLITZ_TIMEOUT_SECONDS = int(os.environ.get("BLITZ_TIMEOUT_SECONDS", "10"))
BLITZ_HINT_AFTER_SECONDS = 0
BLITZ_MULTIPLIER = 3

# ── Stealth Mode ──────────────────────────────────────────
STEALTH_TIMEOUT_SECONDS = int(os.environ.get("STEALTH_TIMEOUT_SECONDS", "45"))
STEALTH_HINT_AFTER_SECONDS = int(os.environ.get("STEALTH_HINT_AFTER_SECONDS", "20"))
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

# ── Admins ────────────────────────────────────────────────
ADMIN_IDS: list[int] = [
    int(x) for x in os.environ.get("ADMIN_IDS", "").split(",") if x.strip()
]

# Optional play gate. Use @channelusername or a numeric Telegram channel ID.
REQUIRED_CHANNEL = os.environ.get("REQUIRED_CHANNEL", "").strip()
REQUIRED_CHANNEL_URL = os.environ.get("REQUIRED_CHANNEL_URL", "").strip()

# Telegram Mini App served behind an HTTPS reverse proxy.
MINI_APP_URL = os.environ.get("MINI_APP_URL", "https://game.byaref.icu/").strip()
MINIAPP_BIND = os.environ.get("MINIAPP_BIND", "127.0.0.1").strip()
MINIAPP_PORT = int(os.environ.get("MINIAPP_PORT", "8081"))


def required_channel_id() -> str | int:
    """Return a Telegram chat reference from a username, URL, or numeric ID."""
    value = REQUIRED_CHANNEL.strip()
    if value.startswith(("https://t.me/", "http://t.me/", "t.me/")):
        parsed = urlsplit(value if "://" in value else f"https://{value}")
        value = parsed.path.strip("/").split("/", 1)[0]
    if value and not value.startswith("@") and not value.lstrip("-").isdigit():
        value = f"@{value}"
    return int(value) if value.lstrip("-").isdigit() else value
