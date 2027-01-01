import hashlib
import hmac
import json
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlencode

import aiohttp
from miniapp import MODES, MiniAppService, validate_init_data


def signed_init_data(token, user_id=101, auth_date=None):
    fields = {
        "auth_date": str(auth_date if auth_date is not None else int(time.time())),
        "query_id": "AAE-test",
        "user": json.dumps({"id": user_id, "first_name": "آرمان", "username": "arman"}),
    }
    check = "\n".join(f"{key}={fields[key]}" for key in sorted(fields))
    secret = hmac.new(b"WebAppData", token.encode(), hashlib.sha256).digest()
    fields["hash"] = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
    return urlencode(fields)


class InitDataTests(unittest.TestCase):
    def test_accepts_valid_telegram_signature_and_returns_minimal_user(self):
        user = validate_init_data(signed_init_data("test-token"), "test-token")
        self.assertEqual(user, {"id": 101, "first_name": "آرمان", "username": "arman"})

    def test_rejects_tampered_or_expired_data(self):
        data = signed_init_data("test-token")
        with self.assertRaises(ValueError):
            validate_init_data(data.replace("arman", "hacker"), "test-token")
        with self.assertRaises(ValueError):
            validate_init_data(signed_init_data("test-token", auth_date=100), "test-token", now=100_000)

    def test_rejects_duplicate_fields(self):
        data = signed_init_data("test-token") + "&auth_date=123"
        with self.assertRaises(ValueError):
            validate_init_data(data, "test-token")


class MiniAppRoomTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.service = MiniAppService(object(), db_path=str(Path(self.temp.name) / "mini.db"))
        self.service.bot_username = "test_bot"
        await self.service.initialize()

    async def asyncTearDown(self):
        self.temp.cleanup()

    async def test_mode_catalog_contains_spy_and_all_existing_modes(self):
        self.assertEqual(set(MODES), {"normal", "blitz", "stealth", "wordle", "memory", "reaction", "spy"})

    async def test_room_view_redacts_spy_secret_from_other_players(self):
        import aiosqlite

        room_id = "A1B2C3D4E5F60718"
        state = {"phase": "discussion", "spy_id": 101, "location": "سینما",
                 "category": "تفریح", "questions": [], "votes": {}}
        async with aiosqlite.connect(self.service.db_path) as conn:
            await conn.execute("INSERT INTO mini_rooms VALUES(?,?,?,?,?,?,?)",
                               (room_id, 101, "spy", "playing", json.dumps(state), 1, 1))
            await conn.executemany(
                "INSERT INTO mini_room_players(room_id,user_id,first_name,username,joined_at) VALUES(?,?,?,?,?)",
                [(room_id, 101, "آرمان", "", 1), (room_id, 202, "سارا", "", 2)],
            )
            await conn.commit()
        civilian_view = await self.service._room_view(room_id, {"id": 202, "first_name": "سارا"})
        spy_view = await self.service._room_view(room_id, {"id": 101, "first_name": "آرمان"})
        self.assertEqual(civilian_view["private"],
                         {"role": "civilian", "location": "سینما", "category": "تفریح"})
        self.assertEqual(spy_view["private"], {"role": "spy"})
        self.assertNotIn("spy_id", civilian_view["state"])
        self.assertNotIn("location", civilian_view["state"])
        self.assertNotIn("category", civilian_view["state"])
        self.assertEqual(civilian_view["user_id"], 202)

    async def test_http_server_serves_shell_and_requires_telegram_auth_for_api(self):
        self.service.bot = SimpleNamespace(get_me=lambda: None)

        async def get_me():
            return SimpleNamespace(username="test_bot")

        self.service.bot.get_me = get_me
        await self.service.start_server("127.0.0.1", 0)
        try:
            site = next(iter(self.service._runner.sites))
            port = site._server.sockets[0].getsockname()[1]
            async with aiohttp.ClientSession() as session:
                async with session.get(f"http://127.0.0.1:{port}/health") as response:
                    self.assertEqual(response.status, 200)
                    self.assertTrue((await response.json())["ok"])
                async with session.get(f"http://127.0.0.1:{port}/") as response:
                    self.assertEqual(response.status, 200)
                    self.assertIn("واژه‌لند", await response.text())
                async with session.get(f"http://127.0.0.1:{port}/api/me") as response:
                    self.assertEqual(response.status, 401)
                    self.assertEqual(response.headers.get("Cache-Control"), "no-store")
        finally:
            await self.service.stop_server()


if __name__ == "__main__":
    unittest.main()
