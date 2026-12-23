# -*- coding: utf-8 -*-
"""v1.1 のモックテスト (実サーバーに接続しない)。

対象: ExecuteInherit の JWT 生成と呼び出し、曲・難易度指定ライブ、
ライブパネルのセレクト用ヘルパー、DM 進捗文面と獲得石の集計、
保存庫の Discord ユーザー紐付け。

実行: PYTHONPATH=~/workspace/.deps python3 -m unittest tests.test_v11 -v
"""
import base64
import hashlib
import hmac
import json
import os
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sekai_client import (  # noqa: E402
    SekaiClient, SekaiApiError, create_inherit_verify_token,
    INHERIT_JWT_KEY, INHERIT_VERIFY_TOKEN_HEADER,
)
from panel_helpers import (  # noqa: E402
    paginate_songs, song_options, difficulty_options, song_page_text,
)
from botlog import build_dm_progress_text, build_stone_summary_text  # noqa: E402
from store import AccountStore  # noqa: E402


def _b64url_decode(s):
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


FAKE_MASTER = {
    "musics": [
        {"id": 1, "title": "Tell Your World", "secForMusicScoreMaker": 122,
         "fillerSec": 9.0},
        {"id": 2, "title": "ロキ", "secForMusicScoreMaker": 106,
         "fillerSec": 8.989},
    ],
    "musicDifficulties": [
        {"id": 1, "musicId": 1, "musicDifficulty": "easy", "totalNoteCount": 220},
        {"id": 2, "musicId": 1, "musicDifficulty": "normal", "totalNoteCount": 492},
        {"id": 3, "musicId": 1, "musicDifficulty": "hard", "totalNoteCount": 719},
        {"id": 4, "musicId": 1, "musicDifficulty": "expert", "totalNoteCount": 961},
        {"id": 5, "musicId": 1, "musicDifficulty": "master", "totalNoteCount": 1147},
        {"id": 6, "musicId": 2, "musicDifficulty": "easy", "totalNoteCount": 166},
        {"id": 7, "musicId": 2, "musicDifficulty": "normal", "totalNoteCount": 296},
        {"id": 8, "musicId": 2, "musicDifficulty": "hard", "totalNoteCount": 635},
        {"id": 9, "musicId": 2, "musicDifficulty": "expert", "totalNoteCount": 827},
        {"id": 10, "musicId": 2, "musicDifficulty": "master", "totalNoteCount": 975},
    ],
    "musicVocals": [
        {"id": 1, "musicId": 1, "musicVocalType": "original_song"},
        {"id": 2, "musicId": 2, "musicVocalType": "original_song"},
        {"id": 3, "musicId": 2, "musicVocalType": "sekai"},
    ],
}


class TestResolveLiveParams(unittest.TestCase):
    def test_tell_your_world_easy(self):
        p = SekaiClient.resolve_live_params(FAKE_MASTER, 1, "easy")
        self.assertEqual(p["musicDifficultyId"], 1)
        self.assertEqual(p["musicVocalId"], 1)
        self.assertEqual(p["totalNoteCount"], 220)
        self.assertEqual(p["title"], "Tell Your World")
        self.assertAlmostEqual(p["songSeconds"], 131.0)

    def test_roki_normal(self):
        p = SekaiClient.resolve_live_params(FAKE_MASTER, 2, "normal")
        self.assertEqual(p["musicDifficultyId"], 7)
        self.assertEqual(p["musicVocalId"], 2)
        self.assertEqual(p["totalNoteCount"], 296)
        self.assertEqual(p["title"], "ロキ")
        self.assertAlmostEqual(p["songSeconds"], 114.989)

    def test_unknown_music_raises(self):
        with self.assertRaises(SekaiApiError):
            SekaiClient.resolve_live_params(FAKE_MASTER, 999, "easy")

    def test_unknown_difficulty_raises(self):
        with self.assertRaises(SekaiApiError):
            SekaiClient.resolve_live_params(FAKE_MASTER, 1, "append")


