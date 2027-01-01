"""
Word Guessing Bot – Main Entry Point

Usage:
  python main.py

Make sure to set BOT_TOKEN in your .env file or environment.
"""

import logging
import sys
import asyncio
import sqlite3

from telegram.ext import Application
from telegram.error import TelegramError
from telegram.request import HTTPXRequest
from game_ui import send_rich_card, status_html, edit_rich_card, question_rich_html

import config
import database as db
from bot import setup_handlers
from game_engine import engine
from arcade_game import arcade
from wordle_game import wordle, HINT_COST
from match_store import record_match
import history_store

# ── Logging ───────────────────────────────────────────────

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    stream=sys.stdout,
)
logger = logging.getLogger(__name__)


# ── Main ──────────────────────────────────────────────────


async def post_init(app: Application) -> None:
    """Called after the Application is initialized."""
    await db.init_db()
    app.bot_data["maintenance"] = await db.get_setting("maintenance", "off") == "on"
    if not config.REQUIRED_CHANNEL:
        logger.warning("REQUIRED_CHANNEL is empty; the channel membership gate is disabled")
    else:
        try:
            bot_member = await app.bot.get_chat_member(config.required_channel_id(), app.bot.id)
            if str(bot_member.status) not in {"administrator", "creator", "owner"}:
                logger.error(
                    "Channel gate cannot verify users: bot is not an administrator of REQUIRED_CHANNEL=%s",
                    config.REQUIRED_CHANNEL,
                )
        except TelegramError as exc:
            logger.error(
                "Channel gate setup failed for REQUIRED_CHANNEL=%s. Check the channel reference and make the bot an admin: %s",
                config.REQUIRED_CHANNEL, exc,
            )
    await history_store.initialize()
    engine.recent.attach(history_store, "words")
    wordle.recent.attach(history_store, "wordle")
    logger.info("Database initialized")

    async def send_to_chat(chat_id: int, text: str):
        try:
            message_id = await send_rich_card(app.bot, chat_id, status_html(text))
            if message_id is not None:
                return message_id
            msg = await app.bot.send_message(chat_id=chat_id, text=text, parse_mode="HTML")
            return msg.message_id
        except Exception as e:
            logger.error(f"Failed to send message to {chat_id}: {e}")
            try:
                msg = await app.bot.send_message(chat_id=chat_id, text=text)
                return msg.message_id
            except Exception as e2:
                logger.error(f"Fallback send also failed for {chat_id}: {e2}")
                return None

    engine.on_update = send_to_chat

    async def send_question(chat_id: int, fallback: str, rich_html: str):
        try:
            message_id = await send_rich_card(app.bot, chat_id, rich_html)
        except TelegramError as exc:
            logger.warning("Question delivery failed: %s", exc)
            message_id = None
        if message_id is None:
            return await send_to_chat(chat_id, fallback)
        return message_id

    engine.on_question = send_question

    async def update_revealed_question(chat_id, question):
        if not question.message_id:
            return
        session = engine.sessions.get(chat_id)
        if not session:
            return
        labels = {"easy": "آسان", "medium": "متوسط", "hard": "سخت"}
        html = question_rich_html(question, question.question_number, session.total_questions,
                                  labels.get(question.difficulty, ""))
        try:
            if await edit_rich_card(app.bot, chat_id, question.message_id, html, None):
                return
            text = question.revealed_fallback()
            await app.bot.edit_message_text(text, chat_id=chat_id, message_id=question.message_id,
                                            parse_mode="HTML")
        except Exception as exc:
            logger.warning("Could not update revealed letters: %s", exc)

    engine.on_reveal = update_revealed_question

    async def send_finished(chat_id, text):
        from telegram import InlineKeyboardButton, InlineKeyboardMarkup
        keyboard = InlineKeyboardMarkup([[InlineKeyboardButton("🏠 منوی اصلی", callback_data="game:home")]])
        try:
            if await send_rich_card(app.bot, chat_id, status_html(text), keyboard) is None:
                await app.bot.send_message(chat_id, text, parse_mode="HTML", reply_markup=keyboard)
        except TelegramError as exc:
            logger.warning("Final message delivery failed: %s", exc)

    engine.on_finished = send_finished

    async def on_game_end(chat_id: int, player_ids: list[int]) -> None:
        await db.increment_games_played_bulk(player_ids)
        await db.increment_group_games_played(chat_id, player_ids)
        logger.info(f"Game ended in {chat_id}: {len(player_ids)} players recorded")

    engine.on_game_end = on_game_end

    async def save_completed_match(kind, game) -> None:
        for attempt in range(3):
            try:
                await record_match(f"{kind}:{game.token}", game.chat_id, game.players, game.scores)
                return
            except sqlite3.OperationalError:
                if attempt == 2:
                    raise
                await asyncio.sleep(0.2 * (2 ** attempt))

    async def record_arcade(game) -> None:
        await save_completed_match("arcade", game)

    arcade.on_complete = record_arcade

    async def record_wordle(game) -> None:
        await save_completed_match("wordle", game)

    wordle.on_complete = record_wordle

    async def buy_wordle_hint(game, user_id: int) -> bool:
        player_name = game.players.get(user_id, "بازیکن")
        await db.get_or_create_player(user_id, "", player_name)
        paid, _ = await db.spend_coins(user_id, HINT_COST)
        return paid

    wordle.on_hint = buy_wordle_hint

    async def reward_first_time_join(owner_id: int, joined_id: int, owner_name: str,
                                     joined_name: str, mode: str, chat_id: int) -> None:
        await db.get_or_create_player(owner_id, "", owner_name)
        await db.get_or_create_player(joined_id, "", joined_name)
        rewarded = await db.claim_referral_reward(
            owner_id, joined_id, mode, chat_id, owner_name, joined_name,
        )
        if not rewarded:
            return
        try:
            await app.bot.send_message(
                owner_id,
                f"🎁 {joined_name} که اولین بازی‌اش بود به بازی تو پیوست؛ ۱۰ سکه جایزه گرفتی!",
            )
        except TelegramError as exc:
            logger.info("Referral reward recorded but owner DM failed (%s): %s", owner_id, exc)
            try:
                await app.bot.send_message(
                    chat_id,
                    f"🎁 {owner_name} برای پیوستن بازیکن تازه ۱۰ سکه جایزه گرفت. برای دریافت پیام خصوصی، یک‌بار ربات را /start کن.",
                )
            except TelegramError:
                logger.info("Could not show referral fallback in chat %s", chat_id)

    async def reward_wordle_join(game, joined_id: int) -> None:
        if game.group:
            await reward_first_time_join(
                game.owner, joined_id, game.players.get(game.owner, "سازنده"),
                game.players.get(joined_id, "بازیکن"), "wordle", game.chat_id,
            )

    async def reward_arcade_join(game, joined_id: int) -> None:
        if game.group and game.mode in {"memory", "reaction"}:
            await reward_first_time_join(
                game.owner, joined_id, game.players.get(game.owner, "سازنده"),
                game.players.get(joined_id, "بازیکن"), game.mode, game.chat_id,
            )

    wordle.on_join = reward_wordle_join
    arcade.on_join = reward_arcade_join

    try:
        from telegram import BotCommand, BotCommandScopeAllGroupChats, BotCommandScopeAllPrivateChats
        group_commands = [
            BotCommand("play", "شروع رقابت گروهی"),
            BotCommand("wordle", "بازی وردل فارسی"),
            BotCommand("done", "پایان بازی"),
            BotCommand("rank", "رتبه شما"),
            BotCommand("top", "جدول امتیازات"),
            BotCommand("grouptop", "جدول امتیازات گروه"),
            BotCommand("help", "راهنما"),
        ]
        private_commands = [
            BotCommand("start", "منوی واژه‌لند"),
            BotCommand("wordle", "بازی وردل فارسی"),
            BotCommand("coins", "موجودی سکه"),
            BotCommand("done", "پایان بازی"),
        ]
        await app.bot.set_my_commands(private_commands, scope=BotCommandScopeAllPrivateChats())
        await app.bot.set_my_commands(group_commands, scope=BotCommandScopeAllGroupChats())
        await app.bot.set_my_commands(group_commands)
        logger.info("Bot commands set for all scopes")
    except Exception as e:
        logger.error(f"Failed to set bot commands: {e}")

    me = await app.bot.get_me()
    logger.info(f"Bot started: @{me.username}")


async def post_shutdown(app: Application) -> None:
    await db.close()
    logger.info("Bot shutting down...")


def main() -> None:
    if not config.BOT_TOKEN:
        logger.error("BOT_TOKEN is not set! Please set it in .env or environment.")
        sys.exit(1)

    builder = Application.builder().token(config.BOT_TOKEN)

    if config.PROXY_URL:
        try:
            config.validate_proxy_url(config.PROXY_URL)
        except ValueError as exc:
            logger.error("%s", exc)
            sys.exit(1)
        logger.info("Using proxy")
        request = HTTPXRequest(proxy=config.PROXY_URL)
        polling_request = HTTPXRequest(proxy=config.PROXY_URL)
        builder = builder.request(request).get_updates_request(polling_request)

    app = (
        builder
        .post_init(post_init)
        .post_shutdown(post_shutdown)
        .build()
    )

    setup_handlers(app)

    logger.info("Starting bot polling...")
    app.run_polling(
        drop_pending_updates=False,
        allowed_updates=[
            "message",
            "callback_query",
            "my_chat_member",
        ],
    )


if __name__ == "__main__":
    main()
