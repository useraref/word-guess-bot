"""
شریک (Partner) – social deduction mode for group chats.

Rules:
  * 4 to 10 players join.
  * Two players get the same word. Everyone else gets a different word
    from the same category. Nobody is told if they are a partner.
  * Three clue rounds. Each turn a player sends exactly two words.
  * Then everyone votes for the two players they think share a word.
  * Points are awarded and the words are revealed.
"""

from __future__ import annotations

import asyncio
import html
import logging
import random
from dataclasses import dataclass, field
from enum import Enum

from telegram import InlineKeyboardButton, InlineKeyboardMarkup

from word_db import get_category_round, normalise_word

logger = logging.getLogger(__name__)

JOIN_SECONDS = 60
TURN_SECONDS = 20
VOTE_SECONDS = 60
ROUNDS = 3
MIN_PLAYERS = 4
MAX_PLAYERS = 10

# Points
PTS_CORRECT_VOTE = 6
PTS_PAIR_HIDDEN = 8
PTS_PAIR_SEEN = 4
PTS_SINGLE = 2
PTS_SINGLE_DECOY = 3


def esc(text: str) -> str:
    return html.escape(text or "", quote=False)


class PPhase(str, Enum):
    IDLE = "idle"
    JOIN = "join"
    STARTING = "starting"
    CLUE = "clue"
    VOTE = "vote"
    END = "end"


@dataclass
class PPlayer:
    user_id: int
    name: str
    is_pair: bool = False
    word: str = ""
    clues: list = field(default_factory=list)  # list[list[str]] per round
    received: int = 0
    points: int = 0


@dataclass
class PGame:
    chat_id: int
    started_by: int
    phase: PPhase = PPhase.JOIN
    players: dict = field(default_factory=dict)
    pair_ids: list = field(default_factory=list)
    secret: str = ""
    category: str = ""
    round_no: int = 0
    order: list = field(default_factory=list)
    turn_index: int = 0
    current_turn: int | None = None
    votes: dict = field(default_factory=dict)  # voter -> [uid, uid]
    submitted_votes: set = field(default_factory=set)
    vote_msg_id: int | None = None
    tasks: list = field(default_factory=list)

    def cancel_tasks(self) -> None:
        for task in self.tasks:
            if task and task is not asyncio.current_task() and not task.done():
                task.cancel()
        self.tasks.clear()


