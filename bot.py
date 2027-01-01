"""
Telegram bot handlers for the Persian word-guessing game.

Modes: normal, blitz, stealth, and Wordle.
Group-only: games run in group chats. Private chat has a small menu.
"""

from __future__ import annotations

import logging
import asyncio
import time
from telegram import (
    Update,
    InlineKeyboardMarkup,
    KeyboardButton,
    ReplyKeyboardMarkup,
    WebAppInfo,
    InlineKeyboardButton as TelegramInlineKeyboardButton,
)
from telegram.ext import (
    Application,
    CommandHandler,
    MessageHandler,
    CallbackQueryHandler,
    ChatMemberHandler,
    filters,
    ContextTypes,
)
from telegram.constants import ParseMode, ChatMemberStatus
from telegram.error import TelegramError

import config
from game_ui import send_rich_card, mode_menu_html, welcome_html, difficulty_html, edit_rich_card, status_html, wordle_mode_html
from telegram_compat import button as InlineKeyboardButton
import database as db
from game_engine import engine, GamePhase
from wordle_game import wordle, HINT_COST
from arcade_game import arcade, LABELS as ARCADE_LABELS, LEVELS as ARCADE_LEVELS

logger = logging.getLogger(__name__)

PARSE = ParseMode.HTML
_CHANNEL_CACHE: dict[int, float] = {}
_GATE_NOTICE_AT: dict[tuple[int, int], float] = {}
_CHANNEL_CACHE_SECONDS = 300
_GATE_NOTICE_SECONDS = 60


def _rank_progress_bar(score: int) -> str:
    """Generate a visual progress bar toward next rank."""
    next_rank = None
    prev_threshold = 0
    for threshold, (title, _) in sorted(config.RANK_TITLES.items()):
        if score < threshold:
            next_rank = (threshold, title)
            break
        prev_threshold = threshold
    if not next_rank:
        return "▰▰▰▰▰▰▰▰▰▰ ۱۰۰٪ به نظر رسید!"
    range_size = next_rank[0] - prev_threshold
    progress = score - prev_threshold
    pct = min(100, int(progress / range_size * 100)) if range_size > 0 else 0
    filled = pct // 10
    empty = 10 - filled
    bar = "▰" * filled + "▱" * empty
    needed = next_rank[0] - score
    return f"{bar} {pct}% تا رتبه <b>{next_rank[1]}</b>: {needed} امتیاز"


def _escape_html(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _display_name(user) -> str:
    """Raw display name. Escape it before putting it in an HTML message."""
    name = (user.first_name or "").strip()
    if name:
        return name
    if user.username:
        return f"@{user.username}"
    return "بی‌نام"


def _safe_name(user) -> str:
    return _escape_html(_display_name(user))


def _is_group(update: Update) -> bool:
    chat = update.effective_chat
    return chat is not None and chat.type in ("group", "supergroup")


def _maintenance(ctx) -> bool:
    application = getattr(ctx, "application", None)
    return bool(getattr(application, "bot_data", {}).get("maintenance", False))


def _channel_url() -> str:
    if config.REQUIRED_CHANNEL_URL:
        return config.REQUIRED_CHANNEL_URL
    channel = config.REQUIRED_CHANNEL
    if channel.startswith("@"):
        return f"https://t.me/{channel[1:]}"
    return ""


def _channel_gate_keyboard() -> InlineKeyboardMarkup:
    rows = []
    url = _channel_url()
    if url:
        rows.append([InlineKeyboardButton("📢 عضویت در کانال", url=url, style="primary")])
    rows.append([InlineKeyboardButton("✅ بررسی عضویت", callback_data="chan:check")])
    return InlineKeyboardMarkup(rows)


async def _channel_member(ctx, user_id: int) -> bool | None:
    if not config.REQUIRED_CHANNEL or _is_admin(user_id):
        return True
    now = time.monotonic()
    if _CHANNEL_CACHE.get(user_id, 0) > now:
        return True
    try:
        channel_id = config.required_channel_id()
        member = await ctx.bot.get_chat_member(channel_id, user_id)
    except Exception as exc:
        logger.warning("Could not verify required channel membership for %s: %s", user_id, exc)
        return None
    status = str(member.status)
    allowed = status in {"member", "administrator", "creator", "owner"} or (
        status == "restricted" and bool(getattr(member, "is_member", False))
    )
    if allowed:
        _CHANNEL_CACHE[user_id] = now + _CHANNEL_CACHE_SECONDS
    else:
        _CHANNEL_CACHE.pop(user_id, None)
    return allowed


async def _grant_channel_join_rewards(user, ctx) -> bool:
    if not config.REQUIRED_CHANNEL or _is_admin(user.id):
        return False
    rewarded = await db.reward_channel_join(
        user.id, user.username or "", user.first_name or ""
    )
    if rewarded:
        try:
            await ctx.bot.send_message(
                user.id, "🎉 عضویتت تأیید شد؛ ۵۰ سکه‌ی خوش‌آمدگویی به کیف پولت اضافه شد."
            )
        except TelegramError as exc:
            logger.info("Could not send channel reward DM to %s: %s", user.id, exc)
    return rewarded


def _private_start_url(ctx) -> str:
    return f"https://t.me/{ctx.bot.username}?start=gate"


def _group_gate_markup(ctx) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[
        InlineKeyboardButton("💬 رفتن به پیوی ربات", url=_private_start_url(ctx), style="primary")
    ]])


async def _delete_group_gate_prompts(user_id: int, ctx) -> None:
    prompts = await db.get_channel_gate_prompts(user_id)
    for chat_id, message_id in prompts:
        try:
            await ctx.bot.delete_message(chat_id=chat_id, message_id=message_id)
        except TelegramError as exc:
            logger.info("Could not delete channel gate prompt %s in %s: %s", message_id, chat_id, exc)
    await db.clear_channel_gate_prompts(user_id)


