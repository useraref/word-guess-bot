"""Structured Telegram Rich Message layout for game questions."""

from html import escape
from telegram.error import BadRequest, EndPointNotFound
import logging

logger = logging.getLogger(__name__)


def status_html(text: str) -> str:
    """Keep game announcements in the same visual format as question cards."""
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    lines = [line for line in lines if not all(ch in "━═─ " for ch in line)]
    if not lines:
        return "<p> </p>"
    return f"<h3>{lines[0]}</h3><hr/>" + "".join(f"<p>{line}</p>" for line in lines[1:])


async def send_rich_card(bot, chat_id: int, html: str, keyboard=None) -> int | None:
    """Return the message ID, or None when the server rejects rich formatting."""
    args = {"chat_id": chat_id, "rich_message": {"html": html, "is_rtl": True}}
    if keyboard is not None:
        args["reply_markup"] = keyboard.to_dict()
    try:
        result = await bot.do_api_request("sendRichMessage", api_kwargs=args)
        return result["message_id"]
    except (BadRequest, EndPointNotFound) as exc:
        logger.warning("Rich message unavailable, using standard layout: %s", exc)
        return None


def mode_menu_html() -> str:
    return (
        "<h2>🎮 انتخاب حالت بازی</h2><hr/>"
        "<p><b>🟩 وردل</b> · کلمه مخفی را در فرصت‌های انتخابی پیدا کنید. گروه با نوبت‌های چرخشی بازی می‌کند.</p>"
        "<p><b>عادی</b> · حروف به‌هم‌ریخته را مرتب کنید.</p>"
        "<p><b>بلیتز</b> · چالش ۳۰ ثانیه‌ای با امتیاز پایه سه‌برابر و آشکار شدن تدریجی حروف.</p>"
        "<p><b>استتار</b> · معما را از روی سرنخ حل کنید.</p>"
        "<p><b>⚡ واکنش سریع</b> · پس از ظاهر شدن علامت، نماد درست را سریع انتخاب کنید.</p>"
        "<p><b>🧠 حافظه</b> · ترتیب نمادها را ببینید و پس از پنهان شدن تکرار کنید.</p>"
        "<footer>حالت مورد نظر را از دکمه‌های زیر انتخاب کنید.</footer>"
    )


def welcome_html(name: str) -> str:
    return (
        "<h2>🎮 واژه‌لند | سرزمین بازی‌های کلمه‌ای</h2><hr/>"
        f"<p>👋 سلام {escape(name)} عزیز!</p>"
        "<p>به دنیای واژه‌ها و معماهای فارسی خوش اومدی.</p>"
        "<p>🟩 وردل رو از همین منو تک‌نفره بازی کن و رتبه‌ات رو ببین.</p>"
        "<p>👥 برای رقابت گروهی، ربات رو به گروه اضافه کن و /play بزن.</p>"
        "<footer>👇 از دکمه‌های زیر شروع کن.</footer>"
    )


def wordle_mode_html() -> str:
    return (
        "<h2>🟩 وردل</h2><hr/>"
        "<p><b>تک‌نفره</b> · کلمه را با ۳ تا ۱۰ فرصت حدس پیدا کنید.</p>"
        "<p><b>چندنفره</b> · با ۲ تا ۶ نفر و نوبت‌های چرخشی بازی کنید.</p>"
        "<footer>حالت بازی را انتخاب کنید.</footer>"
    )


def difficulty_html(mode: str) -> str:
    labels = {"normal": "عادی", "blitz": "بلیتز", "stealth": "استتار"}
    return (
        f"<h2>📊 سطح بازی</h2><p>حالت انتخاب‌شده · <b>{escape(labels.get(mode, mode))}</b></p><hr/>"
        "<p>🟢 <b>آسان</b> · واژه‌های روزمره</p>"
        "<p>🟡 <b>متوسط</b> · اشیا و چیستان‌های روزمره</p>"
        "<p>🔴 <b>سخت</b> · چیستان‌های فکری و بازی با واژه‌ها</p>"
        "<footer>سطح دلخواه یا انتخاب تصادفی را بزنید.</footer>"
    )


async def edit_rich_card(bot, chat_id: int, message_id: int, html: str, keyboard) -> bool:
    try:
        await bot.do_api_request("editMessageText", api_kwargs={
            "chat_id": chat_id,
            "message_id": message_id,
            "rich_message": {"html": html, "is_rtl": True},
            "reply_markup": keyboard.to_dict() if keyboard else None,
        })
        return True
    except (BadRequest, EndPointNotFound) as exc:
        if isinstance(exc, BadRequest) and "message is not modified" in str(exc).lower():
            return True
        logger.warning("Rich edit unavailable, using standard layout: %s", exc)
        return False


def hint_line_html(question) -> str:
    return "\u200f" + " ".join(f"<b>{escape(letter)}</b>" if letter else "—"
                                for letter in question.hint_slots())


def question_rich_html(question, current: int, total: int, level: str) -> str:
    progress = "●" * min(10, round(current / max(1, total) * 10))
    progress += "○" * (10 - len(progress))
    title = f"سؤال {current} از {total}"
    if question.is_stealth:
        body = f"<p>{escape(question.description)}</p>"
        instruction = "پاسخ معما را در گروه بنویسید."
    else:
        tiles = "　•　".join(f"<b>{escape(letter)}</b>"
                              for letter in question.scrambled_word.split(" • "))
        slots = hint_line_html(question)
        body = (f"<p>🔤 حروف به‌هم‌ریخته</p><blockquote>{tiles}</blockquote>"
                f"<p>💡 راهنمای جای حروف</p><p>{slots}</p>")
        instruction = "با این حروف یک کلمه بسازید و در گروه بنویسید."
    return (
        f"<h2>🎯 {title}</h2><p>{progress}</p><hr/>"
        f"<p><b>{escape(level)}</b> · ⏱ {question.timeout} ثانیه</p>"
        f"{body}<footer>{instruction}</footer>"
    )