class PartnerManager:
    """Holds partner games, one per chat."""

    def __init__(self) -> None:
        self.games: dict[int, PGame] = {}
        self.on_update = None      # async (chat_id, text)
        self.on_kb = None          # async (chat_id, text, keyboard) -> message_id
        self.on_edit = None        # async (chat_id, message_id, text, keyboard)
        self.on_dm = None          # async (user_id, text) -> bool
        self.on_score = None       # async (chat_id, user_id, points)
        self.on_game_end = None    # async (chat_id, player_ids)

    # ── helpers ───────────────────────────────────────────

    def get(self, chat_id: int) -> PGame | None:
        return self.games.get(chat_id)

    def is_active(self, chat_id: int) -> bool:
        game = self.games.get(chat_id)
        return game is not None and game.phase in (PPhase.JOIN, PPhase.STARTING, PPhase.CLUE, PPhase.VOTE)

    async def _say(self, chat_id: int, text: str) -> None:
        if self.on_update:
            await self.on_update(chat_id, text)

    async def _say_kb(self, chat_id: int, text: str, keyboard) -> int | None:
        if self.on_kb:
            return await self.on_kb(chat_id, text, keyboard)
        return None

    # ── join phase ────────────────────────────────────────

    async def start_join(self, chat_id: int, starter_id: int, starter_name: str) -> bool:
        if self.is_active(chat_id):
            return False
        game = PGame(chat_id=chat_id, started_by=starter_id)
        game.players[starter_id] = PPlayer(user_id=starter_id, name=starter_name)
        self.games[chat_id] = game

        text = (
            "🤝 <b>بازی شریک</b>\n"
            "━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
            "📌 <b>قانون:</b>\n"
            "دو نفر از بازیکن‌ها کلمهٔ یکسان دارند. بقیه کلمهٔ خودشان را.\n"
            "هیچ‌کس نمی‌داند شریک دارد یا نه!\n\n"
            "هر دور، هر بازیکن <b>دو کلمه</b> می‌گوید که کلمهٔ خودش را توصیف کند.\n"
            "آخرش همه رأی می‌دهند: کدام دو نفر کلمهٔ یکسان دارند؟\n\n"
            f"👥 بازیکن‌ها: <b>1</b> (حداقل {MIN_PLAYERS} نفر)\n"
            "⏳ دکمهٔ شرکت را بزنید:"
        )
        keyboard = InlineKeyboardMarkup([
            [InlineKeyboardButton("🙋 شرکت می‌کنم", callback_data="pr_join", style="primary")],
            [InlineKeyboardButton("▶️ شروع بازی", callback_data="pr_start", style="success")],
        ])
        await self._say_kb(chat_id, text, keyboard)

        game.tasks.append(asyncio.create_task(self._join_timeout(chat_id)))
        return True

    async def _join_timeout(self, chat_id: int) -> None:
        try:
            await asyncio.sleep(JOIN_SECONDS)
        except asyncio.CancelledError:
            return
        game = self.games.get(chat_id)
        if not game or game.phase != PPhase.JOIN:
            return
        if len(game.players) < MIN_PLAYERS:
            await self._say(
                chat_id,
                f"⌛ زمان ثبت‌نام تمام شد. بازیکن کافی نبود ({len(game.players)} از {MIN_PLAYERS}).\n"
                "بازی لغو شد. با /play دوباره تلاش کنید.",
            )
            self._drop(chat_id)
            return
        await self.begin(chat_id)

    async def join(self, chat_id: int, user_id: int, name: str) -> tuple[bool, str]:
        game = self.games.get(chat_id)
        if not game or game.phase != PPhase.JOIN:
            return False, "ثبت‌نام باز نیست."
        if user_id in game.players:
            return False, "شما قبلاً ثبت‌نام کرده‌اید."
        if len(game.players) >= MAX_PLAYERS:
            return False, f"بازی پر است ({MAX_PLAYERS} نفر)."
        game.players[user_id] = PPlayer(user_id=user_id, name=name)
        count = len(game.players)
        if self.on_update:
            await self.on_update(
                chat_id,
                f"🙋 {esc(name)} ثبت‌نام شد. 👥 بازیکن‌ها: <b>{count}</b>",
            )
        return True, f"ثبت‌نام شدی! ({count} بازیکن)"

    async def begin(self, chat_id: int, by_user: int | None = None) -> tuple[bool, str]:
        game = self.games.get(chat_id)
        if not game or game.phase != PPhase.JOIN:
            return False, "ثبت‌نام باز نیست."
        if by_user is not None and by_user != game.started_by:
            return False, "فقط شروع‌کننده بازی می‌تواند شروع کند."
        if len(game.players) < MIN_PLAYERS:
            return False, f"حداقل {MIN_PLAYERS} بازیکن لازم است."

        game.phase = PPhase.STARTING
        game.cancel_tasks()
        ok = await self._assign_words(game)
        if self.games.get(chat_id) is not game or game.phase != PPhase.STARTING:
            return False, "بازی متوقف شده است."
        if not ok:
            self._drop(chat_id)
            return False, "ارسال پیام خصوصی ممکن نشد. بازی لغو شد."

        game.phase = PPhase.CLUE
        names = "، ".join(esc(p.name) for p in game.players.values())
        await self._say(
            chat_id,
            "🎬 <b>بازی شروع شد!</b>\n\n"
            f"👥 بازیکن‌ها ({len(game.players)}): {names}\n"
            f"📂 دستهٔ کلمه‌ها: <b>{esc(game.category)}</b>\n\n"
            "📩 کلمهٔ خود را در پیام خصوصی ربات دیدید.\n"
            "دو نفر کلمهٔ یکسان دارند. آن دو را پیدا کنید!",
        )
        await self._start_round(game)
        return True, "بازی شروع شد."

    async def _assign_words(self, game: PGame) -> bool:
        """Pick words and send them in private. Returns False if DM fails."""
        players = list(game.players.values())
        count = len(players)
        for attempt in range(2):
            category, words = get_category_round(count)
            random.shuffle(players)
            pair = random.sample(players, 2)
            game.pair_ids = [p.user_id for p in pair]
            game.category = category
            game.secret = words[0]
            others = [w for w in words[1:]]
            random.shuffle(others)
            assignments = []
            for i, player in enumerate(players):
                player.is_pair = player.user_id in game.pair_ids
                word = words[0] if player.is_pair else others.pop()
                player.word = word
                assignments.append((player.user_id, word))
            delivered = await asyncio.gather(
                *(self._dm_word(uid, word, category) for uid, word in assignments)
            )
            failed = [uid for (uid, _), ok in zip(assignments, delivered) if not ok]
            if not failed:
                return True
            for uid in failed:
                game.players.pop(uid, None)
                if uid in game.pair_ids:
                    game.pair_ids.remove(uid)
            if len(game.players) < MIN_PLAYERS:
                await self._say(
                    game.chat_id,
                    "⚠️ نتوانستم به بعضی بازیکن‌ها پیام خصوصی بدهم.\n"
                    "اول در پیام خصوصی ربات <b>/start</b> را بزنید.\n"
                    f"بازیکن کافی نماند، بازی لغو شد.",
                )
                return False
            players = list(game.players.values())
            count = len(players)
            await self._say(
                game.chat_id,
                "⚠️ بعضی بازیکن‌ها پیام خصوصی ربات را باز نکرده بودند و حذف شدند.",
            )
        return False

    async def _dm_word(self, user_id: int, word: str, category: str) -> bool:
        if not self.on_dm:
            return False
        text = (
            "🤝 <b>بازی شریک</b>\n\n"
            f"📂 دسته: <b>{esc(category)}</b>\n"
            f"🔑 کلمهٔ تو: <b>{esc(word)}</b>\n\n"
            "این کلمه را به کسی نگو. با دو کلمه توصیفش کن."
        )
        try:
            return bool(await self.on_dm(user_id, text))
        except Exception as e:
            logger.error(f"DM failed for {user_id}: {e}")
            return False

    # ── clue rounds ───────────────────────────────────────

    async def _start_round(self, game: PGame) -> None:
        game.round_no += 1
        if game.round_no > ROUNDS:
            await self._start_vote(game)
            return

        order = list(game.players.keys())
        random.shuffle(order)
        if game.round_no == 2:
            order.reverse()
        game.order = order
        game.turn_index = 0

        names = " ← ".join(esc(game.players[uid].name) for uid in order)
        await self._say(
            game.chat_id,
            f"🗣 <b>دور {game.round_no} از {ROUNDS}</b>\n"
            f"ترتیب: {names}\n"
            f"⏱ هر نفر {TURN_SECONDS} ثانیه، فقط دو کلمه.",
        )
        await self._next_turn(game)

    async def _next_turn(self, game: PGame) -> None:
        if game.phase != PPhase.CLUE:
            return
        if game.turn_index >= len(game.order):
            await self._start_round(game)
            return

        uid = game.order[game.turn_index]
        player = game.players.get(uid)
        if not player:
            game.turn_index += 1
            await self._next_turn(game)
            return

        game.current_turn = uid
        await self._say(
            game.chat_id,
            f"👉 <b>{esc(player.name)}</b> دو کلمه بنویس. ⏱ {TURN_SECONDS} ثانیه",
        )
        game.tasks.append(asyncio.create_task(self._turn_timeout(game, uid)))

    async def _turn_timeout(self, game: PGame, uid: int) -> None:
        try:
            await asyncio.sleep(TURN_SECONDS)
        except asyncio.CancelledError:
            return
        if game.phase != PPhase.CLUE or game.current_turn != uid:
            return
        game.current_turn = None
        player = game.players.get(uid)
        await self._say(
            game.chat_id,
            f"⌛ وقت <b>{esc(player.name if player else '')}</b> تمام شد.",
        )
        await self._advance(game)

    async def _advance(self, game: PGame) -> None:
        if self.games.get(game.chat_id) is not game or game.phase != PPhase.CLUE:
            return
        if game.tasks:
            task = game.tasks.pop()
            if task and task is not asyncio.current_task() and not task.done():
                task.cancel()
        game.current_turn = None
        game.turn_index += 1
        await self._next_turn(game)

    async def handle_message(self, chat_id: int, user_id: int, name: str, text: str) -> bool:
        """Returns True when the message was used by the partner game."""
        game = self.games.get(chat_id)
        if not game or game.phase != PPhase.CLUE:
            return False
        if game.current_turn != user_id:
            return False

        words = [w for w in text.replace("،", " ").split() if w.strip()]
        if len(words) != 2:
            await self._say(
                chat_id,
                f"⚠️ <b>{esc(name)}</b> باید دقیقاً <b>دو کلمه</b> بنویسد. دوباره بفرست.",
            )
            return True

        blocked = {normalise_word(game.secret), normalise_word(game.players[user_id].word)}
        for uid, other in game.players.items():
            if uid == user_id:
                continue
            for pair in other.clues:
                blocked.update(normalise_word(word) for word in pair)
        cleaned = []
        for word in words:
            word = word.strip("!؟.,،:;\"'«»")
            if len(word) < 2:
                await self._say(chat_id, "⚠️ هر کلمه باید حداقل دو حرف باشد.")
                return True
            if normalise_word(word) in blocked:
                await self._say(chat_id, "⛔ نمی‌توانی کلمهٔ اصلی یا کلمهٔ کس دیگری را بگویی.")
                return True
            cleaned.append(word)

        if normalise_word(cleaned[0]) == normalise_word(cleaned[1]):
            await self._say(chat_id, "⚠️ دو راهنما باید متفاوت باشند.")
            return True
        game.current_turn = None
        player = game.players[user_id]
        player.clues.append(cleaned)
        await self._say(
            chat_id,
            f"🗣 <b>{esc(player.name)}:</b> «{esc(cleaned[0])}» «{esc(cleaned[1])}»",
        )
        await self._advance(game)
        return True

    # ── voting ────────────────────────────────────────────

    def _vote_keyboard(self, game: PGame) -> InlineKeyboardMarkup:
        rows = []
        for uid, player in game.players.items():
            rows.append([InlineKeyboardButton(
                player.name, callback_data=f"pr_v_{uid}"
            )])
        rows.append([InlineKeyboardButton("🗳 ثبت رأی", callback_data="pr_go", style="primary")])
        return InlineKeyboardMarkup(rows)

    async def _start_vote(self, game: PGame) -> None:
        game.phase = PPhase.VOTE
        game.current_turn = None

        lines = ["📋 <b>خلاصهٔ راهنماها</b>", ""]
        for player in game.players.values():
            clues = []
            for pair in player.clues:
                clues.extend(pair)
            lines.append(f"• <b>{esc(player.name)}</b>: {'، '.join(esc(c) for c in clues)}")
        lines.append("")
        lines.append("🗳 روی <b>دو نفر</b> کلیک کنید و بعد «ثبت رأی» را بزنید.")
        lines.append(f"⏱ {VOTE_SECONDS} ثانیه")

        text = "\n".join(lines)
        game.vote_msg_id = await self._say_kb(
            game.chat_id, text, self._vote_keyboard(game)
        )
        game.tasks.append(asyncio.create_task(self._vote_timeout(game)))

    async def _vote_timeout(self, game: PGame) -> None:
        try:
            await asyncio.sleep(VOTE_SECONDS)
        except asyncio.CancelledError:
            return
        if game.phase != PPhase.VOTE:
            return
        await self._reveal(game)

    async def vote(self, chat_id: int, voter_id: int, target_id: int) -> tuple[bool, str]:
        game = self.games.get(chat_id)
        if not game or game.phase != PPhase.VOTE:
            return False, "رأی‌گیری باز نیست."
        if voter_id not in game.players:
            return False, "شما در این بازی نیستید."
        if voter_id in game.submitted_votes:
            return False, "رأی شما قبلاً ثبت شده است."
        if target_id not in game.players:
            return False, "بازیکن معتبر نیست."
        if target_id == voter_id:
            return False, "به خودت نمی‌توانی رأی بدهی."

        picked = game.votes.setdefault(voter_id, [])
        if target_id in picked:
            picked.remove(target_id)
            return True, "حذف شد."
        if len(picked) >= 2:
            return False, "فقط دو نفر. یکی را برداشت کن."
        picked.append(target_id)
        return True, f"انتخاب شد ({len(picked)} از 2)."

    async def submit_vote(self, chat_id: int, voter_id: int) -> tuple[bool, str]:
        game = self.games.get(chat_id)
        if not game or game.phase != PPhase.VOTE:
            return False, "رأی‌گیری باز نیست."
        if voter_id not in game.players or voter_id in game.submitted_votes:
            return False, "رأی قابل ثبت نیست."
        picked = game.votes.get(voter_id, [])
        if len(picked) != 2:
            return False, "باید دقیقاً دو نفر را انتخاب کنی."
        game.votes[voter_id] = list(dict.fromkeys(picked))
        game.submitted_votes.add(voter_id)
        done = len(game.submitted_votes)
        total = len(game.players)
        if done >= total:
            game.cancel_tasks()
            await self._reveal(game)
            return True, "همه رأی دادند."
        await self._say(chat_id, f"✅ رأی ثبت شد. ({done} از {total})")
        return True, "رأی ثبت شد."

    async def _reveal(self, game: PGame) -> None:
        game.phase = PPhase.END
        game.cancel_tasks()

        pair_set = set(game.pair_ids)
        voters = [uid for uid in game.submitted_votes if len(game.votes.get(uid, [])) == 2]
        correct_voters = [uid for uid in voters if set(game.votes[uid]) == pair_set]
        for uid in voters:
            for target in game.votes[uid]:
                player = game.players.get(target)
                if player:
                    player.received += 1

        for player in game.players.values():
            if player.is_pair:
                if player.received == 0:
                    player.points = PTS_PAIR_HIDDEN
                elif len(correct_voters) < max(1, len(voters) / 2):
                    player.points = PTS_PAIR_SEEN
                else:
                    player.points = 0
            else:
                player.points = PTS_SINGLE
                if player.received > 0:
                    player.points = PTS_SINGLE_DECOY
        for uid in correct_voters:
            game.players[uid].points += PTS_CORRECT_VOTE

        pair_names = "، ".join(esc(game.players[uid].name) for uid in game.pair_ids if uid in game.players)
        lines = [
            "🎭 <b>پایان بازی شریک</b>",
            "━━━━━━━━━━━━━━━━━━━━━━━━━━",
            "",
            f"📂 دسته: <b>{esc(game.category)}</b>",
            f"🤝 شریک‌ها: <b>{pair_names}</b>",
            f"🔑 کلمهٔ آن دو: <b>{esc(game.secret)}</b>",
            "",
            "🗳 <b>آرای گرفته‌شده:</b>",
        ]
        for player in sorted(game.players.values(), key=lambda p: p.received, reverse=True):
            lines.append(f"• {esc(player.name)}: {player.received} رأی")

        lines.append("")
        lines.append("📊 <b>امتیاز</b>")
        ranking = sorted(game.players.values(), key=lambda p: p.points, reverse=True)
        medals = ["🥇", "🥈", "🥉"]
        for i, player in enumerate(ranking):
            medal = medals[i] if i < len(medals) else f"{i + 1}."
            lines.append(f"{medal} {esc(player.name)}: <b>+{player.points}</b>")

        for player in game.players.values():
            if player.points and self.on_score:
                try:
                    await self.on_score(game.chat_id, player.user_id, player.points)
                except Exception as e:
                    logger.error(f"Score save failed for {player.user_id}: {e}")

        await self._say(game.chat_id, "\n".join(lines))
        player_ids = list(game.players.keys())
        if self.on_game_end:
            try:
                await self.on_game_end(game.chat_id, player_ids)
            except Exception as e:
                logger.error(f"on_game_end failed: {e}")
        self._drop(game.chat_id)

    # ── stop ──────────────────────────────────────────────

    def _drop(self, chat_id: int) -> None:
        game = self.games.pop(chat_id, None)
        if game:
            game.phase = PPhase.END
            game.cancel_tasks()

    async def stop(self, chat_id: int, by_user: int | None = None) -> tuple[bool, str]:
        game = self.games.get(chat_id)
        if not game or game.phase == PPhase.IDLE:
            return False, "بازی شریک فعالی نیست."
        if by_user is not None and by_user != game.started_by:
            return False, "فقط شروع‌کننده می‌تواند بازی را تمام کند."
        self._drop(chat_id)
        await self._say(chat_id, "🔄 بازی شریک متوقف شد.")
        return True, "بازی شریک متوقف شد."


partner = PartnerManager()
