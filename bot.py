"""
Telegram bot handlers for the Persian word-guessing game.

Modes: normal, blitz, stealth, and partner (شریک).
Group-only: games run in group chats. Private chat has a small menu.
"""

from __future__ import annotations

import logging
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
from game_ui import send_rich_card, mode_menu_html, welcome_html, difficulty_html, edit_rich_card, status_html
import database as db
from game_engine import engine, GamePhase
from partner_mode import partner
from wordle_game import wordle

logger = logging.getLogger(__name__)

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
    return session is not None and session.phase == GamePhase.PLAYING


def _is_starter(chat_id: int, user_id: int) -> bool:
    session = engine.sessions.get(chat_id)
    if not session or session.phase != GamePhase.PLAYING:
        return True
    if not session.started_by:
        return True
    return user_id == session.started_by


PRIVATE_MSG = (
    "🎮 <b>این بازی فقط در گروه کار می‌کند!</b>\n\n"
    "من را به یک گروه اضافه کنید و دستور <code>/play</code> را بزنید."
)

MODE_NAMES = {
    "normal": "🎮 عادی",
    "blitz": "⚡ بلیتز برق (3x)",
    "stealth": "🕵️ استتار (2x)",
    "partner": "🤝 شریک",
}


# ── Private Chat Menu ─────────────────────────────────────

def _private_main_menu_text(user) -> str:
    return (
        f"سلام {_safe_name(user)}! 👋\n\n"
        "🎮 <b>بازی حدس کلمه فارسی</b>\n\n"
        "⚠️ <b>بازی فقط در گروه اجرا می‌شود!</b>\n"
        "من را به گروه اضافه کنید و /play بزنید.\n\n"
        "از دکمه‌های زیر استفاده کنید:"
    )


def _private_main_menu() -> InlineKeyboardMarkup:
    keyboard = [
        [
            InlineKeyboardButton("📊 رتبه من", callback_data="pm_rank", style="primary"),
            InlineKeyboardButton("🏆 جدول امتیازات", callback_data="pm_top", style="success"),
        ],
        [InlineKeyboardButton("🟩 وردل تک‌نفره", callback_data="wdl:solo", style="success")],
        [InlineKeyboardButton("📖 راهنما", callback_data="pm_help")],
    ]
    return InlineKeyboardMarkup(keyboard)


# ── Group Keyboards ───────────────────────────────────────

