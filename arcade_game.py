"""Reaction and memory games using a single editable Telegram message."""
import asyncio
import logging
import time
from random import SystemRandom
from collections import OrderedDict
from dataclasses import dataclass, field
from html import escape
from uuid import uuid4

from telegram import InlineKeyboardMarkup as Keyboard
from telegram.error import BadRequest, TelegramError

from game_ui import edit_rich_card, status_html
from telegram_compat import button as Button

logger = logging.getLogger(__name__)
SYMBOLS = ("🍎", "🌙", "⭐", "🐱", "🍋", "💎", "🎈", "🌵",
           "🍇", "🐶", "🚀", "🎲", "🍉", "🦊", "🎯", "🌻")
LABELS = {"reaction": "واکنش سریع", "memory": "حافظه"}
LEVELS = {
    "easy": ("آسان", 6, 5, 3, 8, 20),
    "medium": ("متوسط", 8, 4, 4, 7, 18),
    "hard": ("سخت", 12, 3.5, 5, 6, 16),
    "expert": ("فوق‌سخت", 16, 2.8, 6, 5, 14),
}
MAX_PLAYERS = 6
ROUNDS = 5
SECURE_RANDOM = SystemRandom()


@dataclass
class ArcadeGame:
    chat_id: int
    message_id: int
    owner: int
    mode: str
    group: bool
    players: dict[int, str]
    difficulty: str = "medium"
    token: str = field(default_factory=lambda: uuid4().hex)
    phase: str = "lobby"
    round: int = 0
    turn_index: int = 0
    scores: dict[int, int] = field(default_factory=dict)
    sequence: list[str] = field(default_factory=list)
    choices: list[str] = field(default_factory=list)
    progress: dict[int, int] = field(default_factory=dict)
    finished: set[int] = field(default_factory=set)
    result: str = ""
    timer: asyncio.Task | None = None
    deadline: float | None = None
    opened_at: float | None = None
    processed_actions: set[tuple[int, str]] = field(default_factory=set)
    score_saved: bool = False
    response_started: dict[int, float] = field(default_factory=dict)
    reaction_place: int = 0
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)

    def mention(self, uid):
        return f'<a href="tg://user?id={uid}">{escape(self.players[uid])}</a>'

    @property
    def turn_user(self):
        order = list(self.players)
        return order[(self.round - 1 + self.turn_index) % len(order)] if order else None

    def render(self):
        lines = [f"🎮 <b>واژه‌لند · {LABELS[self.mode]}</b>",
                 f"📊 {LEVELS[self.difficulty][0]}"]
        if self.phase == "lobby":
            lines += [f"👥 بازیکنان {len(self.players)}/{MAX_PLAYERS}",
                      "، ".join(self.mention(uid) for uid in self.players),
                      f"🔁 {ROUNDS} دور", "برای ورود شرکت را بزنید. شروع با سازنده است."]
        else:
            lines.append(f"🔁 دور {self.round}/{ROUNDS}")
            if self.phase == "between":
                lines.append(self.result)
            if self.group:
                lines.append("👥 " + "، ".join(self.mention(uid) for uid in self.players))
                if self.mode == "reaction" and self.phase in ("wait", "reaction"):
                    lines.append("⚡ همه‌ی بازیکنان هم‌زمان رقابت می‌کنند.")
                elif self.phase not in ("end", "stopped", "between"):
                    lines.append(f"👉 نوبت {self.mention(self.turn_user)}")
            if self.phase == "wait":
                lines.append("⏳ آماده باشید، منتظر علامت بمانید.")
            elif self.phase == "reaction":
                lines.append(f"⚡ سریع بزنید · {self.sequence[0]} · پاسخ‌ها {len(self.finished)}/{len(self.players)}")
            elif self.phase == "show":
                lines += ["🧠 ترتیب را به خاطر بسپارید.", "　".join(self.sequence)]
            elif self.phase == "memory":
                lines += ["🧠 ترتیب نمادها را وارد کنید.", f"✅ تکمیل‌شده {len(self.finished)}/{len(self.players)}"]
            elif self.phase in ("between", "between_turn"):
                lines.append(self.result)
            else:
                lines += ["🏁 بازی پایان یافت" if self.phase == "end" else "⏹ بازی متوقف شد", self.result]
            if self.phase in ("between", "end", "stopped"):
                ordered = sorted(self.players, key=lambda uid: -self.scores.get(uid, 0))
                lines += ["", "🏆 <b>امتیازها</b>"]
                visible = ordered[:3] if self.phase == "between" else ordered
                lines += [f"{i}. {self.mention(uid)} · {self.scores.get(uid, 0)}"
                          for i, uid in enumerate(visible, 1)]
        return "\n".join(line for line in lines if line is not None)

    def keyboard(self):
        def b(label, action, style=None):
            return Button(label, callback_data=f"arc:{self.token}:{action}", style=style)
        if self.phase == "lobby":
            return Keyboard([[b("🙋 شرکت", "join", "primary"), b("🚪 خروج", "leave")],
                             [b("▶️ شروع", "start", "success")], [b("⏹ پایان", "stop", "danger")]])
        if self.phase in ("end", "stopped"):
            return Keyboard([[b("🔄 بازی مجدد", "replay", "success")],
                             [Button("🏠 منوی اصلی", callback_data="game:home")]])
        rows = []
        if self.phase in ("reaction", "memory"):
            buttons = [b(symbol, f"s{i}") for i, symbol in enumerate(self.choices)]
            rows.extend(buttons[i:i + 4] for i in range(0, len(buttons), 4))
        rows.append([b("⏹ پایان", "stop", "danger")])
        return Keyboard(rows)


