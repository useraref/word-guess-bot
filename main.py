"""
Word Guessing Bot – Main Entry Point

Usage:
  python main.py

Make sure to set BOT_TOKEN in your .env file or environment.
"""

import logging
import sys

from telegram.ext import Application
from telegram.request import HTTPXRequest
from game_ui import send_rich_card, status_html, edit_rich_card, question_rich_html

import config
import database as db
from question_cards import render_question_card, question_caption
from telegram import InputMediaPhoto
from telegram.error import TelegramError
from bot import setup_handlers
from game_engine import engine
from arcade_game import arcade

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
        message_id = await send_rich_card(app.bot, chat_id, rich_html)
        if message_id is None:
            return await send_to_chat(chat_id, fallback)
        return message_id

    engine.on_question = send_question

    async def send_card_question(chat_id, question, total, level):
        try:
            image = render_question_card(question)
            message = await app.bot.send_photo(chat_id, photo=image,
                                               caption=question_caption(question, total, level),
                                               parse_mode="HTML")
            question.image_card = True
            return message.message_id
        except (TelegramError, OSError, ValueError) as exc:
            logger.warning("Could not send letter card, using text: %s", exc)
            rich = question_rich_html(question, question.question_number, total, level)
            return await send_question(chat_id, question.fallback_text, rich)

    engine.on_card_question = send_card_question

    async def update_revealed_question(chat_id, question):
        if not question.message_id:
            return
        session = engine.sessions.get(chat_id)
        if not session:
            return
        labels = {"easy": "آسان", "medium": "متوسط", "hard": "سخت"}
        if question.image_card:
            try:
                media = InputMediaPhoto(render_question_card(question),
                                        caption=question_caption(question, session.total_questions,
                                                                 labels.get(question.difficulty, "")),
                                        parse_mode="HTML")
                await app.bot.edit_message_media(media=media, chat_id=chat_id, message_id=question.message_id)
            except (TelegramError, OSError, ValueError) as exc:
                logger.warning("Could not update letter card: %s", exc)
                try:
                    await app.bot.edit_message_caption(
                        chat_id=chat_id, message_id=question.message_id, parse_mode="HTML",
                        caption=question_caption(question, session.total_questions,
                                                 labels.get(question.difficulty, ""))
                        + f"\n💡 {question.revealed_slots()}",
                    )
                except TelegramError as fallback_exc:
                    logger.warning("Could not update letter hint caption: %s", fallback_exc)
            return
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
        if await send_rich_card(app.bot, chat_id, status_html(text), keyboard) is None:
            await app.bot.send_message(chat_id, text, parse_mode="HTML", reply_markup=keyboard)

    engine.on_finished = send_finished

    async def on_game_end(chat_id: int, player_ids: list[int]) -> None:
        await db.increment_games_played_bulk(player_ids)
        await db.increment_group_games_played(chat_id, player_ids)
        logger.info(f"Game ended in {chat_id}: {len(player_ids)} players recorded")

    engine.on_game_end = on_game_end

    async def record_arcade(game) -> None:
        for uid, name in game.players.items():
            await db.get_or_create_player(uid, first_name=name)
            points = game.scores.get(uid, 0)
            if points:
                await db.add_score(uid, points)
            if game.chat_id < 0:
                await db.update_group_score(game.chat_id, uid, points, correct=points > 0)
        await db.increment_games_played_bulk(list(game.players))
        if game.chat_id < 0:
            await db.increment_group_games_played(game.chat_id, list(game.players))

    arcade.on_complete = record_arcade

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