def _mode_keyboard(prefix: str = "pick") -> InlineKeyboardMarkup:
    keyboard = [
        [InlineKeyboardButton("🎮 عادی", callback_data=f"{prefix}_mode_normal", style="primary")],
        [InlineKeyboardButton("⚡ بلیتز برق (3x)", callback_data=f"{prefix}_mode_blitz", style="danger")],
        [InlineKeyboardButton("🕵️ استتار (2x)", callback_data=f"{prefix}_mode_stealth")],
        [InlineKeyboardButton("🤝 شریک (بازی گروهی)", callback_data=f"{prefix}_mode_partner", style="success")],
        [InlineKeyboardButton("🟩 وردل گروهی", callback_data="wdl:open", style="primary")],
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
        bot_name = result.new_chat_member.user.first_name or "بازی حدس کلمه"
        welcome_text = (
            f"🎮 <b>{_escape_html(bot_name)}</b> به گروه اضافه شد!\n\n"
            "📖 برای شروع بازی <b>/play</b> بزنید\n"
            "📖 برای راهنما <b>/help</b> بزنید"
        )
        try:
            await chat.send_message(text=welcome_text, parse_mode=PARSE)
        except Exception as e:
            logger.error(f"Failed to send welcome to {chat.id}: {e}")


# ── Commands ──────────────────────────────────────────────

async def cmd_start(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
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
        keyboard = [[InlineKeyboardButton("➕ اضافه کردن به گروه", url=add_url, style="primary")]]
        await update.message.reply_text(
            PRIVATE_MSG, parse_mode=PARSE, reply_markup=InlineKeyboardMarkup(keyboard)
        )
        return
    chat_id = update.effective_chat.id
    if _is_game_running(chat_id) or partner.is_active(chat_id):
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
    if wordle.is_active(chat_id):
        await wordle.stop(ctx.bot, chat_id, user.id)
        return

    if partner.is_active(chat_id):
        ok, msg = await partner.stop(chat_id, user.id)
        if not ok:
            await update.message.reply_text(msg)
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
    text = (
        "📖 <b>راهنمای بازی</b>\n\n"
        "🎯 <b>حالت‌های بازی:</b>\n"
        "• 🎮 <b>عادی:</b> حروف به‌هم‌ریخته را حدس بزنید\n"
        "• ⚡ <b>بلیتز:</b> ۱۰ ثانیه | 3x امتیاز\n"
        "• 🕵️ <b>استتار:</b> معما | 2x امتیاز\n"
        "• 🤝 <b>شریک:</b> بازی گروهی حرف زدن و رأی‌گیری\n\n"
        "👤 <b>دستورات گروه:</b>\n"
        "  /play – شروع بازی\n"
        "  /done – پایان بازی\n"
        "  /rank – رتبه شما\n"
        "  /top – جدول امتیازات\n"
        "  /grouptop – جدول امتیازات گروه\n"
        "  /help – راهنما"
    )
    await update.message.reply_text(text, parse_mode=PARSE)


# ── Partner callbacks ─────────────────────────────────────

async def _handle_partner_callback(query, data: str) -> bool:
    user = query.from_user
    chat_id = _get_chat_id(query)
    if not chat_id:
        return True

    if data == "pr_join":
        ok, msg = await partner.join(chat_id, user.id, _display_name(user))
        try:
            await query.answer(msg, show_alert=not ok)
        except Exception:
            pass
        return True

    if data == "pr_start":
        ok, msg = await partner.begin(chat_id, user.id)
        try:
            await query.answer(msg, show_alert=not ok)
        except Exception:
            pass
        return True

    if data.startswith("pr_v_"):
        try:
            target_id = int(data.replace("pr_v_", ""))
        except ValueError:
            await query.answer()
            return True
        ok, msg = await partner.vote(chat_id, user.id, target_id)
        try:
            await query.answer(msg, show_alert=not ok)
        except Exception:
            pass
        return True

    if data == "pr_go":
        ok, msg = await partner.submit_vote(chat_id, user.id)
        try:
            await query.answer(msg, show_alert=not ok)
        except Exception:
            pass
        return True

    return False


# ── Callback Handler ──────────────────────────────────────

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
    if update.effective_chat and wordle.is_active(update.effective_chat.id):
        await query.answer("وردل در حال اجراست.")
        return
    logger.info(f"Callback: data={data}, user={user.id}")

    # Partner mode callbacks answer themselves.
    if data.startswith("pr_"):
        await _handle_partner_callback(query, data)
        return

    # ALWAYS answer first to prevent loading spinner
    try:
        await query.answer()
    except Exception as e:
        logger.error(f"Initial answer error: {e}")

    # ── Game flow: start_flow ──
    if data == "start_flow":
        chat_id = _get_chat_id(query)
        if not chat_id:
            return
        chat_type = query.message.chat.type if query.message and query.message.chat else None
        if chat_type not in ("group", "supergroup"):
            return
        if (_is_game_running(chat_id) or partner.is_active(chat_id)) and not _is_starter(chat_id, user.id):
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
        if (_is_game_running(chat_id) or partner.is_active(chat_id)) and not _is_starter(chat_id, user.id):
            try: await query.answer("⛔ بازی در حال اجراست!", show_alert=True)
            except Exception: pass
            return
        session = engine.sessions.get(chat_id)
        if session and session.keyboard_owner and user.id != session.keyboard_owner:
            try: await query.answer("⛔ فقط کسی که /play زده می‌تواند.", show_alert=True)
            except Exception: pass
            return

        if mode == "partner":
            if partner.is_active(chat_id) or _is_game_running(chat_id):
                try: await query.answer("⛔ بازی در حال اجراست!", show_alert=True)
                except Exception: pass
                return
            try:
                await query.edit_message_text(
                    text="🤝 <b>بازی شریک</b>\n\n⏳ در حال آماده‌سازی اتاق...",
                    parse_mode=PARSE,
                )
            except Exception:
                pass
            await partner.start_join(chat_id, user.id, _display_name(user))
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

    # ── pick_diff → start game ──
    if data.startswith("pick_diff_"):
        parts = data.replace("pick_diff_", "").rsplit("_", 1)
        difficulty = parts[0] if parts else "random"
        mode = parts[1] if len(parts) > 1 else "normal"
        if difficulty == "random":
            difficulty = None
        chat_id = _get_chat_id(query)
        if not chat_id:
            return
        chat_type = query.message.chat.type if query.message and query.message.chat else None
        if chat_type not in ("group", "supergroup"):
            return
        if (_is_game_running(chat_id) or partner.is_active(chat_id)) and not _is_starter(chat_id, user.id):
            try: await query.answer("⛔ بازی در حال اجراست!", show_alert=True)
            except Exception: pass
            return
        session = engine.sessions.get(chat_id)
        if session and session.keyboard_owner and user.id != session.keyboard_owner:
            try: await query.answer("⛔ فقط کسی که /play زده می‌تواند.", show_alert=True)
            except Exception: pass
            return
        await db.get_or_create_player(user.id, user.username or "", user.first_name or "")
        success, msg = await engine.start_game(chat_id, difficulty=difficulty, started_by=user.id, mode=mode)
        if success:
            mode_icons = {"normal": "🎮", "blitz": "⚡", "stealth": "🕵️"}
            diff_names = {"easy": "🟢 آسان", "medium": "🟡 متوسط", "hard": "🔴 سخت"}
            diff_text = diff_names.get(difficulty, "🎲 تصادفی") if difficulty else "🎲 تصادفی"
            icon = mode_icons.get(mode, "🎮")
            try:
                await query.edit_message_text(
                    text=f"✅ <b>بازی شروع شد!</b>\n{icon} حالت: {diff_text}\n\n⏳ منتظر سؤال اول...",
                    parse_mode=PARSE,
                )
            except Exception as e:
                logger.error(f"Failed to edit message: {e}")
        else:
            try: await query.answer(msg, show_alert=True)
            except Exception: pass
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
        text = (
            "📖 <b>راهنمای بازی</b>\n\n"
            "🎯 حروف به‌هم‌ریخته را حدس بزنید!\n\n"
            "🎮 عادی: حالت معمولی بازی\n"
            "⚡ بلیتز: ۱۰ ثانیه | 3x\n"
            "🕵️ استتار: معما | 2x\n"
            "🤝 شریک: بازی گروهی حرف زدن و رأی‌گیری\n\n"
            "برای شروع، ربات را به گروه اضافه کنید و /play بزنید."
        )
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


# ── Message handler (group guesses and partner clues) ─────

async def handle_message(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    if not _is_group(update):
        return
    chat_id = update.effective_chat.id
    user = update.effective_user
    text = update.message.text.strip()

    # Partner mode: clue words during a turn.
    if partner.is_active(chat_id):
        handled = await partner.handle_message(chat_id, user.id, _display_name(user), text)
        if handled:
            return

    session = engine.sessions.get(chat_id)
    if not session or session.phase != GamePhase.PLAYING:
        return
    question = session.current_question
    if not question or question.answered_by is not None:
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

async def cmd_wordle(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    chat, user = update.effective_chat, update.effective_user
    if not chat or not user or chat.type not in ("private", "group", "supergroup"):
        return
    if wordle.is_active(chat.id):
        return
    if _is_game_running(chat.id) or partner.is_active(chat.id):
        await update.message.reply_text("بازی دیگری در این گروه فعال است.")
        return
    await wordle.open(ctx.bot, chat.id, user.id, _display_name(user), _is_group(update))


async def wordle_callback(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if query.data not in ("wdl:open", "wdl:solo"):
        await wordle.callback(query)
        return
    chat, user = update.effective_chat, query.from_user
    group = _is_group(update)
    if not chat or not query.message or (query.data == "wdl:solo" and chat.type != "private"):
        await query.answer("این گزینه در دسترس نیست.")
        return
    if wordle.is_active(chat.id) or _is_game_running(chat.id) or partner.is_active(chat.id):
        await query.answer("بازی دیگری فعال است.")
        return
    session = engine.sessions.get(chat.id)
    if group and session and session.keyboard_owner and session.keyboard_owner != user.id:
        await query.answer("فقط سازنده منو می‌تواند شروع کند.")
        return
    await query.answer()
    await wordle.open(ctx.bot, chat.id, user.id, _display_name(user), group, query.message.message_id)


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
    app.add_handler(CallbackQueryHandler(handle_callback_query))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_message))
