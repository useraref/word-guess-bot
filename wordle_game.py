"""Single-message Persian Wordle for private chats and rotating group games."""

import asyncio
import logging
import random
from collections import Counter, OrderedDict
from dataclasses import dataclass, field
from html import escape
from uuid import uuid4

from telegram import InlineKeyboardMarkup as Keyboard
from telegram.error import BadRequest, TelegramError

from game_ui import send_rich_card, edit_rich_card, status_html
from telegram_compat import button as Button
from word_db import normalise_word
from wordle_words import ALPHABET, WORDS, difficulty_targets
from daily_words import CATEGORY_BY_WORD, DAILY_WORDS, display_word
from recent_words import RecentWords

MAX_GUESSES = 6
MIN_PLAYERS = 2
MAX_PLAYERS = 6
ROUND_OPTIONS = (1, 3, 5, 10)
MAX_ROUNDS = 10
MIN_GUESSES = 3
MAX_ALLOWED_GUESSES = 10
SETUP_TIMEOUT = 120
PLAY_TIMEOUT = 300
BETWEEN_TIMEOUT = 30
DIFFICULTIES = {"easy": "آسان", "medium": "متوسط", "hard": "سخت"}
GREEN_POINTS = 10
YELLOW_POINTS = 5
SOLVE_BONUS = 50
SCORE_PAGE_SIZE = 5
HINT_COST = 15
TILES = {"correct": "🟢", "present": "🟡", "absent": "⚫"}
KEY_STYLES = {"correct": "success", "present": "primary", "absent": "danger"}
logger = logging.getLogger(__name__)


def keyboard_letter_states(guesses) -> dict[str, str]:
    """Keep the strongest known evidence for each letter."""
    priority = {"absent": 1, "present": 2, "correct": 3}
    states = {}
    for _, word, result in guesses:
        for letter, state in zip(word, result):
            if priority[state] > priority.get(states.get(letter), 0):
                states[letter] = state
    return states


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


