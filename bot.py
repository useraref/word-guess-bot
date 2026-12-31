"""
Telegram bot handlers for the Persian word-guessing game.

Modes: normal, blitz, stealth, and Wordle.
Group-only: games run in group chats. Private chat has a small menu.
"""

from __future__ import annotations

import logging
import time
from uuid import uuid4
from telegram import (
    Update,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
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

import config
from game_ui import send_rich_card, mode_menu_html, welcome_html, difficulty_html, edit_rich_card, status_html, wordle_mode_html
import database as db
from game_engine import engine, GamePhase
from wordle_game import wordle
from arcade_game import arcade, LABELS as ARCADE_LABELS, LEVELS as ARCADE_LEVELS

logger = logging.getLogger(__name__)
normal_lobbies = {}

PARSE = ParseMode.HTML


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
        [InlineKeyboardButton("⚡ واکنش سریع", callback_data="arc:open:reaction"),
         InlineKeyboardButton("🧠 حافظه", callback_data="arc:open:memory")],
        [InlineKeyboardButton("📖 راهنما", callback_data="pm_help")],
    ]
    return InlineKeyboardMarkup(keyboard)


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
        "/top – جدول جهانی\n"
        "/grouptop – جدول گروه\n"
        "/help – راهنمای بازی"
    )