async def _ensure_channel_member(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> bool:
    if not config.REQUIRED_CHANNEL:
        return True
    user, chat = update.effective_user, update.effective_chat
    if not user:
        return False
    is_private = bool(chat and chat.type == "private")
    private_started = False
    channel_verified = False
    if not is_private:
        private_started = await db.has_private_started(user.id)
        channel_verified = await db.has_channel_verified(user.id)
        if private_started and channel_verified:
            allowed = await _channel_member(ctx, user.id)
            if allowed is True:
                await _delete_group_gate_prompts(user.id, ctx)
                return True
        else:
            allowed = False
    else:
        if not await db.has_private_started(user.id):
            allowed = False
        else:
            allowed = await _channel_member(ctx, user.id)
            if allowed is True:
                await db.mark_channel_verified(user.id)
                await _grant_channel_join_rewards(user, ctx)
                await _delete_group_gate_prompts(user.id, ctx)
                return True
    key = (chat.id if chat else 0, user.id)
    now = time.monotonic()
    query = update.callback_query
    if query:
        await query.answer("برای ادامه، پیوی ربات را باز کن و /start بزن.", show_alert=True)
    if now - _GATE_NOTICE_AT.get(key, 0) < _GATE_NOTICE_SECONDS:
        return False
    _GATE_NOTICE_AT[key] = now
    if is_private:
        text = (
            "برای فعال‌شدن بررسی عضویت، اول /start را بزن."
            if not await db.has_private_started(user.id) else
            "برای بازی در کانال عضو شو و «بررسی عضویت» را همین‌جا بزن؛ بعد برگرد گروه و دوباره شرکت کن."
            if allowed is False else
            "بررسی عضویت از تلگرام پاسخ نگرفت. مدیر باید ربات را در کانال ادمین کند و مقدار REQUIRED_CHANNEL را در .env بررسی کند."
        )
        keyboard = _channel_gate_keyboard()
    else:
        mention = f'<a href="tg://user?id={user.id}">{_safe_name(user)}</a>'
        if not private_started:
            instruction = "اول ربات را در پیوی باز کن و /start بزن؛ عضویت کانال را همان‌جا بررسی کن."
        elif not channel_verified:
            instruction = "حالا پیوی ربات را باز کن و عضویت کانال را همان‌جا بررسی کن."
        elif allowed is False:
            instruction = "عضویت فعلی‌ات در کانال تأیید نشد؛ در پیوی دوباره عضویت را بررسی کن."
        else:
            instruction = "بررسی عضویت از تلگرام پاسخ نگرفت؛ مدیر باید دسترسی ربات و تنظیم کانال را بررسی کند."
        text = f"{mention} برای شرکت، {instruction} بعد برگرد و دوباره دکمه‌ی شرکت را بزن."
        keyboard = _group_gate_markup(ctx)
    try:
        if query and query.message:
            sent = await query.message.reply_text(text, parse_mode=PARSE, reply_markup=keyboard)
        elif update.effective_message:
            sent = await update.effective_message.reply_text(text, parse_mode=PARSE, reply_markup=keyboard)
        else:
            sent = None
        if not is_private and sent and chat:
            await db.save_channel_gate_prompt(user.id, chat.id, sent.message_id)
    except TelegramError as exc:
        logger.info("Could not show channel gate to user %s: %s", user.id, exc)
    return False


async def channel_callback(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    user = query.from_user
    allowed = await _channel_member(ctx, user.id)
    if allowed is True:
        await db.mark_private_started(user.id)
        await db.mark_channel_verified(user.id)
        rewarded = await _grant_channel_join_rewards(user, ctx)
        await _delete_group_gate_prompts(user.id, ctx)
        pending_room_id = ctx.user_data.pop("pending_miniapp_room", None)
        await query.answer("عضویت تأیید شد ✅")
        if query.message:
            try:
                confirmation = "✅ عضویت تأیید شد."
                if rewarded:
                    confirmation += " ۵۰ سکه‌ی خوش‌آمدگویی اضافه شد."
                confirmation += " حالا به بازی برگرد و دوباره شروع/شرکت را بزن."
                await query.edit_message_text(confirmation)
            except TelegramError:
                pass
        if pending_room_id:
            await _resume_miniapp_room(user, ctx, pending_room_id)
    elif allowed is False:
        await query.answer("هنوز عضویت کانال تأیید نشد.", show_alert=True)
    else:
        await query.answer(
            "تلگرام نتوانست عضویت را بررسی کند. ربات باید ادمین کانال باشد و REQUIRED_CHANNEL درست تنظیم شده باشد.",
            show_alert=True,
        )


def _get_chat_id(query) -> int | None:
    if query.message and query.message.chat:
        return query.message.chat.id
    return None


def _is_game_running(chat_id: int) -> bool:
    session = engine.sessions.get(chat_id)
    return arcade.is_active(chat_id) or (session is not None and session.phase == GamePhase.PLAYING)


def _is_starter(chat_id: int, user_id: int) -> bool:
    session = engine.sessions.get(chat_id)
    if not session or session.phase != GamePhase.PLAYING:
        return True
    if not session.started_by:
        return True
    return user_id == session.started_by


PRIVATE_MSG = (
    "🎮 <b>انتخاب بازی</b>\n\n"
    "وردل را همین‌جا تک‌نفره بازی کنید. برای بازی گروهی، ربات را به گروه اضافه کنید و /play بزنید."
)

MODE_NAMES = {
    "normal": "🎮 عادی",
    "blitz": "⚡ بلیتز برق (3x)",
    "stealth": "🕵️ استتار (2x)",
}


# ── Private Chat Menu ─────────────────────────────────────

def _private_main_menu_text(user) -> str:
    return (
        "🎮 <b>واژه‌لند | سرزمین بازی‌های کلمه‌ای</b>\n\n"
        f"👋 سلام {_safe_name(user)} عزیز!\n\n"
        "به دنیای واژه‌ها و معماهای فارسی خوش اومدی.\n"
        "🟩 وردل رو از همین منو تک‌نفره بازی کن و رتبه‌ات رو ببین.\n\n"
        "👥 برای رقابت گروهی، ربات رو به گروه اضافه کن و /play بزن.\n\n"
        "👇 از دکمه‌های زیر شروع کن."
    )


def _private_main_menu() -> InlineKeyboardMarkup:
    keyboard = [
        [
            InlineKeyboardButton("📊 رتبه من", callback_data="pm_rank", style="primary"),
            InlineKeyboardButton("🏆 جدول امتیازات", callback_data="pm_top", style="success"),
        ],
        [InlineKeyboardButton("🟩 وردل", callback_data="wdl:solo", style="success")],
        [TelegramInlineKeyboardButton("🎮 مینی‌اپ آرکید", web_app=WebAppInfo(url=config.MINI_APP_URL))],
        [InlineKeyboardButton("🪙 کیف پول", callback_data="pm_coins")],
        [InlineKeyboardButton("🚩 گزارش کلمه", callback_data="pm_report")],
        [InlineKeyboardButton("⚡ واکنش سریع", callback_data="arc:open:reaction"),
         InlineKeyboardButton("🧠 حافظه", callback_data="arc:open:memory")],
        [InlineKeyboardButton("📖 راهنما", callback_data="pm_help")],
    ]
    return InlineKeyboardMarkup(keyboard)


def _miniapp_room_url(room_id: str) -> str:
    return f"{config.MINI_APP_URL.rstrip('/')}?room={room_id}"


async def _resume_miniapp_room(user, ctx, room_id: str) -> bool:
    service = ctx.application.bot_data.get("miniapp_service")
    if not service:
        await ctx.bot.send_message(user.id, "مینی‌اپ فعلاً در دسترس نیست؛ کمی بعد دوباره امتحان کن.")
        return False
    try:
        room = await service.join_room({
            "id": user.id,
            "first_name": user.first_name or "بازیکن",
            "username": user.username or "",
        }, room_id)
    except Exception as exc:
        logger.info("Mini App room join failed for %s: %s", user.id, exc)
        await ctx.bot.send_message(user.id, "این اتاق پیدا نشد، شروع شده یا ظرفیتش تکمیل است.")
        return False
    keyboard = InlineKeyboardMarkup([[TelegramInlineKeyboardButton(
        "بازکردن اتاق در مینی‌اپ", web_app=WebAppInfo(url=_miniapp_room_url(room["room_id"]))
    )]])
    await ctx.bot.send_message(
        user.id, f"✅ وارد اتاق <code>{room['room_id']}</code> شدی. برای دیدن لابی، دکمه را بزن.",
        parse_mode=PARSE, reply_markup=keyboard,
    )
    return True


_REPORT_CATEGORIES = {
    "missing": "کلمه در واژه‌نامه نیست",
    "wrong": "پاسخ یا جای کلمه اشتباه است",
    "spelling": "املای کلمه مشکل دارد",
    "other": "مورد دیگر",
}


def _report_category_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [InlineKeyboardButton(label, callback_data=f"report:kind:{key}")]
        for key, label in _REPORT_CATEGORIES.items()
    ] + [[InlineKeyboardButton("لغو", callback_data="report:cancel")]])


# ── Group Keyboards ───────────────────────────────────────

def _mode_keyboard(prefix: str = "pick") -> InlineKeyboardMarkup:
    keyboard = [
        [InlineKeyboardButton("🟩 وردل", callback_data="wdl:open", style="success"),
         InlineKeyboardButton("🎮 عادی", callback_data=f"{prefix}_mode_normal")],
        [InlineKeyboardButton("⚡ بلیتز", callback_data=f"{prefix}_mode_blitz"),
         InlineKeyboardButton("🕵️ استتار", callback_data=f"{prefix}_mode_stealth")],
        [InlineKeyboardButton("⚡ واکنش سریع", callback_data="arc:open:reaction"),
         InlineKeyboardButton("🧠 حافظه", callback_data="arc:open:memory")],
    ]
    return InlineKeyboardMarkup(keyboard)


def _difficulty_keyboard(prefix: str = "pick", mode: str = "normal") -> InlineKeyboardMarkup:
    keyboard = [
        [
            InlineKeyboardButton("🟢 آسان | 10+", callback_data=f"{prefix}_diff_easy_{mode}", style="success"),
            InlineKeyboardButton("🟡 متوسط | 20+", callback_data=f"{prefix}_diff_medium_{mode}"),
        ],
        [
            InlineKeyboardButton("🔴 سخت | 30+", callback_data=f"{prefix}_diff_hard_{mode}", style="danger"),
            InlineKeyboardButton("🎲 تصادفی", callback_data=f"{prefix}_diff_random_{mode}"),
        ],
    ]
    return InlineKeyboardMarkup(keyboard)


# ── Chat Member Handler ──────────────────────────────────

