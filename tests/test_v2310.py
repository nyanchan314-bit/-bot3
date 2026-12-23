# -*- coding: utf-8 -*-
"""v2.3.10: 難易度別ライブスコア + /新規垢作成の「作成停止」ボタンのモックテスト。

実サーバーに接続しない。SekaiClient の通信部分をフェイクで差し替える。
- score_for_difficulty: 難易度ごとの範囲、ランダム性、ノーツ数上限、絶対上限。
- run_live_once: 409 時の低スコア再送 (新しいライブ、1 回まで)。
- run_stone_flow / read_all_stories / clear_purchased_songs_ap: 停止対応。
- _create_stone_accounts_sync: 停止で新しい垢を開始しない。
- まとめ txt / DM パネル: 途中停止の表示。DMProgressView の停止ボタン。
"""
import asyncio
import os
import queue
import random
import sys
import threading
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import discord

import bot as bot_module
from botlog import (  # noqa: E402
    apply_dm_progress_state, build_dm_progress_text,
    build_stone_summary_text,
)
from sekai_client import SekaiApiError, SekaiClient  # noqa: E402

FAKE_MASTER = {
    "musics": [
        {"id": 1, "title": "Tell Your World",
         "secForMusicScoreMaker": 122, "fillerSec": 9},
    ],
    "musicDifficulties": [
        {"id": 101, "musicId": 1, "musicDifficulty": "easy",
         "totalNoteCount": 220},
        {"id": 102, "musicId": 1, "musicDifficulty": "normal",
         "totalNoteCount": 350},
        {"id": 103, "musicId": 1, "musicDifficulty": "hard",
         "totalNoteCount": 500},
        {"id": 104, "musicId": 1, "musicDifficulty": "expert",
         "totalNoteCount": 700},
        {"id": 105, "musicId": 1, "musicDifficulty": "master",
         "totalNoteCount": 900},
    ],
    "musicVocals": [
        {"id": 1, "musicId": 1, "musicVocalType": "original_song"},
    ],
}

RANGES = {"easy": (60000, 80000), "normal": (80000, 100000),
          "hard": (100000, 120000), "expert": (110000, 130000),
          "master": (120000, 135000)}


class TestScoreForDifficulty(unittest.TestCase):
    def test_ranges_per_difficulty(self):
        """難易度ごとにスコア範囲が違う。master は 140,000 を超えない。"""
        rng = random.Random(0)
        notes = {"easy": 220, "normal": 350, "hard": 500,
                 "expert": 700, "master": 900}
        for diff, (lo, hi) in RANGES.items():
            for _ in range(200):
                s = SekaiClient.score_for_difficulty(diff, notes[diff],
                                                     rng=rng)
                self.assertGreaterEqual(s, lo, diff)
                self.assertLessEqual(s, hi, diff)
                self.assertLessEqual(s, 140000, diff)

    def test_randomness(self):
        """同じ難易度でも毎回違う値になる (50 回で 2 種類以上)。"""
        vals = {SekaiClient.score_for_difficulty("master", 900)
                for _ in range(50)}
        self.assertGreater(len(vals), 1)

    def test_small_note_count_capped(self):
        """ノーツ数が極端に少ない曲はスコアが抑えられる (600/ノーツ)。"""
        # easy 74 ノーツなら上限 74*600=44,400。
        rng = random.Random(0)
        for _ in range(50):
            s = SekaiClient.score_for_difficulty("easy", 74, rng=rng)
            self.assertLessEqual(s, 44400)
        # easy 100 ノーツなら上限 60,000。
        for _ in range(50):
            s = SekaiClient.score_for_difficulty("easy", 100, rng=rng)
            self.assertLessEqual(s, 60000)

    def test_unknown_difficulty_falls_back(self):
        """難易度が不明なら LIVE_SCORE (80000)。"""
        self.assertEqual(SekaiClient.score_for_difficulty(None, 220), 80000)
        self.assertEqual(
            SekaiClient.score_for_difficulty("append", 531), 80000)

    def test_absolute_cap(self):
        """ノーツ数が多くても 135,000 を超えない。"""
        rng = random.Random(0)
        for _ in range(50):
            s = SekaiClient.score_for_difficulty("master", 5000, rng=rng)
            self.assertLessEqual(s, 135000)


