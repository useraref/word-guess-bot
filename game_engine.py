"""
Game engine: continuous question flow with first-come-first-served scoring.
Supports normal, blitz, and stealth modes.
"""

from __future__ import annotations

import asyncio
import time
import logging
import random
from dataclasses import dataclass, field
from enum import Enum
from typing import Optional, Callable

from config import (
    TOTAL_QUESTIONS,
    QUESTION_DELAY_SECONDS,
    QUESTION_TIMEOUT_SECONDS,
    HINT_AFTER_SECONDS,
    INACTIVITY_TIMEOUT_SECONDS,
    CORRECT_POINTS,
    SPEED_BONUS_MAX,
    STREAK_BONUS,
    BLITZ_TIMEOUT_SECONDS,
    BLITZ_HINT_AFTER_SECONDS,
    BLITZ_MULTIPLIER,
    STEALTH_TIMEOUT_SECONDS,
    STEALTH_HINT_AFTER_SECONDS,
    STEALTH_MULTIPLIER,
)
from word_db import get_word, get_stealth_word, get_clue, verify_guess, Difficulty, count_answers
from recent_words import RecentWords
from daily_words import display_word
from game_ui import question_rich_html

logger = logging.getLogger(__name__)


def _timer_emoji(seconds: int) -> str:
    """Return dynamic timer emoji based on remaining seconds."""
    if seconds > 20:
        return "🟢"
    elif seconds > 10:
        return "🟡"
    elif seconds > 5:
        return "🟠"
    else:
        return "🔴"


