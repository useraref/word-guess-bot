"""
Telegram bot handlers for the Persian word-guessing game.
Supports normal, blitz, and stealth modes.
Group-only: game only works in group chats, not private.
Shop is private-only with a menu keyboard.
"""

from __future__ import annotations

import asyncio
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
import database as db
from game_engine import engine, GamePhase, GameMode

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
    name = (user.first_name or "").strip()
    if name:
        return _escape_html(name)
    if user.username:
        return _escape_html(f"@{user.username}")
    return "بی‌نام"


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


# ── Private Chat Menu ─────────────────────────────────────

def _private_main_menu_text(user) -> str:
    return (
        f"سلام {user.first_name}! 👋\n\n"
        "🎮 <b>بازی حدس کلمه فارسی</b>\n\n"
        "⚠️ <b>بازی فقط در گروه اجرا می‌شود!</b>\n"
        "من را به گروه اضافه کنید و /play بزنید.\n\n"
        "از دکمه‌های زیر استفاده کنید:"
    )


def _private_main_menu(user_id: int) -> InlineKeyboardMarkup:
    keyboard = [
        [
            InlineKeyboardButton("📊 رتبه من", callback_data="pm_rank"),
            InlineKeyboardButton("🏆 جدول امتیازات", callback_data="pm_top"),
        ],
        [
            InlineKeyboardButton("🛒 فروشگاه آیتم", callback_data="pm_shop"),
            InlineKeyboardButton("📦 آیتم‌های من", callback_data="pm_inv"),
        ],
        [InlineKeyboardButton("📖 راهنما", callback_data="pm_help")],
    ]
    return InlineKeyboardMarkup(keyboard)


def _shop_keyboard() -> InlineKeyboardMarkup:
    keyboard = []
    for item_id, item in config.ITEMS.items():
        keyboard.append([
            InlineKeyboardButton(f"{item['name']} — {item['price']}⭐", callback_data=f"pm_s_{item_id}"),
        ])
    keyboard.append([InlineKeyboardButton("🔙 بازگشت", callback_data="pm_back")])
    return InlineKeyboardMarkup(keyboard)


def _buy_confirm_keyboard(item_id: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton("✅ خرید", callback_data=f"pm_buy_{item_id}"),
            InlineKeyboardButton("❌ انصراف", callback_data="pm_shop"),
        ]
    ])


# ── Group Keyboards ───────────────────────────────────────

def _mode_keyboard(prefix: str = "pick") -> InlineKeyboardMarkup:
    keyboard = [
        [InlineKeyboardButton("🎮 عادی", callback_data=f"{prefix}_mode_normal")],
        [InlineKeyboardButton("⚡ بلیتز برق (3x)", callback_data=f"{prefix}_mode_blitz")],
        [InlineKeyboardButton("🕵️ استتار (2x)", callback_data=f"{prefix}_mode_stealth")],
    ]
    return InlineKeyboardMarkup(keyboard)


def _difficulty_keyboard(prefix: str = "pick", mode: str = "normal") -> InlineKeyboardMarkup:
    keyboard = [
        [
            InlineKeyboardButton("🟢 آسان | 10+", callback_data=f"{prefix}_diff_easy_{mode}"),
            InlineKeyboardButton("🟡 متوسط | 20+", callback_data=f"{prefix}_diff_medium_{mode}"),
        ],
        [
            InlineKeyboardButton("🔴 سخت | 30+", callback_data=f"{prefix}_diff_hard_{mode}"),
            InlineKeyboardButton("🎲 تصادفی", callback_data=f"{prefix}_diff_random_{mode}"),
        ],
    ]
    return InlineKeyboardMarkup(keyboard)


# ── Chat Member Handler ──────────────────────────────────

