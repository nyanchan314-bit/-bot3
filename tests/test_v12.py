# -*- coding: utf-8 -*-
"""v1.2 / v1.2.1 のモックテスト (実サーバーに接続しない)。

対象: マスター取得の高速化 (Cookie 付き並列 + フォールバック)、
イベントボーナスデッキ、楽曲購入 (ミュージックカード)、
run_stone_flow の master stage 送出とキャッシュ再利用、
botlog の DM 文面 (経過時間・マスター進捗・楽曲購入表示・state 適用・
まとめ txt の楽曲購入行)。
bot.py の View・定期更新タスク・起動時取得タスク自体は discord 依存のため対象外
(py_compile のみ)。

実行: PYTHONPATH=~/workspace/.deps python3 -m unittest tests.test_v12 -v
"""
import json
import os
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import requests  # noqa: E402
from sekai_crypt import encrypt  # noqa: E402
from sekai_client import SekaiClient, SekaiApiError, load_cached_master  # noqa: E402
from botlog import (build_dm_progress_text, build_stone_summary_text,
                    apply_dm_progress_state)  # noqa: E402


def _dm_state(**over):
    s = {"index": 1, "userId": "820000000000000001", "stage": "登録",
         "status": "進行中", "story_done": 0, "story_total": 423,
         "crystals_gained": 0, "crystals": None, "inherit_id": None,
         "cause": None, "stage_started_at": None}
    s.update(over)
    return s


class TestDmProgressElapsed(unittest.TestCase):
    def test_elapsed_shown_after_30s(self):
        s = _dm_state(stage="ライブ", stage_started_at=time.monotonic() - 45)
        text = build_dm_progress_text([s], 1)
        self.assertIn("ライブ実行中… (45秒経過)", text)

    def test_elapsed_hidden_under_30s(self):
        s = _dm_state(stage="ライブ", stage_started_at=time.monotonic() - 5)
        text = build_dm_progress_text([s], 1)
        self.assertIn("ライブ実行中…", text)
        self.assertNotIn("秒経過", text)

    def test_elapsed_hidden_without_started_at(self):
        s = _dm_state(stage="ライブ")
        text = build_dm_progress_text([s], 1)
        self.assertIn("ライブ実行中…", text)
        self.assertNotIn("秒経過", text)


class TestDmProgressMaster(unittest.TestCase):
    def test_master_progress_text(self):
        s = _dm_state(stage="マスター", master_done=3, master_total=7,
                      master_bytes=100 * 1024 * 1024,
                      master_total_bytes=270 * 1024 * 1024,
                      master_elapsed=12.5, master_mode="parallel-cookie")
        text = build_dm_progress_text([s], 1)
        self.assertIn("マスター取得中 (Cookie 付き並列)… 3/7 件・100.0 MB / 270 MB・12秒経過", text)

    def test_master_progress_unknown_total(self):
        # 認証付き逐次は bytes を返さないため MB は出さない。件数が主表示。
        s = _dm_state(stage="マスター", master_done=1, master_total=7,
                      master_bytes=0, master_total_bytes=None,
                      master_elapsed=2.0, master_mode="sequential-auth")
        text = build_dm_progress_text([s], 1)
        self.assertIn("マスター取得中 (認証付き逐次)… 1/7 件・2秒経過", text)
        self.assertNotIn("MB", text)

    def test_master_progress_no_mode_no_mb(self):
        s = _dm_state(stage="マスター", master_done=0, master_total=7,
                      master_bytes=0, master_total_bytes=None,
                      master_elapsed=5.0)
        text = build_dm_progress_text([s], 1)
        self.assertIn("マスター取得中… 0/7 件・5秒経過", text)
        self.assertNotIn("MB", text)

    def test_master_cached_text(self):
        s = _dm_state(stage="マスター読込済み", master_keys=417)
        text = build_dm_progress_text([s], 1)
        self.assertIn("マスター読込済み (417 キー)・キャッシュ", text)


class TestDmProgressMusicShop(unittest.TestCase):
    def test_music_shop_progress_text(self):
        s = _dm_state(stage="楽曲購入", music_done=5, music_total=744,
                      music_spent=10, music_left=20)
        text = build_dm_progress_text([s], 1)
        self.assertIn("楽曲購入中… 5/744 曲・ミュージックカード 10 枚消費・残り 20 枚", text)

    def test_done_line_shows_music_bought(self):
        s = _dm_state(status="完了", crystals=21040, crystals_gained=21040,
                      inherit_id="abcdefgh12345678", music_bought=120)
        text = build_dm_progress_text([s], 1)
        self.assertIn("楽曲 120曲購入", text)