def _escape_html(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _round_progress(current: int, total: int) -> str:
    if total <= 0:
        return ""
    filled = max(0, min(10, round(current / total * 10)))
    return "●" * filled + "○" * (10 - filled)


class GamePhase(str, Enum):
    IDLE = "idle"
    PLAYING = "playing"
    FINISHED = "finished"


class GameMode(str, Enum):
    NORMAL = "normal"
    BLITZ = "blitz"
    STEALTH = "stealth"


@dataclass
class Player:
    user_id: int
    username: str
    display_name: str
    total_score: int = 0
    streak: int = 0
    best_streak: int = 0
    questions_correct: int = 0
    last_answer_time: float = 0.0


@dataclass
class Question:
    question_number: int
    original_word: str
    scrambled_word: str
    difficulty: str
    started_at: float = 0.0
    answered_by: Optional[int] = None
    answer_time: float = 0.0
    points_awarded: int = 0
    hint_revealed: bool = False
    is_stealth: bool = False
    description: str = ""
    timeout: int = QUESTION_TIMEOUT_SECONDS
    attempts: set = field(default_factory=set)
    revealed: set[int] = field(default_factory=set)
    message_id: int | None = None
    fallback_text: str = ""
    deadline: float | None = None
    closed: bool = False

    def accepts_guess(self) -> bool:
        return (not self.closed and self.answered_by is None
                and (self.deadline is None or time.monotonic() < self.deadline))
    def hint_slots(self) -> list[str | None]:
        from word_db import normalise_word
        return [letter if i in self.revealed else None
                for i, letter in enumerate(normalise_word(self.original_word))]

    def revealed_slots(self) -> str:
        return "\u200f" + " ".join(letter or "—" for letter in self.hint_slots())

    def revealed_fallback(self) -> str:
        head, marker, tail = self.fallback_text.rpartition("\n📝 ")
        if not marker:
            return self.fallback_text
        _, separator, footer = tail.partition("\n")
        return head + marker + self.revealed_slots() + separator + footer


@dataclass
class GameSession:
    chat_id: int
    phase: GamePhase = GamePhase.IDLE
    mode: GameMode = GameMode.NORMAL
    difficulty: Optional[Difficulty] = None
    players: dict = field(default_factory=dict)
    current_question: Optional[Question] = None
    question_number: int = 0
    total_questions: int = TOTAL_QUESTIONS
    questions: list = field(default_factory=list)
    used_words: set = field(default_factory=set)
    created_at: float = 0.0
    last_activity: float = 0.0
    question_task: Optional[asyncio.Task] = None
    hint_task: Optional[asyncio.Task] = None
    inactivity_task: Optional[asyncio.Task] = None
    started_by: Optional[int] = None
    keyboard_owner: Optional[int] = None
    inline_message_id: Optional[str] = None
    word_length: int | None = None


class GameEngine:
    def __init__(self) -> None:
        self.sessions = {}
        self.recent = RecentWords()
        self.on_update = None
        self.on_question = None
        self.on_reveal = None
        self.on_finished = None
        self.on_game_end = None
        self.on_leaderboard = None

    def _touch_activity(self, session):
        session.last_activity = time.time()

    def _get_timeout(self, session):
        if session.mode == GameMode.STEALTH:
            return STEALTH_TIMEOUT_SECONDS
        return 30

    def _get_hint_delay(self, session):
        if session.mode == GameMode.BLITZ:
            return BLITZ_HINT_AFTER_SECONDS
        if session.mode == GameMode.STEALTH:
            return STEALTH_HINT_AFTER_SECONDS
        return HINT_AFTER_SECONDS

    def _get_multiplier(self, session):
        if session.mode == GameMode.BLITZ:
            return BLITZ_MULTIPLIER
        if session.mode == GameMode.STEALTH:
            return STEALTH_MULTIPLIER
        return 1

    async def start_game(self, chat_id, difficulty=None, started_by=None, mode="normal", word_length=None):
        session = self.get_or_create_session(chat_id)
        if session.phase == GamePhase.PLAYING:
            return False, "⚠️ بازی در حال اجراست!"

        diff = None
        if difficulty:
            try:
                diff = Difficulty(difficulty.lower())
            except ValueError:
                diff = None

        game_mode = GameMode(mode) if mode in [m.value for m in GameMode] else GameMode.NORMAL

        session.phase = GamePhase.PLAYING
        session.mode = game_mode
        session.difficulty = diff
        session.word_length = word_length
        session.total_questions = TOTAL_QUESTIONS
        if word_length:
            available = count_answers(diff, word_length, stealth=game_mode == GameMode.STEALTH)
            if available < 1:
                session.phase = GamePhase.IDLE
                return False, "برای این طول و سطح واژه‌ای موجود نیست."
            session.total_questions = min(TOTAL_QUESTIONS, available)
        session.question_number = 0
        session.players.clear()
        session.questions.clear()
        session.used_words.clear()
        session.current_question = None
        session.created_at = time.time()
        session.last_activity = time.time()
        session.started_by = started_by

        logger.info(f"Game started: chat={chat_id}, mode={game_mode.value}, diff={diff}, by={started_by}")

        timeout = self._get_timeout(session)
        multiplier = self._get_multiplier(session)

        mode_icons = {GameMode.NORMAL: "🎮", GameMode.BLITZ: "⚡", GameMode.STEALTH: "🕵️"}
        mode_names = {GameMode.NORMAL: "عادی", GameMode.BLITZ: "بلیتز برق", GameMode.STEALTH: "استتار"}

        diff_text = ""
        if diff:
            diff_names = {"easy": "🟢 آسان", "medium": "🟡 متوسط", "hard": "🔴 سخت"}
            dname = diff_names.get(diff.value, diff.value)
            diff_text = f"📊 سطح: <b>{dname}</b>\n"

        icon = mode_icons.get(game_mode, "🎮")
        mname = mode_names.get(game_mode, "عادی")

        start_msg = (
            "━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"{icon} <b>بازی حدس کلمه شروع شد!</b>\n"
            "━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
            f"🎯 حالت: <b>{mname}</b> (امتیاز: <b>{multiplier}x</b>)\n"
            f"{diff_text}"
            f"📝 تعداد سؤالات: <b>{session.total_questions}</b>\n"
            f"⏱️ زمان هر سؤال: <b>{timeout} ثانیه</b>\n\n"
            "💡 اولین نفر که درست جواب بدهد، امتیاز می‌گیرد!\n\n"
            "🏆 امتیازات:\n"
            f"  ✅ پاسخ درست: <b>{CORRECT_POINTS}</b>\n"
            f"  ⚡ سرعت: حداکثر <b>{SPEED_BONUS_MAX}</b>\n"
            f"  🔥 برد پیاپی: +<b>{STREAK_BONUS}</b>"
        )

        if self.on_update:
            await self.on_update(chat_id, start_msg)

        if INACTIVITY_TIMEOUT_SECONDS > 0:
            session.inactivity_task = asyncio.create_task(self._inactivity_timeout(chat_id))

        await self.next_question(chat_id)
        return True, start_msg

    async def next_question(self, chat_id):
        session = self.sessions.get(chat_id)
        if not session or session.phase != GamePhase.PLAYING:
            return

        session.question_number += 1
        if session.question_number > session.total_questions:
            await self.end_game(chat_id)
            return

        is_stealth = session.mode == GameMode.STEALTH
        timeout = self._get_timeout(session)

        await self.recent.hydrate(chat_id)
        if self.sessions.get(chat_id) is not session or session.phase != GamePhase.PLAYING:
            return
        recent = self.recent.get(chat_id)
        if is_stealth:
            original, description, difficulty = get_stealth_word(
                session.difficulty, exclude=session.used_words, recent=recent, length=session.word_length
            )
            scrambled = ""
        else:
            original, scrambled, difficulty = get_word(
                session.difficulty, exclude=session.used_words, recent=recent, length=session.word_length
            )
        session.used_words.add(original)
        await self.recent.remember_saved(chat_id, original)
        if self.sessions.get(chat_id) is not session or session.phase != GamePhase.PLAYING:
            return

        question = Question(
            question_number=session.question_number,
            original_word=original,
            scrambled_word=scrambled,
            difficulty=difficulty.value,
            started_at=time.time(),
            timeout=timeout,
            is_stealth=is_stealth,
            description=description if is_stealth else "",
            closed=True,
        )
        session.current_question = question
        self._touch_activity(session)

        diff_emoji = {"easy": "🟢", "medium": "🟡", "hard": "🔴"}
        diff_label = {"easy": "آسان", "medium": "متوسط", "hard": "سخت"}
        de = diff_emoji.get(difficulty.value, "⚪")
        dl = diff_label.get(difficulty.value, "")
        progress = _round_progress(session.question_number, session.total_questions)
        header = (
            f"🎯 <b>سؤال {session.question_number} از {session.total_questions}</b>\n"
            f"{progress}\n"
            f"{de} {dl}\n\n"
        )

        if is_stealth:
            nbsp = "\u200c"
            char_count = len(original.replace(nbsp, ""))
            blanks = " _ " * char_count
            msg = (
                f"{header}"
                f"👁️ حالت: <b>استتار</b>\n\n"
                f"🎭 توضیح:\n<b>{description}</b>\n\n"
                f"📝 {blanks.strip()} ({char_count} حرف)\n\n"
                f"{_timer_emoji(question.timeout)} {question.timeout} ثانیه"
            )
        else:
            nbsp = "\u200c"
            letter_count = len(original.replace(nbsp, ""))
            msg = (
                f"{header}"
                f"📝 {letter_count} حرف\n\n"
                f"🔤 حروف به‌هم‌ریخته\n<blockquote><b>{_escape_html(scrambled)}</b></blockquote>\n"
                f"📝 {question.revealed_slots()}\n"
                f"{_timer_emoji(question.timeout)} {question.timeout} ثانیه"
            )

        question.fallback_text = msg
        if self.on_question:
            rich_html = question_rich_html(question, session.question_number, session.total_questions, dl)
            question.message_id = await self.on_question(chat_id, msg, rich_html)
            if self.sessions.get(chat_id) is not session or session.phase != GamePhase.PLAYING:
                return
            if question.message_id is None:
                question.closed = True
                await self.end_game(chat_id)
                return
        elif self.on_update:
            await self.on_update(chat_id, msg)

        # Start the response window once Telegram has delivered the question.
        question.started_at = time.time()
        if question.timeout > 0:
            question.deadline = time.monotonic() + question.timeout
        question.closed = False
        if session.inactivity_task and session.inactivity_task is not asyncio.current_task() and not session.inactivity_task.done():
            session.inactivity_task.cancel()
        if INACTIVITY_TIMEOUT_SECONDS > 0:
            session.inactivity_task = asyncio.create_task(self._inactivity_timeout(chat_id))

        if session.question_task and session.question_task is not asyncio.current_task() and not session.question_task.done():
            session.question_task.cancel()
        if session.hint_task and session.hint_task is not asyncio.current_task() and not session.hint_task.done():
            session.hint_task.cancel()

        if question.timeout > 0:
            session.question_task = asyncio.create_task(self._question_timeout(chat_id, question.timeout, question))

        hint_delay = self._get_hint_delay(session)
        if not is_stealth:
            session.hint_task = asyncio.create_task(self._reveal_letters(chat_id, question))
        elif hint_delay > 0:
            session.hint_task = asyncio.create_task(self._send_hint(chat_id, hint_delay, is_stealth))

    async def _reveal_letters(self, chat_id, question):
        from word_db import normalise_word
        word = normalise_word(question.original_word)
        positions = list(range(len(word)))
        random.shuffle(positions)
        if positions:
            other = next((i for i in positions[1:] if word[i] != word[positions[0]]), None)
            if other is not None:
                positions.remove(other)
                positions.insert(1, other)
        try:
            for position in positions[:2]:
                await asyncio.sleep(10)
                session = self.sessions.get(chat_id)
                if (not session or session.phase != GamePhase.PLAYING
                        or session.current_question is not question or not question.accepts_guess()):
                    return
                question.revealed.add(position)
                if self.on_reveal:
                    await self.on_reveal(chat_id, question)
        except asyncio.CancelledError:
            return

    async def handle_guess(self, chat_id, user_id, username, display_name, guess):
        session = self.sessions.get(chat_id)
        if not session or session.phase != GamePhase.PLAYING:
            return False, "", 0

        question = session.current_question
        if not question or not question.accepts_guess():
            return False, "", 0

        if not verify_guess(guess, question.original_word):
            return False, "", 0

        now = time.time()
        elapsed = now - question.started_at
        self._touch_activity(session)

        if user_id not in session.players:
            session.players[user_id] = Player(user_id=user_id, username=username, display_name=display_name)

        player = session.players[user_id]
        for other_id, other in session.players.items():
            if other_id != user_id:
                other.streak = 0
        question.answered_by = user_id
        question.answer_time = elapsed
        question._answered = True

        multiplier = self._get_multiplier(session)
        base_points = CORRECT_POINTS * multiplier

        timeout = question.timeout
        speed_bonus = max(0, int(SPEED_BONUS_MAX * max(0, 1 - elapsed / timeout))) if timeout > 0 else 0

        streak_bonus = STREAK_BONUS * multiplier if player.streak > 0 else 0
        player.streak += 1
        if player.streak > player.best_streak:
            player.best_streak = player.streak

        total_points = base_points + speed_bonus + streak_bonus
        player.total_score += total_points
        player.questions_correct += 1
        player.last_answer_time = now
        question.points_awarded = total_points

        speed_pct = max(0, int(100 * (1 - elapsed / timeout))) if timeout > 0 else 50
        speed_icon = "⚡" if speed_pct > 70 else ("⏱️" if speed_pct > 40 else "😮")
        streak_text = f" | 🔥 برد پیاپی: +{streak_bonus}" if streak_bonus > 0 else ""
        safe_name = _escape_html(display_name)

        msg = (
            f"✅ <b>آفرین {safe_name}!</b>\n"
            f"⏱️ {elapsed:.1f} ثانیه {speed_icon}\n"
            f"📊 +{total_points} امتیاز (پایه: {base_points} + سرعت: {speed_bonus}){streak_text}\n"
            f"🔑 کلمه: <b>{_escape_html(display_word(question.original_word))}</b>"
        )

        if session.question_task and session.question_task is not asyncio.current_task() and not session.question_task.done():
            session.question_task.cancel()
        if session.hint_task and session.hint_task is not asyncio.current_task() and not session.hint_task.done():
            session.hint_task.cancel()
        if session.inactivity_task and not session.inactivity_task.done():
            session.inactivity_task.cancel()
            session.inactivity_task = asyncio.create_task(self._inactivity_timeout(chat_id))

        session.questions.append(question)
        async def advance_after_delay():
            if self.on_update:
                await self.on_update(chat_id, msg)
            await asyncio.sleep(QUESTION_DELAY_SECONDS)
            if self.sessions.get(chat_id) is session and session.current_question is question:
                await self.next_question(chat_id)

        session.question_task = asyncio.create_task(advance_after_delay())
        return True, msg, total_points

    async def end_game(self, chat_id):
        session = self.sessions.get(chat_id)
        if not session:
            return
        session.phase = GamePhase.FINISHED
        session.finished_at = time.time()

        for task in [session.question_task, session.hint_task, session.inactivity_task]:
            if task and task is not asyncio.current_task() and not task.done():
                task.cancel()

        sorted_players = sorted(session.players.values(), key=lambda p: p.total_score, reverse=True)

        if sorted_players:
            game_results = self._format_final_results(session, sorted_players)
        else:
            game_results = "══════════════════════════\n🏆 <b>پایان بازی</b> 🏆\n══════════════════════════\n\n😢 کسی شرکت نکرد!"

        if self.on_finished:
            await self.on_finished(chat_id, game_results)
        elif self.on_update:
            await self.on_update(chat_id, game_results)
        if self.on_game_end:
            await self.on_game_end(chat_id, list(session.players.keys()))
        asyncio.create_task(self._cleanup_session(chat_id))

    async def _cleanup_session(self, chat_id: int) -> None:
        """Drop finished sessions so `sessions` does not grow forever."""
        try:
            await asyncio.sleep(300)
        except asyncio.CancelledError:
            return
        session = self.sessions.get(chat_id)
        if session and session.phase == GamePhase.FINISHED:
            self.sessions.pop(chat_id, None)

    async def _inactivity_timeout(self, chat_id):
        try:
            await asyncio.sleep(INACTIVITY_TIMEOUT_SECONDS)
        except asyncio.CancelledError:
            return
        session = self.sessions.get(chat_id)
        if not session or session.phase != GamePhase.PLAYING:
            return
        question = session.current_question
        if question and question.answered_by is None:
            nbsp = "\u200c"
            msg = f"⏰ <b>بی{nbsp}اکتیویتی! زمان تمام شد!</b>\n🔑 کلمه: <b>{_escape_html(display_word(question.original_word))}</b>"
            if self.on_update:
                await self.on_update(chat_id, msg)
            for p in session.players.values():
                p.streak = 0
            session.questions.append(question)
        await self.end_game(chat_id)

    async def _question_timeout(self, chat_id, timeout, question=None):
        session = self.sessions.get(chat_id)
        if not session or session.phase != GamePhase.PLAYING:
            return
        question = question or session.current_question
        if not question:
            return
        delay = max(0, question.deadline - time.monotonic()) if timeout > 0 and question.deadline is not None else timeout
        try:
            await asyncio.sleep(delay)
        except asyncio.CancelledError:
            return
        session = self.sessions.get(chat_id)
        if not session or session.phase != GamePhase.PLAYING:
            return
        if session.current_question is not question or question.answered_by is not None or question.closed:
            return
        # Close before any Telegram request can yield control to a late guess.
        question.closed = True
        if session.hint_task and not session.hint_task.done():
            session.hint_task.cancel()
        msg = f"⏰ <b>زمان تمام شد!</b>\n🔑 کلمه صحیح: <b>{_escape_html(display_word(question.original_word))}</b>\n😔 کسی جواب نداد!"
        if self.on_update:
            await self.on_update(chat_id, msg)
        if self.sessions.get(chat_id) is not session or session.phase != GamePhase.PLAYING:
            return
        for p in session.players.values():
            p.streak = 0
        session.questions.append(question)
        if session.inactivity_task and not session.inactivity_task.done():
            session.inactivity_task.cancel()
            session.inactivity_task = asyncio.create_task(self._inactivity_timeout(chat_id))
        await asyncio.sleep(QUESTION_DELAY_SECONDS)
        if self.sessions.get(chat_id) is session and session.current_question is question:
            await self.next_question(chat_id)

    async def _send_hint(self, chat_id, delay, is_stealth=False):
        try:
            await asyncio.sleep(delay)
        except asyncio.CancelledError:
            return
        session = self.sessions.get(chat_id)
        if not session or session.phase != GamePhase.PLAYING:
            return
        question = session.current_question
        if not question or not question.accepts_guess() or question.hint_revealed:
            return
        question.hint_revealed = True
        word = question.original_word
        nbsp = "\u200c"
        char_count = len(word.replace(nbsp, ""))
        clue = get_clue(word, 1 if is_stealth else 0)
        if not clue:
            return
        hint = f"💡 <b>راهنمای سؤال {question.question_number}:</b> {_escape_html(clue)}"
        if self.on_update:
            await self.on_update(chat_id, hint)

    def get_or_create_session(self, chat_id):
        if chat_id not in self.sessions or self.sessions[chat_id].phase in (GamePhase.IDLE, GamePhase.FINISHED):
            self.sessions[chat_id] = GameSession(chat_id=chat_id, created_at=time.time())
        return self.sessions[chat_id]

    async def stop_game(self, chat_id):
        session = self.sessions.get(chat_id)
        if not session or session.phase != GamePhase.PLAYING:
            return False, "⚠️ بازی فعالی وجود ندارد."
        for task in [session.question_task, session.hint_task, session.inactivity_task]:
            if task and task is not asyncio.current_task() and not task.done():
                task.cancel()
        session.phase = GamePhase.FINISHED
        session.finished_at = time.time()
        sorted_players = sorted(session.players.values(), key=lambda p: p.total_score, reverse=True)
        result = "⏹ <b>بازی متوقف شد!</b>"
        if sorted_players:
            result += "\n\n" + self._format_in_game_leaderboard(session, sorted_players)
        if self.on_finished:
            await self.on_finished(chat_id, result)
        elif self.on_update:
            await self.on_update(chat_id, result)
        if self.on_game_end:
            await self.on_game_end(chat_id, list(session.players.keys()))
        return True, "🔄 بازی متوقف شد."

    def _format_in_game_leaderboard(self, session, sorted_players):
        lines = ["📊 <b>جدول امتیازات این بازی</b>", "━━━━━━━━━━━━━━━━━━━━━━━━━━\n"]
        medals = ["🥇", "🥈", "🥉", "4️⃣", "5️⃣", "6️⃣", "7️⃣", "8️⃣", "9️⃣", "🔟"]
        for i, p in enumerate(sorted_players):
            medal = medals[i] if i < len(medals) else f"{i+1}."
            badge = " 👑" if i == 0 else ""
            name = _escape_html(p.display_name.lstrip("@"))
            lines.append(f"{medal} <b>{name}</b>{badge} — ⭐ {p.total_score} امتیاز | ✅ {p.questions_correct}/{session.question_number}")
        return "\n".join(lines)

    def _format_final_results(self, session, sorted_players):
        mode_icons = {GameMode.NORMAL: "🎮", GameMode.BLITZ: "⚡", GameMode.STEALTH: "🕵️"}
        mode_names = {GameMode.NORMAL: "عادی", GameMode.BLITZ: "بلیتز برق", GameMode.STEALTH: "استتار"}
        icon = mode_icons.get(session.mode, "🎮")
        mname = mode_names.get(session.mode, "عادی")
        lines = ["══════════════════════════", f"{icon} <b>پایان بازی</b> 🏆", "══════════════════════════\n", f"🎯 حالت: {mname}\n"]
        medals = ["🥇", "🥈", "🥉", "4️⃣", "5️⃣", "6️⃣", "7️⃣", "8️⃣", "9️⃣", "🔟"]
        for i, p in enumerate(sorted_players):
            medal = medals[i] if i < len(medals) else f"{i+1}."
            badge = " 👑" if i == 0 else ""
            accuracy = (p.questions_correct / session.total_questions * 100) if session.total_questions > 0 else 0
            name = _escape_html(p.display_name.lstrip("@"))
            lines.append(f"{medal} <b>{name}</b>{badge}\n   ⭐ {p.total_score} امتیاز | ✅ {p.questions_correct}/{session.total_questions} ({accuracy:.0f}%) | 🔥 بهترین: {p.best_streak}")
        if sorted_players:
            champion = sorted_players[0]
            champ_name = _escape_html(champion.display_name.lstrip("@"))
            lines.append(f"\n🎉 <b>تبریک به {champ_name}!</b> 🎉")
            lines.append(f"📈 امتیاز نهایی: {champion.total_score}")
        return "\n".join(lines)


engine = GameEngine()