async def cmd_start(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    if _is_group(update) and ctx.args == ["wordle"]:
        await cmd_wordle(update, ctx)
        return
    user = update.effective_user
    await db.get_or_create_player(user.id, user.username or "", user.first_name or "")
    if await send_rich_card(ctx.bot, update.effective_chat.id,
                            welcome_html(_display_name(user)), _private_main_menu()) is not None:
        return
    await update.message.reply_text(
        _private_main_menu_text(user), parse_mode=PARSE, reply_markup=_private_main_menu()
    )


async def cmd_play(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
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
        await arcade.stop(ctx.bot, chat_id, user.id)
        return
    if wordle.is_active(chat_id):
        await wordle.stop(ctx.bot, chat_id, user.id)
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
    if update.effective_chat and arcade.is_active(update.effective_chat.id):
        await query.answer("بازی دیگری در حال اجراست.")
        return
    if update.effective_chat and wordle.is_active(update.effective_chat.id):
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
        now = time.monotonic()
        for token, lobby in list(normal_lobbies.items()):
            if now - lobby["created"] > 120:
                normal_lobbies.pop(token, None)
        if len(normal_lobbies) >= 256:
            normal_lobbies.pop(next(iter(normal_lobbies)))
        token = uuid4().hex[:12]
        lobby = {"chat": chat_id, "message": query.message.message_id, "owner": user.id,
                 "players": {user.id: _display_name(user)}, "mode": mode,
                 "difficulty": difficulty, "created": now}
        normal_lobbies[token] = lobby
        await _show_normal_lobby(query, token, lobby)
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
    if not _is_group(update):
        return
    chat_id = update.effective_chat.id
    user = update.effective_user
    text = update.message.text.strip()

    session = engine.sessions.get(chat_id)
    if not session or session.phase != GamePhase.PLAYING:
        return
    question = session.current_question
    if not question or question.answered_by is not None:
        return
    if question.turn_user_id is not None and user.id != question.turn_user_id:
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
    else:
        # Wrong guess: reset the player's streak.
        try:
            player = session.players.get(user.id)
            if player and player.streak > 0:
                player.streak = 0
                await db.reset_streak(user.id)
        except Exception as e:
            logger.error(f"Failed to reset streak: {e}")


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
    if wordle.is_active(chat.id):
        return
    if _is_game_running(chat.id):
        await update.message.reply_text("بازی دیگری در این گروه فعال است.")
        return
    await _show_wordle_modes(ctx.bot, chat.id, user.id)


async def wordle_callback(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    data = query.data or ""
    menu_action = data in ("wdl:open", "wdl:solo") or data.startswith(("wdl:menu:", "wdl:mode:"))
    if not menu_action:
        if data.endswith((":start", ":replay")) and update.effective_chat and _is_game_running(update.effective_chat.id):
            await query.answer("بازی دیگری در این گفتگو فعال است.")
            return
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


async def _show_normal_lobby(query, token, lobby):
    players = lobby["players"]
    names = "، ".join(f'<a href="tg://user?id={uid}">{_escape_html(name)}</a>'
                      for uid, name in players.items())
    keyboard = InlineKeyboardMarkup([
        [InlineKeyboardButton("🙋 شرکت", callback_data=f"nl:{token}:join", style="primary"),
         InlineKeyboardButton("🚪 خروج", callback_data=f"nl:{token}:leave")],
        [InlineKeyboardButton("▶️ شروع", callback_data=f"nl:{token}:start", style="success"),
         InlineKeyboardButton("⏹ پایان", callback_data=f"nl:{token}:stop", style="danger")],
    ])
    await _edit_status(query, f"👥 <b>اتاق بازی</b> · {len(players)}/۶\n{names}\n\n"
                       "پس از ورود بازیکنان، سازنده شروع را بزند.", keyboard)


async def normal_lobby_callback(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    parts = (query.data or "").split(":")
    if len(parts) != 3 or not query.message:
        await query.answer("اتاق پیدا نشد.")
        return
    _, token, action = parts
    lobby = normal_lobbies.get(token)
    if (not lobby or time.monotonic() - lobby["created"] > 120
            or lobby["chat"] != query.message.chat.id or lobby["message"] != query.message.message_id):
        normal_lobbies.pop(token, None)
        await query.answer("زمان اتاق تمام شده است.")
        return
    user = query.from_user
    players = lobby["players"]
    if action == "join" and user.id not in players and len(players) < 6:
        players[user.id] = _display_name(user)
    elif action == "leave" and user.id != lobby["owner"]:
        players.pop(user.id, None)
    elif action == "stop" and user.id == lobby["owner"]:
        normal_lobbies.pop(token, None)
        await query.answer()
        await _edit_status(query, "⏹ اتاق بسته شد.", InlineKeyboardMarkup([
            [InlineKeyboardButton("🏠 منوی اصلی", callback_data="game:home")]]))
        return
    elif action == "start" and user.id == lobby["owner"] and len(players) >= 2:
        if _is_game_running(lobby["chat"]) or wordle.is_active(lobby["chat"]):
            await query.answer("بازی دیگری فعال است.")
            return
        normal_lobbies.pop(token, None)
        await query.answer()
        for uid, name in players.items():
            await db.get_or_create_player(uid, first_name=name)
        success, message = await engine.start_game(
            lobby["chat"], difficulty=lobby["difficulty"], started_by=user.id,
            mode=lobby["mode"], participants=list(players.items()),
        )
        await _edit_status(query, "✅ بازی شروع شد." if success else message, InlineKeyboardMarkup([
            [InlineKeyboardButton("🏠 منوی اصلی", callback_data="game:home")]]))
        return
    else:
        await query.answer("امکان انجام این کار وجود ندارد.")
        return
    await query.answer()
    await _show_normal_lobby(query, token, lobby)


async def arcade_callback(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    chat, user = update.effective_chat, query.from_user
    if not chat or not query.message or chat.type not in ("private", "group", "supergroup"):
        await query.answer("این گزینه در دسترس نیست.")
        return
    session = engine.sessions.get(chat.id)
    can_start = not wordle.is_active(chat.id) and not (
        session and session.phase == GamePhase.PLAYING
    )
    data = query.data or ""
    parts = data.split(":")
    if len(parts) >= 2 and parts[1] in ("open", "choose", "level"):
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


def setup_handlers(app: Application) -> None:
    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CommandHandler("play", cmd_play))
    app.add_handler(CommandHandler("done", cmd_done))
    app.add_handler(CommandHandler("rank", cmd_rank))
    app.add_handler(CommandHandler("top", cmd_top))
    app.add_handler(CommandHandler("grouptop", cmd_grouptop))
    app.add_handler(CommandHandler("help", cmd_help))
    app.add_handler(CommandHandler("wordle", cmd_wordle))
    app.add_handler(ChatMemberHandler(handle_chat_member, ChatMemberHandler.MY_CHAT_MEMBER))
    app.add_handler(CallbackQueryHandler(wordle_callback, pattern=r"^wdl:"))
    app.add_handler(CallbackQueryHandler(arcade_callback, pattern=r"^arc:"))
    app.add_handler(CallbackQueryHandler(normal_lobby_callback, pattern=r"^nl:"))
    app.add_handler(CallbackQueryHandler(handle_callback_query))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_message))