async def handle_chat_member(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    result = update.my_chat_member
    if not result:
        return
    old_status = result.old_chat_member.status
    new_status = result.new_chat_member.status
    chat = result.chat
    if (
        old_status in (ChatMemberStatus.LEFT, ChatMemberStatus.BANNED)
        and new_status in (ChatMemberStatus.MEMBER, ChatMemberStatus.ADMINISTRATOR)
    ):
        welcome_text = (
            "🎮 <b>واژه‌لند</b> به گروه خوش اومد!\n\n"
            "🟩 وردل، حدس کلمه، بلیتز و معما آماده‌ان.\n"
            "▶️ شروع رقابت گروهی با /play\n"
            "📖 راهنمای بازی با /help"
        )
        try:
            await chat.send_message(text=welcome_text, parse_mode=PARSE)
        except Exception as e:
            logger.error(f"Failed to send welcome to {chat.id}: {e}")


# ── Commands ──────────────────────────────────────────────

def _game_help_text() -> str:
    return (
        "📖 <b>راهنمای واژه‌لند</b>\n\n"
        "🟩 <b>وردل</b> · کلمه مخفی رو با کمک دایره‌های رنگی پیدا کن.\n"
        "🎮 <b>عادی</b> · حروف به‌هم‌ریخته رو مرتب کن.\n"
        f"⚡ <b>بلیتز</b> · چالش سرعت با امتیاز {config.BLITZ_MULTIPLIER} برابر.\n"
        f"🕵️ <b>استتار</b> · از روی معما جواب بده و امتیاز {config.STEALTH_MULTIPLIER} برابر بگیر.\n\n"
        "⚡ <b>واکنش سریع</b> · پس از علامت، نماد درست را سریع بزن.\n"
        "🧠 <b>حافظه</b> · ترتیب نمادها را به خاطر بسپار و تکرار کن.\n\n"
        "🎯 <b>دستورها</b>\n"
        "/play – شروع بازی گروهی\n"
        "/wordle – وردل تک‌نفره یا چندنفره\n"
        "/done – پایان بازی توسط سازنده\n"
        "/rank – رتبه و امتیاز شما\n"
        "/coins – موجودی سکه\n"
        "🚩 گزارش کلمه – از منوی خصوصی ربات\n"
        "/top – جدول جهانی\n"
        "/grouptop – جدول گروه\n"
        "/help – راهنمای بازی"
    )

async def cmd_start(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    if _is_group(update) and ctx.args == ["wordle"]:
        await cmd_wordle(update, ctx)
        return
    user = update.effective_user
    if user and ctx.args and ctx.args[0].startswith("room_"):
        room_id = ctx.args[0][5:].upper()
        if len(room_id) == 16 and all(char in "0123456789ABCDEF" for char in room_id):
            ctx.user_data["pending_miniapp_room"] = room_id
    if user and update.effective_chat and update.effective_chat.type == "private":
        await db.mark_private_started(user.id)
    if not await _ensure_channel_member(update, ctx):
        return
    room_id = ctx.user_data.pop("pending_miniapp_room", None)
    if room_id:
        await _resume_miniapp_room(user, ctx, room_id)
        return
    await db.get_or_create_player(user.id, user.username or "", user.first_name or "")
    if await send_rich_card(ctx.bot, update.effective_chat.id,
                            welcome_html(_display_name(user)), _private_main_menu()) is not None:
        if _is_admin(user.id) and update.effective_chat.type == "private":
            await update.effective_message.reply_text(
                "🛠 ابزار مدیریت", reply_markup=_admin_reply_keyboard()
            )
        return
    await update.message.reply_text(
        _private_main_menu_text(user), parse_mode=PARSE, reply_markup=_private_main_menu()
    )
    if _is_admin(user.id) and update.effective_chat.type == "private":
        await update.effective_message.reply_text(
            "🛠 ابزار مدیریت", reply_markup=_admin_reply_keyboard()
        )


async def cmd_play(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    if _maintenance(ctx):
        await update.effective_message.reply_text("🛠 ربات موقتاً در حالت نگهداری است؛ کمی بعد دوباره تلاش کنید.")
        return
    if wordle.is_active(update.effective_chat.id):
        return
    if not _is_group(update):
        bot_username = ctx.bot.username
        add_url = f"https://t.me/{bot_username}?startgroup=true"
        keyboard = [
            [InlineKeyboardButton("🟩 وردل", callback_data="wdl:solo", style="success")],
            [InlineKeyboardButton("➕ اضافه کردن به گروه", url=add_url, style="primary")],
        ]
        await update.message.reply_text(
            PRIVATE_MSG, parse_mode=PARSE, reply_markup=InlineKeyboardMarkup(keyboard)
        )
        return
    chat_id = update.effective_chat.id
    if _is_game_running(chat_id):
        await update.message.reply_text("⚠️ <b>بازی در حال اجراست!</b>\n/done بزنید.", parse_mode=PARSE)
        return
    user = update.effective_user
    session = engine.get_or_create_session(chat_id)
    session.keyboard_owner = user.id
    if await send_rich_card(ctx.bot, chat_id, mode_menu_html(), _mode_keyboard("pick")) is not None:
        return
    await update.message.reply_text(
        f"🎯 <b>{_safe_name(user)} حالت بازی را انتخاب کنید:</b>",
        parse_mode=PARSE, reply_markup=_mode_keyboard("pick"),
    )


async def cmd_done(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    user = update.effective_user
    chat_id = update.effective_chat.id
    if arcade.is_active(chat_id):
        if not await arcade.stop(ctx.bot, chat_id, user.id):
            await update.message.reply_text("فقط سازنده می‌تواند بازی را پایان دهد.")
        return
    if wordle.is_active(chat_id):
        if not await wordle.stop(ctx.bot, chat_id, user.id):
            await update.message.reply_text("فقط سازنده می‌تواند بازی را پایان دهد.")
        return

    if await wordle.stop(ctx.bot, chat_id, user.id) or await arcade.stop(ctx.bot, chat_id, user.id):
        return

    session = engine.sessions.get(chat_id)
    if not session or session.phase != GamePhase.PLAYING:
        for sid, s in engine.sessions.items():
            if s.phase == GamePhase.PLAYING and s.started_by == user.id:
                session = s
                chat_id = sid
                break
    if not session or session.phase != GamePhase.PLAYING:
        await update.message.reply_text("📍 بازی فعالی پیدا نشد.")
        return
    if session.started_by and user.id != session.started_by:
        await update.message.reply_text("⛔ فقط شروع‌کننده بازی می‌تواند آن را تمام کند.")
        return
    if not session.started_by:
        await update.message.reply_text("⛔ اطلاعات شروع‌کننده موجود نیست.")
        return
    success, msg = await engine.stop_game(chat_id)
    if update.effective_chat.id != chat_id:
        await update.message.reply_text(msg, parse_mode=PARSE)


async def cmd_rank(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    user = update.effective_user
    await db.get_or_create_player(user.id, user.username or "", user.first_name or "")
    stats = await db.get_player_stats(user.id)
    if not stats:
        await update.message.reply_text("📊 شما هنوز بازی نکرده‌اید!\nدر گروه /play بزنید.")
        return
    score = stats.get("score", 0)
    games_played = stats.get("games_played", 0)
    correct_answers = stats.get("correct_answers", 0)
    total_q = stats.get("total_questions_answered", 0)
    best_streak = stats.get("best_streak", 0)
    rank_title = "برنزی 🥉"
    for threshold, (title, _) in sorted(config.RANK_TITLES.items()):
        if score >= threshold:
            rank_title = title
    try:
        global_rank = await db.get_player_rank(user.id)
    except Exception:
        global_rank = "?"
    accuracy = (correct_answers / total_q * 100) if total_q > 0 else 0
    text = (
        f"📊 <b>پروفایل شما</b>\n━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
        f"👤 {_safe_name(user)}\n"
        f"🏷️ رتبه: <b>{rank_title}</b> | 🏆 جهانی: <b>#{global_rank}</b>\n\n"
        f"⭐ امتیاز: <b>{score}</b>\n"
        f"🪙 سکه: <b>{stats.get('coins', 0)}</b>\n"
        f"🎮 بازی‌ها: <b>{games_played}</b>\n"
        f"✅ پاسخ درست: <b>{correct_answers}</b> / <b>{total_q}</b> ({accuracy:.0f}%)\n"
        f"🔥 بهترین برد پیاپی: <b>{best_streak}</b>\n\n"
        f"📈 {_rank_progress_bar(score)}"
    )
    await update.message.reply_text(text, parse_mode=PARSE)


async def cmd_top(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    leaderboard = await db.get_leaderboard(10)
    if not leaderboard:
        await update.message.reply_text("📊 هنوز بازیکنی ثبت نشده!")
        return
    medals = ["🥇", "🥈", "🥉", "4️⃣", "5️⃣", "6️⃣", "7️⃣", "8️⃣", "9️⃣", "🔟"]
    text = "🏆 <b>جدول امتیازات کل</b>\n━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
    for i, p in enumerate(leaderboard):
        medal = medals[i] if i < len(medals) else f"{i+1}."
        name = p.get("first_name") or "بی‌نام"
        text += f"{medal} <b>{_escape_html(name)}</b>: {p.get('score', 0)} امتیاز\n"
    await update.message.reply_text(text, parse_mode=PARSE)


async def cmd_coins(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    user = update.effective_user
    await db.get_or_create_player(user.id, user.username or "", user.first_name or "")
    stats = await db.get_player_stats(user.id) or {}
    await update.message.reply_text(
        f"🪙 موجودی کیف پول شما: <b>{stats.get('coins', 0)}</b> سکه\n"
        f"💡 هر راهنمای وردل {HINT_COST} سکه است. سکه‌ی خوش‌آمدگویی پس از تأیید عضویت و پاداش سازنده پس از ورود بازیکن تازه به بازی گروهی داده می‌شود.",
        parse_mode=PARSE,
    )


async def cmd_help(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    await update.message.reply_text(_game_help_text(), parse_mode=PARSE)



# Callback handlers

async def _edit_status(query, text, keyboard) -> None:
    if query.message and await edit_rich_card(
        query.get_bot(), query.message.chat.id, query.message.message_id,
        status_html(text), keyboard,
    ):
        return
    await query.edit_message_text(text=text, parse_mode=PARSE, reply_markup=keyboard)


async def handle_callback_query(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    data = query.data
    user = query.from_user
    if _maintenance(ctx) and (
        data == "start_flow" or data.startswith(("pick_mode_", "pick_diff_", "pick_length_"))
    ):
        await query.answer("🛠 ربات موقتاً در حالت نگهداری است.", show_alert=True)
        return
    is_menu_action = data.startswith(("pm_", "report:")) or data == "game:home"
    if update.effective_chat and arcade.is_active(update.effective_chat.id) and not is_menu_action:
        await query.answer("بازی دیگری در حال اجراست.")
        return
    if update.effective_chat and wordle.is_active(update.effective_chat.id) and not is_menu_action:
        await query.answer("وردل در حال اجراست.")
        return
    logger.info(f"Callback: data={data}, user={user.id}")

    # ALWAYS answer first to prevent loading spinner
    try:
        await query.answer()
    except Exception as e:
        logger.error(f"Initial answer error: {e}")

    if data == "game:home" and query.message:
        chat = query.message.chat
        if _is_game_running(chat.id):
            return
        if chat.type in ("group", "supergroup"):
            session = engine.get_or_create_session(chat.id)
            session.keyboard_owner = user.id
            if not await edit_rich_card(ctx.bot, chat.id, query.message.message_id,
                                        mode_menu_html(), _mode_keyboard()):
                await query.edit_message_text("🎮 <b>انتخاب بازی</b>", parse_mode=PARSE,
                                              reply_markup=_mode_keyboard())
        elif chat.type == "private":
            if not await edit_rich_card(ctx.bot, chat.id, query.message.message_id,
                                        welcome_html(_display_name(user)), _private_main_menu()):
                await query.edit_message_text(_private_main_menu_text(user), parse_mode=PARSE,
                                              reply_markup=_private_main_menu())
        return

    # ── Game flow: start_flow ──
    if data == "start_flow":
        chat_id = _get_chat_id(query)
        if not chat_id:
            return
        chat_type = query.message.chat.type if query.message and query.message.chat else None
        if chat_type not in ("group", "supergroup"):
            return
        if (_is_game_running(chat_id)) and not _is_starter(chat_id, user.id):
            try: await query.answer("⛔ بازی در حال اجراست!", show_alert=True)
            except Exception: pass
            return
        session = engine.get_or_create_session(chat_id)
        session.keyboard_owner = user.id
        try:
            await query.edit_message_text(
                text=f"🎯 <b>{_safe_name(user)} حالت بازی را انتخاب کنید:</b>",
                parse_mode=PARSE, reply_markup=_mode_keyboard("pick"),
            )
        except Exception:
            pass
        return

    # ── pick_mode ──
    if data.startswith("pick_mode_"):
        mode = data.replace("pick_mode_", "")
        chat_id = _get_chat_id(query)
        if not chat_id:
            return
        chat_type = query.message.chat.type if query.message and query.message.chat else None
        if chat_type not in ("group", "supergroup"):
            return
        if (_is_game_running(chat_id)) and not _is_starter(chat_id, user.id):
            try: await query.answer("⛔ بازی در حال اجراست!", show_alert=True)
            except Exception: pass
            return
        session = engine.sessions.get(chat_id)
        if session and session.keyboard_owner and user.id != session.keyboard_owner:
            try: await query.answer("⛔ فقط کسی که /play زده می‌تواند.", show_alert=True)
            except Exception: pass
            return

        if session:
            session._pending_mode = mode
        keyboard = _difficulty_keyboard("pick", mode)
        if query.message and await edit_rich_card(
            query.get_bot(), chat_id, query.message.message_id, difficulty_html(mode), keyboard
        ):
            return
        try:
            await query.edit_message_text(
                text=f"{MODE_NAMES.get(mode, mode)}\n\n📊 <b>سطح سختی را انتخاب کنید:</b>",
                parse_mode=PARSE, reply_markup=keyboard,
            )
        except Exception:
            pass
        return

    if data.startswith("pick_diff_"):
        difficulty, mode = data.removeprefix("pick_diff_").rsplit("_", 1)
        chat_id = _get_chat_id(query)
        session = engine.sessions.get(chat_id)
        if not chat_id or not session or (session.keyboard_owner and user.id != session.keyboard_owner):
            return
        if mode not in MODE_NAMES or difficulty not in ("easy", "medium", "hard", "random"):
            return
        data = f"pick_length_{mode}_{difficulty}_auto"

    # ── Length selection starts the game ──
    if data.startswith("pick_length_"):
        mode, difficulty, length_text = data.removeprefix("pick_length_").split("_")
        if mode not in MODE_NAMES or difficulty not in ("easy", "medium", "hard", "random"):
            return
        if length_text == "auto":
            word_length = None
        else:
            return
        if difficulty == "random":
            difficulty = None
        chat_id = _get_chat_id(query)
        if not chat_id:
            return
        chat_type = query.message.chat.type if query.message and query.message.chat else None
        if chat_type not in ("group", "supergroup"):
            return
        if (_is_game_running(chat_id)) and not _is_starter(chat_id, user.id):
            try: await query.answer("⛔ بازی در حال اجراست!", show_alert=True)
            except Exception: pass
            return
        session = engine.sessions.get(chat_id)
        if session and session.keyboard_owner and user.id != session.keyboard_owner:
            try: await query.answer("⛔ فقط کسی که /play زده می‌تواند.", show_alert=True)
            except Exception: pass
            return
        await db.get_or_create_player(user.id, getattr(user, "username", "") or "",
                                      getattr(user, "first_name", "") or "")
        success, msg = await engine.start_game(chat_id, difficulty=difficulty, started_by=user.id,
                                               mode=mode, word_length=word_length)
        if success:
            await query.edit_message_text("✅ <b>بازی شروع شد!</b>\n⏳ منتظر سؤال اول...",
                                          parse_mode=PARSE)
        else:
            await query.answer(msg, show_alert=True)
        return

    # ── Private menu buttons ──
    if data == "pm_rank":
        await db.get_or_create_player(user.id, user.username or "", user.first_name or "")
        stats = await db.get_player_stats(user.id)
        if stats:
            rank_title = "برنزی 🥉"
            for threshold, (title, _) in sorted(config.RANK_TITLES.items()):
                if stats.get("score", 0) >= threshold:
                    rank_title = title
            score_val = stats.get("score", 0)
            correct = stats.get("correct_answers", 0)
            total_q = stats.get("total_questions_answered", 0)
            accuracy = (correct / total_q * 100) if total_q > 0 else 0
            best = stats.get("best_streak", 0)
            games = stats.get("games_played", 0)
            try:
                rank = await db.get_player_rank(user.id)
            except Exception:
                rank = "?"
            text = (
                f"📊 <b>پروفایل شما</b>\n━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
                f"👤 {_safe_name(user)}\n"
                f"🏷️ رتبه: <b>{rank_title}</b> | 🏆 جهانی: <b>#{rank}</b>\n\n"
                f"⭐ امتیاز: <b>{score_val}</b>\n"
                f"🎮 بازی‌ها: <b>{games}</b>\n"
                f"✅ پاسخ درست: <b>{correct}</b> / <b>{total_q}</b> ({accuracy:.0f}%)\n"
                f"🔥 بهترین برد پیاپی: <b>{best}</b>\n\n"
                f"📈 {_rank_progress_bar(score_val)}"
            )
        else:
            text = "📊 هنوز بازی نکرده‌اید!"
        kb = InlineKeyboardMarkup([[InlineKeyboardButton("🔙 بازگشت", callback_data="pm_back")]])
        try: await _edit_status(query, text, kb)
        except Exception: pass
        return

    if data == "pm_report":
        if not query.message or query.message.chat.type != "private":
            await query.answer("فرم گزارش فقط در گفتگوی خصوصی ربات است.", show_alert=True)
            return
        await _edit_status(query, "🚩 <b>گزارش واژه</b>\n\nمشکل کلمه از چه نوعی است؟",
                           _report_category_keyboard())
        return

    if data == "report:cancel":
        for key in ("word_report_state", "word_report_kind", "word_report_word"):
            ctx.user_data.pop(key, None)
        if query.message:
            try:
                await query.edit_message_text("گزارش لغو شد. هر وقت خواستی از منوی خصوصی «گزارش کلمه» را بزن.")
            except Exception:
                pass
        return

    if data == "report:skip":
        await _finish_private_word_report(update, ctx, "")
        return

    if data.startswith("report:kind:"):
        kind = data.split(":")[-1]
        if not query.message or query.message.chat.type != "private" or kind not in _REPORT_CATEGORIES:
            await query.answer("این فرم در دسترس نیست.", show_alert=True)
            return
        ctx.user_data["word_report_kind"] = kind
        ctx.user_data["word_report_state"] = "word"
        keyboard = InlineKeyboardMarkup([[InlineKeyboardButton("لغو", callback_data="report:cancel")]])
        await query.message.reply_text("حالا خود کلمه را دقیقاً همان‌طور که در بازی دیدی بفرست.",
                                       reply_markup=keyboard)
        return

    if data == "pm_top":
        leaderboard = await db.get_leaderboard(5)
        medals = ["🥇", "🥈", "🥉", "4️⃣", "5️⃣"]
        text = "🏆 <b>برترین‌ها</b>\n\n"
        for i, p in enumerate(leaderboard):
            medal = medals[i] if i < len(medals) else f"{i+1}."
            name = _escape_html(p.get("first_name") or "بی‌نام")
            text += f"{medal} <b>{name}</b>: {p.get('score', 0)}\n"
        if not leaderboard:
            text += "هنوز کسی نیست!"
        kb = InlineKeyboardMarkup([[InlineKeyboardButton("🔙 بازگشت", callback_data="pm_back")]])
        try: await _edit_status(query, text, kb)
        except Exception: pass
        return

    if data == "pm_coins":
        await db.get_or_create_player(user.id, user.username or "", user.first_name or "")
        stats = await db.get_player_stats(user.id) or {}
        text = (f"🪙 <b>کیف پول</b>\n\nموجودی شما: <b>{stats.get('coins', 0)}</b> سکه\n"
                f"💡 هر راهنمای وردل {HINT_COST} سکه است. پاداش سازنده پس از ورود بازیکن تازه به بازی گروهی داده می‌شود.")
        keyboard = InlineKeyboardMarkup([[InlineKeyboardButton("🔙 بازگشت", callback_data="pm_back")]])
        try:
            await _edit_status(query, text, keyboard)
        except Exception:
            pass
        return

    if data == "pm_help":
        text = _game_help_text()
        kb = InlineKeyboardMarkup([[InlineKeyboardButton("🔙 بازگشت", callback_data="pm_back")]])
        try: await _edit_status(query, text, kb)
        except Exception: pass
        return

    if data == "pm_back":
        if query.message and await edit_rich_card(
            query.get_bot(), query.message.chat.id, query.message.message_id,
            welcome_html(_display_name(user)), _private_main_menu(),
        ):
            return
        try:
            await query.edit_message_text(
                text=_private_main_menu_text(user), parse_mode=PARSE, reply_markup=_private_main_menu()
            )
        except Exception: pass
        return


# ── Message handler (group guesses) ─────

async def handle_message(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    if await handle_admin_message(update, ctx):
        return
    if await handle_private_word_report(update, ctx):
        return
    if not _is_group(update):
        return
    chat_id = update.effective_chat.id
    user = update.effective_user
    text = update.message.text.strip()

    session = engine.sessions.get(chat_id)
    if not session or session.phase != GamePhase.PLAYING:
        return
    question = session.current_question
    if not question or not question.accepts_guess():
        return
    first_attempt = user.id not in question.attempts
    question.attempts.add(user.id)

    is_correct, msg, points = await engine.handle_guess(
        chat_id, user.id, user.username or "", _display_name(user), text,
    )

    # Accuracy: count one attempt per player per question.
    if first_attempt:
        try:
            await db.get_or_create_player(user.id, user.username or "", user.first_name or "")
            await db.increment_stat(user.id, "total_questions_answered")
        except Exception as e:
            logger.error(f"Failed to increment attempts: {e}")

    if is_correct:
        try:
            await db.add_score(user.id, points)
            await db.increment_stat(user.id, "correct_answers")
            player = session.players.get(user.id)
            if player:
                stats = await db.get_player_stats(user.id)
                best = max((stats or {}).get("best_streak", 0), player.streak)
                await db.update_player(user.id, streak=player.streak, best_streak=best)
            await db.update_group_score(chat_id, user.id, points, correct=True)
            logger.info(f"Stats updated: user={user.id}, points={points}")
        except Exception as e:
            logger.error(f"Failed to update stats: {e}")
async def cmd_grouptop(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    if not _is_group(update):
        await update.message.reply_text("⚠️ این دستور فقط در گروه کار می‌کند.")
        return
    chat_id = update.effective_chat.id
    leaderboard = await db.get_group_leaderboard(chat_id, 10)
    if not leaderboard:
        await update.message.reply_text("📊 هنوز بازیکنی در این گروه ثبت نشده است!")
        return
    medals = ["🥇", "🥈", "🥉", "4️⃣", "5️⃣", "6️⃣", "7️⃣", "8️⃣", "9️⃣", "🔟"]
    text = "🏆 <b>جدول امتیازات گروه</b>\n━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
    for i, p in enumerate(leaderboard):
        medal = medals[i] if i < len(medals) else f"{i+1}."
        name = _escape_html(p.get("first_name") or "بی‌نام")
        score = p.get("score", 0)
        correct = p.get("correct_answers", 0)
        games = p.get("games_played", 0)
        text += f"{medal} <b>{name}</b> — ⭐ {score} امتیاز | ✅ {correct} | 🎮 {games}\n"
    await update.message.reply_text(text, parse_mode=PARSE)


# ── Setup ─────────────────────────────────────────────────

def _wordle_modes_keyboard(uid: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("👤 تک‌نفره", callback_data=f"wdl:mode:{uid}:solo", style="primary")],
        [InlineKeyboardButton("👥 چندنفره", callback_data=f"wdl:mode:{uid}:multi", style="success")],
    ])


WORDLE_MODE_TEXT = "🟩 <b>وردل</b>\n\nحالت تک‌نفره یا چندنفره را انتخاب کنید."


async def _show_wordle_modes(bot, chat_id: int, uid: int, message_id: int = 0) -> None:
    keyboard = _wordle_modes_keyboard(uid)
    if message_id:
        if await edit_rich_card(bot, chat_id, message_id, wordle_mode_html(), keyboard):
            return
        await bot.edit_message_text(WORDLE_MODE_TEXT, chat_id=chat_id, message_id=message_id,
                                    parse_mode=PARSE, reply_markup=keyboard)
    elif await send_rich_card(bot, chat_id, wordle_mode_html(), keyboard) is None:
        await bot.send_message(chat_id, WORDLE_MODE_TEXT, parse_mode=PARSE, reply_markup=keyboard)


async def cmd_wordle(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    chat, user = update.effective_chat, update.effective_user
    if not chat or not user or chat.type not in ("private", "group", "supergroup"):
        return
    if _maintenance(ctx):
        await update.effective_message.reply_text("🛠 ربات موقتاً در حالت نگهداری است؛ کمی بعد دوباره تلاش کنید.")
        return
    if not await _ensure_channel_member(update, ctx):
        return
    await db.get_or_create_player(user.id, getattr(user, "username", "") or "",
                                  getattr(user, "first_name", "") or "")
    if wordle.is_active(chat.id):
        return
    if _is_game_running(chat.id):
        await update.message.reply_text("بازی دیگری در این گروه فعال است.")
        return
    await _show_wordle_modes(ctx.bot, chat.id, user.id)


async def _remember_group_game_invitation(update: Update, mode: str) -> None:
    chat, user, query = update.effective_chat, update.effective_user, update.callback_query
    if not chat or not user or not query or chat.type not in ("group", "supergroup"):
        return
    parts = (query.data or "").split(":")
    if not parts or parts[-1] != "join":
        return
    if mode == "wordle":
        game = wordle.games.get(chat.id)
        if not game and len(parts) >= 2:
            game = wordle.pending.get(parts[1])
        eligible = bool(game and game.group)
    else:
        game = arcade.games.get(chat.id)
        if not game and len(parts) >= 2:
            game = arcade.pending.get(parts[1])
        eligible = bool(game and game.group and game.mode in {"memory", "reaction"})
    if eligible and game.owner != user.id and user.id not in game.players:
        await db.remember_pending_referral(user.id, game.owner, chat.id)


async def wordle_callback(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    data = query.data or ""
    user = query.from_user
    menu_action = data in ("wdl:open", "wdl:solo") or data.startswith(("wdl:menu:", "wdl:mode:"))
    action = data.rsplit(":", 1)[-1]
    if action == "join":
        await _remember_group_game_invitation(update, "wordle")
    non_game_actions = {"finish", "mine", "scores", "prev", "nextpage", "backscore"}
    if (menu_action or action not in non_game_actions) and not await _ensure_channel_member(update, ctx):
        return
    if menu_action and _maintenance(ctx):
        await query.answer("🛠 ربات موقتاً در حالت نگهداری است.", show_alert=True)
        return
    if not menu_action:
        if data.endswith((":start", ":replay")) and update.effective_chat and _is_game_running(update.effective_chat.id):
            await query.answer("بازی دیگری در این گفتگو فعال است.")
            return
        if data.rsplit(":", 1)[-1] == "join":
            await db.get_or_create_player(user.id, getattr(user, "username", "") or "",
                                          getattr(user, "first_name", "") or "")
        await wordle.callback(query)
        return
    chat, user = update.effective_chat, query.from_user
    group = _is_group(update)
    if not chat or not query.message or chat.type not in ("private", "group", "supergroup"):
        await query.answer("این گزینه در دسترس نیست.")
        return
    if wordle.is_active(chat.id) or _is_game_running(chat.id):
        await query.answer("بازی دیگری فعال است.")
        return
    parts = data.split(":")
    if data.startswith(("wdl:menu:", "wdl:mode:")):
        if len(parts) not in (3, 4) or parts[2] != str(user.id):
            await query.answer("این منو برای بازیکن دیگری است.")
            return
    elif group:
        session = engine.sessions.get(chat.id)
        if session and session.phase == GamePhase.IDLE and session.keyboard_owner and session.keyboard_owner != user.id:
            await query.answer("فقط سازنده منو می‌تواند شروع کند.")
            return
    await query.answer()
    mid = query.message.message_id
    if data in ("wdl:open", "wdl:solo") or data.startswith("wdl:menu:"):
        await _show_wordle_modes(ctx.bot, chat.id, user.id, mid)
        return
    if len(parts) != 4 or parts[3] not in ("solo", "multi"):
        return
    if parts[3] == "multi" and not group:
        keyboard = InlineKeyboardMarkup([
            [InlineKeyboardButton("➕ انتخاب گروه", url=f"https://t.me/{ctx.bot.username}?startgroup=wordle", style="primary")],
            [InlineKeyboardButton("🔙 بازگشت", callback_data=f"wdl:menu:{user.id}")],
        ])
        text = "👥 <b>وردل چندنفره</b>\n\nیک گروه انتخاب کنید تا منوی وردل در آن باز شود."
        await _edit_status(query, text, keyboard)
        return
    await wordle.open(ctx.bot, chat.id, user.id, _display_name(user), parts[3] == "multi", mid)


async def arcade_callback(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    chat, user = update.effective_chat, query.from_user
    if not chat or not query.message or chat.type not in ("private", "group", "supergroup"):
        await query.answer("این گزینه در دسترس نیست.")
        return
    data = query.data or ""
    if data.rsplit(":", 1)[-1] == "join":
        await _remember_group_game_invitation(update, "arcade")
    if data.rsplit(":", 1)[-1] != "stop" and not await _ensure_channel_member(update, ctx):
        return
    session = engine.sessions.get(chat.id)
    can_start = not wordle.is_active(chat.id) and not (
        session and session.phase == GamePhase.PLAYING
    )
    parts = data.split(":")
    if data.rsplit(":", 1)[-1] == "join":
        await db.get_or_create_player(user.id, getattr(user, "username", "") or "",
                                      getattr(user, "first_name", "") or "")
    if len(parts) >= 2 and parts[1] in ("open", "choose", "level") and _maintenance(ctx):
        await query.answer("🛠 ربات موقتاً در حالت نگهداری است.", show_alert=True)
        return
    if len(parts) >= 2 and parts[1] in ("open", "choose", "level"):
        if parts[1] == "open":
            await db.get_or_create_player(user.id, getattr(user, "username", "") or "",
                                          getattr(user, "first_name", "") or "")
        if not can_start or arcade.is_active(chat.id):
            await query.answer("بازی دیگری فعال است.", show_alert=True)
            return
        in_group = chat.type != "private"
        if in_group and session and session.phase == GamePhase.IDLE and session.keyboard_owner and session.keyboard_owner != user.id:
            await query.answer("این منو برای سازنده است.")
            return
        if len(parts) < 3 or parts[2] not in ARCADE_LABELS:
            await query.answer("حالت بازی پیدا نشد.")
            return
        mode = parts[2]
        uid = str(user.id)
        if parts[1] == "open" and len(parts) == 3:
            keyboard = InlineKeyboardMarkup([
                [InlineKeyboardButton("👤 تک‌نفره", callback_data=f"arc:choose:{mode}:{uid}:solo", style="primary")],
                [InlineKeyboardButton("👥 چندنفره", callback_data=f"arc:choose:{mode}:{uid}:multi")],
                [InlineKeyboardButton("🏠 منوی اصلی", callback_data="game:home")],
            ])
            await query.answer()
            await _edit_status(query, f"🎮 <b>{ARCADE_LABELS[mode]}</b>\n\nنوع بازی را انتخاب کنید.", keyboard)
            return
        if len(parts) < 5 or parts[3] != uid or parts[4] not in ("solo", "multi"):
            await query.answer("این منو برای بازیکن دیگری است.")
            return
        if parts[1] == "choose" and len(parts) == 5:
            kind = parts[4]
            await query.answer()
            if kind == "multi" and not in_group:
                keyboard = InlineKeyboardMarkup([
                    [InlineKeyboardButton("➕ انتخاب گروه", url=f"https://t.me/{ctx.bot.username}?startgroup=true")],
                    [InlineKeyboardButton("🔙 بازگشت", callback_data=f"arc:open:{mode}")],
                ])
                await _edit_status(query, "👥 ربات را به گروه اضافه کنید و /play بزنید.", keyboard)
                return
            keyboard = InlineKeyboardMarkup([
                [InlineKeyboardButton(label[0], callback_data=f"arc:level:{mode}:{uid}:{kind}:{key}")]
                for key, label in ARCADE_LEVELS.items()
            ] + [[InlineKeyboardButton("🔙 بازگشت", callback_data=f"arc:open:{mode}")]])
            await _edit_status(query, f"📊 <b>سختی {ARCADE_LABELS[mode]}</b>\n\nسطح را انتخاب کنید.", keyboard)
            return
        if parts[1] == "level" and len(parts) == 6 and parts[5] in ARCADE_LEVELS:
            kind = parts[4]
            if kind == "multi" and not in_group:
                await query.answer("بازی چندنفره در گروه اجرا می‌شود.")
                return
            await query.answer()
            await arcade.open(ctx.bot, chat.id, query.message.message_id, user.id, _display_name(user),
                              mode, kind == "multi", parts[5])
            return
        await query.answer("گزینه نامعتبر است.")
        return
    await arcade.callback(query, can_start=can_start)


def _admin_keyboard(maintenance: bool = False) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("📊 وضعیت ربات", callback_data="adm:status")],
        [InlineKeyboardButton("📣 پیام همگانی", callback_data="adm:broadcast"),
         InlineKeyboardButton("✉️ پیام به یک کاربر", callback_data="adm:dm")],
        [InlineKeyboardButton("🚩 گزارش کلمه‌ها", callback_data="adm:reports:0"),
         InlineKeyboardButton("👤 جستجوی کاربر", callback_data="adm:users")],
        [InlineKeyboardButton("🛑 توقف همه بازی‌ها", callback_data="adm:stopall_confirm")],
        [InlineKeyboardButton(
            "▶️ فعال‌کردن شروع بازی‌ها" if maintenance else "⏸ توقف شروع بازی‌های تازه",
            callback_data="adm:maintenance",
        )],
    ])


def _admin_reply_keyboard() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        [[KeyboardButton("🛠 پنل مدیریت")]],
        resize_keyboard=True,
        is_persistent=True,
        input_field_placeholder="ابزار مدیریت ربات",
    )


def _is_admin(user_id: int | None) -> bool:
    return user_id is not None and user_id in config.ADMIN_IDS


async def cmd_admin(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    user = update.effective_user
    if not user or not _is_admin(user.id):
        await update.effective_message.reply_text("⛔ این پنل فقط برای مدیر ربات است.")
        return
    if not update.effective_chat or update.effective_chat.type != "private":
        await update.effective_message.reply_text("پنل مدیریت را در گفتگوی خصوصی با ربات باز کنید.")
        return
    maintenance = _maintenance(ctx)
    stats = await db.get_bot_stats()
    await update.effective_message.reply_text(
        "🛠 <b>پنل مدیریت واژه‌لند</b>\n\n"
        f"👥 {stats['users']} کاربر  ·  🚩 {stats['open_reports']} گزارش باز\n"
        f"🎮 {'شروع بازی‌ها متوقف است' if maintenance else 'بازی‌ها فعال هستند'}",
        parse_mode=PARSE,
        reply_markup=_admin_keyboard(maintenance),
    )
    await update.effective_message.reply_text(
        "🛠 پنل مدیریت", reply_markup=_admin_reply_keyboard()
    )


async def _show_admin_reports(query, offset: int = 0, ctx=None) -> None:
    count = (await db.get_bot_stats())["open_reports"]
    offset = min(max(0, offset), max(0, count - 1))
    if ctx is not None:
        ctx.user_data["admin_report_offset"] = offset
    reports = await db.get_word_reports(limit=1, offset=offset)
    if not reports:
        text = "🚩 گزارش بازی برای بررسی وجود ندارد."
        keyboard = InlineKeyboardMarkup([[InlineKeyboardButton("🔄 تازه‌سازی", callback_data="adm:reports:0")],
                                         [InlineKeyboardButton("🔙 پنل", callback_data="adm:home")]])
    else:
        report = reports[0]
        kind_label = _REPORT_CATEGORIES.get(report.get("report_kind", ""), "مورد دیگر")
        text = (
            f"🚩 <b>گزارش {report['report_id']}</b>\n"
            f"نوع: {_escape_html(kind_label)}\n"
            f"واژه: <code>{_escape_html(report['word'])}</code>\n"
            f"توضیح: {_escape_html(report.get('details') or 'ندارد')}\n"
            f"گزارش‌دهنده: <code>{report['reporter_id']}</code>\n"
            f"گفتگو: <code>{report['chat_id']}</code>\n"
            f"بازی: <code>{_escape_html(report['game_token'])}</code>\n"
            f"گزارش {offset + 1} از {count}\n"
            f"زمان: {report['created_at']}"
        )
        navigation = []
        if offset > 0:
            navigation.append(InlineKeyboardButton("◀️ قبلی", callback_data=f"adm:reports:{offset - 1}"))
        if offset + 1 < count:
            navigation.append(InlineKeyboardButton("بعدی ▶️", callback_data=f"adm:reports:{offset + 1}"))
        rows = [
            [InlineKeyboardButton("🧰 مشکل واقعی بود", callback_data=f"adm:report:fixed:{report['report_id']}"),
             InlineKeyboardButton("✅ واژه درست است", callback_data=f"adm:report:valid:{report['report_id']}")],
        ]
        if navigation:
            rows.append(navigation)
        rows.append([InlineKeyboardButton("🔙 پنل", callback_data="adm:home")])
        keyboard = InlineKeyboardMarkup(rows)
    await _edit_status(query, text, keyboard)


async def _show_admin_user(message, user_id: int) -> None:
    stats = await db.get_player_stats(user_id)
    if not stats:
        await message.reply_text("کاربری با این شناسه در دیتابیس پیدا نشد.")
        return
    username = f"@{stats['username']}" if stats.get("username") else "ندارد"
    text = (
        "👤 <b>پرونده کاربر</b>\n\n"
        f"شناسه: <code>{user_id}</code>\n"
        f"نام: {_escape_html(stats.get('first_name') or 'بی‌نام')}\n"
        f"نام کاربری: {_escape_html(username)}\n"
        f"امتیاز: {stats.get('score', 0)}\n"
        f"سکه: {stats.get('coins', 0)}\n"
        f"بازی‌ها: {stats.get('games_played', 0)} | بردها: {stats.get('wins', 0)}"
    )
    keyboard = InlineKeyboardMarkup([
        [InlineKeyboardButton("✉️ پیام به کاربر", callback_data=f"adm:dm:{user_id}")],
    ])
    await message.reply_text(text, parse_mode=PARSE, reply_markup=keyboard)


async def _broadcast_to_users(bot, admin_id: int, text: str) -> None:
    user_ids = await db.get_user_ids()
    sent = failed = 0
    for index, user_id in enumerate(user_ids, 1):
        try:
            await bot.send_message(chat_id=user_id, text=text)
            sent += 1
        except Exception as exc:
            failed += 1
            logger.info("Broadcast delivery failed for user %s: %s", user_id, exc)
        if index % 20 == 0:
            await asyncio.sleep(1)
    try:
        await bot.send_message(admin_id, f"✅ پیام همگانی تمام شد.\nارسال‌شده: {sent}\nناموفق: {failed}")
    except Exception:
        logger.warning("Could not send broadcast summary to admin %s", admin_id)


async def admin_callback(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    user = query.from_user
    if not _is_admin(user.id):
        await query.answer("⛔ دسترسی ندارید.", show_alert=True)
        return
    if not query.message or query.message.chat.type != "private":
        await query.answer("پنل مدیریت فقط در گفتگوی خصوصی در دسترس است.", show_alert=True)
        return
    await query.answer()
    parts = (query.data or "").split(":")
    action = parts[1] if len(parts) > 1 else ""
    if action == "home":
        await _edit_status(query, "🛠 <b>پنل مدیریت واژه‌لند</b>",
                           _admin_keyboard(_maintenance(ctx)))
    elif action == "status":
        stats = await db.get_bot_stats()
        engine_games = sum(session.phase == GamePhase.PLAYING for session in engine.sessions.values())
        wordle_games = len(wordle.games) + len(wordle.pending)
        arcade_games = len(arcade.games) + len(arcade.pending)
        text = (
            "📊 <b>وضعیت ربات</b>\n\n"
            f"کاربران ثبت‌شده: {stats['users']}\n"
            f"موجودی کل سکه‌ها: {stats['coins']}\n"
            f"گزارش‌های باز: {stats['open_reports']}\n"
            f"بازی‌های فعال عادی: {engine_games}\n"
            f"بازی‌های فعال وردل: {wordle_games}\n"
            f"بازی‌های فعال آرکید: {arcade_games}\n"
            f"پذیرش بازی تازه: {'متوقف' if _maintenance(ctx) else 'فعال'}"
        )
        keyboard = InlineKeyboardMarkup([[InlineKeyboardButton("🔙 پنل", callback_data="adm:home")]])
        await _edit_status(query, text, keyboard)
    elif action == "broadcast":
        ctx.user_data["admin_state"] = "broadcast"
        await query.message.reply_text("متن پیام را بفرست. پیام برای کاربرانی ارسال می‌شود که قبلاً ربات را شروع کرده‌اند.")
    elif action == "broadcast_confirm":
        text = ctx.user_data.pop("admin_broadcast_text", "")
        ctx.user_data.pop("admin_state", None)
        if not text:
            await query.message.reply_text("متنی برای ارسال پیدا نشد؛ دوباره پیام همگانی را انتخاب کن.")
        else:
            ctx.application.create_task(_broadcast_to_users(ctx.bot, user.id, text), name="admin-broadcast")
            await query.message.reply_text("📣 ارسال همگانی در پس‌زمینه شروع شد؛ نتیجه را خصوصی می‌فرستم.")
    elif action == "broadcast_cancel":
        ctx.user_data.pop("admin_state", None)
        ctx.user_data.pop("admin_broadcast_text", None)
        await query.message.reply_text("ارسال لغو شد.")
    elif action == "users":
        ctx.user_data["admin_state"] = "user_lookup"
        await query.message.reply_text("شناسه عددی تلگرام کاربر را بفرست تا پرونده‌اش را ببینم.")
    elif action == "dm":
        if len(parts) == 3 and parts[2].isdigit():
            ctx.user_data["admin_dm_target"] = int(parts[2])
            ctx.user_data["admin_state"] = "dm_text"
            await query.message.reply_text("متن پیام خصوصی برای این کاربر را بفرست.")
        else:
            ctx.user_data["admin_state"] = "dm_target"
            await query.message.reply_text("شناسه عددی تلگرام گیرنده را بفرست.")
    elif action == "dm_confirm":
        target = ctx.user_data.pop("admin_dm_target", None)
        text = ctx.user_data.pop("admin_dm_text", "")
        ctx.user_data.pop("admin_state", None)
        if not target or not text:
            await query.message.reply_text("متن یا گیرنده پیدا نشد؛ پیام را دوباره آماده کن.")
        else:
            try:
                await ctx.bot.send_message(target, text)
            except Exception as exc:
                await query.message.reply_text(f"ارسال پیام ناموفق بود: {exc}")
            else:
                await query.message.reply_text(f"✅ پیام به کاربر {target} ارسال شد.")
    elif action == "dm_cancel":
        ctx.user_data.pop("admin_state", None)
        ctx.user_data.pop("admin_dm_target", None)
        ctx.user_data.pop("admin_dm_text", None)
        await query.message.reply_text("ارسال لغو شد.")
    elif action == "maintenance":
        enabled = not _maintenance(ctx)
        await db.set_setting("maintenance", "on" if enabled else "off")
        ctx.application.bot_data["maintenance"] = enabled
        state = "⏸ شروع بازی‌های تازه متوقف شد." if enabled else "▶️ شروع بازی‌های تازه فعال شد."
        await _edit_status(query, f"🛠 <b>پنل مدیریت واژه‌لند</b>\n\n{state}",
                           _admin_keyboard(enabled))
    elif action == "stopall_confirm":
        keyboard = InlineKeyboardMarkup([
            [InlineKeyboardButton("بله، همه را متوقف کن", callback_data="adm:stopall")],
            [InlineKeyboardButton("لغو", callback_data="adm:home")],
        ])
        await _edit_status(query, "⚠️ همه‌ی بازی‌های جاری و لابی‌ها متوقف می‌شوند. ادامه بدهم؟", keyboard)
    elif action == "stopall":
        count = 0
        for chat_id, session in list(engine.sessions.items()):
            if session.phase == GamePhase.PLAYING:
                await engine.stop_game(chat_id)
                count += 1
        count += await wordle.stop_all(ctx.bot)
        count += await arcade.stop_all(ctx.bot)
        keyboard = InlineKeyboardMarkup([[InlineKeyboardButton("🔙 پنل", callback_data="adm:home")]])
        await _edit_status(query, f"🛑 {count} بازی و لابی متوقف شد.", keyboard)
    elif action == "reports":
        offset = int(parts[2]) if len(parts) == 3 and parts[2].isdigit() else 0
        await _show_admin_reports(query, offset, ctx)
    elif action == "report" and len(parts) == 4 and parts[2] in {"fixed", "valid"} and parts[3].isdigit():
        resolved = await db.resolve_word_report(int(parts[3]), parts[2])
        await query.message.reply_text(
            "✅ نتیجه‌ی گزارش ذخیره شد." if resolved else "این گزارش قبلاً بررسی شده است."
        )
        await _show_admin_reports(query, int(ctx.user_data.get("admin_report_offset", 0)), ctx)
    elif action == "user" and len(parts) == 3 and parts[2].isdigit():
        await _show_admin_user(query.message, int(parts[2]))
    else:
        await query.message.reply_text("دستور پنل شناخته نشد.")


async def handle_admin_message(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> bool:
    user = update.effective_user
    message = update.effective_message
    if not user or not _is_admin(user.id) or not message or not update.effective_chat \
            or update.effective_chat.type != "private":
        return False
    text = (message.text or "").strip()
    if text == "🛠 پنل مدیریت":
        maintenance = _maintenance(ctx)
        stats = await db.get_bot_stats()
        await message.reply_text(
            "🛠 <b>پنل مدیریت واژه‌لند</b>\n\n"
            f"👥 {stats['users']} کاربر  ·  🚩 {stats['open_reports']} گزارش باز\n"
            f"🎮 {'شروع بازی‌ها متوقف است' if maintenance else 'بازی‌ها فعال هستند'}",
            parse_mode=PARSE,
            reply_markup=_admin_keyboard(maintenance),
        )
        return True
    state = ctx.user_data.get("admin_state")
    if not state:
        return False
    if state == "broadcast":
        if not text:
            await message.reply_text("پیام متنی بفرست.")
        elif len(text) > 4096:
            await message.reply_text("حداکثر طول پیام تلگرام ۴۰۹۶ نویسه است؛ کوتاه‌ترش کن.")
        else:
            ctx.user_data["admin_broadcast_text"] = text
            ctx.user_data["admin_state"] = "broadcast_confirm"
            keyboard = InlineKeyboardMarkup([[
                InlineKeyboardButton("📣 ارسال برای همه", callback_data="adm:broadcast_confirm"),
                InlineKeyboardButton("لغو", callback_data="adm:broadcast_cancel"),
            ]])
            await message.reply_text(f"پیش‌نمایش پیام برای {len(await db.get_user_ids())} کاربر:\n\n{text}",
                                     reply_markup=keyboard)
        return True
    if state == "user_lookup":
        if not text.isdigit() or int(text) <= 0:
            await message.reply_text("شناسه عددی معتبر بفرست.")
            return True
        ctx.user_data.pop("admin_state", None)
        await _show_admin_user(message, int(text))
        return True
    if state == "dm_target":
        if not text.isdigit() or int(text) <= 0:
            await message.reply_text("شناسه عددی معتبر بفرست.")
            return True
        ctx.user_data["admin_dm_target"] = int(text)
        ctx.user_data["admin_state"] = "dm_text"
        await message.reply_text("متن پیام خصوصی را بفرست.")
        return True
    if state == "dm_text":
        if not text:
            await message.reply_text("متن پیام را بفرست.")
            return True
        if len(text) > 4096:
            await message.reply_text("حداکثر طول پیام تلگرام ۴۰۹۶ نویسه است؛ کوتاه‌ترش کن.")
            return True
        ctx.user_data["admin_dm_text"] = text
        ctx.user_data["admin_state"] = "dm_confirm"
        target = ctx.user_data.get("admin_dm_target")
        keyboard = InlineKeyboardMarkup([[InlineKeyboardButton(
            "✉️ ارسال پیام", callback_data="adm:dm_confirm"),
            InlineKeyboardButton("لغو", callback_data="adm:dm_cancel")]])
        await message.reply_text(f"پیش‌نمایش پیام برای کاربر {target}:\n\n{text}", reply_markup=keyboard)
        return True
    return False


async def _finish_private_word_report(update: Update, ctx: ContextTypes.DEFAULT_TYPE, details: str) -> None:
    user = update.effective_user
    message = update.effective_message
    if not user or not message:
        return
    word = ctx.user_data.get("word_report_word", "")
    kind = ctx.user_data.get("word_report_kind", "other")
    if not word:
        await message.reply_text("کلمه‌ی گزارش پیدا نشد. دوباره از منوی خصوصی شروع کن.")
        return
    await db.get_or_create_player(user.id, getattr(user, "username", "") or "",
                                  getattr(user, "first_name", "") or "")
    report_id, created = await db.create_word_report(
        user.id, update.effective_chat.id, word, "private-form", kind, details[:500],
    )
    for key in ("word_report_state", "word_report_kind", "word_report_word"):
        ctx.user_data.pop(key, None)
    if created:
        notice = (
            f"🚩 گزارش واژه #{report_id}\n"
            f"نوع: {_REPORT_CATEGORIES.get(kind, 'مورد دیگر')}\n"
            f"کلمه: {word}\n"
            f"کاربر: {_display_name(user)} (ID: {user.id})\n"
            f"توضیح: {details[:500] or 'ندارد'}"
        )
        for admin_id in config.ADMIN_IDS:
            try:
                await ctx.bot.send_message(admin_id, notice)
            except TelegramError as exc:
                logger.info("Could not notify admin %s about word report: %s", admin_id, exc)
        await message.reply_text("✅ گزارش ثبت شد و برای بررسی به مدیر فرستادم.")
    else:
        await message.reply_text(f"این کلمه قبلاً گزارش شده است (گزارش #{report_id}).")


async def handle_private_word_report(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> bool:
    chat = update.effective_chat
    message = update.effective_message
    state = ctx.user_data.get("word_report_state")
    if not chat or chat.type != "private" or not message or not state:
        return False
    text = (message.text or "").strip()
    if state == "word":
        word = " ".join(text.split())
        if not word or len(word) > 100:
            await message.reply_text("کلمه را بین ۱ تا ۱۰۰ نویسه بفرست.")
            return True
        ctx.user_data["word_report_word"] = word
        ctx.user_data["word_report_state"] = "details"
        keyboard = InlineKeyboardMarkup([[
            InlineKeyboardButton("بدون توضیح", callback_data="report:skip"),
            InlineKeyboardButton("لغو", callback_data="report:cancel"),
        ]])
        await message.reply_text("اگر توضیح کوتاهی داری بفرست؛ اگر نه «بدون توضیح» را بزن.",
                                 reply_markup=keyboard)
        return True
    if state == "details":
        if len(text) > 500:
            await message.reply_text("توضیح را تا ۵۰۰ نویسه کوتاه کن.")
            return True
        await _finish_private_word_report(update, ctx, "" if text == "-" else text)
        return True
    return False


def setup_handlers(app: Application) -> None:
    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CommandHandler("play", cmd_play))
    app.add_handler(CommandHandler("done", cmd_done))
    app.add_handler(CommandHandler("rank", cmd_rank))
    app.add_handler(CommandHandler("coins", cmd_coins))
    app.add_handler(CommandHandler("admin", cmd_admin))
    app.add_handler(CommandHandler("top", cmd_top))
    app.add_handler(CommandHandler("grouptop", cmd_grouptop))
    app.add_handler(CommandHandler("help", cmd_help))
    app.add_handler(CommandHandler("wordle", cmd_wordle))
    app.add_handler(ChatMemberHandler(handle_chat_member, ChatMemberHandler.MY_CHAT_MEMBER))
    app.add_handler(CallbackQueryHandler(wordle_callback, pattern=r"^wdl:"))
    app.add_handler(CallbackQueryHandler(arcade_callback, pattern=r"^arc:"))
    app.add_handler(CallbackQueryHandler(admin_callback, pattern=r"^adm:"))
    app.add_handler(CallbackQueryHandler(channel_callback, pattern=r"^chan:"))
    app.add_handler(CallbackQueryHandler(handle_callback_query))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_message))
