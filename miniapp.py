"""Secure Telegram Mini App API and persistent multiplayer rooms."""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import secrets
import time
from collections import defaultdict, deque
from pathlib import Path
from urllib.parse import parse_qsl

import aiosqlite
from aiohttp import web

import config
from word_db import Difficulty, get_stealth_word, get_word, normalise_word, verify_guess
from wordle_game import evaluate

logger = logging.getLogger(__name__)
ROOT = Path(__file__).resolve().parent / "webapp"
MODES = {
    "normal": {"name": "عادی", "sub": "حدس واژه با سرعت گروه", "players": "۲ تا ۶"},
    "blitz": {"name": "بلیتز", "sub": "واژه، زمان کمتر، امتیاز بیشتر", "players": "۲ تا ۶"},
    "stealth": {"name": "استتار", "sub": "حل واژه از روی توضیح", "players": "۲ تا ۶"},
    "wordle": {"name": "وردل", "sub": "رنگ حروف را کشف کن", "players": "۲ تا ۶"},
    "memory": {"name": "حافظه", "sub": "الگوی نمادها را به خاطر بسپار", "players": "۲ تا ۶"},
    "reaction": {"name": "واکنش سریع", "sub": "هم‌زمان بزن؛ سریع‌تر امتیاز بگیر", "players": "۲ تا ۶"},
    "spy": {"name": "جاسوس", "sub": "سؤال بپرس؛ هویت پنهان را پیدا کن", "players": "۳ تا ۶"},
    "minesweeper": {"name": "مین‌روب", "sub": "شبکه را پاک‌سازی کن؛ هر خانه می‌تواند آخرین باشد", "players": "تکی یا گروهی"},
}
LOCATIONS = [
    ("سینما", "تفریح"), ("فرودگاه", "سفر"), ("بیمارستان", "مکان عمومی"),
    ("ایستگاه قطار", "سفر"), ("رستوران", "غذا"), ("مدرسه", "آموزش"),
    ("استادیوم", "ورزش"), ("کتابخانه", "فرهنگ"), ("پارک آبی", "تفریح"),
    ("هتل", "سفر"), ("کارگاه نجاری", "کار"), ("موزه", "فرهنگ"),
    ("سوپرمارکت", "خرید"), ("ایستگاه آتش‌نشانی", "خدمات"),
]


