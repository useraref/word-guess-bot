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
import config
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
        self.assertEqual(set(MODES), {"normal", "blitz", "stealth", "wordle", "memory", "reaction", "spy", "minesweeper"})

    async def test_normal_mode_has_ten_rounds_and_advances_after_a_winner(self):
        state = self.service._new_game("normal", [{"id": 101}])
        self.assertEqual((state["round"], state["total_rounds"]), (1, 10))
        self.service._advance_word_round("normal", state,
                                         winner={"id": 101, "first_name": "آرمان"})
        self.assertEqual(state["round"], 2)
        self.assertEqual(state["results"][0]["winner_id"], 101)
        self.assertEqual(state["last_result"], "دور 1: آرمان درست گفت.")

    async def test_normal_mode_timeout_moves_to_next_question(self):
        import aiosqlite

        room_id = "F1B2C3D4E5F60718"
        state = self.service._new_game("normal", [{"id": 101}])
        state.update(deadline=time.time() - 1, max_players=2)
        async with aiosqlite.connect(self.service.db_path) as conn:
            await conn.execute("INSERT INTO mini_rooms VALUES(?,?,?,?,?,?,?)",
                               (room_id, 101, "normal", "playing", json.dumps(state), 1, 1))
            await conn.execute(
                "INSERT INTO mini_room_players(room_id,user_id,first_name,username,joined_at) VALUES(?,?,?,?,?)",
                (room_id, 101, "آرمان", "", 1),
            )
            await conn.commit()
        view = await self.service._room_view(room_id, {"id": 101, "first_name": "آرمان"})
        self.assertEqual(view["state"]["round"], 2)
        self.assertIn("زمان تمام شد", view["state"]["last_result"])
        self.assertEqual(view["status"], "playing")

    async def test_minesweeper_first_click_is_safe_and_board_is_private(self):
        import aiosqlite

        room_id = "E1B2C3D4E5F60718"
        players = [{"id": 101, "name": "آرمان"}, {"id": 202, "name": "سارا"}]
        state = self.service._new_game("minesweeper", players)
        state["boards"]["101"]["mines"] = list(range(10))
        state["boards"]["202"]["mines"] = list(range(20, 30))
        async with aiosqlite.connect(self.service.db_path) as conn:
            await conn.execute("INSERT INTO mini_rooms VALUES(?,?,?,?,?,?,?)",
                               (room_id, 101, "minesweeper", "playing", json.dumps(state), 1, 1))
            await conn.executemany(
                "INSERT INTO mini_room_players(room_id,user_id,first_name,username,joined_at) VALUES(?,?,?,?,?)",
                [(room_id, 101, "آرمان", "", 1), (room_id, 202, "سارا", "", 2)],
            )
            await self.service._apply_action(conn, room_id, "minesweeper", state, players,
                                             {"id": 101, "first_name": "آرمان"}, "mine_reveal", {"cell": 0})
            await conn.execute("UPDATE mini_rooms SET state_json=? WHERE room_id=?",
                               (json.dumps(state), room_id))
            await conn.commit()
        board = state["boards"]["101"]
        self.assertNotIn(0, board["mines"])
        self.assertIn(0, board["revealed"])
        view = await self.service._room_view(room_id, {"id": 101, "first_name": "آرمان"})
        other_view = await self.service._room_view(room_id, {"id": 202, "first_name": "سارا"})
        self.assertNotIn("boards", view["state"])
        self.assertNotIn("mines", view["private"]["board"])
        self.assertNotIn("mines", other_view["private"]["board"])
        self.assertEqual(view["private"]["board"]["revealed"].get("0"),
                         self.service._mine_neighbors(0, board["mines"]))

    async def test_room_view_redacts_spy_secret_from_other_players(self):
        import aiosqlite

        room_id = "A1B2C3D4E5F60718"
        state = {"phase": "discussion", "spy_id": 101, "location": "سینما",
                 "category": "تفریح", "questions": [], "votes": {}, "deadline": time.time() + 90}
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
                         {"role": "civilian", "location": "سینما", "category": "تفریح",
                          "my_question_count": 0, "answered_questions": []})
        self.assertEqual(spy_view["private"],
                         {"role": "spy", "my_question_count": 0, "answered_questions": []})
        self.assertNotIn("spy_id", civilian_view["state"])
        self.assertNotIn("location", civilian_view["state"])
        self.assertNotIn("category", civilian_view["state"])
        self.assertEqual(civilian_view["user_id"], 202)

    async def test_spy_questions_can_be_answered_and_vote_tie_favors_spy(self):
        import aiosqlite

        room_id = "B1B2C3D4E5F60718"
        players = [{"id": 101, "name": "آرمان"}, {"id": 202, "name": "سارا"},
                   {"id": 303, "name": "ندا"}]
        state = {"phase": "discussion", "spy_id": 303, "location": "موزه", "category": "فرهنگ",
                 "questions": [{"user_id": 101, "target_id": 202, "name": "آرمان", "text": "اینجا شلوغ است؟", "answers": []}],
                 "votes": {}, "deadline": time.time() + 90, "turn_order": [101, 202, 303],
                 "turn_index": 0, "turns_per_player": 2, "pending_question": 0}
        async with aiosqlite.connect(self.service.db_path) as conn:
            await conn.execute("INSERT INTO mini_rooms VALUES(?,?,?,?,?,?,?)",
                               (room_id, 101, "spy", "playing", json.dumps(state), 1, 1))
            await self.service._apply_action(conn, room_id, "spy", state, players,
                                             {"id": 202, "first_name": "سارا"}, "question_answer",
                                             {"question_index": 0, "text": "گاهی خلوت می‌شود."})
            self.assertEqual(state["questions"][0]["answers"][0]["user_id"], 202)
        self.assertEqual(state["turn_index"], 1)
        state["votes"] = {"101": 202, "202": 101}
        self.assertTrue(self.service._spy_won_vote(state))
        state["votes"] = {"101": 303, "202": 303, "303": 101}
        self.assertFalse(self.service._spy_won_vote(state))

    async def test_game_setup_applies_round_and_wordle_preferences(self):
        normal = self.service._new_game("normal", [{"id": 101}], {"rounds": 4})
        self.assertEqual(normal["total_rounds"], 4)
        wordle = self.service._new_game("wordle", [{"id": 101}],
                                        {"rounds": 3, "word_length": 7, "difficulty": "hard"})
        self.assertEqual((wordle["word_length"], wordle["total_rounds"], wordle["difficulty"]),
                         (7, 3, "hard"))
        self.assertEqual(len(wordle["answer"]), 7)

    async def test_wordle_round_advances_after_correct_guess(self):
        players = [{"id": 101, "first_name": "آرمان"}, {"id": 202, "first_name": "سارا"}]
        state = self.service._new_game("wordle", players, {"rounds": 3, "word_length": 5})
        first_answer = state["answer"]
        self.service._advance_wordle_round(state, players, winner=players[0])
        self.assertEqual(state["round"], 2)
        self.assertNotEqual(state["answer"], first_answer)
        self.assertEqual(state["round_results"][0]["winner_id"], 101)

    async def test_spy_discussion_and_vote_advance_when_players_are_away(self):
        import aiosqlite

        room_id = "C1B2C3D4E5F60718"
        state = {"phase": "discussion", "spy_id": 202, "location": "موزه", "category": "فرهنگ",
                 "questions": [], "votes": {}, "deadline": time.time() - 1}
        async with aiosqlite.connect(self.service.db_path) as conn:
            await conn.execute("INSERT INTO mini_rooms VALUES(?,?,?,?,?,?,?)",
                               (room_id, 101, "spy", "playing", json.dumps(state), 1, 1))
            await conn.executemany(
                "INSERT INTO mini_room_players(room_id,user_id,first_name,username,joined_at) VALUES(?,?,?,?,?)",
                [(room_id, 101, "آرمان", "", 1), (room_id, 202, "سارا", "", 2),
                 (room_id, 303, "ندا", "", 3)],
            )
            await conn.commit()
        view = await self.service._room_view(room_id, {"id": 101, "first_name": "آرمان"})
        self.assertEqual(view["state"]["phase"], "vote")
        state["phase"] = "vote"; state["deadline"] = time.time() - 1
        async with aiosqlite.connect(self.service.db_path) as conn:
            await conn.execute("UPDATE mini_rooms SET state_json=? WHERE room_id=?",
                               (json.dumps(state), room_id))
            await conn.commit()
        view = await self.service._room_view(room_id, {"id": 101, "first_name": "آرمان"})
        self.assertEqual(view["status"], "ended")
        self.assertIn("جاسوس", view["state"]["result"])

    async def test_memory_sequence_is_hidden_as_soon_as_reveal_phase_ends(self):
        import aiosqlite

        room_id = "D1B2C3D4E5F60718"
        sequence = ["◆", "●", "▲", "✦"]
        state = {"phase": "memory_input", "sequence": sequence, "choices": sequence,
                 "show_until": time.time() - 1, "deadline": time.time() + 40, "submitted": {}}
        async with aiosqlite.connect(self.service.db_path) as conn:
            await conn.execute("INSERT INTO mini_rooms VALUES(?,?,?,?,?,?,?)",
                               (room_id, 101, "memory", "playing", json.dumps(state), 1, 1))
            await conn.execute(
                "INSERT INTO mini_room_players(room_id,user_id,first_name,username,joined_at) VALUES(?,?,?,?,?)",
                (room_id, 101, "آرمان", "", 1),
            )
            await conn.commit()
        view = await self.service._room_view(room_id, {"id": 101, "first_name": "آرمان"})
        self.assertNotIn("sequence", view["state"])
        self.assertNotIn("sequence", view["private"])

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