class TestRunLiveWithMusicParams(unittest.TestCase):
    def test_passes_music_params_to_start_and_clear(self):
        import time as time_module

        client = SekaiClient()
        client.user_id = 111
        start_kwargs = {}
        clear_kwargs = {}

        def fake_start(**kwargs):
            start_kwargs.update(kwargs)
            return {"userLiveId": "live-uuid-2"}

        def fake_clear(user_live_id, score=80000, **kwargs):
            clear_kwargs.update(kwargs)
            return {"beforeEventPoint": 1006, "afterEventPoint": 1509,
                    "userExpResult": {}}

        slept = []
        with patch.object(client, "live_start", side_effect=fake_start), \
             patch.object(client, "live_clear", side_effect=fake_clear), \
             patch.object(time_module, "sleep", side_effect=lambda s: slept.append(s)):
            out = client.run_live_once(music_id=2, music_difficulty_id=7,
                                       music_vocal_id=3, total_note_count=296)
        self.assertEqual(start_kwargs["music_id"], 2)
        self.assertEqual(start_kwargs["music_difficulty_id"], 7)
        self.assertEqual(start_kwargs["music_vocal_id"], 3)
        # ロキ normal の総ノーツ数 296 をクリア時に渡すこと。
        self.assertEqual(clear_kwargs, {"perfect_count": 296, "max_combo": 296,
                                        "tap_count": 296})
        # v2.3.12: 待機は 60〜63 秒のランダム (ユーザー指定の許容範囲)。
        self.assertEqual(len(slept), 1)
        self.assertGreaterEqual(slept[0], 60)
        self.assertLessEqual(slept[0], 63)
        self.assertEqual(out["eventPointGain"], 503)


class TestInheritVerifyToken(unittest.TestCase):
    def test_token_is_hs256_jwt_with_inherit_id_and_password(self):
        token = create_inherit_verify_token("ABCDEFGHIJKLMNOP", "a1b2c3d4")
        parts = token.split(".")
        self.assertEqual(len(parts), 3)
        header = json.loads(_b64url_decode(parts[0]))
        payload = json.loads(_b64url_decode(parts[1]))
        self.assertEqual(header, {"typ": "JWT", "alg": "HS256"})
        self.assertEqual(payload, {"inheritId": "ABCDEFGHIJKLMNOP",
                                   "password": "a1b2c3d4"})
        # 署名を HMAC-SHA256 で検証する。
        signing = f"{parts[0]}.{parts[1]}".encode("ascii")
        expected = hmac.new(INHERIT_JWT_KEY.encode("ascii"), signing,
                            hashlib.sha256).digest()
        self.assertEqual(base64.urlsafe_b64encode(expected).rstrip(b"="),
                         parts[2].encode("ascii"))

    def test_token_is_deterministic(self):
        a = create_inherit_verify_token("ABCDEFGHIJKLMNOP", "a1b2c3d4")
        b = create_inherit_verify_token("ABCDEFGHIJKLMNOP", "a1b2c3d4")
        self.assertEqual(a, b)