class TestApplyDmProgressState(unittest.TestCase):
    def test_stage_change_sets_started_at(self):
        s = _dm_state()
        apply_dm_progress_state(s, {"stage": "registered",
                                    "userId": "820000000000000001"}, now=1000.0)
        self.assertEqual(s["stage"], "チュートリアル")
        self.assertEqual(s["stage_started_at"], 1000.0)
        self.assertEqual(s["userId"], "820000000000000001")

    def test_same_stage_keeps_started_at(self):
        s = _dm_state(stage="ライブ", stage_started_at=900.0)
        apply_dm_progress_state(s, {"stage": "live"}, now=1000.0)
        self.assertEqual(s["stage_started_at"], 900.0)

    def test_master_progress_stored(self):
        s = _dm_state()
        apply_dm_progress_state(
            s, {"stage": "master", "done": 3, "total": 7,
                "bytes": 100 * 1024 * 1024,
                "total_bytes": 270 * 1024 * 1024, "elapsed": 12.5,
                "mode": "parallel-cookie"},
            now=1000.0)
        self.assertEqual(s["stage"], "マスター")
        self.assertEqual(s["master_done"], 3)
        self.assertEqual(s["master_total"], 7)
        self.assertEqual(s["master_elapsed"], 12.5)
        self.assertEqual(s["master_mode"], "parallel-cookie")

    def test_master_done_stored_without_stage_change(self):
        s = _dm_state(stage="マスター", stage_started_at=900.0)
        apply_dm_progress_state(
            s, {"stage": "master_done", "keys": 417, "seconds": 25.0,
                "mode": "parallel-cookie"}, now=1000.0)
        self.assertEqual(s["stage"], "マスター")
        self.assertEqual(s["master_keys"], 417)
        self.assertEqual(s["master_mode"], "parallel-cookie")

    def test_master_cached_sets_stage(self):
        s = _dm_state(stage="チュートリアル", stage_started_at=900.0)
        apply_dm_progress_state(
            s, {"stage": "master_cached", "keys": 417}, now=1000.0)
        self.assertEqual(s["stage"], "マスター読込済み")
        self.assertEqual(s["master_keys"], 417)
        self.assertEqual(s["stage_started_at"], 1000.0)

    def test_story_progress_defaults_to_423(self):
        # total が無い進捗イベントはフローが読む 423 話で受ける
        # (全話 2071 ではない。v2 で分母を直した)。
        s = _dm_state()
        s.pop("story_total", None)
        apply_dm_progress_state(
            s, {"stage": "story", "done": 5}, now=1000.0)
        self.assertEqual(s["stage"], "ストーリー")
        self.assertEqual(s["story_done"], 5)
        self.assertEqual(s["story_total"], 423)

    def test_story_text_defaults_to_423(self):
        s = _dm_state(stage="ストーリー", story_done=5)
        s.pop("story_total", None)
        text = build_dm_progress_text([s], 1)
        self.assertIn("ストーリー閲覧中 (5/423)", text)

    def test_music_shop_progress_stored(self):
        s = _dm_state()
        apply_dm_progress_state(
            s, {"stage": "music_shop", "done": 5, "total": 744,
                "spentCards": 10, "cardsLeft": 20}, now=1000.0)
        self.assertEqual(s["stage"], "楽曲購入")
        self.assertEqual(s["music_done"], 5)
        self.assertEqual(s["music_spent"], 10)
        self.assertEqual(s["music_left"], 20)

    def test_account_done_stores_music(self):
        s = _dm_state()
        apply_dm_progress_state(
            s, {"stage": "account_done", "userId": "820000000000000001",
                "crystals": 21040, "crystalsGained": 21040,
                "inheritId": "abcdefgh12345678",
                "musicBought": 120, "musicSpent": 240}, now=1000.0)
        self.assertEqual(s["status"], "完了")
        self.assertEqual(s["music_bought"], 120)
        self.assertEqual(s["music_spent_total"], 240)


class TestSummaryMusic(unittest.TestCase):
    def test_summary_shows_music_lines(self):
        made = [{"userId": "820000000000000001", "inheritId": "abcdefgh12345678",
                 "password": "abcd1234", "crystals": 21040,
                 "crystalsGained": 21040, "musicBought": 120,
                 "musicSpent": 240}]
        text, filename = build_stone_summary_text(made, [])
        self.assertIn("楽曲購入: 合計 120 曲", text)
        self.assertIn("楽曲購入: 120 曲 (ミュージックカード 240 枚消費)", text)
        self.assertEqual(filename, "石21040垢1個.txt")

    def test_summary_without_music_unchanged(self):
        made = [{"userId": "820000000000000001", "inheritId": "abcdefgh12345678",
                 "password": "abcd1234", "crystals": 21040,
                 "crystalsGained": 21040}]
        text, _filename = build_stone_summary_text(made, [])
        self.assertNotIn("楽曲購入", text)