class _LiveClient(SekaiClient):
    """run_live_once の 409 再送テスト用。live_start/live_clear をフェイク。"""

    def __init__(self, clear_results):
        super().__init__()
        self.user_id = 111
        self.clear_results = list(clear_results)
        self.starts = 0
        self.clear_scores = []

    def live_start(self, **kwargs):
        self.starts += 1
        return {"userLiveId": 1000 + self.starts}

    def live_clear(self, user_live_id, score=80000, **kwargs):
        self.clear_scores.append(score)
        result = self.clear_results.pop(0)
        if isinstance(result, Exception):
            raise result
        return result


class TestRunLiveOnceRetry(unittest.TestCase):
    def test_409_retries_with_lower_score(self):
        """クリア 409 ならスコアを下げて新しいライブで 1 回だけやり直す。"""
        client = _LiveClient([
            SekaiApiError("invalid_live", status=409),
            {"beforeEventPoint": 0, "afterEventPoint": 503,
             "userExpResult": {}},
        ])
        out = client.run_live_once(score=130000, wait_seconds=0,
                                   sleep_fn=lambda s: None,
                                   total_note_count=900, difficulty="master")
        self.assertEqual(client.starts, 2)
        self.assertEqual(client.clear_scores, [130000, 65000])
        self.assertEqual(out["score"], 65000)
        self.assertEqual(out["eventPointGain"], 503)

    def test_409_twice_raises(self):
        """再送も 409 ならそのまま失敗 (無限ループしない)。"""
        client = _LiveClient([
            SekaiApiError("invalid_live", status=409),
            SekaiApiError("invalid_live", status=409),
        ])
        with self.assertRaises(SekaiApiError) as ctx:
            client.run_live_once(score=130000, wait_seconds=0,
                                 sleep_fn=lambda s: None,
                                 total_note_count=900, difficulty="master")
        self.assertEqual(ctx.exception.status, 409)
        self.assertEqual(client.starts, 2)

    def test_non_409_raises_immediately(self):
        """409 以外 (500) は再送せずそのまま失敗。"""
        client = _LiveClient([SekaiApiError("server error", status=500)])
        with self.assertRaises(SekaiApiError) as ctx:
            client.run_live_once(score=80000, wait_seconds=0,
                                 sleep_fn=lambda s: None)
        self.assertEqual(ctx.exception.status, 500)
        self.assertEqual(client.starts, 1)

    def test_score_decided_from_difficulty(self):
        """score 未指定なら難易度から決まる。"""
        client = _LiveClient([{"beforeEventPoint": 0, "afterEventPoint": 503,
                               "userExpResult": {}}])
        out = client.run_live_once(wait_seconds=0, sleep_fn=lambda s: None,
                                   total_note_count=900, difficulty="master")
        self.assertGreaterEqual(out["score"], 120000)
        self.assertLessEqual(out["score"], 135000)


class _StoryClient(SekaiClient):
    """read_all_stories の停止テスト用。read_story をフェイク。"""

    def __init__(self, episodes, stop_after=None, stop_event=None):
        super().__init__()
        self.user_id = 111
        self._episodes = episodes
        self._stop_after = stop_after
        self._stop_event = stop_event
        self.read_count = 0

    def iter_story_episodes(self, master, event_episodes="first_only"):
        return list(self._episodes)

    def story_condition_map(self, master):
        return {}

    def read_story(self, story_type, episode_id, user_id=None):
        self.read_count += 1
        if (self._stop_after is not None
                and self.read_count >= self._stop_after
                and self._stop_event is not None):
            self._stop_event.set()
        return {"result": "read", "response": {"obtainedResources": [
            {"resourceType": "jewel", "quantity": 50}]}}