def score_guess(result: tuple[str, ...], solved: bool = False) -> int:
    return (result.count("correct") * GREEN_POINTS
            + result.count("present") * YELLOW_POINTS
            + (SOLVE_BONUS if solved else 0))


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
    turns_used: int = 0
    rounds: int = 3
    difficulty: str = "medium"
    max_guesses: int = MAX_GUESSES
    word_length: int | None = None
    round_number: int = 1
    scores: dict[int, int] = field(default_factory=dict)
    last_result: str = ""
    score_page: int | None = None
    draft: str = ""
    invalid_draft: bool = False
    revealed_positions: set[int] = field(default_factory=set)
    hinted_users: set[int] = field(default_factory=set)
    reported_by: set[int] = field(default_factory=set)
    draft_task: asyncio.Task | None = None
    expiry_task: asyncio.Task | None = None
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)

    @property
    def turn(self) -> int:
        players = list(self.players)
        return players[(self.round_number - 1 + self.turns_used) % len(players)]

    def mention(self, uid: int) -> str:
        return f'<a href="tg://user?id={uid}">{escape(self.players[uid])}</a>'

    def ranked_scores(self) -> list[tuple[int, int, int]]:
        ordered = sorted(self.players, key=lambda uid: -self.scores.get(uid, 0))
        rows = []
        previous = None
        rank = 0
        for position, uid in enumerate(ordered, 1):
            score = self.scores.get(uid, 0)
            if score != previous:
                rank = position
            rows.append((rank, uid, score))
            previous = score
        return rows

    def standings(self, *, top: int | None = None, page: int = 0) -> list[str]:
        rows = self.ranked_scores()
        if top is not None:
            rows = rows[:top]
        else:
            start = page * SCORE_PAGE_SIZE
            rows = rows[start:start + SCORE_PAGE_SIZE]
        medals = {1: "🥇", 2: "🥈", 3: "🥉"}
        return [f"{medals.get(rank, str(rank) + '.')} {self.mention(uid)} · {score} امتیاز"
                for rank, uid, score in rows]

    @property
    def score_pages(self) -> int:
        return max(1, (len(self.players) + SCORE_PAGE_SIZE - 1) // SCORE_PAGE_SIZE)

    def render(self) -> str:
        if self.score_page is not None:
            page = min(self.score_pages - 1, max(0, self.score_page))
            return "\n".join(["🏆 <b>جدول کامل امتیازات</b>", "",
                              *self.standings(page=page), "",
                              f"📄 صفحه {page + 1} از {self.score_pages}"])
        if self.phase == "stopped" and not self.target:
            return "🟩 <b>وردل</b>\n⏹ بازی متوقف شد."
        if self.phase in ("lobby", "setup"):
            names = "، ".join(self.mention(uid) for uid in self.players)
            title = "وردل چندنفره" if self.group else "وردل تک‌نفره"
            lines = [f"🟩 <b>{title}</b>", "━━━━━━━━━━━━"]
            if self.group:
                lines.extend([f"👥 بازیکنان {len(self.players)}/{MAX_PLAYERS}", names])
            lines.extend([f"🔁 تعداد دورها · <b>{self.rounds}</b>",
                          f"📊 سختی · <b>{DIFFICULTIES[self.difficulty]}</b>",
                          f"🎯 فرصت حدس هر دور · <b>{self.max_guesses}</b>",
                          f"🔤 طول کلمه · <b>{self.word_length or 'خودکار'}</b>",
                          f"🏅 هر خانه سبز {GREEN_POINTS} امتیاز · زرد {YELLOW_POINTS} امتیاز · حل کامل +{SOLVE_BONUS}",
                          "تعداد دور را انتخاب کنید و سپس بازی را شروع کنید.",
                          "هر بازیکن در هر دور یک حدس دارد. حدس نامعتبر نوبت مصرف نمی‌کند."])
            return "\n".join(lines)
        title = "وردل گروهی" if self.group else "وردل تک‌نفره"
        lines = [f"🟩 <b>{title}</b>", f"🔁 دور {self.round_number}/{self.rounds}",
                 f"🔤 {len(self.target)} حرف"]
        if self.phase == "play":
            lines.append(f"🎯 فرصت حدس باقی‌مانده {max(0, self.max_guesses - len(self.guesses))} از {self.max_guesses}")
            if self.group:
                order = list(self.players)
                order_index = order.index(self.turn)
                shown_order = order[order_index:] + order[:order_index]
                lines.append("👥 " + "، ".join(self.mention(uid) for uid in shown_order))
                lines.append(f"🔁 حدس {min(self.max_guesses, len(self.guesses) + 1)} از {self.max_guesses}")
            if self.difficulty == "easy" and self.target in CATEGORY_BY_WORD:
                lines.append(f"🗂 دسته‌بندی · {escape(CATEGORY_BY_WORD[self.target])}")
            if self.revealed_positions:
                revealed = "  ".join(display_word(self.target[i]) if i in self.revealed_positions else "·"
                                      for i in range(len(self.target)))
                lines.append(f"💡 حرف‌های راهنما · {revealed}")
        lines.append("")
        if self.guesses:
            lines.append("🔎 <b>حدس‌ها</b>")
        for uid, word, result in self.guesses:
            if not word:
                lines.append(f"⏭ {self.mention(uid)} نوبت را رد کرد")
                continue
            circles = "".join(TILES[cell] for cell in result)
            lines.append(f"\u200f<b>{escape(display_word(word))}</b>  {circles}")
        if self.phase == "play":
            if self.invalid_draft:
                lines.append(f"\u200f<b>{escape(self.draft)}</b>  " + "🔴" * len(self.target))
            lines.append("")
            if self.group:
                lines.append(f"👉 <b>نوبت</b> {self.mention(self.turn)}")
            lines.append(f"✍️ کلمه فعلی · <code>{escape(self.draft) or '…'}</code>")
            if self.invalid_draft:
                lines.append("🟥 واژه در واژه‌نامه پیدا نشد. کلمه را اصلاح کنید؛ حدسی مصرف نشد.")
            lines.append("حروف را بزنید و کلمه را ثبت کنید.")
            lines.append("رنگ دکمه‌ها · سبز جای درست، آبی جای دیگر، قرمز ناموجود")
        elif self.phase == "between":
            lines.extend(["", self.last_result, f"🔐 پاسخ دور · <b>{escape(display_word(self.target))}</b>",
                          "برای ادامه، دور بعد را شروع کنید."])
        elif self.phase == "stopped":
            lines.extend(["", "⏹ بازی متوقف شد."])
            if self.target:
                lines.append(f"🔐 پاسخ · <b>{escape(display_word(self.target))}</b>")
        else:
            won = bool(self.guesses and self.guesses[-1][1] == self.target)
            headline = "🏆 <b>کلمه پیدا شد!</b>" if won else "🏁 <b>بازی پایان یافت.</b>"
            lines.extend(["", self.last_result, headline,
                          f"🔐 پاسخ · <b>{escape(display_word(self.target))}</b>"])
            if won and self.group:
                lines.append(f"🎉 حدس آخر · {self.mention(self.guesses[-1][0])}")
            if self.group:
                lines.extend(["", "🥇 <b>سه نفر برتر</b>", *self.standings(top=3)])
        return "\n".join(lines)

    def keyboard(self) -> Keyboard | None:
        def button(label, action, style=None):
            return Button(label, callback_data=f"wdl:{self.token}:{action}", style=style)

        score_buttons = [button("📊 جدول کامل", "scores"), button("👤 امتیاز من", "mine")]
        private_score = [button("👤 امتیاز من", "mine")]
        if self.score_page is not None:
            page = min(self.score_pages - 1, max(0, self.score_page))
            rows = []
            navigation = []
            if page > 0:
                navigation.append(button("◀️ قبلی", "prev"))
            if page + 1 < self.score_pages:
                navigation.append(button("بعدی ▶️", "nextpage"))
            if navigation:
                rows.append(navigation)
            rows.append([button("🔙 بازگشت", "backscore"), button("👤 امتیاز من", "mine")])
            return Keyboard(rows)
        if self.phase in ("lobby", "setup"):
            rows = []
            if self.group:
                rows.append([button("🙋 شرکت", "join", "primary"), button("🚪 خروج", "leave")])
            rows.append([button(f"{'✅ ' if self.rounds == n else ''}{n} دور", f"round{n}")
                         for n in ROUND_OPTIONS])
            rows.append([button("➖ حدس", "guessless"), button("➕ حدس", "guessmore")])
            rows.append([button("➖ طول", "lengthless"), button("🔤 طول خودکار", "lengthauto"),
                         button("➕ طول", "lengthmore")])
            rows.append([button(f"{'✅ ' if self.difficulty == key else ''}{label}", f"diff{key}")
                         for key, label in DIFFICULTIES.items()])
            rows.append([button("▶️ شروع بازی", "start", "success")])
            rows.append([button("⏹ پایان بازی", "finish", "danger")])
            return Keyboard(rows)
        if self.phase == "between":
            return Keyboard([[button("▶️ دور بعد", "next", "success")],
                             [button("🚩 گزارش کلمه", "report")], private_score,
                             [button("⏹ پایان بازی", "finish", "danger")]])
        if self.phase in ("end", "stopped"):
            rows = []
            if self.target:
                rows.extend([[button("🔄 بازی مجدد", "replay", "success")],
                             [button("🚩 گزارش کلمه", "report")], score_buttons])
            rows.append([Button("🏠 منوی اصلی", callback_data="game:home")])
            return Keyboard(rows)
        if self.phase != "play":
            return None
        states = keyboard_letter_states(self.guesses)
        rows = [[button(letter, f"l{index}", KEY_STYLES.get(states.get(letter)))
                 for index, letter in enumerate(ALPHABET[start:start + 6], start)]
                for start in range(0, len(ALPHABET), 6)]
        rows.append([button("⌫", "back"), button("پاک کردن", "clear"),
                     button("✅ ثبت کلمه", "submit", "success")])
        rows.append([button(f"💡 راهنما · {HINT_COST} سکه", "hint", "primary"),
                     button("🚩 گزارش کلمه", "report", "danger")])
        rows.append(private_score)
        rows.append([button("⏹ پایان بازی", "finish", "danger")])
        return Keyboard(rows)


class WordleManager:
    def __init__(self):
        self.games: dict[int, WordleGame] = {}
        self.pending: dict[str, WordleGame] = {}
        self.results: OrderedDict[str, WordleGame] = OrderedDict()
        self.finished_matches: set[str] = set()
        self.recent = RecentWords()
        self.open_lock = asyncio.Lock()
        self.on_complete = None
        self.on_hint = None
        self.on_report = None

    def _retire(self, game):
        self._cancel_expiry(game)
        self._cancel_draft_edit(game)
        if self.games.get(game.chat_id) is game:
            self.games.pop(game.chat_id, None)
        self.pending.pop(game.token, None)
        if game.target:
            self._remember_result(game)

    async def _try_edit(self, bot, game):
        try:
            await self._edit(bot, game)
        except TelegramError as exc:
            logger.warning("Wordle message edit failed: %s", exc)

    async def _save_result(self, game):
        if self.on_complete and game.token not in self.finished_matches:
            try:
                await self.on_complete(game)
                self.finished_matches.add(game.token)
            except Exception:
                logger.exception("Wordle result persistence failed")

    def _remember_result(self, game: WordleGame):
        self.results[game.token] = game
        self.results.move_to_end(game.token)
        if len(self.results) > 256:
            self.results.popitem(last=False)

    async def _score_action(self, query, game: WordleGame, action: str):
        if action == "mine":
            row = next(((rank, score) for rank, uid, score in game.ranked_scores()
                        if uid == query.from_user.id), None)
            if row is None:
                await query.answer("شما در این بازی شرکت نکرده‌اید.", show_alert=True)
            else:
                rank, score = row
                await query.answer(f"رتبه شما: {rank}\nامتیاز شما: {score}", show_alert=True)
            return
        if action == "scores":
            game.score_page = 0
        elif action == "backscore":
            game.score_page = None
        elif game.score_page is not None:
            change = 1 if action == "nextpage" else -1
            game.score_page = min(game.score_pages - 1, max(0, game.score_page + change))
        else:
            await query.answer("جدول باز نیست.")
            return
        await query.answer()
        await self._edit(query.get_bot(), game)

    def is_active(self, chat_id: int) -> bool:
        return chat_id in self.games

    async def _start(self, game: WordleGame):
        pool = difficulty_targets(game.group, game.difficulty, game.word_length)
        await self.recent.hydrate(game.chat_id)
        recent = self.recent.get(game.chat_id)
        fresh = [word for word in pool if word not in recent]
        if not fresh and recent:
            oldest = set(list(recent)[:max(1, len(recent) // 2)])
            fresh = [word for word in pool if word not in oldest]
        game.target = random.choice(fresh or pool)
        await self.recent.remember_saved(game.chat_id, game.target)
        game.guesses.clear()
        game.turns_used = 0
        game.revealed_positions.clear()
        game.hinted_users.clear()
        game.draft = ""
        game.invalid_draft = False
        game.phase = "play"

    def _cancel_expiry(self, game: WordleGame):
        task = game.expiry_task
        if task and task is not asyncio.current_task() and not task.done():
            task.cancel()
        game.expiry_task = None

    def _arm_expiry(self, bot, game: WordleGame):
        self._cancel_expiry(game)
        timeout = (SETUP_TIMEOUT if game.phase in ("lobby", "setup") else
                   BETWEEN_TIMEOUT if game.phase == "between" else PLAY_TIMEOUT)

        async def expire():
            try:
                await asyncio.sleep(timeout)
                async with game.lock:
                    if self.games.get(game.chat_id) is not game and self.pending.get(game.token) is not game:
                        return
                    if game.phase == "between":
                        game.round_number += 1
                        game.turns_used = 0
                        await self._start(game)
                        self._arm_expiry(bot, game)
                        try:
                            await self._edit(bot, game)
                        except TelegramError as exc:
                            logger.warning("Wordle next round edit failed: %s", exc)
                        return
                    if game.phase == "play" and game.group and len(game.players) > 1:
                        skipped = game.turn
                        game.last_result = f"⏰ نوبت {game.mention(skipped)} تمام شد."
                        game.guesses.append((skipped, "", tuple()))
                        game.turns_used += 1
                        game.draft = ""
                        if len(game.guesses) >= game.max_guesses:
                            self._finish_round(game)
                            if game.phase == "end":
                                await self._save_result(game)
                                self._retire(game)
                            else:
                                self._arm_expiry(bot, game)
                        else:
                            self._arm_expiry(bot, game)
                        await self._try_edit(bot, game)
                        return
                    self._cancel_draft_edit(game)
                    game.score_page = None
                    game.phase = "stopped"
                    self._retire(game)
                    await self._try_edit(bot, game)
            except asyncio.CancelledError:
                pass

        game.expiry_task = asyncio.create_task(expire())

    def _finish_round(self, game: WordleGame):
        solved = bool(game.guesses and game.guesses[-1][1] == game.target)
        if solved:
            uid = game.guesses[-1][0]
            game.last_result = f"🏆 کلمه را {game.mention(uid)} پیدا کرد."
        else:
            game.last_result = "🏁 فرصت‌های این دور تمام شد."
        game.phase = "end" if game.round_number >= game.rounds else "between"
        if game.phase == "end":
            game.last_result += f"\n🏅 مجموع امتیاز شرکت‌کنندگان: {sum(game.scores.values())}"

    async def open(self, bot, chat_id: int, uid: int, name: str, group: bool,
                   message_id: int = 0):
        async with self.open_lock:
            if self.is_active(chat_id):
                return
            game = WordleGame(chat_id, uid, group, players={uid: name})
            if not group:
                game.phase = "setup"
            self.pending[game.token] = game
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
                self._arm_expiry(bot, game)
            except Exception:
                self.pending.pop(game.token, None)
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
        parts = (query.data or "").split(":")
        if len(parts) != 3:
            await query.answer("این بازی دیگر فعال نیست.")
            return
        game = self.games.get(message.chat.id)
        if not game or parts[1] != game.token:
            game = self.pending.get(parts[1]) or self.results.get(parts[1])
        if not game or game.chat_id != message.chat.id or message.message_id != game.message_id:
            await query.answer("این بازی دیگر فعال نیست.")
            return
        uid, action = query.from_user.id, parts[2]
        async with game.lock:
            if action == "replay" and game.phase in ("end", "stopped"):
                if uid != game.owner:
                    await query.answer("فقط سازنده می‌تواند بازی مجدد را باز کند.", show_alert=True)
                    return
                async with self.open_lock:
                    if self.is_active(game.chat_id):
                        await query.answer("بازی دیگری فعال است.", show_alert=True)
                        return
                    fresh = WordleGame(game.chat_id, game.owner, game.group,
                                       players={game.owner: game.players[game.owner]},
                                       message_id=game.message_id, rich=game.rich,
                                       phase="lobby" if game.group else "setup",
                                       rounds=game.rounds, difficulty=game.difficulty,
                                       max_guesses=game.max_guesses, word_length=game.word_length)
                    self.pending[fresh.token] = fresh
                    self.results.pop(game.token, None)
                    self._arm_expiry(query.get_bot(), fresh)
                await query.answer()
                await self._edit(query.get_bot(), fresh)
                return
            if action in ("scores", "prev", "nextpage") and game.phase not in ("end", "stopped"):
                await query.answer("جدول کامل پس از پایان بازی در دسترس است.", show_alert=True)
                return
            if action in ("scores", "mine", "prev", "nextpage", "backscore") and game.phase not in ("lobby", "setup"):
                await self._score_action(query, game, action)
                return
            if action == "report" and game.phase in ("end", "stopped"):
                if uid not in game.players:
                    await query.answer("فقط بازیکنان این بازی می‌توانند گزارش بدهند.")
                elif uid in game.reported_by:
                    await query.answer("این کلمه را قبلاً گزارش کرده‌اید.")
                elif not self.on_report:
                    await query.answer("گزارش کلمه فعلاً در دسترس نیست.")
                else:
                    try:
                        created = await self.on_report(game, uid)
                    except Exception:
                        logger.exception("Word report failed")
                        await query.answer("ارسال گزارش انجام نشد. دوباره تلاش کنید.")
                    else:
                        game.reported_by.add(uid)
                        await query.answer("گزارش کلمه برای مدیر ارسال شد." if created
                                           else "این کلمه قبلاً گزارش شده است.")
                return
            if self.games.get(game.chat_id) is not game and self.pending.get(game.token) is not game:
                await query.answer("بازی پایان یافته است.")
                return
            if game.score_page is not None:
                await query.answer("برای ادامه بازی به صفحه بازی بازگردید.")
                return
            note = ""
            refresh = False
            if action == "finish":
                if uid != game.owner:
                    note = "فقط سازنده می‌تواند بازی را پایان دهد."
                else:
                    self._cancel_expiry(game)
                    game.phase = "stopped"
            elif action == "report":
                if uid not in game.players:
                    note = "فقط بازیکنان این بازی می‌توانند گزارش بدهند."
                elif uid in game.reported_by:
                    note = "این کلمه را قبلاً گزارش کرده‌اید."
                elif not self.on_report:
                    note = "گزارش کلمه فعلاً در دسترس نیست."
                else:
                    try:
                        created = await self.on_report(game, uid)
                    except Exception:
                        logger.exception("Word report failed")
                        note = "ارسال گزارش انجام نشد. دوباره تلاش کنید."
                    else:
                        game.reported_by.add(uid)
                        note = "گزارش کلمه برای مدیر ارسال شد." if created else "این کلمه قبلاً گزارش شده است."
            elif action == "hint" and game.phase == "play":
                if uid != game.turn:
                    note = "فقط بازیکنِ نوبت می‌تواند راهنما بگیرد."
                elif uid in game.hinted_users:
                    note = "در این دور قبلاً راهنما گرفته‌اید."
                elif not self.on_hint:
                    note = "خرید راهنما فعلاً در دسترس نیست."
                else:
                    available = [i for i in range(len(game.target)) if i not in game.revealed_positions]
                    if not available:
                        note = "همه‌ی حروف کلمه نمایش داده شده‌اند."
                    else:
                        try:
                            paid = await self.on_hint(game, uid)
                        except Exception:
                            logger.exception("Wordle hint purchase failed")
                            paid = False
                        if not paid:
                            note = f"سکه کافی نیست؛ هر راهنما {HINT_COST} سکه است."
                        else:
                            position = random.choice(available)
                            game.revealed_positions.add(position)
                            game.hinted_users.add(uid)
                            note = f"حرف «{display_word(game.target[position])}» در جای {position + 1} آشکار شد."
                            refresh = True
            elif game.phase in ("lobby", "setup"):
                if action in {f"diff{key}" for key in DIFFICULTIES} | {"guessless", "guessmore", "lengthless", "lengthmore", "lengthauto"}:
                    if uid != game.owner:
                        note = "فقط سازنده می‌تواند تنظیمات را تغییر دهد."
                    elif action.startswith("diff"):
                        game.difficulty = action[4:]
                    elif action.startswith("length"):
                        lengths = sorted({len(word) for word in DAILY_WORDS})
                        if action == "lengthauto":
                            game.word_length = None
                        else:
                            index = lengths.index(game.word_length) if game.word_length in lengths else -1
                            index = min(len(lengths) - 1, max(0, index + (1 if action == "lengthmore" else -1)))
                            game.word_length = lengths[index]
                    else:
                        change = 1 if action == "guessmore" else -1
                        game.max_guesses = min(MAX_ALLOWED_GUESSES, max(MIN_GUESSES, game.max_guesses + change))
                elif action in {f"round{n}" for n in ROUND_OPTIONS}:
                    if uid != game.owner:
                        note = "فقط سازنده می‌تواند تعداد دور را تعیین کند."
                    else:
                        game.rounds = int(action[5:])
                elif action == "join" and game.group:
                    if uid in game.players:
                        note = "قبلاً وارد شده‌اید."
                    elif len(game.players) >= MAX_PLAYERS:
                        note = "ظرفیت تکمیل است."
                    else:
                        game.players[uid] = query.from_user.first_name or "بازیکن"
                elif action == "leave" and game.group:
                    if uid == game.owner:
                        note = "سازنده با /done بازی را متوقف می‌کند."
                    else:
                        game.players.pop(uid, None)
                elif action == "start":
                    if uid != game.owner:
                        note = "فقط سازنده می‌تواند شروع کند."
                    elif game.group and len(game.players) < MIN_PLAYERS:
                        note = "حداقل دو بازیکن لازم است."
                    else:
                        async with self.open_lock:
                            if self.is_active(game.chat_id):
                                note = "بازی دیگری در این گفتگو فعال است."
                            else:
                                try:
                                    await self._start(game)
                                except ValueError as exc:
                                    note = str(exc)
                                else:
                                    self.games[game.chat_id] = game
                                    self.pending.pop(game.token, None)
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
                        result = evaluate(game.target, word)
                        game.guesses.append((uid, word, result))
                        game.scores[uid] = game.scores.get(uid, 0) + score_guess(result, word == game.target)
                        game.draft = ""
                        game.turns_used += 1
                        if word == game.target or len(game.guesses) >= game.max_guesses:
                            self._finish_round(game)
                else:
                    note = "دکمه نامعتبر است."
            elif game.phase == "between":
                if action != "next":
                    note = "دکمه نامعتبر است."
                elif uid != game.owner:
                    note = "فقط سازنده می‌تواند دور بعد را شروع کند."
                elif uid not in game.players:
                    note = "فقط بازیکنان این بازی می‌توانند ادامه دهند."
                else:
                    game.round_number += 1
                    game.turns_used = 0
                    try:
                        await self._start(game)
                    except ValueError as exc:
                        game.round_number -= 1
                        note = str(exc)
            else:
                note = "بازی پایان یافته است."
            draft_action = action in ("back", "clear") or (action.startswith("l") and action[1:].isdigit())
            if game.phase in ("end", "stopped"):
                if game.phase == "end":
                    await self._save_result(game)
                self._retire(game)
            if not note and game.phase not in ("end", "stopped") and action not in ("scores", "mine"):
                self._arm_expiry(query.get_bot(), game)
            if game.phase == "play" and draft_action and not note:
                await query.answer(game.draft or "پاک شد")
                self._queue_draft_edit(query.get_bot(), game)
            else:
                await query.answer(note or None)
                if not note or refresh:
                    self._cancel_draft_edit(game)
                    await self._try_edit(query.get_bot(), game)

    async def stop(self, bot, chat_id: int, uid: int) -> bool:
        game = self.games.get(chat_id) or next(
            (g for g in reversed(list(self.pending.values())) if g.chat_id == chat_id and g.owner == uid), None)
        if not game or uid != game.owner:
            return False
        async with game.lock:
            self._cancel_draft_edit(game)
            self._cancel_expiry(game)
            game.score_page = None
            game.phase = "stopped"
            self._retire(game)
            await self._try_edit(bot, game)
        return True

    async def stop_all(self, bot) -> int:
        games = list({game.token: game for game in (*self.games.values(), *self.pending.values())}.values())
        for game in games:
            async with game.lock:
                self._cancel_draft_edit(game)
                self._cancel_expiry(game)
                game.score_page = None
                game.phase = "stopped"
                self._retire(game)
                await self._try_edit(bot, game)
        return len(games)


wordle = WordleManager()