class ArcadeManager:
    def __init__(self):
        self.games = {}
        self.pending = {}
        self.results = OrderedDict()
        self.open_lock = asyncio.Lock()
        self.on_complete = None
        self.on_join = None

    def is_active(self, chat_id):
        return chat_id in self.games

    def _remember(self, game):
        self.results[game.token] = game
        if len(self.results) > 128:
            self.results.popitem(last=False)

    def _cancel(self, game):
        if game.timer and game.timer is not asyncio.current_task():
            game.timer.cancel()
        game.timer = None
        game.deadline = None

    async def _edit(self, bot, game):
        if await edit_rich_card(bot, game.chat_id, game.message_id, status_html(game.render()), game.keyboard()):
            return
        try:
            await bot.edit_message_text(game.render(), chat_id=game.chat_id, message_id=game.message_id,
                                        parse_mode="HTML", reply_markup=game.keyboard())
        except BadRequest as exc:
            if "message is not modified" not in str(exc).lower():
                raise

    def _later(self, bot, game, delay, expected, transition):
        self._cancel(game)
        if expected in ("reaction", "memory"):
            if game.opened_at is None:
                game.opened_at = time.monotonic()
            game.deadline = game.opened_at + delay
        async def run():
            try:
                await asyncio.sleep(delay)
                async with game.lock:
                    if game.phase != expected or (self.games.get(game.chat_id) is not game
                                                  and self.pending.get(game.token) is not game):
                        return
                    await transition(bot, game)
            except asyncio.CancelledError:
                pass
            except Exception as exc:
                logger.exception("Arcade update failed: %s", exc)
                if self.games.get(game.chat_id) is game or self.pending.get(game.token) is game:
                    game.phase = "stopped"
                    game.result = "بازی به‌دلیل خطای ارتباطی متوقف شد."
                    if self.games.get(game.chat_id) is game:
                        self.games.pop(game.chat_id, None)
                    self.pending.pop(game.token, None)
                    self._remember(game)
                    await self._try_edit(bot, game)
        game.timer = asyncio.create_task(run())

    async def open(self, bot, chat_id, message_id, uid, name, mode, group, difficulty="medium"):
        if mode not in LABELS or difficulty not in LEVELS:
            return
        async with self.open_lock:
            if self.is_active(chat_id):
                return
            game = ArcadeGame(chat_id, message_id, uid, mode, group, {uid: name}, difficulty)
            if group:
                self.pending[game.token] = game
                self._later(bot, game, 300, "lobby", self._expire)
            else:
                self.games[chat_id] = game
                self._begin_round(bot, game)
            try:
                await self._edit(bot, game)
            except Exception:
                self._cancel(game)
                self.pending.pop(game.token, None)
                self.games.pop(chat_id, None)
                raise

    async def _expire(self, bot, game):
        game.phase = "stopped"
        game.result = "زمان انتظار تمام شد."
        self.pending.pop(game.token, None)
        self._remember(game)
        await self._try_edit(bot, game)

    def _begin_round(self, bot, game):
        game.round += 1
        game.turn_index = 0
        self._begin_turn(bot, game)

    def _begin_turn(self, bot, game):
        game.progress.clear()
        game.finished.clear()
        game.response_started.clear()
        game.processed_actions.clear()
        game.reaction_place = 0
        game.result = ""
        if game.mode == "reaction":
            game.phase = "wait"
            game.choices = SECURE_RANDOM.sample(SYMBOLS, LEVELS[game.difficulty][1])
            game.sequence = [SECURE_RANDOM.choice(game.choices)]
            self._later(bot, game, SECURE_RANDOM.uniform(2, 5), "wait", self._show_reaction)
        else:
            game.phase = "show"
            _, count, _, length, show_time, _ = LEVELS[game.difficulty]
            game.choices = SECURE_RANDOM.sample(SYMBOLS, count)
            game.sequence = SECURE_RANDOM.sample(game.choices, min(length + (game.round - 1) // 2, count))
            self._later(bot, game, show_time, "show", self._show_memory)

    async def _show_reaction(self, bot, game):
        game.phase = "reaction"
        self._later(bot, game, LEVELS[game.difficulty][2], "reaction", self._round_timeout)
        game.opened_at = time.monotonic()
        game.deadline = game.opened_at + LEVELS[game.difficulty][2]
        await self._try_edit(bot, game)

    async def _show_memory(self, bot, game):
        game.phase = "memory"
        self._later(bot, game, LEVELS[game.difficulty][5], "memory", self._round_timeout)
        game.opened_at = time.monotonic()
        game.deadline = game.opened_at + LEVELS[game.difficulty][5]
        await self._try_edit(bot, game)

    async def _try_edit(self, bot, game):
        try:
            await self._edit(bot, game)
        except TelegramError as exc:
            logger.warning("Arcade message edit failed: %s", exc)

    async def _transition_failed(self, bot, game, error):
        logger.exception("Arcade transition failed: %s", error)
        game.phase = "stopped"
        game.result = "بازی به‌دلیل خطای ارتباطی متوقف شد."
        if self.games.get(game.chat_id) is game:
            self.games.pop(game.chat_id, None)
        self.pending.pop(game.token, None)
        self._remember(game)
        await self._try_edit(bot, game)

    async def _round_timeout(self, bot, game):
        if game.mode == "reaction":
            await self._finish_round(bot, game, "⏱ زمان واکنش تمام شد.")
            return
        await self._finish_turn(bot, game, "⏱ زمان نوبت تمام شد.")

    async def _finish_turn(self, bot, game, result):
        if game.group and game.turn_index + 1 < len(game.players):
            self._cancel(game)
            game.phase = "between_turn"
            game.result = result
            game.turn_index += 1
            self._later(bot, game, 2, "between_turn", self._next_turn)
            await self._try_edit(bot, game)
        else:
            await self._finish_round(bot, game, result)

    async def _next_turn(self, bot, game):
        self._begin_turn(bot, game)
        await self._try_edit(bot, game)

    async def _finish_round(self, bot, game, result):
        self._cancel(game)
        game.result = result
        if game.round >= ROUNDS:
            game.phase = "end"
            self.games.pop(game.chat_id, None)
            self._remember(game)
            await self._save_score(game)
        else:
            game.phase = "between"
            self._later(bot, game, 3, "between", self._next)
        await self._try_edit(bot, game)

    async def _save_score(self, game):
        if game.score_saved or not self.on_complete:
            return
        try:
            await self.on_complete(game)
            game.score_saved = True
        except Exception:
            logger.exception("Arcade score persistence failed")

    async def _next(self, bot, game):
        self._begin_round(bot, game)
        await self._try_edit(bot, game)

    async def callback(self, query, can_start=True):
        message = query.message
        parts = (query.data or "").split(":")
        if not message or len(parts) != 3:
            await query.answer("بازی پیدا نشد.")
            return
        token, action = parts[1:]
        game = self.games.get(message.chat.id)
        if not game or game.token != token:
            game = self.pending.get(token) or self.results.get(token)
        if not game or game.chat_id != message.chat.id or game.message_id != message.message_id:
            await query.answer("این بازی دیگر فعال نیست.")
            return
        uid, bot = query.from_user.id, query.get_bot()
        async with game.lock:
            if action == "replay" and game.phase in ("end", "stopped") and uid == game.owner:
                if not can_start or self.is_active(game.chat_id):
                    await query.answer("بازی دیگری فعال است.", show_alert=True)
                    return
                self.results.pop(game.token, None)
                await query.answer()
                await self.open(bot, game.chat_id, game.message_id, uid, game.players[uid], game.mode,
                                game.group, game.difficulty)
                return
            if self.games.get(game.chat_id) is not game and self.pending.get(token) is not game:
                await query.answer("این بازی پایان یافته است.")
                return
            note = ""
            changed = True
            if action == "stop":
                if uid != game.owner:
                    note, changed = "فقط سازنده می‌تواند پایان دهد.", False
                else:
                    self._cancel(game)
                    game.phase = "stopped"
                    self.games.pop(game.chat_id, None)
                    self.pending.pop(token, None)
                    self._remember(game)
            elif game.phase == "lobby":
                if action == "join" and uid not in game.players and len(game.players) < MAX_PLAYERS:
                    game.players[uid] = query.from_user.first_name or "بازیکن"
                    if self.on_join:
                        try:
                            await self.on_join(game, uid)
                        except Exception:
                            logger.exception("Arcade join reward failed")
                elif action == "leave" and uid != game.owner:
                    game.players.pop(uid, None)
                elif action == "start" and uid == game.owner and len(game.players) >= 2:
                    async with self.open_lock:
                        if not can_start or self.is_active(game.chat_id):
                            note, changed = "بازی دیگری فعال است.", False
                        else:
                            self.pending.pop(token, None)
                            self.games[game.chat_id] = game
                            self._begin_round(bot, game)
                else:
                    note, changed = "امکان انجام این کار وجود ندارد.", False
            elif game.phase in ("reaction", "memory") and action.startswith("s") and action[1:].isdigit():
                if game.deadline is not None and time.monotonic() >= game.deadline:
                    await query.answer("زمان این نوبت تمام شده است.")
                    return
                if (uid, action) in game.processed_actions:
                    await query.answer("این پاسخ قبلاً ثبت شده است.")
                    return
                finished_before = len(game.finished)
                index = int(action[1:])
                if (uid not in game.players or (game.group and game.mode == "memory" and uid != game.turn_user)
                        or uid in game.finished or index >= len(game.choices)):
                    note, changed = "امکان ثبت پاسخ نیست.", False
                else:
                    game.processed_actions.add((uid, action))
                    symbol = game.choices[index]
                    if uid not in game.scores:
                        game.scores[uid] = 0
                    if game.phase == "memory" and game.progress.get(uid, 0) == 0:
                        game.response_started[uid] = time.monotonic()
                    if game.phase == "reaction":
                        game.finished.add(uid)
                        if symbol == game.sequence[0]:
                            points = max(5, 50 - game.reaction_place * 10)
                            game.reaction_place += 1
                            game.scores[uid] = game.scores.get(uid, 0) + points
                            elapsed = time.monotonic() - game.opened_at if game.opened_at is not None else 0
                            note = f"درست بود! +{points} · {elapsed:.2f} ثانیه"
                        else:
                            note = "پاسخ اشتباه بود."
                        if len(game.finished) == len(game.players):
                            await query.answer(note)
                            await self._finish_round(bot, game, "✅ همه پاسخ دادند.")
                            return
                        await query.answer(note)
                        await self._try_edit(bot, game)
                        return
                    else:
                        pos = game.progress.get(uid, 0)
                        if symbol != game.sequence[pos]:
                            game.finished.add(uid)
                            note = "ترتیب اشتباه شد."
                        else:
                            game.progress[uid] = pos + 1
                            game.scores[uid] = game.scores.get(uid, 0) + 10
                            note = f"درست · {pos + 1}/{len(game.sequence)}"
                            if pos + 1 == len(game.sequence):
                                game.finished.add(uid)
                                started = game.response_started.get(uid, time.monotonic())
                                elapsed = time.monotonic() - started
                                speed_bonus = max(0, int(30 * (1 - elapsed / LEVELS[game.difficulty][5])))
                                game.scores[uid] += 20 + speed_bonus
                                note = f"درست · +{20 + speed_bonus} امتیاز · {elapsed:.1f} ثانیه"
                    if game.group and uid in game.finished:
                        await query.answer(note or None)
                        await self._finish_turn(bot, game, f"✅ نوبت {game.mention(uid)} پایان یافت.")
                        return
                    if len(game.finished) == len(game.players):
                        await query.answer(note or None)
                        await self._finish_round(bot, game, "✅ دور تمام شد.")
                        return
                    changed = game.phase == "memory" and len(game.finished) != finished_before
            else:
                note, changed = "اکنون امکان پاسخ نیست.", False
            await query.answer(note or None)
            if changed:
                await self._try_edit(bot, game)

    async def stop(self, bot, chat_id, uid):
        game = self.games.get(chat_id) or next(
            (g for g in reversed(list(self.pending.values())) if g.chat_id == chat_id and g.owner == uid), None)
        if not game or game.owner != uid:
            return False
        async with game.lock:
            self._cancel(game)
            game.phase = "stopped"
            if self.games.get(chat_id) is game:
                self.games.pop(chat_id, None)
            self.pending.pop(game.token, None)
            self._remember(game)
            await self._try_edit(bot, game)
            return True

    async def stop_all(self, bot):
        games = list({game.token: game for game in (*self.games.values(), *self.pending.values())}.values())
        for game in games:
            async with game.lock:
                self._cancel(game)
                game.phase = "stopped"
                game.result = "بازی به‌دستور مدیر متوقف شد."
                self.games.pop(game.chat_id, None)
                self.pending.pop(game.token, None)
                self._remember(game)
                await self._try_edit(bot, game)
        return len(games)


arcade = ArcadeManager()