class FakeResp:
    """requests.Response の代用。"""

    def __init__(self, status_code=200, content=b"", headers=None):
        self.status_code = status_code
        self.content = content
        self.headers = headers or {}

    def iter_content(self, chunk_size=1024 * 1024):
        # ストリーミング経路 (v2.3) の代用。content を chunk_size ずつ返す。
        for i in range(0, len(self.content), chunk_size):
            yield self.content[i:i + chunk_size]


def make_fake_session(parts, status=200, record=None):
    """requests.Session の代用を作る。parts は {entry: dict}。
    URL は API_BASE + "/" + entry 形のため entry を切り出す。
    record があれば各リクエストのヘッダを記録する。"""

    class FakeSession:
        def __init__(self):
            pass

        def request(self, method, url, headers=None, timeout=None, **kwargs):
            if record is not None:
                record.append(dict(headers or {}))
            entry = url.split("/api/", 1)[1]
            part = parts.get(entry)
            if part is None or status != 200:
                return FakeResp(status, b"")
            body = encrypt(part)
            return FakeResp(200, body, {"Content-Length": str(len(body))})

        def close(self):
            pass

    return FakeSession


def split_entries(n=7):
    return [f"suitemasterfile/7.1.0.95/0{i}_hash{i}" for i in range(n)]


def split_parts(n=7):
    return {e: {f"k{i}": i} for i, e in enumerate(split_entries(n))}


class TestMasterParallelCookie(unittest.TestCase):
    def _client_with_entries(self, entries):
        client = SekaiClient()
        client.user_id = 111
        client.suite_master_split_path = list(entries)
        patcher = patch.object(
            client, "ensure_login",
            side_effect=lambda: setattr(
                client, "suite_master_split_path", list(entries)))
        patcher.start()
        self.addCleanup(patcher.stop)
        # Cookie 取得はモックする (実サーバーには行かない)。
        cookie_patcher = patch.object(
            client, "ensure_cookie",
            side_effect=lambda: setattr(client, "cookie", "CloudFront-Test=abc"))
        cookie_patcher.start()
        self.addCleanup(cookie_patcher.stop)
        return client

    def test_cookie_parallel_success(self):
        entries = split_entries()
        parts = split_parts()
        client = self._client_with_entries(entries)
        seen = []
        record = []

        with patch.object(requests, "Session",
                          make_fake_session(parts, record=record)):
            merged = client.get_master(progress_callback=seen.append)
        self.assertEqual(len(merged), 7)
        self.assertEqual(merged["k3"], 3)
        done = sorted(s["done"] for s in seen
                      if s.get("stage") == "master" and "done" in s)
        self.assertEqual(done, [1, 2, 3, 4, 5, 6, 7])
        final = [s for s in seen if s.get("stage") == "master_done"]
        self.assertEqual(len(final), 1)
        self.assertEqual(final[0]["mode"], "parallel-cookie")
        self.assertEqual(final[0]["keys"], 7)
        self.assertGreater(final[0]["bytes"], 0)
        # 分割ファイルの GET には Cookie が付き、X-Session-Token は付かない。
        self.assertEqual(len(record), 7)
        for headers in record:
            self.assertEqual(headers.get("Cookie"), "CloudFront-Test=abc")
            self.assertNotIn("X-Session-Token", headers)

    def test_cookie_403_falls_back_to_auth(self):
        entries = split_entries()
        parts = split_parts()
        client = self._client_with_entries(entries)
        seen = []
        auth_calls = []

        def fake_request(method, path, body=None, need_auth=False,
                         need_cookie=False):
            auth_calls.append(path)
            entry = path.lstrip("/")
            return parts[entry]

        with patch.object(requests, "Session",
                          make_fake_session(parts, status=403)), \
             patch.object(client, "_request", side_effect=fake_request):
            merged = client.get_master(progress_callback=seen.append)
        self.assertEqual(len(merged), 7)
        self.assertEqual(len(auth_calls), 7)
        final = [s for s in seen if s.get("stage") == "master_done"]
        self.assertEqual(final[0]["mode"], "sequential-auth")

    def test_cookie_fetch_failure_falls_back_to_auth(self):
        # Cookie 取得自体が失敗しても認証付き逐次にフォールバックする。
        entries = split_entries()
        parts = split_parts()
        client = self._client_with_entries(entries)
        seen = []
        auth_calls = []

        def fake_request(method, path, body=None, need_auth=False,
                         need_cookie=False):
            auth_calls.append(path)
            return parts[path.lstrip("/")]

        with patch.object(client, "ensure_cookie",
                          side_effect=SekaiApiError("Cookie 取得失敗",
                                                    status=500)), \
             patch.object(client, "_request", side_effect=fake_request):
            merged = client.get_master(progress_callback=seen.append)
        self.assertEqual(len(merged), 7)
        self.assertEqual(len(auth_calls), 7)
        final = [s for s in seen if s.get("stage") == "master_done"]
        self.assertEqual(final[0]["mode"], "sequential-auth")

    def test_parallel_false_uses_auth_directly(self):
        entries = split_entries()
        parts = split_parts()
        client = self._client_with_entries(entries)
        seen = []

        def fake_request(method, path, body=None, need_auth=False,
                         need_cookie=False):
            return parts[path.lstrip("/")]

        with patch.object(client, "_request", side_effect=fake_request):
            merged = client.get_master(progress_callback=seen.append,
                                       parallel=False)
        self.assertEqual(len(merged), 7)
        final = [s for s in seen if s.get("stage") == "master_done"]
        self.assertEqual(final[0]["mode"], "sequential-auth")

    def test_cookie_key_overlap_raises(self):
        entries = split_entries(2)
        parts = {entries[0]: {"dup": 1}, entries[1]: {"dup": 2}}
        client = self._client_with_entries(entries)
        with patch.object(requests, "Session", make_fake_session(parts)):
            with self.assertRaises(SekaiApiError) as ctx:
                client._fetch_master_parts_cookie(entries)
        self.assertIn("重複", str(ctx.exception))