def validate_init_data(init_data: str, bot_token: str, *, now: int | None = None,
                       max_age: int = 86_400) -> dict:
    """Validate Telegram WebApp initData according to Telegram's HMAC scheme."""
    if not init_data or len(init_data) > 16_384:
        raise ValueError("missing initData")
    pairs = parse_qsl(init_data, keep_blank_values=True, strict_parsing=True)
    values: dict[str, str] = {}
    for key, value in pairs:
        if key in values:
            raise ValueError("duplicate initData field")
        values[key] = value
    received_hash = values.pop("hash", "")
    if len(received_hash) != 64:
        raise ValueError("invalid initData hash")
    check_string = "\n".join(f"{key}={values[key]}" for key in sorted(values))
    secret_key = hmac.new(b"WebAppData", bot_token.encode(), hashlib.sha256).digest()
    expected_hash = hmac.new(secret_key, check_string.encode(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(received_hash, expected_hash):
        raise ValueError("initData signature mismatch")
    current = int(time.time()) if now is None else now
    try:
        auth_date = int(values["auth_date"])
        user = json.loads(values["user"])
        user_id = int(user["id"])
    except (KeyError, TypeError, ValueError, json.JSONDecodeError) as exc:
        raise ValueError("invalid initData user or auth_date") from exc
    if auth_date > current + 60 or current - auth_date > max_age:
        raise ValueError("expired initData")
    if user_id <= 0:
        raise ValueError("invalid user")
    return {"id": user_id, "first_name": str(user.get("first_name", "بازیکن"))[:80],
            "username": str(user.get("username", ""))[:64]}


class MiniAppService:
    def __init__(self, bot, *, db_path: str | None = None):
        self.bot = bot
        self.db_path = db_path
        if self.db_path is None:
            from database import DB_PATH
            self.db_path = DB_PATH
        self.bot_username = ""
        self._member_cache: dict[int, tuple[float, bool]] = {}
        self._rates: dict[int, deque[float]] = defaultdict(deque)
        self._init_lock = asyncio.Lock()
        self._rate_lock = asyncio.Lock()
        self._runner: web.AppRunner | None = None

    async def initialize(self):
        async with aiosqlite.connect(self.db_path) as conn:
            await conn.executescript("""
            CREATE TABLE IF NOT EXISTS mini_rooms (
                room_id TEXT PRIMARY KEY,
                owner_id INTEGER NOT NULL,
                mode TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'lobby',
                state_json TEXT NOT NULL DEFAULT '{}',
                created_at INTEGER NOT NULL,
                updated_at INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS mini_room_players (
                room_id TEXT NOT NULL,
                user_id INTEGER NOT NULL,
                first_name TEXT NOT NULL,
                username TEXT NOT NULL DEFAULT '',
                score INTEGER NOT NULL DEFAULT 0,
                joined_at INTEGER NOT NULL,
                PRIMARY KEY(room_id, user_id),
                FOREIGN KEY(room_id) REFERENCES mini_rooms(room_id) ON DELETE CASCADE
            );
            CREATE TABLE IF NOT EXISTS mini_room_events (
                event_id INTEGER PRIMARY KEY AUTOINCREMENT,
                room_id TEXT NOT NULL,
                user_id INTEGER NOT NULL,
                kind TEXT NOT NULL,
                content TEXT NOT NULL,
                created_at INTEGER NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_mini_room_events ON mini_room_events(room_id, event_id);
            """)
            await conn.commit()

    async def start_server(self, bind: str, port: int):
        await self.initialize()
        me = await self.bot.get_me()
        self.bot_username = me.username or ""
        app = web.Application(client_max_size=16_384, middlewares=[self._security_headers])
        app.router.add_get("/health", self.health)
        app.router.add_get("/api/me", self.api_me)
        app.router.add_get("/api/modes", self.api_modes)
        app.router.add_get("/api/my-rooms", self.api_my_rooms)
        app.router.add_post("/api/rooms", self.api_create_room)
        app.router.add_get("/api/rooms/{room_id}", self.api_room)
        app.router.add_post("/api/rooms/{room_id}/join", self.api_join_room)
        app.router.add_post("/api/rooms/{room_id}/start", self.api_start_room)
        app.router.add_post("/api/rooms/{room_id}/action", self.api_action)
        app.router.add_get("/", self.static_index)
        app.router.add_get("/{asset:.*}", self.static_asset)
        self._runner = web.AppRunner(app, access_log=None)
        await self._runner.setup()
        site = web.TCPSite(self._runner, bind, port)
        await site.start()
        logger.info("Mini App API listening on %s:%s", bind, port)

    async def stop_server(self):
        if self._runner:
            await self._runner.cleanup()
            self._runner = None

    @web.middleware
    async def _security_headers(self, request, handler):
        try:
            response = await handler(request)
        except web.HTTPException as exc:
            response = web.Response(status=exc.status, reason=exc.reason,
                                    text=exc.text, headers=exc.headers)
        if request.path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; script-src 'self' https://telegram.org; "
            "style-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net; img-src 'self' data:; "
            "connect-src 'self'; font-src 'self' data: https://cdn.jsdelivr.net; "
            "frame-ancestors https://web.telegram.org https://*.telegram.org https://t.me"
        )
        return response

    async def health(self, _request):
        return web.json_response({"ok": True})

    async def static_index(self, _request):
        return web.FileResponse(ROOT / "index.html", headers={"Cache-Control": "no-cache"})

    async def static_asset(self, request):
        name = request.match_info["asset"]
        if name not in {"app.js", "style.css"}:
            raise web.HTTPNotFound()
        path = (ROOT / name).resolve()
        if path.parent != ROOT.resolve():
            raise web.HTTPNotFound()
        return web.FileResponse(path, headers={"Cache-Control": "no-cache"})

    def _init_user(self, request) -> dict:
        header = request.headers.get("Authorization", "")
        if not header.startswith("tma "):
            raise web.HTTPUnauthorized(text="مینی‌اپ را از داخل تلگرام باز کن.")
        try:
            user = validate_init_data(header[4:], config.BOT_TOKEN)
        except ValueError as exc:
            raise web.HTTPUnauthorized(text="اطلاعات نشست تلگرام معتبر یا تازه نیست؛ مینی‌اپ را دوباره باز کن.") from exc
        return user

    async def _rate_limit(self, user_id: int):
        now = time.monotonic()
        async with self._rate_lock:
            bucket = self._rates[user_id]
            while bucket and bucket[0] < now - 60:
                bucket.popleft()
            if len(bucket) >= 120:
                raise web.HTTPTooManyRequests(text="درخواست‌ها زیاد است؛ چند لحظه صبر کن.")
            bucket.append(now)

    async def _authorized(self, request) -> dict:
        user = self._init_user(request)
        await self._rate_limit(user["id"])
        if not config.REQUIRED_CHANNEL:
            return user
        cached = self._member_cache.get(user["id"])
        if cached and cached[0] > time.monotonic() and cached[1]:
            return user
        try:
            member = await self.bot.get_chat_member(config.required_channel_id(), user["id"])
        except Exception as exc:
            logger.warning("Mini App channel membership check failed: %s", exc)
            raise web.HTTPServiceUnavailable(text="بررسی عضویت فعلاً در دسترس نیست.") from exc
        status = str(member.status)
        allowed = status in {"member", "administrator", "creator", "owner"} or (
            status == "restricted" and bool(getattr(member, "is_member", False))
        )
        self._member_cache[user["id"]] = (time.monotonic() + 60, allowed)
        if not allowed:
            raise web.HTTPForbidden(text=json.dumps({
                "error": "channel_required",
                "message": "برای ورود به مینی‌اپ، اول در کانال عضو شو و دوباره بررسی کن.",
                "join_url": config.REQUIRED_CHANNEL_URL or (
                    f"https://t.me/{config.REQUIRED_CHANNEL.lstrip('@')}"
                    if config.REQUIRED_CHANNEL.startswith("@") else ""
                ),
            }, ensure_ascii=False), content_type="application/json")
        return user

    async def api_me(self, request):
        user = await self._authorized(request)
        return web.json_response({"user": user, "modes": MODES})

    async def api_modes(self, request):
        await self._authorized(request)
        return web.json_response({"modes": MODES})

    async def api_my_rooms(self, request):
        user = await self._authorized(request)
        async with aiosqlite.connect(self.db_path) as conn:
            rows = await (await conn.execute(
                "SELECT r.room_id FROM mini_rooms r JOIN mini_room_players p ON p.room_id=r.room_id "
                "WHERE p.user_id=? ORDER BY r.updated_at DESC LIMIT 20", (user["id"],)
            )).fetchall()
        rooms = []
        for (room_id,) in rows:
            try:
                rooms.append(await self._room_view(room_id, user))
            except web.HTTPNotFound:
                continue
        return web.json_response({"rooms": rooms})

    async def _body(self, request) -> dict:
        try:
            value = await request.json()
        except (json.JSONDecodeError, ValueError) as exc:
            raise web.HTTPBadRequest(text="JSON نامعتبر است.") from exc
        if not isinstance(value, dict):
            raise web.HTTPBadRequest(text="درخواست نامعتبر است.")
        return value

    async def api_create_room(self, request):
        user = await self._authorized(request)
        body = await self._body(request)
        mode = str(body.get("mode", ""))
        if mode not in MODES:
            raise web.HTTPBadRequest(text="مود بازی معتبر نیست.")
        max_players = body.get("max_players", 6)
        minimum = 1 if mode == "minesweeper" else 2
        if type(max_players) is not int or not minimum <= max_players <= 6:
            raise web.HTTPBadRequest(text=f"ظرفیت اتاق باید بین {minimum} تا ۶ نفر باشد.")
        if mode == "spy" and max_players < 3:
            raise web.HTTPBadRequest(text="اتاق جاسوس دست‌کم به ۳ نفر ظرفیت نیاز دارد.")
        rounds = body.get("rounds", 10)
        if type(rounds) is not int or not 3 <= rounds <= 10:
            raise web.HTTPBadRequest(text="تعداد دور باید بین ۳ تا ۱۰ باشد.")
        word_length = body.get("word_length", 5)
        if type(word_length) is not int or word_length not in {4, 5, 6, 7}:
            raise web.HTTPBadRequest(text="تعداد حروف واژه باید ۴ تا ۷ باشد.")
        difficulty = body.get("difficulty", "easy")
        if difficulty not in {item.value for item in Difficulty}:
            raise web.HTTPBadRequest(text="درجه‌ی دشواری معتبر نیست.")
        now = int(time.time())
        async with aiosqlite.connect(self.db_path) as conn:
            for _ in range(5):
                room_id = secrets.token_hex(8).upper()
                try:
                    await conn.execute(
                        "INSERT INTO mini_rooms(room_id, owner_id, mode, status, state_json, created_at, updated_at) "
                        "VALUES (?, ?, ?, 'lobby', '{}', ?, ?)", (room_id, user["id"], mode, now, now),
                    )
                    break
                except aiosqlite.IntegrityError:
                    room_id = ""
            if not room_id:
                raise web.HTTPServiceUnavailable(text="ساخت کد اتاق ناموفق بود.")
            await conn.execute(
                "INSERT INTO mini_room_players(room_id,user_id,first_name,username,joined_at) VALUES(?,?,?,?,?)",
                (room_id, user["id"], user["first_name"], user["username"], now),
            )
            setup = {"max_players": max_players, "rounds": rounds,
                     "word_length": word_length, "difficulty": difficulty}
            await conn.execute("UPDATE mini_rooms SET state_json=? WHERE room_id=?",
                               (json.dumps(setup, ensure_ascii=False), room_id))
            await conn.commit()
        return web.json_response(await self._room_view(room_id, user), status=201)

    async def api_join_room(self, request):
        user = await self._authorized(request)
        room_id = self._room_id(request)
        return web.json_response(await self.join_room(user, room_id))

    async def join_room(self, user: dict, room_id: str) -> dict:
        room_id = room_id.upper()
        if len(room_id) != 16 or any(char not in "0123456789ABCDEF" for char in room_id):
            raise web.HTTPBadRequest(text="کد اتاق معتبر نیست.")
        async with aiosqlite.connect(self.db_path) as conn:
            await conn.execute("BEGIN IMMEDIATE")
            room = await (await conn.execute("SELECT mode,status,state_json FROM mini_rooms WHERE room_id=?",
                                             (room_id,))).fetchone()
            if not room:
                await conn.rollback()
                raise web.HTTPNotFound(text="اتاق پیدا نشد یا منقضی شده است.")
            existing = await (await conn.execute("SELECT 1 FROM mini_room_players WHERE room_id=? AND user_id=?",
                                                 (room_id, user["id"]))).fetchone()
            state = json.loads(room[2] or "{}")
            count = await (await conn.execute("SELECT COUNT(*) FROM mini_room_players WHERE room_id=?",
                                              (room_id,))).fetchone()
            if not existing:
                if room[1] != "lobby":
                    await conn.rollback()
                    raise web.HTTPConflict(text="بازی شروع شده و ورود بسته است.")
                if count[0] >= int(state.get("max_players", 6)):
                    await conn.rollback()
                    raise web.HTTPConflict(text="ظرفیت اتاق تکمیل است.")
                await conn.execute(
                    "INSERT INTO mini_room_players(room_id,user_id,first_name,username,joined_at) VALUES(?,?,?,?,?)",
                    (room_id, user["id"], user["first_name"], user["username"], int(time.time())),
                )
            await conn.execute("UPDATE mini_rooms SET updated_at=? WHERE room_id=?", (int(time.time()), room_id))
            await conn.commit()
        return await self._room_view(room_id, user)

    async def api_room(self, request):
        user = await self._authorized(request)
        room_id = self._room_id(request)
        async with aiosqlite.connect(self.db_path) as conn:
            member = await (await conn.execute("SELECT 1 FROM mini_room_players WHERE room_id=? AND user_id=?",
                                               (room_id, user["id"]))).fetchone()
        if not member:
            raise web.HTTPForbidden(text="ابتدا با پیوند اتاق وارد شو.")
        return web.json_response(await self._room_view(room_id, user))

    async def api_start_room(self, request):
        user = await self._authorized(request)
        room_id = self._room_id(request)
        async with aiosqlite.connect(self.db_path) as conn:
            await conn.execute("BEGIN IMMEDIATE")
            room = await (await conn.execute("SELECT owner_id,mode,status,state_json FROM mini_rooms WHERE room_id=?",
                                             (room_id,))).fetchone()
            if not room:
                await conn.rollback()
                raise web.HTTPNotFound(text="اتاق پیدا نشد.")
            if room[0] != user["id"]:
                await conn.rollback()
                raise web.HTTPForbidden(text="فقط سازنده‌ی اتاق می‌تواند بازی را شروع کند.")
            if room[2] != "lobby":
                await conn.rollback()
                raise web.HTTPConflict(text="بازی قبلاً شروع شده است.")
            players = await self._players(conn, room_id)
            minimum = 3 if room[1] == "spy" else 1 if room[1] == "minesweeper" else 2
            if len(players) < minimum:
                await conn.rollback()
                raise web.HTTPConflict(text=f"برای شروع دست‌کم {minimum} بازیکن لازم است.")
            room_setup = json.loads(room[3] or "{}")
            state = self._new_game(room[1], players, room_setup)
            state["max_players"] = int(room_setup.get("max_players", 6))
            await conn.execute("UPDATE mini_rooms SET status='playing',state_json=?,updated_at=? WHERE room_id=?",
                               (json.dumps(state, ensure_ascii=False), int(time.time()), room_id))
            await conn.commit()
        return web.json_response(await self._room_view(room_id, user))

    async def api_action(self, request):
        user = await self._authorized(request)
        room_id = self._room_id(request)
        body = await self._body(request)
        kind = str(body.get("kind", ""))
        async with aiosqlite.connect(self.db_path) as conn:
            await conn.execute("BEGIN IMMEDIATE")
            room = await (await conn.execute("SELECT mode,status,state_json FROM mini_rooms WHERE room_id=?",
                                             (room_id,))).fetchone()
            player = await (await conn.execute("SELECT first_name FROM mini_room_players WHERE room_id=? AND user_id=?",
                                               (room_id, user["id"]))).fetchone()
            if not room or not player:
                await conn.rollback()
                raise web.HTTPForbidden(text="این اتاق یا عضویت شما پیدا نشد.")
            if room[1] != "playing":
                await conn.rollback()
                raise web.HTTPConflict(text="بازی در حال اجرا نیست.")
            state = json.loads(room[2])
            players = await self._players(conn, room_id)
            try:
                await self._apply_action(conn, room_id, room[0], state, players, user, kind, body)
            except web.HTTPException:
                await conn.rollback()
                raise
            status = "ended" if state.get("phase") == "ended" else "playing"
            await conn.execute("UPDATE mini_rooms SET status=?,state_json=?,updated_at=? WHERE room_id=?",
                               (status, json.dumps(state, ensure_ascii=False), int(time.time()), room_id))
            await conn.commit()
        return web.json_response(await self._room_view(room_id, user))

    def _room_id(self, request) -> str:
        room_id = request.match_info.get("room_id", "").upper()
        if len(room_id) != 16 or any(char not in "0123456789ABCDEF" for char in room_id):
            raise web.HTTPBadRequest(text="کد اتاق معتبر نیست.")
        return room_id

    async def _players(self, conn, room_id: str) -> list[dict]:
        cursor = await conn.execute(
            "SELECT user_id,first_name,username,score FROM mini_room_players WHERE room_id=? ORDER BY joined_at,user_id",
            (room_id,),
        )
        return [{"id": row[0], "name": row[1], "username": row[2], "score": row[3]}
                for row in await cursor.fetchall()]

    def _new_game(self, mode: str, players: list[dict], settings: dict | None = None) -> dict:
        settings = settings or {}
        now = time.time()
        if mode == "minesweeper":
            boards = {}
            for player in players:
                mines = secrets.SystemRandom().sample(range(64), 10)
                boards[str(player["id"])] = {"mines": mines, "revealed": [], "flags": [],
                                               "status": "playing", "score": 0}
            return {"phase": "minesweeper", "size": 8, "mine_count": 10,
                    "deadline": now + 480, "boards": boards, "started_at": now}
        if mode == "spy":
            location, category = secrets.choice(LOCATIONS)
            spy = secrets.choice(players)["id"]
            return {"phase": "discussion", "location": location, "category": category,
                    "spy_id": spy, "questions": [], "votes": {}, "started_at": now,
                    "deadline": now + 120, "turn_order": [player["id"] for player in players],
                    "turn_index": 0, "turns_per_player": 2, "pending_question": None}
        if mode == "reaction":
            icons = ["◆", "●", "▲", "✦", "■", "⬟", "✚", "◈"]
            choices = secrets.SystemRandom().sample(icons, 6)
            target = secrets.choice(choices)
            return {"phase": "reaction", "target": target, "choices": choices,
                    "deadline": now + 15, "responded": [], "correct_order": [], "started_at": now}
        if mode == "memory":
            icons = ["◆", "●", "▲", "✦", "■", "⬟", "✚", "◈"]
            choices = secrets.SystemRandom().sample(icons, 6)
            sequence = secrets.SystemRandom().choices(choices, k=4)
            return {"phase": "show", "choices": choices, "sequence": sequence,
                    "show_until": now + 4, "deadline": now + 50,
                    "submitted": {}, "started_at": now}
        if mode in {"normal", "blitz", "stealth"}:
            return self._word_round_state(mode, 1, int(settings.get("rounds", 10)), [])
        # Wordle rooms share a hidden target; every player maintains an independent board.
        difficulty = Difficulty(settings.get("difficulty", Difficulty.EASY.value))
        word_length = int(settings.get("word_length", 5))
        word, _, _ = get_word(difficulty, exclude=set(settings.get("exclude", [])), length=word_length)
        return {"phase": "guess", "answer": word, "guesses": {}, "max_guesses": 6,
                "round": 1, "total_rounds": int(settings.get("rounds", 10)),
                "word_length": word_length, "difficulty": difficulty.value,
                "round_results": [], "started_at": now}

    def _word_round_state(self, mode: str, round_no: int, total_rounds: int,
                          results: list[dict]) -> dict:
        used = {item["word"] for item in results if item.get("word")}
        if mode == "stealth":
            word, prompt, _ = get_stealth_word(Difficulty.MEDIUM, exclude=used)
            duration = 45
        else:
            word, prompt, _ = get_word(Difficulty.MEDIUM, exclude=used)
            duration = 12 if mode == "blitz" else 30
        return {"phase": "guess", "answer": word, "prompt": prompt, "deadline": time.time() + duration,
                "attempts": {}, "round": round_no, "total_rounds": total_rounds,
                "results": results, "started_at": time.time()}

    def _advance_word_round(self, mode: str, state: dict, *, winner: dict | None = None,
                            timed_out: bool = False) -> None:
        answer = state.get("answer", "")
        round_no = int(state.get("round", 1))
        total = int(state.get("total_rounds", 10))
        results = list(state.get("results", []))
        results.append({"round": round_no, "word": answer,
                        "winner_id": winner.get("id") if winner else None,
                        "winner_name": winner.get("first_name") if winner else None,
                        "timed_out": timed_out})
        if round_no >= total:
            state.update(phase="ended", round=round_no, total_rounds=total, results=results,
                         result=f"هر {total} دور تمام شد.", answer=answer, attempts={})
            return
        next_state = self._word_round_state(mode, round_no + 1, total, results)
        next_state["last_result"] = (f"دور {round_no}: {winner['first_name']} درست گفت."
                                     if winner else f"دور {round_no}: زمان تمام شد؛ پاسخ «{answer}» بود.")
        next_state["max_players"] = state.get("max_players", 6)
        state.clear()
        state.update(next_state)

    def _advance_wordle_round(self, state: dict, players: list[dict], *, winner: dict | None = None) -> None:
        round_no = int(state.get("round", 1))
        total = int(state.get("total_rounds", 10))
        results = list(state.get("round_results", []))
        results.append({"round": round_no, "word": state["answer"],
                        "winner_id": winner.get("id") if winner else None,
                        "winner_name": winner.get("first_name") if winner else None})
        if round_no >= total:
            state.update(phase="ended", round=round_no, round_results=results,
                         answer=state["answer"], result=f"هر {total} دور وردل تمام شد.")
            return
        settings = {"difficulty": state.get("difficulty", Difficulty.EASY.value),
                    "word_length": state.get("word_length", 5), "rounds": total,
                    "exclude": {item.get("word") for item in results if item.get("word")}}
        fresh = self._new_game("wordle", players, settings)
        fresh["round"] = round_no + 1
        fresh["round_results"] = results
        fresh["last_result"] = (f"دور {round_no}: {winner['first_name']} واژه را پیدا کرد."
                                if winner else f"دور {round_no}: فرصت‌ها تمام شد؛ پاسخ «{state['answer']}» بود.")
        state.clear()
        state.update(fresh)

    async def _apply_action(self, conn, room_id: str, mode: str, state: dict,
                            players: list[dict], user: dict, kind: str, body: dict):
        uid = user["id"]
        player_ids = {item["id"] for item in players}
        if mode == "minesweeper" and kind in {"mine_reveal", "mine_flag"}:
            cell = body.get("cell")
            if type(cell) is not int or not 0 <= cell < 64:
                raise web.HTTPBadRequest(text="خانه‌ی انتخاب‌شده معتبر نیست.")
            board = state.get("boards", {}).get(str(uid))
            if not board or board.get("status") != "playing":
                raise web.HTTPConflict(text="صفحه‌ی مین‌روب تو قبلاً تمام شده است.")
            revealed, flags = board["revealed"], board["flags"]
            if kind == "mine_flag":
                if cell in revealed:
                    raise web.HTTPConflict(text="خانه‌ی بازشده را نمی‌توان علامت زد.")
                if cell in flags:
                    flags.remove(cell)
                elif len(flags) < state["mine_count"]:
                    flags.append(cell)
                else:
                    raise web.HTTPConflict(text="بیشتر از تعداد مین‌ها نمی‌توان علامت گذاشت.")
                return
            if cell in revealed or cell in flags:
                raise web.HTTPConflict(text="ابتدا علامت این خانه را بردار یا خانه‌ی دیگری انتخاب کن.")
            mines = board["mines"]
            if not revealed and cell in mines:
                mines.remove(cell)
                safe_cells = [value for value in range(64) if value != cell and value not in mines]
                mines.append(secrets.choice(safe_cells))
            if cell in mines:
                board["status"] = "lost"
                board["mine_hit"] = cell
            else:
                before = len(revealed)
                queue = [cell]
                visited = set()
                while queue:
                    current = queue.pop()
                    if current in visited or current in mines or current in flags:
                        continue
                    visited.add(current)
                    if current not in revealed:
                        revealed.append(current)
                    count = self._mine_neighbors(current, mines)
                    if count == 0:
                        queue.extend(self._mine_adjacent(current))
                score_delta = (len(revealed) - before) * 5
                board["score"] += score_delta
                if score_delta:
                    await conn.execute("UPDATE mini_room_players SET score=score+? WHERE room_id=? AND user_id=?",
                                       (score_delta, room_id, uid))
                if len(revealed) >= 54:
                    board["status"] = "won"
                    board["score"] += 50
                    await conn.execute("UPDATE mini_room_players SET score=score+50 WHERE room_id=? AND user_id=?",
                                       (room_id, uid))
            if all(item.get("status") != "playing" for item in state["boards"].values()):
                state["phase"] = "ended"
                state["result"] = "پاک‌سازی مین‌روب تمام شد؛ نتیجه‌ها ثبت شدند."
            return
        if mode == "spy":
            if state.get("phase") == "discussion" and kind == "question":
                turn_order = state.get("turn_order", [])
                turn_index = int(state.get("turn_index", 0))
                if turn_index >= len(turn_order) * int(state.get("turns_per_player", 2)):
                    raise web.HTTPConflict(text="نوبت‌های پرسش تمام شده؛ رأی‌گیری را آغاز کنید.")
                if uid != turn_order[turn_index % len(turn_order)]:
                    raise web.HTTPConflict(text="هنوز نوبت پرسش تو نیست.")
                if state.get("pending_question") is not None:
                    raise web.HTTPConflict(text="اول باید بازیکن انتخاب‌شده پاسخ دهد.")
                text = str(body.get("text", "")).strip()
                if not text or len(text) > 160:
                    raise web.HTTPBadRequest(text="سؤال باید بین ۱ تا ۱۶۰ نویسه باشد.")
                target_id = body.get("target_id")
                if type(target_id) is not int or target_id not in player_ids or target_id == uid:
                    raise web.HTTPBadRequest(text="برای سؤال، بازیکن دیگری را انتخاب کن.")
                questions = state.setdefault("questions", [])
                if sum(1 for item in questions if item["user_id"] == uid) >= 2:
                    raise web.HTTPConflict(text="دو نوبت پرسش خودت را استفاده کرده‌ای.")
                questions.append({"user_id": uid, "name": user["first_name"], "target_id": target_id,
                                  "text": text, "answers": [], "at": int(time.time())})
                state["pending_question"] = len(questions) - 1
                await conn.execute("INSERT INTO mini_room_events(room_id,user_id,kind,content,created_at) VALUES(?,?,?,?,?)",
                                   (room_id, uid, "question", text, int(time.time())))
                return
            if state.get("phase") == "discussion" and kind == "question_answer":
                index = body.get("question_index")
                answer = str(body.get("text", "")).strip()
                questions = state.setdefault("questions", [])
                if type(index) is not int or not 0 <= index < len(questions):
                    raise web.HTTPBadRequest(text="این سؤال دیگر در دسترس نیست.")
                question = questions[index]
                if index != state.get("pending_question") or uid != question.get("target_id"):
                    raise web.HTTPConflict(text="این سؤال برای پاسخ تو نیست یا نوبتش گذشته است.")
                if not answer or len(answer) > 120:
                    raise web.HTTPBadRequest(text="پاسخ باید بین ۱ تا ۱۲۰ نویسه باشد.")
                answers = question.setdefault("answers", [])
                if answers:
                    raise web.HTTPConflict(text="به این سؤال قبلاً پاسخ داده شده است.")
                answers.append({"user_id": uid, "name": user["first_name"], "text": answer,
                                "at": int(time.time())})
                state["pending_question"] = None
                state["turn_index"] = int(state.get("turn_index", 0)) + 1
                if state["turn_index"] >= len(state.get("turn_order", [])) * int(state.get("turns_per_player", 2)):
                    state["phase"] = "vote"
                    state["votes"] = {}
                    state["deadline"] = time.time() + 45
                await conn.execute("INSERT INTO mini_room_events(room_id,user_id,kind,content,created_at) VALUES(?,?,?,?,?)",
                                   (room_id, uid, "answer", answer, int(time.time())))
                return
            if state.get("phase") == "discussion" and kind == "skip_turn":
                turn_order = state.get("turn_order", [])
                turn_index = int(state.get("turn_index", 0))
                if not turn_order or uid != turn_order[turn_index % len(turn_order)]:
                    raise web.HTTPConflict(text="فقط بازیکنی که نوبتش است می‌تواند رد کند.")
                if state.get("pending_question") is not None:
                    raise web.HTTPConflict(text="تا زمانی که سؤال بی‌پاسخ است نمی‌شود نوبت را رد کرد.")
                state["turn_index"] = turn_index + 1
                if state["turn_index"] >= len(turn_order) * int(state.get("turns_per_player", 2)):
                    state["phase"] = "vote"
                    state["votes"] = {}
                    state["deadline"] = time.time() + 45
                return
            if state.get("phase") == "discussion" and kind == "guess_location":
                if uid != state.get("spy_id"):
                    raise web.HTTPForbidden(text="فقط جاسوس می‌تواند مکان را حدس بزند.")
                guess = " ".join(str(body.get("text", "")).split())
                if normalise_word(guess) == normalise_word(state["location"]):
                    await self._finish_spy(conn, room_id, state, players, spy_won=True,
                                           result="جاسوس مکان را پیدا کرد.")
                else:
                    await self._finish_spy(conn, room_id, state, players, spy_won=False,
                                           result="حدس جاسوس اشتباه بود؛ شهروندها برنده شدند.")
                return
            if state.get("phase") == "discussion" and kind == "start_vote":
                room = await (await conn.execute("SELECT owner_id FROM mini_rooms WHERE room_id=?", (room_id,))).fetchone()
                if not room or room[0] != uid:
                    raise web.HTTPForbidden(text="فقط سازنده‌ی اتاق می‌تواند رأی‌گیری را شروع کند.")
                state["phase"] = "vote"
                state["votes"] = {}
                state["deadline"] = time.time() + 45
                return
            if state.get("phase") == "vote" and kind == "vote":
                target = body.get("target_id")
                if type(target) is not int or target not in player_ids or target == uid:
                    raise web.HTTPBadRequest(text="رأی معتبر نیست.")
                state.setdefault("votes", {})[str(uid)] = target
                if len(state["votes"]) >= len(players):
                    spy_won = self._spy_won_vote(state)
                    await self._finish_spy(conn, room_id, state, players, spy_won=spy_won,
                                           result="جاسوس از رأی‌ها جان سالم به‌در برد." if spy_won
                                           else "شهروندها جاسوس را پیدا کردند.")
                return
            raise web.HTTPConflict(text="این حرکت در مرحله‌ی فعلی مجاز نیست.")

        if mode in {"normal", "blitz", "stealth"} and kind == "guess":
            if type(body.get("round")) is not int or body["round"] != state.get("round"):
                raise web.HTTPConflict(text="این سؤال عوض شده؛ دور تازه را ببین و دوباره حدس بزن.")
            if time.time() > state.get("deadline", 0):
                raise web.HTTPConflict(text="زمان پاسخ تمام شده است.")
            attempts = state.setdefault("attempts", {})
            if int(attempts.get(str(uid), 0)) >= 5:
                raise web.HTTPConflict(text="سهمیه‌ی حدس این دورت تمام شده است.")
            attempts[str(uid)] = int(attempts.get(str(uid), 0)) + 1
            guess = str(body.get("text", "")).strip()
            if len(guess) > 80:
                raise web.HTTPBadRequest(text="حدس خیلی طولانی است.")
            if verify_guess(guess, state["answer"]):
                points = 60 if mode == "blitz" else 40
                await conn.execute("UPDATE mini_room_players SET score=score+? WHERE room_id=? AND user_id=?",
                                   (points, room_id, uid))
                self._advance_word_round(mode, state, winner=user)
            return

        if mode == "wordle" and kind == "guess":
            if type(body.get("round")) is not int or body["round"] != state.get("round", 1):
                raise web.HTTPConflict(text="این دور عوض شده؛ صفحه را تازه کن و دوباره حدس بزن.")
            guess = normalise_word(str(body.get("text", "")).strip())
            if len(guess) != len(state["answer"]) or len(guess) > 12:
                raise web.HTTPBadRequest(text="حدس باید هم‌اندازه‌ی واژه‌ی بازی باشد.")
            guesses = state.setdefault("guesses", {}).setdefault(str(uid), [])
            if len(guesses) >= state["max_guesses"] or any(item["word"] == guess for item in guesses):
                raise web.HTTPConflict(text="این حدس تکراری است یا فرصت‌هایت تمام شده.")
            result = evaluate(state["answer"], guess)
            guesses.append({"word": guess, "tiles": result})
            if all(tile == "correct" for tile in result):
                points = max(10, 70 - len(guesses) * 10)
                await conn.execute("UPDATE mini_room_players SET score=score+? WHERE room_id=? AND user_id=?",
                                   (points, room_id, uid))
                state["winner_id"] = uid
                self._advance_wordle_round(state, players, winner=user)
            elif all(len(state["guesses"].get(str(player_id), [])) >= state["max_guesses"]
                     for player_id in player_ids):
                self._advance_wordle_round(state, players)
            return

        if mode == "reaction" and kind == "reaction_pick":
            if time.time() >= state.get("deadline", 0):
                raise web.HTTPConflict(text="زمان واکنش تمام شده است.")
            responded = state.setdefault("responded", [])
            if uid in responded or state["phase"] != "reaction":
                raise web.HTTPConflict(text="پاسخت قبلاً ثبت شده است.")
            index = body.get("index")
            choices = state["choices"]
            if type(index) is not int or not 0 <= index < len(choices):
                raise web.HTTPBadRequest(text="دکمه معتبر نیست.")
            responded.append(uid)
            if choices[index] == state["target"]:
                order = state.setdefault("correct_order", [])
                order.append(uid)
                points = max(5, 50 - (len(order) - 1) * 10)
                await conn.execute("UPDATE mini_room_players SET score=score+? WHERE room_id=? AND user_id=?",
                                   (points, room_id, uid))
            if len(responded) == len(players) or time.time() >= state["deadline"]:
                state["phase"] = "ended"
                state["result"] = "واکنش این راند تمام شد."
            return

        if mode == "memory" and kind == "memory_submit":
            if state["phase"] == "show" and time.time() < state["show_until"]:
                raise web.HTTPConflict(text="چند لحظه دیگر الگو پنهان می‌شود.")
            state["phase"] = "memory_input"
            sequence = body.get("sequence")
            if not isinstance(sequence, list) or len(sequence) != len(state["sequence"]):
                raise web.HTTPBadRequest(text="الگو کامل نیست.")
            if uid in state.setdefault("submitted", {}):
                raise web.HTTPConflict(text="پاسخت قبلاً ثبت شده است.")
            correct = sequence == state["sequence"]
            state["submitted"][str(uid)] = correct
            if correct:
                await conn.execute("UPDATE mini_room_players SET score=score+50 WHERE room_id=? AND user_id=?",
                                   (room_id, uid))
            if len(state["submitted"]) == len(players):
                state["phase"] = "ended"
                state["result"] = "همه پاسخ دادند."
            return
        raise web.HTTPConflict(text="این حرکت در این مود پشتیبانی نمی‌شود.")

    @staticmethod
    def _mine_adjacent(cell: int) -> list[int]:
        row, col = divmod(cell, 8)
        return [r * 8 + c for r in range(max(0, row - 1), min(8, row + 2))
                for c in range(max(0, col - 1), min(8, col + 2)) if (r, c) != (row, col)]

    @classmethod
    def _mine_neighbors(cls, cell: int, mines: list[int]) -> int:
        return sum(1 for neighbor in cls._mine_adjacent(cell) if neighbor in mines)

    async def _finish_spy(self, conn, room_id: str, state: dict, players: list[dict], *, spy_won: bool, result: str):
        state["phase"] = "ended"
        state["result"] = result
        state["spy_revealed"] = state.get("spy_id")
        state["location_revealed"] = state.get("location")
        for player in players:
            won = (player["id"] == state.get("spy_id")) if spy_won else (player["id"] != state.get("spy_id"))
            if won:
                await conn.execute("UPDATE mini_room_players SET score=score+50 WHERE room_id=? AND user_id=?",
                                   (room_id, player["id"]))

    def _spy_won_vote(self, state: dict) -> bool:
        tally: dict[int, int] = {}
        for vote in state.get("votes", {}).values():
            tally[vote] = tally.get(vote, 0) + 1
        if not tally:
            return True
        highest = max(tally.values())
        accused = [target_id for target_id, count in tally.items() if count == highest]
        return len(accused) != 1 or accused[0] != state.get("spy_id")

    async def _room_view(self, room_id: str, user: dict) -> dict:
        async with aiosqlite.connect(self.db_path) as conn:
            conn.row_factory = aiosqlite.Row
            room = await (await conn.execute("SELECT * FROM mini_rooms WHERE room_id=?", (room_id,))).fetchone()
            if not room:
                raise web.HTTPNotFound(text="اتاق پیدا نشد.")
            room_status = room["status"]
            if room["status"] == "playing":
                state = json.loads(room["state_json"] or "{}")
                now = time.time()
                if room["mode"] == "spy" and state.get("phase") == "discussion" and now >= state.get("deadline", 0):
                    state["phase"] = "vote"
                    state["votes"] = {}
                    state["deadline"] = now + 45
                    await conn.execute("UPDATE mini_rooms SET state_json=?,updated_at=? WHERE room_id=?",
                                       (json.dumps(state, ensure_ascii=False), int(now), room_id))
                    await conn.commit()
                elif room["mode"] == "spy" and state.get("phase") == "vote" and now >= state.get("deadline", 0):
                    players = await self._players(conn, room_id)
                    spy_won = self._spy_won_vote(state)
                    result = "جاسوس از رأی‌ها جان سالم به‌در برد." if spy_won else "شهروندها جاسوس را پیدا کردند."
                    await self._finish_spy(conn, room_id, state, players, spy_won=spy_won, result=result)
                    await conn.execute("UPDATE mini_rooms SET status='ended',state_json=?,updated_at=? WHERE room_id=?",
                                       (json.dumps(state, ensure_ascii=False), int(now), room_id))
                    await conn.commit()
                    room_status = "ended"
                elif state.get("phase") == "show" and now >= state.get("show_until", 0):
                    state["phase"] = "memory_input"
                    await conn.execute("UPDATE mini_rooms SET state_json=?,updated_at=? WHERE room_id=?",
                                       (json.dumps(state, ensure_ascii=False), int(now), room_id))
                    await conn.commit()
                elif room["mode"] in {"normal", "blitz", "stealth"} and now >= state.get("deadline", 0):
                    self._advance_word_round(room["mode"], state, timed_out=True)
                    next_status = "ended" if state.get("phase") == "ended" else "playing"
                    await conn.execute("UPDATE mini_rooms SET status=?,state_json=?,updated_at=? WHERE room_id=?",
                                       (next_status, json.dumps(state, ensure_ascii=False), int(now), room_id))
                    await conn.commit()
                    room_status = next_status
                elif state.get("deadline") and now >= state["deadline"]:
                    state["phase"] = "ended"
                    state["result"] = "زمان این دور تمام شد."
                    if room["mode"] == "minesweeper":
                        for board in state.get("boards", {}).values():
                            if board.get("status") == "playing":
                                board["status"] = "timeout"
                    await conn.execute("UPDATE mini_rooms SET status='ended',state_json=?,updated_at=? WHERE room_id=?",
                                       (json.dumps(state, ensure_ascii=False), int(now), room_id))
                    await conn.commit()
                    room_status = "ended"
            else:
                state = json.loads(room["state_json"] or "{}")
            players = await self._players(conn, room_id)
            events = await (await conn.execute(
                "SELECT user_id,kind,content,created_at FROM mini_room_events WHERE room_id=? ORDER BY event_id DESC LIMIT 50",
                (room_id,),
            )).fetchall()
        mode = room["mode"]
        private: dict = {}
        public = {key: value for key, value in state.items()
                  if key not in {"answer", "spy_id", "location", "category", "sequence",
                                 "guesses", "submitted", "votes", "attempts", "boards"}}
        if mode == "spy" and room["status"] != "lobby":
            private["role"] = "spy" if state.get("spy_id") == user["id"] else "civilian"
            if state.get("spy_id") != user["id"]:
                private["location"] = state.get("location")
                private["category"] = state.get("category")
            private["my_question_count"] = sum(1 for item in state.get("questions", [])
                                                if item.get("user_id") == user["id"])
            private["answered_questions"] = [index for index, item in enumerate(state.get("questions", []))
                                               if any(answer.get("user_id") == user["id"]
                                                      for answer in item.get("answers", []))]
            if state.get("phase") == "ended":
                public["spy_revealed"] = state.get("spy_revealed")
                public["location_revealed"] = state.get("location_revealed")
            public["votes_count"] = len(state.get("votes", {}))
            public["questions"] = state.get("questions", [])[-20:]
            public["turn_index"] = int(state.get("turn_index", 0))
            public["total_turns"] = len(state.get("turn_order", [])) * int(state.get("turns_per_player", 2))
            public["current_turn_user_id"] = (
                state["turn_order"][state["turn_index"] % len(state["turn_order"])]
                if state.get("phase") == "discussion" and state.get("turn_order")
                and state.get("turn_index", 0) < len(state["turn_order"]) * int(state.get("turns_per_player", 2))
                else None
            )
            public["pending_question"] = state.get("pending_question")
        if mode == "wordle":
            private["guesses"] = state.get("guesses", {}).get(str(user["id"]), [])
            public["max_guesses"] = state.get("max_guesses", 6)
            if state.get("phase") == "ended":
                public["answer_revealed"] = state.get("answer")
        if mode in {"normal", "blitz", "stealth"}:
            private["my_attempts"] = state.get("attempts", {}).get(str(user["id"]), 0)
            if state.get("phase") == "ended":
                public["answer_revealed"] = state.get("answer")
        if mode == "memory":
            private["submitted"] = state.get("submitted", {}).get(str(user["id"]))
            if state.get("phase") == "show":
                public["sequence"] = state.get("sequence", [])
            public["submitted_count"] = len(state.get("submitted", {}))
        if mode == "reaction":
            private["responded"] = user["id"] in state.get("responded", [])
            public["responded_count"] = len(state.get("responded", []))
        if mode == "minesweeper":
            board = state.get("boards", {}).get(str(user["id"]), {})
            mines = board.get("mines", [])
            revealed = board.get("revealed", [])
            private_board = {
                "size": state.get("size", 8), "mine_count": state.get("mine_count", 10),
                "revealed": {str(cell): self._mine_neighbors(cell, mines) for cell in revealed},
                "flags": board.get("flags", []), "status": board.get("status", "playing"),
                "score": board.get("score", 0),
            }
            if board.get("status") != "playing":
                private_board["mines"] = mines
                private_board["mine_hit"] = board.get("mine_hit")
            private["board"] = private_board
        public["my_vote"] = state.get("votes", {}).get(str(user["id"]))
        public["my_attempts"] = state.get("attempts", {}).get(str(user["id"]), 0)
        names = {player["id"]: player["name"] for player in players}
        public["events"] = [{"name": names.get(event[0], "بازیکن"), "kind": event[1],
                             "text": event[2], "created_at": event[3]} for event in reversed(events)]
        return {"room_id": room_id, "user_id": user["id"], "mode": mode, "mode_info": MODES[mode],
                "status": room_status, "owner_id": room["owner_id"],
                "players": players, "max_players": int(state.get("max_players", 6)),
                "state": public, "private": private,
                "is_owner": room["owner_id"] == user["id"],
                "min_players": 3 if mode == "spy" else 1 if mode == "minesweeper" else 2,
                "invite_url": f"https://t.me/{self.bot_username}?start=room_{room_id}"}
