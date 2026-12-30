"""Single-message Persian Wordle for private chats and rotating group games."""

import asyncio
import logging
import random
from collections import Counter
from dataclasses import dataclass, field
from html import escape
from uuid import uuid4

from telegram import InlineKeyboardButton as Button, InlineKeyboardMarkup as Keyboard
from telegram.error import BadRequest, TelegramError

from game_ui import send_rich_card, edit_rich_card, status_html
from word_db import normalise_word
from wordle_words import ALPHABET, WORDS, SOLO_TARGETS, GROUP_TARGETS
from recent_words import RecentWords

MAX_GUESSES = 6
MIN_PLAYERS = 2
MAX_PLAYERS = 6
TILES = {"correct": "🟩", "present": "🟨", "absent": "⬛"}
logger = logging.getLogger(__name__)


def evaluate(target: str, guess: str) -> tuple[str, ...]:
    """Score exact positions first, then consume remaining letters once."""
    if len(target) != len(guess):
        raise ValueError("Words must have equal length")
    result = ["absent"] * len(target)
    remaining = Counter()
    for i, (wanted, given) in enumerate(zip(target, guess)):
        if wanted == given:
            result[i] = "correct"
        else:
            remaining[wanted] += 1
    for i, given in enumerate(guess):
        if result[i] != "correct" and remaining[given] > 0:
            result[i] = "present"
            remaining[given] -= 1
    return tuple(result)


@dataclass
class WordleGame:
    chat_id: int
    owner: int
    group: bool
    players: dict[int, str] = field(default_factory=dict)
    token: str = field(default_factory=lambda: uuid4().hex[:10])
    message_id: int = 0
    rich: bool = False
    phase: str = "lobby"
    target: str = ""
    guesses: list = field(default_factory=list)
    draft: str = ""
    invalid_draft: bool = False
    draft_task: asyncio.Task | None = None
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)

    @property
    def turn(self) -> int:
        players = list(self.players)
        return players[len(self.guesses) % len(players)]

    def mention(self, uid: int) -> str:
        return f'<a href="tg://user?id={uid}">{escape(self.players[uid])}</a>'

    def render(self) -> str:
        if self.phase == "stopped" and not self.target:
            return "🟩 <b>وردل</b>\n⏹ بازی متوقف شد."
        if self.phase == "lobby":
            names = "، ".join(self.mention(uid) for uid in self.players)
            return (
                "🟩 <b>وردل گروهی</b>\n"
                "━━━━━━━━━━━━\n"
                f"👥 بازیکنان {len(self.players)}/{MAX_PLAYERS}\n{names}\n\n"
                "با دکمه شرکت وارد شوید. شروع بازی با سازنده است."
            )
        title = "وردل گروهی" if self.group else "وردل تک‌نفره"
        lines = [f"🟩 <b>{title}</b>", f"🔤 {len(self.target)} حرف · حدس {len(self.guesses)}/{MAX_GUESSES}", ""]
        for uid, word, result in self.guesses:
            tiles = " · ".join(f"{TILES[cell]} <b>{escape(letter)}</b>"
                               for letter, cell in zip(word, result))
            who = f" · {self.mention(uid)}" if self.group else ""
            lines.append(f"\u200f{tiles}{who}")
        if self.phase == "play":
            if self.invalid_draft:
                lines.append(" ".join("🟥" for _ in self.target))
            for _ in range(MAX_GUESSES - len(self.guesses) - int(self.invalid_draft)):
                lines.append(" ".join("⬜" for _ in self.target))
            lines.append("")
            if self.group:
                lines.append(f"👉 نوبت {self.mention(self.turn)}")
            lines.append(f"✍️ کلمه فعلی · <code>{escape(self.draft) or '…'}</code>")
            if self.invalid_draft:
                lines.append("🟥 واژه در واژه‌نامه پیدا نشد. کلمه را اصلاح کنید؛ حدسی مصرف نشد.")
            lines.append("حروف را بزنید و کلمه را ثبت کنید.")
            lines.append("🟩 جای درست · 🟨 جای دیگر · ⬛ در کلمه نیست")
        elif self.phase == "stopped":
            lines.extend(["", "⏹ بازی متوقف شد."])
            if self.target:
                lines.append(f"🔐 پاسخ · <b>{escape(self.target)}</b>")
        else:
            won = bool(self.guesses and self.guesses[-1][1] == self.target)
            lines.extend(["", "🏆 <b>کلمه پیدا شد!</b>" if won else "🏁 <b>بازی پایان یافت.</b>",
                          f"🔐 پاسخ · <b>{escape(self.target)}</b>"])
            if won and self.group:
                lines.append(f"🎉 حدس آخر · {self.mention(self.guesses[-1][0])}")
        return "\n".join(lines)

    def keyboard(self) -> Keyboard | None:
        def button(label, action, style=None):
            return Button(label, callback_data=f"wdl:{self.token}:{action}", style=style)

        if self.phase == "lobby":
            return Keyboard([[button("🙋 شرکت", "join", "primary"), button("🚪 خروج", "leave")],
                             [button("▶️ شروع بازی", "start", "success")]])
        if self.phase != "play":
            return None
        rows = [[button(letter, f"l{index}") for index, letter in
                 enumerate(ALPHABET[start:start + 7], start)]
                for start in range(0, len(ALPHABET), 7)]
        rows.append([button("⌫", "back"), button("پاک کردن", "clear"),
                     button("✅ ثبت کلمه", "submit", "success")])
        return Keyboard(rows)