class TestReadAllStoriesStop(unittest.TestCase):
    def test_stops_midway(self):
        """3 話読んだところで停止したら、部分結果で stopped=True。"""
        episodes = [("unit_story", i) for i in range(1, 11)]
        ev = threading.Event()
        client = _StoryClient(episodes, stop_after=3, stop_event=ev)
        out = client.read_all_stories({}, stop_event=ev)
        self.assertTrue(out["stopped"])
        self.assertEqual(out["progress"]["read"], 3)
        self.assertEqual(out["crystals"], 150)

    def test_no_stop_completes(self):
        """停止が無ければ最後まで読む。"""
        episodes = [("unit_story", i) for i in range(1, 6)]
        client = _StoryClient(episodes)
        out = client.read_all_stories({})
        self.assertFalse(out["stopped"])
        self.assertEqual(out["progress"]["read"], 5)


class _FlowClient(SekaiClient):
    """run_stone_flow の停止テスト用。各工程を記録だけする。"""

    def __init__(self, stop_event=None, stop_in_stories=False):
        super().__init__()
        self.user_id = 111
        self.calls = []
        self._stop_event = stop_event
        self._stop_in_stories = stop_in_stories

    def get_user(self, user_id=None):
        self.calls.append("get_user")
        return {"userTutorial": {"tutorialStatus": "end"},
                "userChargedCurrency": {"free": 100, "paid": 0},
                "userGamedata": {"rank": 2, "totalExp": 400},
                "userMusics": [], "userMaterials": []}

    def _run_tutorial(self, current_status, progress_callback=None,
                      log_callback=None):
        self.calls.append("tutorial")
        return True

    def arrange_best_bonus_deck(self, master, user_data=None, event_id=None):
        self.calls.append("deck")
        return {"arranged": False}

    def run_live_once(self, **kwargs):
        self.calls.append("live")
        return {"eventPointGain": 503}

    def read_all_stories(self, master, progress_callback=None,
                         record_callback=None, stop_event=None, **kwargs):
        self.calls.append("stories")
        if self._stop_in_stories and stop_event is not None:
            stop_event.set()
            return {"progress": {"read": 10, "skipped": 0, "not_ready": 0,
                                 "error": 0, "unavailable": 0, "by_type": {}},
                    "crystals": 500, "stopped": True}
        return {"progress": {"read": 423, "skipped": 0, "not_ready": 0,
                             "error": 0, "unavailable": 0, "by_type": {}},
                "crystals": 21040, "stopped": False}

    def _receive_all_presents(self):
        self.calls.append("presents")
        return 10

    def _receive_achieved_missions(self, log_callback=None):
        self.calls.append("missions")
        return {}

    def buy_all_music(self, master, user_data=None, progress_callback=None,
                      log_callback=None):
        self.calls.append("music")
        return {"bought": 0, "boughtMusicIds": [], "skippedOwned": 0,
                "skippedPoor": 0, "spentCards": 0, "cardsLeft": 0,
                "failed": 0, "aborted": False}

    def clear_purchased_songs_ap(self, master, bought_music_ids,
                                 progress_callback=None, log_callback=None,
                                 score=None, wait_seconds=None, sleep_fn=None,
                                 stop_event=None):
        self.calls.append("song_clear")
        return {"songs": 0, "lives": 0, "cleared": 0, "failed": 0,
                "skipped": 0, "crystalsGained": 0, "expGained": 0,
                "eventPointGained": 0, "rankBefore": 2, "rankAfter": 2,
                "missionsReceived": {}, "missionCrystals": 0, "perSong": [],
                "stopped": False}


class TestRunStoneFlowStop(unittest.TestCase):
    def test_stop_before_stories(self):
        """開始前に停止されていたら、チュートリアル後に中断して stopped=True。"""
        ev = threading.Event()
        ev.set()
        client = _FlowClient()
        out = client.run_stone_flow(master={}, stop_event=ev)
        self.assertTrue(out["stopped"])
        self.assertNotIn("stories", client.calls)
        self.assertEqual(out["crystals"], 100)

    def test_stop_in_stories(self):
        """ストーリー中に停止したら、そこで中断して後の工程は走らない。"""
        ev = threading.Event()
        client = _FlowClient(stop_in_stories=True)
        out = client.run_stone_flow(master={}, stop_event=ev)
        self.assertTrue(out["stopped"])
        self.assertIn("stories", client.calls)
        self.assertNotIn("presents", client.calls)
        self.assertNotIn("music", client.calls)
        self.assertNotIn("song_clear", client.calls)
        self.assertEqual(out["progress"]["read"], 10)

    def test_no_stop_completes(self):
        """停止が無ければ最後まで走り stopped=False。"""
        client = _FlowClient()
        out = client.run_stone_flow(master={})
        self.assertFalse(out["stopped"])
        self.assertIn("song_clear", client.calls)