class TestExecuteInherit(unittest.TestCase):
    def _client(self):
        client = SekaiClient()
        client.login = lambda: {"sessionToken": "fake-session-token"}
        return client

    def test_verify_then_execute_with_header(self):
        client = self._client()
        calls = []

        def fake_raw(method, url, payload=None, session_token=None, cookie=None,
                     extra_headers=None):
            calls.append({"method": method, "url": url, "payload": payload,
                          "extra_headers": extra_headers})
            if url.endswith("?isExecuteInherit=false"):
                return {"userId": 222}
            return {"credential": "fake-credential",
                    "afterUserGamedata": {"userId": 222},
                    "beforeUserGamedata": {"userId": 111}}

        with patch.object(client, "_raw", side_effect=fake_raw):
            out = client.execute_inherit("ABCDEFGHIJKLMNOP", "a1b2c3d4")
        self.assertEqual(len(calls), 2)
        self.assertTrue(calls[0]["url"].endswith(
            "/inherit/user/ABCDEFGHIJKLMNOP?isExecuteInherit=false"))
        self.assertTrue(calls[1]["url"].endswith(
            "/inherit/user/ABCDEFGHIJKLMNOP?isExecuteInherit=true"))
        for c in calls:
            self.assertEqual(c["method"], "POST")
            self.assertEqual(c["payload"], {})
            self.assertIn(INHERIT_VERIFY_TOKEN_HEADER, c["extra_headers"])
            self.assertEqual(
                c["extra_headers"][INHERIT_VERIFY_TOKEN_HEADER],
                create_inherit_verify_token("ABCDEFGHIJKLMNOP", "a1b2c3d4"))
        self.assertEqual(out["userId"], 222)
        self.assertEqual(client.user_id, 222)
        self.assertEqual(client.credential, "fake-credential")

    def test_verify_first_false_calls_once(self):
        client = self._client()
        calls = []

        def fake_raw(method, url, payload=None, session_token=None, cookie=None,
                     extra_headers=None):
            calls.append(url)
            return {"credential": "fake-credential",
                    "afterUserGamedata": {"userId": 333}}

        with patch.object(client, "_raw", side_effect=fake_raw):
            out = client.execute_inherit("ABCDEFGHIJKLMNOP", "a1b2c3d4",
                                         verify_first=False)
        self.assertEqual(len(calls), 1)
        self.assertTrue(calls[0].endswith("?isExecuteInherit=true"))
        self.assertEqual(out["userId"], 333)

    def test_cookie_is_passed_to_raw(self):
        client = self._client()
        seen = {}

        def fake_raw(method, url, payload=None, session_token=None, cookie=None,
                     extra_headers=None):
            seen["cookie"] = cookie
            return {"credential": "fake-credential",
                    "afterUserGamedata": {"userId": 555}}

        with patch.object(client, "_raw", side_effect=fake_raw):
            client.execute_inherit("ABCDEFGHIJKLMNOP", "a1b2c3d4",
                                   verify_first=False, cookie="ck-value")
        self.assertEqual(seen["cookie"], "ck-value")

    def test_missing_credential_raises(self):
        client = self._client()

        def fake_raw(method, url, payload=None, session_token=None, cookie=None,
                     extra_headers=None):
            return {"afterUserGamedata": {"userId": 444}}

        with patch.object(client, "_raw", side_effect=fake_raw):
            with self.assertRaises(SekaiApiError):
                client.execute_inherit("ABCDEFGHIJKLMNOP", "a1b2c3d4",
                                       verify_first=False)


class TestPanelHelpers(unittest.TestCase):
    def _musics(self, n):
        return [{"id": i + 1, "title": f"曲{i + 1}",
                 "secForMusicScoreMaker": 100, "fillerSec": 5.0}
                for i in range(n)]

    def test_paginate_744_songs(self):
        musics = self._musics(744)
        items, page_count, page = paginate_songs(musics, 0)
        self.assertEqual(page_count, 30)
        self.assertEqual(len(items), 25)
        self.assertEqual(items[0]["id"], 1)
        items, _, page = paginate_songs(musics, 29)
        self.assertEqual(len(items), 19)
        self.assertEqual(items[-1]["id"], 744)
        self.assertEqual(page, 29)

    def test_paginate_clamps_out_of_range(self):
        musics = self._musics(744)
        _, _, page = paginate_songs(musics, 100)
        self.assertEqual(page, 29)
        _, _, page = paginate_songs(musics, -1)
        self.assertEqual(page, 0)

    def test_song_options(self):
        opts = song_options(self._musics(2))
        self.assertEqual(len(opts), 2)
        self.assertEqual(opts[0]["label"], "曲1")
        self.assertEqual(opts[0]["value"], "1")
        self.assertEqual(opts[0]["description"], "約105秒")

    def test_difficulty_options_order_and_no_append(self):
        opts = difficulty_options(FAKE_MASTER, 2)
        self.assertEqual([o["value"] for o in opts],
                         ["easy", "normal", "hard", "expert", "master"])

    def test_song_page_text(self):
        self.assertEqual(song_page_text(0, 30), "曲を選んでください (1/30 ページ)")
        self.assertEqual(song_page_text(29, 30), "曲を選んでください (30/30 ページ)")