def fake_bonus_master(now_ms=None):
    """イベント 227 風の fake マスター。
    eventDeckBonuses: unit 1〜4 × attr cool/cute -> 75、無し -> 25。
    eventRarityBonusRates: ★3 MR0 -> 0、★4 MR0 -> 10、★4 MR5 -> 25。"""
    now = now_ms if now_ms is not None else int(time.time() * 1000)
    bonuses = []
    for unit in (1, 2, 3, 4, None):
        for attr in ("cool", "cute"):
            bonuses.append({"id": len(bonuses) + 1, "eventId": 227,
                            "gameCharacterUnitId": unit, "cardAttr": attr,
                            "bonusRate": 75.0 if unit is not None else 25.0})
    return {
        "events": [{"id": 227, "startAt": now - 1000,
                    "aggregateAt": now + 1000000, "closedAt": now + 2000000,
                    "unit": "none"}],
        "eventDeckBonuses": bonuses,
        "gameCharacterUnits": [
            {"id": 1, "gameCharacterId": 1, "unit": "light_sound"},
            {"id": 2, "gameCharacterId": 2, "unit": "light_sound"},
            {"id": 3, "gameCharacterId": 3, "unit": "light_sound"},
            {"id": 4, "gameCharacterId": 4, "unit": "light_sound"},
        ],
        "eventRarityBonusRates": [
            {"cardRarityType": "rarity_3", "masterRank": 0, "bonusRate": 0},
            {"cardRarityType": "rarity_4", "masterRank": 0, "bonusRate": 10.0},
            {"cardRarityType": "rarity_4", "masterRank": 5, "bonusRate": 25.0},
        ],
        "cards": [
            {"id": 101, "characterId": 1, "cardRarityType": "rarity_3",
             "attr": "cool"},
            {"id": 102, "characterId": 2, "cardRarityType": "rarity_3",
             "attr": "cool"},
            {"id": 103, "characterId": 3, "cardRarityType": "rarity_3",
             "attr": "cool"},
            {"id": 104, "characterId": 4, "cardRarityType": "rarity_3",
             "attr": "cool"},
            {"id": 105, "characterId": 21, "cardRarityType": "rarity_3",
             "attr": "cool"},
            # 一歌の別カード (★4、cute)。キャラボーナス 75 + レア 10 = 85。
            {"id": 106, "characterId": 1, "cardRarityType": "rarity_4",
             "attr": "cute"},
        ],
    }


def fake_user_cards(ids=(101, 102, 103, 104, 105)):
    return [{"cardId": i, "level": 1, "masterRank": 0} for i in ids]


