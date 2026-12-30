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
from game_ui import send_rich_card, status_html

import config
import database as db
from bot import setup_handlers
from game_engine import engine
from partner_mode import partner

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

    async def send_markup(chat_id: int, text: str, keyboard):
        try:
            message_id = await send_rich_card(app.bot, chat_id, status_html(text), keyboard)
            if message_id is not None:
                return message_id
            msg = await app.bot.send_message(
                chat_id=chat_id, text=text, parse_mode="HTML", reply_markup=keyboard
            )
            return msg.message_id
        except Exception as e:
            logger.error(f"Failed to send keyboard message to {chat_id}: {e}")
            return None

    async def send_dm(user_id: int, text: str) -> bool:
        try:
            if await send_rich_card(app.bot, user_id, status_html(text)) is not None:
                return True
            await app.bot.send_message(chat_id=user_id, text=text, parse_mode="HTML")
            return True
        except Exception as e:
            logger.error(f"Failed to send private message to {user_id}: {e}")
            return False

    async def on_game_end(chat_id: int, player_ids: list[int]) -> None:
        await db.increment_games_played_bulk(player_ids)
        await db.increment_group_games_played(chat_id, player_ids)
        logger.info(f"Game ended in {chat_id}: {len(player_ids)} players recorded")

        if player_ids:
            group_lb = await db.get_group_leaderboard(chat_id, 5)
            if group_lb:
                medals = ["🥇", "🥈", "🥉", "4️⃣", "5️⃣"]
                text = "🏆 <b>جدول امتیازات گروه</b>\n━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
                for i, p in enumerate(group_lb):
                    medal = medals[i] if i < len(medals) else f"{i+1}."
                    name = p.get("first_name") or "بی‌نام"
                    name = name.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
                    text += f"{medal} <b>{name}</b>: {p.get('score', 0)} امتیاز\n"
                await send_to_chat(chat_id, text)

    engine.on_game_end = on_game_end

    # Partner (شریک) mode wiring
    partner.on_update = send_to_chat
    partner.on_kb = send_markup
    partner.on_dm = send_dm
    async def save_partner_score(chat_id: int, user_id: int, points: int) -> None:
        await db.get_or_create_player(user_id)
        await db.add_score(user_id, points)
        await db.update_group_score(chat_id, user_id, points)

    partner.on_score = save_partner_score
    partner.on_game_end = on_game_end

    try:
        from telegram import BotCommand, BotCommandScopeAllGroupChats, BotCommandScopeAllPrivateChats
        group_commands = [
            BotCommand("play", "شروع بازی"),
            BotCommand("wordle", "وردل فارسی"),
            BotCommand("done", "پایان بازی"),
            BotCommand("rank", "رتبه شما"),
            BotCommand("top", "جدول امتیازات"),
            BotCommand("grouptop", "جدول امتیازات گروه"),
            BotCommand("help", "راهنما"),
        ]
        private_commands = [
            BotCommand("start", "شروع"),
            BotCommand("wordle", "وردل تک‌نفره"),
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