class TestBoostOptions(unittest.TestCase):
    def test_boost_options(self):
        from panel_helpers import boost_options, boost_stock_text, BOOST_DEFAULT
        opts = boost_options()
        self.assertEqual([o["value"] for o in opts], ["0", "1", "5", "10"])
        self.assertEqual(BOOST_DEFAULT, "10")
        self.assertIn("35倍", opts[3]["description"])
        self.assertIn("+17,605P", opts[3]["description"])
        self.assertIn("5倍", opts[1]["description"])
        self.assertEqual(boost_stock_text(25), "現在のブースト: 25")
        self.assertEqual(boost_stock_text(None), "")


class TestRunLiveLoop(unittest.TestCase):
    def _client_with_stock(self, stock, clear_stocks):
        """get_boost_state が stock を返し、run_live_once が
        clear_stocks から在庫を順に返すクライアントを作る。"""
        client = SekaiClient()
        client.user_id = 111
        calls = []

        def fake_get_boost_state():
            return stock, {}

        def fake_run_live_once(**kwargs):
            calls.append(kwargs.get("boost_count"))
            next_stock = clear_stocks.pop(0) if clear_stocks else 0
            return {"userLiveId": f"live-{len(calls)}",
                    "eventPointGain": 503 * {0: 1, 1: 5, 5: 25, 10: 35}.get(
                        kwargs.get("boost_count") or 0, 1),
                    "response": {"updatedResources": {
                        "userBoost": {"current": next_stock}}}}

        client.get_boost_state = fake_get_boost_state
        client.run_live_once = fake_run_live_once
        return client, calls

    def test_boost_10_until_empty(self):
        client, calls = self._client_with_stock(25, [15, 5, 0])
        params = {"musicId": 2, "musicDifficultyId": 7, "musicVocalId": 2,
                  "totalNoteCount": 296, "title": "ロキ"}
        progress = []
        out = client.run_live_loop(params, boost=10,
                                   progress_callback=progress.append)
        self.assertEqual(calls, [10, 10, 5])
        self.assertEqual(len(out["lives"]), 3)
        self.assertEqual(out["lives"][0]["boostUsed"], 10)
        self.assertEqual(out["lives"][2]["boostUsed"], 5)
        self.assertEqual(out["totalEventPointGain"], 17605 * 2 + 12575)
        self.assertEqual(out["finalBoost"], 0)
        self.assertEqual(out["stoppedReason"], "boost_empty")
        self.assertEqual(len(progress), 3)
        self.assertEqual(progress[-1]["stock"], 0)

    def test_boost_0_runs_once(self):
        client, calls = self._client_with_stock(25, [25])
        params = {"musicId": 1, "musicDifficultyId": 1, "musicVocalId": 1,
                  "totalNoteCount": 220, "title": "Tell Your World"}
        out = client.run_live_loop(params, boost=0)
        self.assertEqual(calls, [0])
        self.assertEqual(len(out["lives"]), 1)
        self.assertEqual(out["totalEventPointGain"], 503)
        self.assertEqual(out["stoppedReason"], "done_once")

    def test_boost_empty_runs_zero_lives(self):
        client, calls = self._client_with_stock(0, [])
        params = {"musicId": 1, "musicDifficultyId": 1, "musicVocalId": 1,
                  "totalNoteCount": 220, "title": "Tell Your World"}
        out = client.run_live_loop(params, boost=10)
        self.assertEqual(calls, [])
        self.assertEqual(out["lives"], [])
        self.assertEqual(out["stoppedReason"], "boost_empty")

    def test_boost_11_raises(self):
        client, _ = self._client_with_stock(25, [])
        params = {"musicId": 1, "musicDifficultyId": 1, "musicVocalId": 1,
                  "totalNoteCount": 220, "title": "Tell Your World"}
        with self.assertRaises(SekaiApiError):
            client.run_live_loop(params, boost=11)

    def test_stock_fallback_without_updated_resources(self):
        client = SekaiClient()
        client.user_id = 111
        client.get_boost_state = lambda: (12, {})
        seen = []

        def fake_run_live_once(**kwargs):
            seen.append(kwargs.get("boost_count"))
            # クリア応答に userBoost が無い場合。
            return {"userLiveId": "live-1", "eventPointGain": 17605,
                    "response": {}}

        client.run_live_once = fake_run_live_once
        params = {"musicId": 1, "musicDifficultyId": 1, "musicVocalId": 1,
                  "totalNoteCount": 220, "title": "Tell Your World"}
        out = client.run_live_loop(params, boost=10)
        # 12 -> 10 で 1 回、残り 2 で 1 回 (2 で回す)、残り 0 で終了。
        self.assertEqual(seen, [10, 2])
        self.assertEqual(out["finalBoost"], 0)
        self.assertEqual(out["stoppedReason"], "boost_empty")