class TestEventBonusDeck(unittest.TestCase):
    def test_current_event_active_and_ended(self):
        now = int(time.time() * 1000)
        master = fake_bonus_master(now)
        self.assertEqual(SekaiClient.current_event(master, now).get("id"), 227)
        ended = fake_bonus_master(now)
        ended["events"][0]["aggregateAt"] = now - 1000
        ended["events"][0]["closedAt"] = now - 500
        self.assertIsNone(SekaiClient.current_event(ended, now))
        self.assertIsNone(SekaiClient.current_event({"events": []}, now))

    def test_best_bonus_deck_325(self):
        master = fake_bonus_master()
        best = SekaiClient.best_bonus_deck(master, fake_user_cards())
        self.assertEqual(best["eventId"], 227)
        self.assertEqual(best["cardIds"], [101, 102, 103, 104, 105])
        self.assertEqual(best["bonusRate"], 325)
        self.assertEqual(SekaiClient.bonus_rate_text(325),
                         "ボーナス 325% (x4.25)")
        self.assertEqual(SekaiClient.bonus_rate_text(None), "")

    def test_best_bonus_deck_excludes_same_character(self):
        # 一歌は 101 (75) と 106 (85) の 2 枚。高い方だけ選ばれる。
        master = fake_bonus_master()
        best = SekaiClient.best_bonus_deck(
            master, fake_user_cards((101, 102, 103, 104, 105, 106)))
        self.assertIn(106, best["cardIds"])
        self.assertNotIn(101, best["cardIds"])
        self.assertEqual(best["bonusRate"], 335)

    def test_card_bonus_rate_includes_rarity(self):
        master = fake_bonus_master()
        card106 = [c for c in master["cards"] if c["id"] == 106][0]
        self.assertEqual(
            SekaiClient.card_bonus_rate(card106, master, 227,
                                        {"masterRank": 0}), 85)
        self.assertEqual(
            SekaiClient.card_bonus_rate(card106, master, 227,
                                        {"masterRank": 5}), 100)

    def test_deck_bonus_rate(self):
        master = fake_bonus_master()
        rate = SekaiClient.deck_bonus_rate(master, [101, 102, 103, 104, 105],
                                           227, fake_user_cards())
        self.assertEqual(rate, 325)

    def test_best_bonus_deck_too_few_cards(self):
        master = fake_bonus_master()
        self.assertIsNone(
            SekaiClient.best_bonus_deck(master, fake_user_cards((101, 102))))
        self.assertIsNone(
            SekaiClient.best_bonus_deck({"events": []}, fake_user_cards()))

    def test_set_deck_body(self):
        client = SekaiClient()
        client.user_id = 111
        sent = {}

        def fake_request(method, path, body=None, need_auth=False,
                         need_cookie=False):
            sent.update(method=method, path=path, body=body)
            return {}

        user_data = {"userDecks": [{"deckId": 1, "name": "ユニット01",
                                    "member1": 1, "member2": 2, "member3": 3,
                                    "member4": 4, "member5": 5}]}
        with patch.object(client, "_request", side_effect=fake_request):
            client.set_deck([101, 102, 103, 104, 105], user_data=user_data)
        self.assertEqual(sent["method"], "PUT")
        self.assertEqual(sent["path"], "/user/111/deck")
        deck = sent["body"]["userDeckUpdates"][0]["userDeck"]
        self.assertEqual(deck["leader"], 101)
        self.assertEqual(deck["subLeader"], 102)
        self.assertEqual(deck["member5"], 105)
        self.assertEqual(deck["name"], "ユニット01")

    def test_arrange_already_best(self):
        client = SekaiClient()
        client.user_id = 111
        master = fake_bonus_master()
        user_data = {"userCards": fake_user_cards(),
                     "userDecks": [{"deckId": 1, "name": "ユニット01",
                                    "member1": 101, "member2": 102,
                                    "member3": 103, "member4": 104,
                                    "member5": 105}]}
        with patch.object(client, "_request",
                          side_effect=AssertionError("呼ばれてはいけない")):
            out = client.arrange_best_bonus_deck(master, user_data=user_data)
        self.assertFalse(out["arranged"])
        self.assertEqual(out["reason"], "already_best")
        self.assertEqual(out["bonusRate"], 325)

    def test_arrange_failure_returns_error_without_raise(self):
        client = SekaiClient()
        client.user_id = 111
        master = fake_bonus_master()
        user_data = {"userCards": fake_user_cards(),
                     "userDecks": [{"deckId": 1, "name": "ユニット01",
                                    "member1": 1, "member2": 2, "member3": 3,
                                    "member4": 4, "member5": 5}]}
        with patch.object(client, "_request",
                          side_effect=SekaiApiError("deck 失敗", status=400)):
            out = client.arrange_best_bonus_deck(master, user_data=user_data)
        self.assertFalse(out["arranged"])
        self.assertIn("deck 失敗", out["error"])

    def test_run_live_loop_returns_deck_info(self):
        client = SekaiClient()
        client.user_id = 111
        master = fake_bonus_master()
        with patch.object(client, "get_boost_state", return_value=(0, [])), \
             patch.object(client, "run_live_once",
                          return_value={"eventPointGain": 503}), \
             patch.object(client, "arrange_best_bonus_deck",
                          return_value={"arranged": True, "eventId": 227,
                                        "cardIds": [101, 102, 103, 104, 105],
                                        "bonusRate": 325}):
            out = client.run_live_loop({"musicId": 1, "musicDifficultyId": 1,
                                        "musicVocalId": 1, "totalNoteCount": 1},
                                       boost=0, master=master)
        self.assertEqual(out["deck"]["bonusRate"], 325)
        with patch.object(client, "get_boost_state", return_value=(0, [])), \
             patch.object(client, "run_live_once",
                          return_value={"eventPointGain": 503}):
            out2 = client.run_live_loop({"musicId": 1, "musicDifficultyId": 1,
                                         "musicVocalId": 1, "totalNoteCount": 1},
                                        boost=0, master=None)
        self.assertIsNone(out2["deck"])