class TestCreateStoneAccountsStop(unittest.TestCase):
    def test_stop_before_start(self):
        """停止済みなら新しい垢を開始しない (register も呼ばれない)。"""
        registered = []

        class FakeClient(SekaiClient):
            def __init__(self):
                super().__init__()
                self.user_id = 999

            def register(self):
                registered.append(self.user_id)
                return {"userId": self.user_id}

        ev = threading.Event()
        ev.set()
        q = queue.Queue()
        with patch.object(bot_module, "SekaiClient", FakeClient):
            made, stopped, errors = bot_module._create_stone_accounts_sync(
                3, master={"musics": []}, progress_queue=q, stop_event=ev)
        self.assertEqual(made, [])
        self.assertEqual(stopped, [])
        self.assertEqual(registered, [])

    def test_stopped_midway_gets_inherit(self):
        """実行中の垢が途中で止まったら、引き継ぎを発行して保存する。"""
        class FakeClient(SekaiClient):
            def __init__(self):
                super().__init__()
                self.user_id = 820900000000000001

            def register(self):
                return {"userId": self.user_id}

            def run_stone_flow(self, master=None, progress_callback=None,
                               log_callback=None, master_cache_path=None,
                               stop_event=None):
                return {"crystals": 5000, "crystalsGained": 5000,
                        "music": {"bought": 0, "spentCards": 0},
                        "songClear": {"cleared": 0, "songs": 0,
                                      "crystalsGained": 0},
                        "stopped": True}

            def setup_inherit(self, password, user_id=None):  # noqa: A002
                return {"inheritId": "ABCD1234EFGH5678",
                        "password": password, "response": {}}

            def account_dict(self):
                return {"userId": self.user_id, "credential": "cred"}

        saved = []
        q = queue.Queue()
        with patch.object(bot_module, "SekaiClient", FakeClient), \
             patch.object(bot_module.store, "add",
                          side_effect=lambda a: saved.append(a)):
            made, stopped, errors = bot_module._create_stone_accounts_sync(
                1, master={"musics": []}, progress_queue=q,
                stop_event=threading.Event())
        self.assertEqual(len(made), 1)
        self.assertTrue(made[0]["stoppedMidway"])
        self.assertEqual(made[0]["inheritId"], "ABCD1234EFGH5678")
        self.assertEqual(made[0]["crystals"], 5000)
        self.assertEqual(len(saved), 1)
        self.assertEqual(errors, [])


class TestSummaryAndPanelStop(unittest.TestCase):
    def test_summary_marks_stopped_midway(self):
        """まとめ txt で途中で止めた垢が分かる。"""
        made = [{"userId": 111, "inheritId": "AAA", "password": "pw1",
                 "crystals": 21040, "crystalsGained": 21040,
                 "stoppedMidway": False},
                {"userId": 222, "inheritId": "BBB", "password": "pw2",
                 "crystals": 5000, "crystalsGained": 5000,
                 "stoppedMidway": True}]
        text, filename = build_stone_summary_text(made, [])
        self.assertIn("途中で停止", text)
        self.assertIn("BBB", text)
        self.assertIn("5000", text)

    def test_dm_progress_text_stopped(self):
        """停止時はパネルに「作成停止済み」と出る。"""
        states = [{"index": 1, "userId": 111, "stage": "ストーリー",
                   "status": "進行中", "story_done": 10, "story_total": 423,
                   "crystals_gained": 500, "crystals": None,
                   "inherit_id": None, "cause": None,
                   "stage_started_at": None}]
        text = build_dm_progress_text(states, 1, stopped=True)
        self.assertIn("作成停止済み", text)

    def test_dm_progress_text_stopped_midway(self):
        """途中で止めた垢は「完了 (途中で停止・石は少なめ)」と出る。"""
        states = [{"index": 1, "userId": 111, "stage": "引き継ぎ",
                   "status": "完了", "story_done": 423, "story_total": 423,
                   "crystals_gained": 5000, "crystals": 5000,
                   "inherit_id": "BBB", "cause": None,
                   "stage_started_at": None, "stopped_midway": True}]
        text = build_dm_progress_text(states, 1)
        self.assertIn("途中で停止", text)

    def test_account_done_marks_stopped_midway(self):
        """account_done の stoppedMidway が state に反映される。"""
        state = {"index": 1, "userId": None, "stage": "登録",
                 "status": "進行中"}
        apply_dm_progress_state(state, {
            "stage": "account_done", "userId": 111, "crystals": 5000,
            "crystalsGained": 5000, "inheritId": "BBB",
            "stoppedMidway": True})
        self.assertEqual(state["status"], "完了")
        self.assertTrue(state["stopped_midway"])