class TestBoostStockParsing(unittest.TestCase):
    def test_stock_from_response(self):
        self.assertEqual(
            SekaiClient._boost_stock_from_response(
                {"updatedResources": {"userBoost": {"current": 15}}}, 25), 15)
        self.assertEqual(
            SekaiClient._boost_stock_from_response({"updatedResources": {}}, 25),
            25)
        self.assertEqual(
            SekaiClient._boost_stock_from_response(None, 25), 25)

    def test_boost_stock_of_user_data(self):
        self.assertEqual(
            SekaiClient.boost_stock_of({"userBoost": {"current": 25}}), 25)
        self.assertEqual(SekaiClient.boost_stock_of({}), 0)
        self.assertEqual(
            SekaiClient.boost_items_of(
                {"userBoostItems": [{"boostItemId": 2, "quantity": 5},
                                    {"boostItemId": 1, "quantity": 3}]}),
            {2: 5, 1: 3})


class TestDmProgressText(unittest.TestCase):
    def test_progress_states(self):
        states = [
            {"index": 1, "userId": 111, "stage": "ストーリー", "status": "進行中",
             "story_done": 12, "story_total": 423, "crystals_gained": 600,
             "crystals": None, "inherit_id": None, "cause": None},
            {"index": 2, "userId": 222, "stage": "引き継ぎ", "status": "完了",
             "story_done": 423, "story_total": 423, "crystals_gained": 4210,
             "crystals": 4210, "inherit_id": "ABCDEFGHIJKLMNOP", "cause": None},
            {"index": 3, "userId": 333, "stage": "ライブ", "status": "停止",
             "story_done": 0, "story_total": 423, "crystals_gained": 0,
             "crystals": None, "inherit_id": None, "cause": "409 invalid_live"},
        ]
        text = build_dm_progress_text(states, 3)
        self.assertIn("完了 1/3", text)
        self.assertIn("ストーリー閲覧中 (12/423)", text)
        self.assertIn("獲得石 600", text)
        self.assertIn("完了 クリスタル 4210 (獲得石 4210)", text)
        self.assertIn("引き継ぎID: ABCDEFGHIJKLMNOP", text)
        self.assertIn("停止 (ライブ) 原因: 409 invalid_live", text)
        self.assertIn("合計獲得石: 4810", text)

    def test_empty_states(self):
        states = [{"index": 1, "userId": None, "stage": "登録", "status": "進行中",
                   "story_done": 0, "story_total": 423, "crystals_gained": 0,
                   "crystals": None, "inherit_id": None, "cause": None}]
        text = build_dm_progress_text(states, 1)
        self.assertIn("完了 0/1", text)
        self.assertIn("登録中…", text)
        self.assertIn("合計獲得石: 0", text)


class TestStoneSummaryCrystals(unittest.TestCase):
    def test_summary_shows_gained_and_total(self):
        import datetime
        made = [{"userId": 111, "inheritId": "AAAAAAAAAAAAAAAA", "password": "a1b2c3d4",
                 "crystals": 4210, "crystalsGained": 4210},
                {"userId": 222, "inheritId": "BBBBBBBBBBBBBBBB", "password": "e5f6g7h8",
                 "crystals": 4050, "crystalsGained": 4050}]
        now = datetime.datetime(2026, 11, 29, 15, 0,
                                tzinfo=datetime.timezone.utc)
        text, filename = build_stone_summary_text(made, [], now=now)
        self.assertEqual(filename, "石4050垢2個.txt")
        self.assertIn("合計獲得石: 8260", text)
        self.assertIn("獲得石: 4210", text)
        self.assertIn("獲得石: 4050", text)