def fake_music_master():
    """楽曲ショップの fake マスター。cost は全てミュージックカード 10 枚。
    ただし 10004 はクリスタル払い (除外される)、10005 は楽曲以外
    (除外される)、10006 は別ショップ (除外される)。"""
    return {
        "shopItems": [
            {"id": 10001, "shopId": 2, "resourceBoxId": 10001,
             "costs": [{"cost": {"resourceId": 13, "resourceType": "material",
                                 "quantity": 10}}]},
            {"id": 10002, "shopId": 2, "resourceBoxId": 10002,
             "costs": [{"cost": {"resourceId": 13, "resourceType": "material",
                                 "quantity": 10}}]},
            {"id": 10003, "shopId": 2, "resourceBoxId": 10003,
             "costs": [{"cost": {"resourceId": 13, "resourceType": "material",
                                 "quantity": 10}}]},
            {"id": 10004, "shopId": 2, "resourceBoxId": 10004,
             "costs": [{"cost": {"resourceId": 1, "resourceType": "jewel",
                                 "quantity": 50}}]},
            {"id": 10005, "shopId": 2, "resourceBoxId": 10005,
             "costs": [{"cost": {"resourceId": 13, "resourceType": "material",
                                 "quantity": 10}}]},
            {"id": 10006, "shopId": 3, "resourceBoxId": 10006,
             "costs": [{"cost": {"resourceId": 13, "resourceType": "material",
                                 "quantity": 10}}]},
        ],
        "resourceBoxes": [
            {"id": 10001, "details": [{"resourceType": "music",
                                       "resourceId": 6}]},
            {"id": 10002, "details": [{"resourceType": "music",
                                       "resourceId": 3}]},
            {"id": 10003, "details": [{"resourceType": "music",
                                       "resourceId": 9}]},
            {"id": 10004, "details": [{"resourceType": "music",
                                       "resourceId": 12}]},
            {"id": 10005, "details": [{"resourceType": "card",
                                       "resourceId": 1}]},
            {"id": 10006, "details": [{"resourceType": "music",
                                       "resourceId": 99}]},
        ],
    }