async def handle_chat_member(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    result = update.chat_member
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
            f"🎮 <b>{bot_name}</b> به گروه اضافه شد!\n\n"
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
    await update.message.reply_text(_private_main_menu_text(user), parse_mode=PARSE, reply_markup=_private_main_menu(user.id))


async def cmd_play(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    if not _is_group(update):
        bot_username = ctx.bot.username
        add_url = f"https://t.me/{bot_username}?startgroup=true"
        keyboard = [[InlineKeyboardButton("➕ اضافه کردن به گروه", url=add_url)]]
        await update.message.reply_text(PRIVATE_MSG, parse_mode=PARSE, reply_markup=InlineKeyboardMarkup(keyboard))
        return
    chat_id = update.effective_chat.id
    if _is_game_running(chat_id):
        await update.message.reply_text("⚠️ <b>بازی در حال اجراست!</b>\n/done بزنید.", parse_mode=PARSE)
        return
    user = update.effective_user
    session = engine.get_or_create_session(chat_id)
    session.keyboard_owner = user.id
    await update.message.reply_text(
        f"🎯 <b>{_display_name(user)} حالت بازی را انتخاب کنید:</b>",
        parse_mode=PARSE, reply_markup=_mode_keyboard("pick"),
    )


async def cmd_done(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    user = update.effective_user
    chat_id = update.effective_chat.id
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


async def cmd_items(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    if not _is_group(update):
        return
    user = update.effective_user
    await db.get_or_create_player(user.id, user.username or "", user.first_name or "")
    inventory = await db.get_inventory(user.id)
    if not inventory:
        await update.message.reply_text("📦 آیتمی ندارید!\n🛒 در ربات /shop بزنید.", parse_mode=PARSE)
        return
    chat_id = update.effective_chat.id
    session = engine.sessions.get(chat_id)
    is_in_game = session and session.phase == GamePhase.PLAYING and user.id in session.players
    keyboard = []
    for item_id, qty in inventory.items():
        if item_id in config.ITEMS and qty > 0:
            item = config.ITEMS[item_id]
            if is_in_game:
                keyboard.append([InlineKeyboardButton(
                    f"{item['name']} × {qty} — استفاده", callback_data=f"use_{user.id}_{item_id}"
                )])
            else:
                keyboard.append([InlineKeyboardButton(
                    f"{item['name']} × {qty}", callback_data=f"info_{user.id}_{item_id}"
                )])
    if not keyboard:
        await update.message.reply_text("📦 آیتمی ندارید!", parse_mode=PARSE)
        return
    text = "📦 <b>آیتم‌های شما:</b>\n\n"
    if is_in_game:
        text += "روی آیتم کلیک کنید تا فعال شود:"
    else:
        text += "برای استفاده، ابتدا وارد بازی شوید."
    await update.message.reply_text(text, parse_mode=PARSE, reply_markup=InlineKeyboardMarkup(keyboard))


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
        f"👤 {_display_name(user)}\n"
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
        "🎯 <b>حالات بازی:</b>\n"
        "• 🎮 <b>عادی:</b> حروف به‌هم‌ریخته\n"
        "• ⚡ <b>بلیتز:</b> 10 ثانیه | 3x امتیاز\n"
        "• 🕵️ <b>استتار:</b> معما با حرف اول و جای‌خالی | 2x امتیاز\n\n"
        "👤 <b>دستورات گروه:</b>\n"
        "  /play – شروع بازی\n"
        "  /done – پایان بازی\n"
        "  /items – نمایش آیتم‌های شما\n"
        "  /rank – رتبه شما\n"
        "  /top – جدول امتیازات\n"
        "  /help – راهنما\n\n"
        "🛒 <b>آیتم‌ها:</b> در ربات از /shop دیدن کنید."
    )
    await update.message.reply_text(text, parse_mode=PARSE)


# ── Callback Handler ──────────────────────────────────────

async def handle_callback_query(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    data = query.data
    user = query.from_user
    logger.info(f"Callback: data={data}, user={user.id}")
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
        if _is_game_running(chat_id) and not _is_starter(chat_id, user.id):
            try: await query.answer("⛔ بازی در حال اجراست!", show_alert=True)
            except: pass
            return
        session = engine.get_or_create_session(chat_id)
        session.keyboard_owner = user.id
        try:
            await query.edit_message_text(text=f"🎯 <b>{_display_name(user)} حالت بازی را انتخاب کنید:</b>", parse_mode=PARSE, reply_markup=_mode_keyboard("pick"))
        except: pass
        return

    # ── pick_mode ──
    if data.startswith("pick_mode_"):
        mode = data.replace("pick_mode_", "")
        chat_id = _get_chat_id(query)
        if not chat_id: return
        chat_type = query.message.chat.type if query.message and query.message.chat else None
        if chat_type not in ("group", "supergroup"): return
        if _is_game_running(chat_id) and not _is_starter(chat_id, user.id):
            try: await query.answer("⛔ بازی در حال اجراست!", show_alert=True)
            except: pass
            return
        session = engine.sessions.get(chat_id)
        if session and session.keyboard_owner and user.id != session.keyboard_owner:
            try: await query.answer("⛔ فقط کسی که /play زده می‌تواند.", show_alert=True)
            except: pass
            return
        if session: session._pending_mode = mode
        mode_names = {"normal": "🎮 عادی", "blitz": "⚡ بلیتز برق (3x)", "stealth": "🕵️ استتار (2x)"}
        try:
            await query.edit_message_text(text=f"{mode_names.get(mode, mode)}\n\n📊 <b>سطح سختی را انتخاب کنید:</b>", parse_mode=PARSE, reply_markup=_difficulty_keyboard("pick", mode))
        except: pass
        return

    # ── pick_diff → start game ──
    if data.startswith("pick_diff_"):
        parts = data.replace("pick_diff_", "").rsplit("_", 1)
        difficulty = parts[0] if parts else "random"
        mode = parts[1] if len(parts) > 1 else "normal"
        if difficulty == "random": difficulty = None
        chat_id = _get_chat_id(query)
        if not chat_id: return
        chat_type = query.message.chat.type if query.message and query.message.chat else None
        if chat_type not in ("group", "supergroup"): return
        if _is_game_running(chat_id) and not _is_starter(chat_id, user.id):
            try: await query.answer("⛔ بازی در حال اجراست!", show_alert=True)
            except: pass
            return
        session = engine.sessions.get(chat_id)
        if session and session.keyboard_owner and user.id != session.keyboard_owner:
            try: await query.answer("⛔ فقط کسی که /play زده می‌تواند.", show_alert=True)
            except: pass
            return
        await db.get_or_create_player(user.id, user.username or "", user.first_name or "")
        success, msg = await engine.start_game(chat_id, difficulty=difficulty, started_by=user.id, mode=mode)
        if success:
            mode_icons = {"normal": "🎮", "blitz": "⚡", "stealth": "🕵️"}
            diff_names = {"easy": "🟢 آسان", "medium": "🟡 متوسط", "hard": "🔴 سخت"}
            diff_text = diff_names.get(difficulty, "🎲 تصادفی") if difficulty else "🎲 تصادفی"
            icon = mode_icons.get(mode, "🎮")
            try:
                await query.edit_message_text(text=f"✅ <b>بازی شروع شد!</b>\n{icon} حالت: {diff_text}\n\n⏳ منتظر سؤال اول...", parse_mode=PARSE)
            except Exception as e:
                logger.error(f"Failed to edit message: {e}")
        else:
            try: await query.answer(msg, show_alert=True)
            except: pass
        return

    # ── Private menu buttons ──
    if data == "pm_rank":
        await db.get_or_create_player(user.id, user.username or "", user.first_name or "")
        stats = await db.get_player_stats(user.id)
        if stats:
            rank_title = "برنزی 🥉"
            for threshold, (title, _) in sorted(config.RANK_TITLES.items()):
                if stats.get("score", 0) >= threshold: rank_title = title
            score_val = stats.get('score', 0)
            correct = stats.get('correct_answers', 0)
            total_q = stats.get('total_questions_answered', 0)
            accuracy = (correct / total_q * 100) if total_q > 0 else 0
            best = stats.get('best_streak', 0)
            games = stats.get('games_played', 0)
            try:
                rank = await db.get_player_rank(user.id)
            except Exception:
                rank = "?"
            text = (
                f"📊 <b>پروفایل شما</b>\n━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
                f"👤 {_display_name(user)}\n"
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
        try: await query.edit_message_text(text=text, parse_mode=PARSE, reply_markup=kb)
        except: pass
        return

    if data == "pm_top":
        leaderboard = await db.get_leaderboard(5)
        medals = ["🥇", "🥈", "🥉", "4️⃣", "5️⃣"]
        text = "🏆 <b>برترین‌ها</b>\n\n"
        for i, p in enumerate(leaderboard):
            medal = medals[i] if i < len(medals) else f"{i+1}."
            name = _escape_html(p.get("first_name") or "بی‌نام")
            text += f"{medal} <b>{name}</b>: {p.get('score', 0)}\n"
        if not leaderboard: text += "هنوز کسی نیست!"
        kb = InlineKeyboardMarkup([[InlineKeyboardButton("🔙 بازگشت", callback_data="pm_back")]])
        try: await query.edit_message_text(text=text, parse_mode=PARSE, reply_markup=kb)
        except: pass
        return

    if data == "pm_shop":
        logger.info(f"pm_shop clicked: {data}")
        try: await query.answer()
        except: pass
        await db.get_or_create_player(user.id, user.username or "", user.first_name or "")
        stats = await db.get_player_stats(user.id)
        score = (stats or {}).get("score", 0)
        text = f"🛒 <b>فروشگاه آیتم</b>\n━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n💰 امتیاز شما: <b>{score}</b>\n\nروی آیتم کلیک کنید:"
        try: await query.edit_message_text(text=text, parse_mode=PARSE, reply_markup=_shop_keyboard())
        except: pass
        return

    if data == "pm_inv":
        await db.get_or_create_player(user.id, user.username or "", user.first_name or "")
        inventory = await db.get_inventory(user.id)
        if not inventory:
            text = "📦 <b>آیتم‌های من</b>\n━━━━━━━━━━━━━━━━━━━━━━━━━━\n\nخالی است!"
        else:
            text = "📦 <b>آیتم‌های من</b>\n━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
            for item_id, qty in inventory.items():
                if item_id in config.ITEMS:
                    item = config.ITEMS[item_id]
                    text += f"{item['name']} × {qty}\n"
            text += "\n💡 در گروه با /items استفاده کنید."
        kb = InlineKeyboardMarkup([[InlineKeyboardButton("🔙 بازگشت", callback_data="pm_back")]])
        try: await query.edit_message_text(text=text, parse_mode=PARSE, reply_markup=kb)
        except: pass
        return

    if data == "pm_help":
        text = (
            "📖 <b>راهنمای بازی</b>\n\n"
            "🎯 حروف به‌هم‌ریخته را حدس بزنید!\n\n"
            "🎮 عادی: حالت معمولی بازی\n"
            "⚡ بلیتز: 10ثانیه | 3x\n"
            "🕵️ استتار: معما | 2x\n\n"
            "🛒 آیتم‌ها را از فروشگاه بخرید\n"
            "و در گروه با /items استفاده کنید."
        )
        kb = InlineKeyboardMarkup([[InlineKeyboardButton("🔙 بازگشت", callback_data="pm_back")]])
        try: await query.edit_message_text(text=text, parse_mode=PARSE, reply_markup=kb)
        except: pass
        return

    if data == "pm_back":
        try:
            await query.edit_message_text(text=_private_main_menu_text(user), parse_mode=PARSE, reply_markup=_private_main_menu(user.id))
        except: pass
        return

    if data.startswith("pm_s_"):
        logger.info(f"SHOP ITEM CLICK: {data}")
        item_id = data.replace("pm_s_", "")
        if item_id not in config.ITEMS:
            try: await query.answer()
            except: pass
            return
        item = config.ITEMS[item_id]
        await db.get_or_create_player(user.id, user.username or "", user.first_name or "")
        stats = await db.get_player_stats(user.id)
        score = (stats or {}).get("score", 0)
        inv = await db.get_inventory(user.id)
        owned = inv.get(item_id, 0)
        text = f"{item['name']}\n\n💡 {item['description']}\n\n💰 قیمت: <b>{item['price']}</b> امتیاز\n📦 موجودی فعلی: <b>{owned}</b>\n💰 امتیاز شما: <b>{score}</b>"
        if score >= item['price']:
            try:
                await query.edit_message_text(text=text, parse_mode=PARSE, reply_markup=_buy_confirm_keyboard(item_id))
            except Exception as e:
                logger.error(f"pm_s_ edit error: {e}")
        else:
            text += "\n\n❌ <b>امتیاز کافی ندارید!</b>"
            try: await query.edit_message_text(text=text, parse_mode=PARSE, reply_markup=_shop_keyboard())
            except: pass
        return

    if data.startswith("pm_buy_"):
        logger.info(f"BUY CLICK: {data}")
        item_id = data.replace("pm_buy_", "")
        if item_id not in config.ITEMS:
            try: await query.answer()
            except: pass
            return
        item = config.ITEMS[item_id]
        success = await db.buy_item(user.id, item_id, item["price"])
        if success:
            item_name = item["name"]
            try: await query.answer(f"✅ {item_name} خریداری شد!", show_alert=True)
            except: pass
            await db.get_or_create_player(user.id, user.username or "", user.first_name or "")
            stats = await db.get_player_stats(user.id)
            score = (stats or {}).get("score", 0)
            inv = await db.get_inventory(user.id)
            owned = inv.get(item_id, 0)
            text = f"✅ <b>{item['name']}</b> خریداری شد!\n\n📦 موجودی فعلی: <b>{owned}</b>\n💰 امتیاز باقی‌مانده: <b>{score}</b>\n\n💡 در گروه با /items استفاده کنید."
        else:
            try: await query.answer("❌ خطا!", show_alert=True)
            except: pass
            text = "❌ خطا در خرید!"
        try: await query.edit_message_text(text=text, parse_mode=PARSE, reply_markup=_shop_keyboard())
        except: pass
        return

    # ── Item use buttons (group /items) ──
    if data.startswith("use_"):
        parts = data.replace("use_", "", 1).split("_", 1)
        if len(parts) != 2: return
        owner_id = int(parts[0])
        item_id = parts[1]
        if user.id != owner_id:
            try: await query.answer("⛔ شما نمی‌توانید از این آیتم استفاده کنید!", show_alert=True)
            except: pass
            return
        chat_id = _get_chat_id(query)
        if not chat_id or item_id not in config.ITEMS: return
        session = engine.sessions.get(chat_id)
        if not session or session.phase != GamePhase.PLAYING:
            try: await query.answer("⚠️ بازی فعال نیست!", show_alert=True)
            except: pass
            return
        if user.id not in session.players:
            try: await query.answer("⚠️ شما در بازی نیستید!", show_alert=True)
            except: pass
            return
        inventory = await db.get_inventory(user.id)
        if inventory.get(item_id, 0) <= 0:
            try: await query.answer("❌ آیتم تمام شده!", show_alert=True)
            except: pass
            return
        used = await db.use_item(user.id, item_id)
        if not used:
            try: await query.answer("❌ خطا!", show_alert=True)
            except: pass
            return
        player = session.players[user.id]
        item_config = config.ITEMS[item_id]
        if item_id == "shield":
            player.active_effects["shield"] = True
        elif item_id == "bomb":
            for uid, p in session.players.items():
                if uid != user.id: p.active_effects["bomb_others"] = True
        elif item_id == "hint_plus":
            if session.hint_task and not session.hint_task.done(): session.hint_task.cancel()
            session.hint_task = asyncio.create_task(engine._send_hint(chat_id, 2, session.mode == GameMode.STEALTH))
        elif item_id == "double_points":
            player.active_effects["double_points"] = True
        elif item_id == "extra_time":
            player.active_effects["extra_time"] = True
        try: await query.answer(f"✅ {item_config['name']} فعال شد!", show_alert=True)
        except: pass
        # Update keyboard
        inv = await db.get_inventory(user.id)
        new_kb = []
        for iid, qty in inv.items():
            if iid in config.ITEMS and qty > 0:
                item = config.ITEMS[iid]
                new_kb.append([InlineKeyboardButton(f"{item['name']} × {qty} — استفاده", callback_data=f"use_{iid}")])
        try:
            if new_kb:
                await query.edit_message_reply_markup(reply_markup=InlineKeyboardMarkup(new_kb))
            else:
                await query.edit_message_text("📦 آیتمی باقی نمانده!")
        except: pass
        return

    if data.startswith("info_"):
        parts = data.replace("info_", "", 1).split("_", 1)
        if len(parts) != 2: return
        owner_id = int(parts[0])
        item_id = parts[1]
        if user.id != owner_id:
            try: await query.answer("⛔", show_alert=False)
            except: pass
            return
        if item_id in config.ITEMS:
            try: await query.answer(f"💡 {config.ITEMS[item_id]['description']}", show_alert=True)
            except: pass
        return


# ── Message handler (group guesses) ───────────────────────

async def handle_message(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    if not _is_group(update): return
    chat_id = update.effective_chat.id
    user = update.effective_user
    text = update.message.text.strip()

    if text.startswith("/use_"):
        item_id = text.replace("/use_", "").strip()
        await _use_item_in_group(update, ctx, item_id)
        return

    session = engine.sessions.get(chat_id)
    if not session or session.phase != GamePhase.PLAYING: return
    if not session.current_question: return
    if session.current_question.answered_by is not None: return

    is_correct, msg, points = await engine.handle_guess(
        chat_id, user.id, user.username or "", _display_name(user), text,
    )

    # Count every answer attempt for accuracy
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
        # Wrong answer: reset streak in DB
        try:
            player = session.players.get(user.id)
            if player and player.streak == 0 and not player.active_effects.get("shield"):
                await db.reset_streak(user.id)
        except Exception as e:
            logger.error(f"Failed to reset streak: {e}")


async def _use_item_in_group(update: Update, ctx: ContextTypes.DEFAULT_TYPE, item_id: str) -> None:
    user = update.effective_user
    await db.get_or_create_player(user.id, user.username or "", user.first_name or "")
    if item_id not in config.ITEMS:
        await update.message.reply_text("❌ آیتم نامعتبر است.")
        return
    inventory = await db.get_inventory(user.id)
    if inventory.get(item_id, 0) <= 0:
        await update.message.reply_text("❌ شما این آیتم را ندارید!\nاز ربات /shop بزنید.", parse_mode=PARSE)
        return
    chat_id = update.effective_chat.id
    session = engine.sessions.get(chat_id)
    if not session or session.phase != GamePhase.PLAYING:
        await update.message.reply_text("⚠️ فقط در حالت بازی استفاده می‌شود.")
        return
    if user.id not in session.players:
        await update.message.reply_text("⚠️ شما در بازی نیستید!")
        return
    player = session.players[user.id]
    item_config = config.ITEMS[item_id]
    used = await db.use_item(user.id, item_id)
    if not used:
        await update.message.reply_text("❌ خطا در استفاده از آیتم.")
        return
    if item_id == "shield":
        player.active_effects["shield"] = True
    elif item_id == "bomb":
        for uid, p in session.players.items():
            if uid != user.id: p.active_effects["bomb_others"] = True
    elif item_id == "hint_plus":
        if session.hint_task and not session.hint_task.done(): session.hint_task.cancel()
        session.hint_task = asyncio.create_task(engine._send_hint(chat_id, 2, session.mode == GameMode.STEALTH))
    elif item_id == "double_points":
        player.active_effects["double_points"] = True
    elif item_id == "extra_time":
        player.active_effects["extra_time"] = True
    await update.message.reply_text(
        f"✅ {item_config['name']} استفاده شد!\n💡 {item_config['description']}", parse_mode=PARSE,
    )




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

def setup_handlers(app: Application) -> None:
    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CommandHandler("play", cmd_play))
    app.add_handler(CommandHandler("done", cmd_done))
    app.add_handler(CommandHandler("items", cmd_items))
    app.add_handler(CommandHandler("rank", cmd_rank))
    app.add_handler(CommandHandler("top", cmd_top))
    app.add_handler(CommandHandler("grouptop", cmd_grouptop))
    app.add_handler(CommandHandler("help", cmd_help))
    app.add_handler(ChatMemberHandler(handle_chat_member, ChatMemberHandler.CHAT_MEMBER))
    app.add_handler(CallbackQueryHandler(handle_callback_query))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_message))