class _FakeResponse:
    def __init__(self):
        self.deferred = False
        self.sent = []
        self.edited = []

    async def defer(self, ephemeral=False):
        self.deferred = True

    async def send_message(self, content, ephemeral=False):
        self.sent.append((content, ephemeral))

    async def edit_message(self, content=None, view=None):
        self.edited.append((content, view))


class _FakeMessage:
    def __init__(self):
        self.edits = []

    async def edit(self, content=None, view=None):
        self.edits.append((content, view))


class _FakeUser:
    def __init__(self, uid):
        self.id = uid


class _FakeInteraction:
    def __init__(self, user_id, response, message):
        self.user = _FakeUser(user_id)
        self.response = response
        self.message = message


class TestDMStopButton(unittest.TestCase):
    def _run(self, coro):
        loop = asyncio.get_event_loop_policy().new_event_loop()
        try:
            return loop.run_until_complete(coro)
        finally:
            loop.close()

    def _make_view(self, stop_event):
        return bot_module.DMProgressView(
            owner_id=123,
            render=lambda: ("作成停止済み" if stop_event.is_set()
                            else "作成中"),
            is_done=lambda: False,
            stop_event=stop_event)

    def test_stop_button_sets_event_and_disables(self):
        """作成停止ボタンを押すと stop_event がセットされ、ボタンが無効化される。"""
        ev = threading.Event()
        view = self._make_view(ev)
        self.assertEqual(len(view.children), 2)
        response = _FakeResponse()
        message = _FakeMessage()
        interaction = _FakeInteraction(123, response, message)
        stop_button = view.children[1]
        self._run(stop_button.callback(interaction))
        self.assertTrue(ev.is_set())
        self.assertTrue(stop_button.disabled)
        self.assertEqual(len(response.edited), 1)
        self.assertIn("作成停止済み", response.edited[0][0])

    def test_stop_button_double_press_noop(self):
        """2 回目は無効化されているため何もしない。"""
        ev = threading.Event()
        view = self._make_view(ev)
        response = _FakeResponse()
        message = _FakeMessage()
        interaction = _FakeInteraction(123, response, message)
        stop_button = view.children[1]
        self._run(stop_button.callback(interaction))
        self._run(stop_button.callback(interaction))
        self.assertEqual(len(response.edited), 1)

    def test_stop_button_non_owner(self):
        """持ち主以外は止められない。"""
        ev = threading.Event()
        view = self._make_view(ev)
        response = _FakeResponse()
        message = _FakeMessage()
        interaction = _FakeInteraction(999, response, message)
        stop_button = view.children[1]
        self._run(stop_button.callback(interaction))
        self.assertFalse(ev.is_set())
        self.assertEqual(len(response.sent), 1)

    def test_no_stop_event_no_button(self):
        """stop_event を渡さなければ作成停止ボタンは出ない。"""
        view = bot_module.DMProgressView(
            owner_id=123, render=lambda: "作成中", is_done=lambda: False)
        self.assertEqual(len(view.children), 1)


if __name__ == "__main__":
    unittest.main()