class TestStoreDiscordLink(unittest.TestCase):
    def test_upsert_and_find_by_discord_user(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = AccountStore(key_path=os.path.join(tmp, "key.bin"),
                                 store_path=os.path.join(tmp, "accounts.json.enc"))
            account = {"userId": 111, "credential": "c1", "discord_user_id": 999,
                       "inheritId": "AAAAAAAAAAAAAAAA"}
            store.upsert_user_account(account)
            found = store.find_by_discord_user(999)
            self.assertIsNotNone(found)
            self.assertEqual(found["userId"], 111)
            self.assertIsNone(store.find_by_discord_user(123))
            # 同じ userId で置き換える (重複しない)。
            account2 = dict(account, credential="c2")
            store.upsert_user_account(account2)
            accounts = store.load()
            self.assertEqual(len(accounts), 1)
            self.assertEqual(accounts[0]["credential"], "c2")
            self.assertEqual(store.find_by_discord_user("999")["userId"], 111)


class TestStory404Skip(unittest.TestCase):
    def _client_with_404s(self, n_404, then_read=0):
        client = SekaiClient()
        client.user_id = 111
        episodes = [("event_story", 1001144 + i) for i in range(n_404)]
        episodes += [("unit_story", 30000 + i) for i in range(then_read)]
        client.iter_story_episodes = lambda master, event_episodes="first_only": episodes
        client.story_condition_map = lambda master: {}
        calls = {"n": 0}

        def fake_read_story(story_type, episode_id, user_id=None):
            calls["n"] += 1
            if story_type == "event_story":
                # 実物の read_story は 404 を {"result": "unavailable"} で返す。
                return {"result": "unavailable", "response": {}}
            return {"result": "read",
                    "response": {"obtainedResources": [
                        {"resourceType": "jewel", "quantity": 50}]}}

        client.read_story = fake_read_story
        return client, calls

    def test_404_twelve_in_a_row_does_not_abort(self):
        # 404 が 12 回続いても中断せず、全部 unavailable でスキップする。
        client, calls = self._client_with_404s(12, then_read=1)
        records = []
        out = client.read_all_stories({}, record_callback=records.append)
        self.assertEqual(calls["n"], 13)
        self.assertEqual(out["progress"]["error"], 0)
        self.assertEqual(out["progress"]["skipped"], 12)
        self.assertEqual(out["progress"]["unavailable"], 12)
        self.assertEqual(out["progress"]["read"], 1)
        self.assertEqual(out["crystals"], 50)
        self.assertEqual([r["result"] for r in records[:12]], ["unavailable"] * 12)

    def test_404_does_not_count_toward_consecutive_errors(self):
        # 404 が 9 回続いた後の 500 エラー 1 回では中断しない (連続エラーは 1)。
        client = SekaiClient()
        client.user_id = 111
        episodes = [("event_story", 1001144 + i) for i in range(9)]
        episodes.append(("event_story", 1001200))
        episodes.append(("unit_story", 30000))
        client.iter_story_episodes = lambda master, event_episodes="first_only": episodes
        client.story_condition_map = lambda master: {}

        def fake_read_story(story_type, episode_id, user_id=None):
            if episode_id == 1001200:
                raise SekaiApiError("server error", status=500)
            if story_type == "event_story":
                return {"result": "unavailable", "response": {}}
            return {"result": "read", "response": {"obtainedResources": []}}

        client.read_story = fake_read_story
        out = client.read_all_stories({})
        self.assertEqual(out["progress"]["error"], 1)
        self.assertEqual(out["progress"]["skipped"], 9)
        self.assertEqual(out["progress"]["unavailable"], 9)
        self.assertEqual(out["progress"]["read"], 1)

    def test_read_story_returns_unavailable_on_404(self):
        # read_story 自体が 404 を {"result": "unavailable"} で返すこと。
        client = SekaiClient()
        client.user_id = 111

        def fake_request(method, path, payload=None, need_auth=True,
                         need_cookie=True, extra_headers=None):
            raise SekaiApiError("HTTP 404", status=404, body={})

        client._request = fake_request
        out = client.read_story("event_story", 1001144)
        self.assertEqual(out["result"], "unavailable")


if __name__ == "__main__":
    unittest.main()