class WordleManager:
    def __init__(self):
        self.games: dict[int, WordleGame] = {}
        self.recent = RecentWords()
        self.open_lock = asyncio.Lock()

    def is_active(self, chat_id: int) -> bool:
        return chat_id in self.games

    def _start(self, game: WordleGame):
        pool = GROUP_TARGETS if game.group else SOLO_TARGETS
        recent = self.recent.get(game.chat_id)
        fresh = [word for word in pool if word not in recent]
        game.target = random.choice(fresh or pool)
        self.recent.remember(game.chat_id, game.target)
        game.phase = "play"

    async def open(self, bot, chat_id: int, uid: int, name: str, group: bool,
                   message_id: int = 0):
        async with self.open_lock:
            if self.is_active(chat_id):
                return
            game = WordleGame(chat_id, uid, group, players={uid: name})
            if not group:
                self._start(game)
            self.games[chat_id] = game
            try:
                if message_id:
                    game.message_id = message_id
                    game.rich = await edit_rich_card(bot, chat_id, message_id,
                                                     status_html(game.render()), game.keyboard())
                    if not game.rich:
                        await bot.edit_message_text(game.render(), chat_id=chat_id,
                                                    message_id=message_id, parse_mode="HTML",
                                                    reply_markup=game.keyboard())
                else:
                    mid = await send_rich_card(bot, chat_id, status_html(game.render()), game.keyboard())
                    game.rich = mid is not None
                    if mid is None:
                        msg = await bot.send_message(chat_id, game.render(), parse_mode="HTML",
                                                     reply_markup=game.keyboard())
                        mid = msg.message_id
                    game.message_id = mid
            except Exception:
                self.games.pop(chat_id, None)
                raise

    async def _edit(self, bot, game: WordleGame):
        text, keyboard = game.render(), game.keyboard()
        if game.rich:
            if await edit_rich_card(bot, game.chat_id, game.message_id, status_html(text), keyboard):
                return
            game.rich = False
        try:
            await bot.edit_message_text(text, chat_id=game.chat_id, message_id=game.message_id,
                                        parse_mode="HTML", reply_markup=keyboard)
        except BadRequest as exc:
            if "message is not modified" not in str(exc).lower():
                raise

    def _cancel_draft_edit(self, game: WordleGame):
        if game.draft_task and not game.draft_task.done():
            game.draft_task.cancel()
        game.draft_task = None

    def _queue_draft_edit(self, bot, game: WordleGame):
        self._cancel_draft_edit(game)

        async def flush():
            try:
                await asyncio.sleep(0.7)
                async with game.lock:
                    if self.games.get(game.chat_id) is game and game.phase == "play":
                        await self._edit(bot, game)
            except asyncio.CancelledError:
                pass
            except TelegramError as exc:
                logger.warning("Wordle draft edit failed: %s", exc)

        game.draft_task = asyncio.create_task(flush())

    async def callback(self, query):
        message = query.message
        if not message:
            await query.answer("پیام بازی پیدا نشد.")
            return
        game = self.games.get(message.chat.id)
        parts = (query.data or "").split(":")
        if not game or len(parts) != 3 or parts[1] != game.token or message.message_id != game.message_id:
            await query.answer("این بازی دیگر فعال نیست.")
            return
        uid, action = query.from_user.id, parts[2]
        async with game.lock:
            if self.games.get(game.chat_id) is not game:
                await query.answer("بازی پایان یافته است.")
                return
            note = ""
            if game.phase == "lobby":
                if action == "join":
                    if uid in game.players:
                        note = "قبلاً وارد شده‌اید."
                    elif len(game.players) >= MAX_PLAYERS:
                        note = "ظرفیت تکمیل است."
                    else:
                        game.players[uid] = query.from_user.first_name or "بازیکن"
                elif action == "leave":
                    if uid == game.owner:
                        note = "سازنده با /done بازی را متوقف می‌کند."
                    else:
                        game.players.pop(uid, None)
                elif action == "start":
                    if uid != game.owner:
                        note = "فقط سازنده می‌تواند شروع کند."
                    elif len(game.players) < MIN_PLAYERS:
                        note = "حداقل دو بازیکن لازم است."
                    else:
                        self._start(game)
                else:
                    note = "دکمه نامعتبر است."
            elif game.phase == "play":
                if uid != game.turn:
                    note = "اکنون نوبت شما نیست."
                elif action.startswith("l") and action[1:].isdigit():
                    index = int(action[1:])
                    if index >= len(ALPHABET):
                        note = "حرف نامعتبر است."
                    elif len(game.draft) < len(game.target):
                        game.invalid_draft = False
                        game.draft += ALPHABET[index]
                    else:
                        note = "کلمه کامل است."
                elif action == "back":
                    game.invalid_draft = False
                    game.draft = game.draft[:-1]
                elif action == "clear":
                    game.invalid_draft = False
                    game.draft = ""
                elif action == "submit":
                    word = normalise_word(game.draft)
                    if len(word) != len(game.target):
                        note = "تعداد حروف کامل نیست."
                    elif word not in WORDS:
                        game.invalid_draft = True
                    elif any(previous == word for _, previous, _ in game.guesses):
                        note = "این کلمه قبلاً ثبت شده است."
                    else:
                        game.invalid_draft = False
                        game.guesses.append((uid, word, evaluate(game.target, word)))
                        game.draft = ""
                        if word == game.target or len(game.guesses) >= MAX_GUESSES:
                            game.phase = "end"
                else:
                    note = "دکمه نامعتبر است."
            else:
                note = "بازی پایان یافته است."
            draft_action = action in ("back", "clear") or (action.startswith("l") and action[1:].isdigit())
            if game.phase == "play" and draft_action and not note:
                await query.answer(game.draft or "پاک شد")
                self._queue_draft_edit(query.get_bot(), game)
            else:
                await query.answer(note or None)
                if not note:
                    self._cancel_draft_edit(game)
                    await self._edit(query.get_bot(), game)
            if game.phase == "end":
                self.games.pop(game.chat_id, None)

    async def stop(self, bot, chat_id: int, uid: int) -> bool:
        game = self.games.get(chat_id)
        if not game or uid != game.owner:
            return False
        async with game.lock:
            self._cancel_draft_edit(game)
            game.phase = "stopped"
            await self._edit(bot, game)
            self.games.pop(chat_id, None)
        return True


wordle = WordleManager()