class TestMusicPurchase(unittest.TestCase):
    def test_music_shop_items_filters(self):
        items = SekaiClient.music_shop_items(fake_music_master())
        # クリスタル払い・楽曲以外・別ショップは除外。マスター順を維持。
        self.assertEqual(
            [(i["shopItemId"], i["musicId"], i["costCards"]) for i in items],
            [(10001, 6, 10), (10002, 3, 10), (10003, 9, 10)])

    def test_buy_shop_item_body(self):
        client = SekaiClient()
        client.user_id = 111
        sent = {}

        def fake_request(method, path, body=None, need_auth=False,
                         need_cookie=False):
            sent.update(method=method, path=path, body=body)
            return {"updatedResources": {}}

        with patch.object(client, "_request", side_effect=fake_request):
            client.buy_shop_item(2, 10001)
        self.assertEqual(sent["method"], "POST")
        self.assertEqual(sent["path"], "/user/111/shop/2/item/10001")
        self.assertEqual(sent["body"], {"shopId": 2, "shopItemId": 10001})

    def test_buy_all_music_happy(self):
        client = SekaiClient()
        client.user_id = 111
        master = fake_music_master()
        user_data = {"userMusics": [{"musicId": 6}],
                     "userMaterials": [{"materialId": 13, "quantity": 25}]}
        bought = []
        seen = []

        def fake_buy(shop_id, shop_item_id):
            bought.append(shop_item_id)
            return {}

        with patch.object(client, "buy_shop_item", side_effect=fake_buy):
            out = client.buy_all_music(master, user_data=user_data,
                                       progress_callback=seen.append)
        # 6 は所持済みでスキップ。3 と 9 を買い (20 枚消費、残り 5)。
        # 9 の次は残り 5 枚で買える曲が無い (対象は 3 曲のみ)。
        self.assertEqual(bought, [10002, 10003])
        self.assertEqual(out["bought"], 2)
        self.assertEqual(out["boughtMusicIds"], [3, 9])
        self.assertEqual(out["skippedOwned"], 1)
        self.assertEqual(out["spentCards"], 20)
        self.assertEqual(out["cardsLeft"], 5)
        self.assertEqual(out["failed"], 0)
        self.assertFalse(out["aborted"])
        self.assertEqual([s["done"] for s in seen], [1, 2])

    def test_buy_all_music_poor_skips(self):
        client = SekaiClient()
        client.user_id = 111
        master = fake_music_master()
        user_data = {"userMusics": [],
                     "userMaterials": [{"materialId": 13, "quantity": 15}]}
        with patch.object(client, "buy_shop_item",
                          return_value={}) as mock_buy:
            out = client.buy_all_music(master, user_data=user_data)
        # 15 枚で 1 曲だけ買える。残り 2 曲は足りずスキップ。
        self.assertEqual(out["bought"], 1)
        self.assertEqual(out["skippedPoor"], 2)
        self.assertEqual(out["cardsLeft"], 5)
        self.assertEqual(mock_buy.call_count, 1)

    def test_buy_all_music_no_cards(self):
        client = SekaiClient()
        client.user_id = 111
        master = fake_music_master()
        user_data = {"userMusics": [], "userMaterials": []}
        with patch.object(client, "buy_shop_item",
                          return_value={}) as mock_buy:
            out = client.buy_all_music(master, user_data=user_data)
        self.assertEqual(out["bought"], 0)
        self.assertEqual(out["skippedPoor"], 3)
        mock_buy.assert_not_called()

    def test_buy_all_music_aborts_after_3_failures(self):
        client = SekaiClient()
        client.user_id = 111
        master = fake_music_master()
        user_data = {"userMusics": [],
                     "userMaterials": [{"materialId": 13, "quantity": 100}]}
        calls = []

        def fake_buy(shop_id, shop_item_id):
            calls.append(shop_item_id)
            raise SekaiApiError("購入 API が通らない", status=404)

        with patch.object(client, "buy_shop_item", side_effect=fake_buy):
            out = client.buy_all_music(master, user_data=user_data)
        self.assertEqual(out["failed"], 3)
        self.assertTrue(out["aborted"])
        self.assertEqual(out["bought"], 0)
        self.assertEqual(len(calls), 3)


class FlowClient(SekaiClient):
    """run_stone_flow の順序テスト用。ネットワークを使わず呼び出し順を記録する。"""

    def __init__(self):
        super().__init__()
        self.user_id = 111
        self.calls = []
        self.stages = []

    def get_user(self, user_id=None):
        self.calls.append("get_user")
        return {"userTutorial": {"tutorialStatus": "end"},
                "userChargedCurrency": {"free": 100, "paid": 0},
                "userMusics": [], "userMaterials": []}

    def get_master(self, progress_callback=None, parallel=True):
        self.calls.append("get_master")
        if progress_callback is not None:
            for i in range(1, 8):
                progress_callback({"stage": "master", "done": i, "total": 7,
                                   "bytes": i, "total_bytes": 7, "elapsed": 0})
            progress_callback({"stage": "master_done", "keys": 1, "seconds": 0,
                               "mode": "parallel-cookie", "bytes": 7})
        return {"unitStories": [], "specialStories": [], "eventStories": []}

    def run_live_once(self, **kwargs):
        self.calls.append("live")
        return {"eventPointGain": 503}

    def read_all_stories(self, master, progress_callback=None,
                         record_callback=None, stop_event=None):
        self.calls.append("stories")
        return {"progress": {"read": 0, "skipped": 0, "not_ready": 0,
                             "error": 0, "unavailable": 0, "by_type": {}},
                "stopped": False}

    def _receive_all_presents(self):
        self.calls.append("presents")
        return 0

    def _receive_achieved_missions(self, log_callback=None):
        self.calls.append("missions")
        return {}

    def buy_all_music(self, master, user_data=None, progress_callback=None,
                      log_callback=None):
        self.calls.append("music")
        if progress_callback is not None:
            progress_callback({"stage": "music_shop", "done": 0, "total": 0})
        return {"bought": 0, "boughtMusicIds": [], "skippedOwned": 0,
                "skippedPoor": 0, "spentCards": 0, "cardsLeft": 0,
                "failed": 0, "aborted": False}


class TestStoneFlowMasterStage(unittest.TestCase):
    def test_master_stage_before_get_master_and_music_in_result(self):
        client = FlowClient()
        out = client.run_stone_flow(
            progress_callback=lambda info: client.stages.append(info))
        # {"stage": "master"} (進捗なし) が get_master のファイル進捗より先。
        first_master = next(i for i, s in enumerate(client.stages)
                            if s.get("stage") == "master"
                            and "done" not in s)
        first_file = next(i for i, s in enumerate(client.stages)
                          if s.get("stage") == "master" and "done" in s)
        self.assertLess(first_master, first_file)
        done = [s["done"] for s in client.stages
                if s.get("stage") == "master" and "done" in s]
        self.assertEqual(done, [1, 2, 3, 4, 5, 6, 7])
        final = [s for s in client.stages if s.get("stage") == "master_done"]
        self.assertEqual(final[0]["mode"], "parallel-cookie")
        # 呼び出し順: マスター取得 -> ライブ -> ストーリー -> 楽曲購入。
        self.assertEqual(
            client.calls,
            ["get_user", "get_master", "live", "stories", "presents",
             "missions", "music", "get_user"])
        self.assertIn("music", out)
        self.assertIn("deck", out)
        self.assertEqual(out["deck"]["reason"], "no_event_or_cards")


def fake_cached_master():
    return {"unitStories": [], "specialStories": [], "eventStories": [],
            "musics": [{"id": 1, "title": "Tell Your World"}]}


class TestLoadCachedMaster(unittest.TestCase):
    def test_valid_file(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "master_data.json")
            with open(path, "w", encoding="utf-8") as f:
                json.dump(fake_cached_master(), f)
            self.assertEqual(load_cached_master(path), fake_cached_master())

    def test_missing_file(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertIsNone(
                load_cached_master(os.path.join(d, "master_data.json")))

    def test_corrupt_file(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "master_data.json")
            with open(path, "w", encoding="utf-8") as f:
                f.write("{壊れた json")
            self.assertIsNone(load_cached_master(path))

    def test_non_dict_file(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "master_data.json")
            with open(path, "w", encoding="utf-8") as f:
                json.dump([1, 2, 3], f)
            self.assertIsNone(load_cached_master(path))


class TestStoneFlowMasterCache(unittest.TestCase):
    def _client(self):
        client = FlowClient()
        client.stages = []
        return client

    def test_cache_file_used_and_no_download(self):
        client = self._client()
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "master_data.json")
            with open(path, "w", encoding="utf-8") as f:
                json.dump(fake_cached_master(), f)
            out = client.run_stone_flow(
                master_cache_path=path,
                progress_callback=lambda info: client.stages.append(info))
        # ダウンロードは呼ばれない。master_cached が出る。
        self.assertNotIn("get_master", client.calls)
        cached = [s for s in client.stages if s.get("stage") == "master_cached"]
        self.assertEqual(len(cached), 1)
        self.assertEqual(cached[0]["keys"], 4)
        self.assertNotIn(
            "master", [s.get("stage") for s in client.stages
                       if s.get("stage") == "master" and "done" in s])
        self.assertIn("live", client.calls)

    def test_corrupt_cache_falls_back_to_download(self):
        client = self._client()
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "master_data.json")
            with open(path, "w", encoding="utf-8") as f:
                f.write("{壊れた json")
            client.run_stone_flow(
                master_cache_path=path,
                progress_callback=lambda info: client.stages.append(info))
        # 壊れたキャッシュは無視してダウンロードする。
        self.assertIn("get_master", client.calls)
        self.assertEqual(
            [s for s in client.stages if s.get("stage") == "master_cached"], [])

    def test_missing_cache_downloads_and_saves(self):
        client = self._client()
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "master_data.json")
            client.run_stone_flow(
                master_cache_path=path,
                progress_callback=lambda info: client.stages.append(info))
            self.assertIn("get_master", client.calls)
            # ダウンロードしたマスターがキャッシュに保存される。
            self.assertTrue(os.path.exists(path))
            with open(path, encoding="utf-8") as f:
                saved = json.load(f)
            self.assertEqual(saved, {"unitStories": [], "specialStories": [],
                                     "eventStories": []})
            # 2 回目はキャッシュから読む (ダウンロードしない)。
            client2 = self._client()
            client2.run_stone_flow(
                master_cache_path=path,
                progress_callback=lambda info: client2.stages.append(info))
            self.assertNotIn("get_master", client2.calls)


if __name__ == "__main__":
    unittest.main()
