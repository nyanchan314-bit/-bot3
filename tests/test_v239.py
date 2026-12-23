# -*- coding: utf-8 -*-
"""v2.3.9 (ライブ代行のミッション受け取り) のテスト。

run_live_loop() がライブ 1 回ごとに達成済みミッションを受け取ること、
受け取りに失敗してもライブが続くこと、戻り値に missionsReceived と
missionCrystals が入ること、DM パネル文面に獲得石が出ることを確認する。
実サーバーには接続しない (get_user / _receive_achieved_missions を差し替える)。
"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import bot as bot_module  # noqa: E402
from sekai_client import SekaiClient, SekaiApiError  # noqa: E402


PARAMS = {"musicId": 1, "musicDifficultyId": 1, "musicVocalId": 1,
          "totalNoteCount": 220, "title": "Tell Your World"}


def _client_with_stock_and_missions(stock, clear_stocks, crystal_gains,
                                    receive_side_effect=None):
    """ブースト在庫とミッション受け取りをモックしたクライアント。
    crystal_gains はライブ 1 回ごとのミッション受け取りで増える石のリスト。
    get_user は呼ばれるたびに現在のクリスタル数を返す (free のみ)。"""
    client = SekaiClient()
    client.user_id = 111
    calls = []
    crystals = [1000]  # 現在のクリスタル数 (free)
    gain_iter = iter(crystal_gains)
    receive_calls = []

    def fake_get_boost_state():
        return stock, {}

    def fake_run_live_once(**kwargs):
        calls.append(kwargs.get("boost_count"))
        next_stock = clear_stocks.pop(0) if clear_stocks else 0
        return {"userLiveId": f"live-{len(calls)}",
                "eventPointGain": 503,
                "response": {"updatedResources": {
                    "userBoost": {"current": next_stock}}}}

    def fake_get_user(user_id=None):
        return {"userMusics": [{"musicId": 1}],
                "userChargedCurrency": {"free": crystals[0], "paid": 0}}

    def fake_receive(log_callback=None):
        receive_calls.append(1)
        if receive_side_effect is not None:
            raise receive_side_effect
        crystals[0] += next(gain_iter, 0)
        return {"live_mission": 2}

    client.get_boost_state = fake_get_boost_state
    client.run_live_once = fake_run_live_once
    client.get_user = fake_get_user
    client._receive_achieved_missions = fake_receive
    return client, calls, receive_calls


class TestLiveLoopReceivesMissions(unittest.TestCase):
    def test_missions_received_after_each_live(self):
        client, calls, receive_calls = _client_with_stock_and_missions(
            25, [15, 5, 0], [50, 100, 0])
        progress = []
        out = client.run_live_loop(PARAMS, boost=10,
                                   progress_callback=progress.append)
        self.assertEqual(calls, [10, 10, 5])
        # ライブ 1 回ごとに受け取りを呼ぶ。
        self.assertEqual(len(receive_calls), 3)
        self.assertEqual(out["missionsReceived"], {"live_mission": 6})
        self.assertEqual(out["missionCrystals"], 150)
        # 進捗コールバックにも累計が載る。
        self.assertEqual(progress[-1]["missionCrystalsTotal"], 150)
        self.assertEqual(progress[-1]["missionsReceivedTotal"],
                         {"live_mission": 6})
        self.assertEqual(progress[0]["missionCrystals"], 50)

    def test_boost_0_also_receives_missions(self):
        client, calls, receive_calls = _client_with_stock_and_missions(
            25, [25], [75])
        out = client.run_live_loop(PARAMS, boost=0)
        self.assertEqual(calls, [0])
        self.assertEqual(len(receive_calls), 1)
        self.assertEqual(out["missionsReceived"], {"live_mission": 2})
        self.assertEqual(out["missionCrystals"], 75)
        self.assertEqual(out["stoppedReason"], "done_once")

    def test_receive_failure_does_not_stop_loop(self):
        client, calls, receive_calls = _client_with_stock_and_missions(
            25, [15, 5, 0], [],
            receive_side_effect=SekaiApiError("受け取り失敗", status=500))
        logs = []
        out = client.run_live_loop(PARAMS, boost=10, log_callback=logs.append)
        # 受け取りが毎回失敗しても 3 回ともライブは回る。
        self.assertEqual(calls, [10, 10, 5])
        self.assertEqual(len(out["lives"]), 3)
        self.assertEqual(out["stoppedReason"], "boost_empty")
        self.assertEqual(out["missionsReceived"], {})
        self.assertEqual(out["missionCrystals"], 0)
        # 失敗はログに残る (3 回分)。
        self.assertEqual(len(logs), 3)
        self.assertEqual(logs[0]["stage"], "ミッション")
        self.assertEqual(logs[0]["result"], "失敗")

    def test_no_achieved_missions_is_zero(self):
        client = SekaiClient()
        client.user_id = 111
        client.get_boost_state = lambda: (10, {})
        client.run_live_once = lambda **kw: {
            "userLiveId": "live-1", "eventPointGain": 17605,
            "response": {"updatedResources": {"userBoost": {"current": 0}}}}
        client.get_user = lambda user_id=None: {
            "userMusics": [{"musicId": 1}],
            "userChargedCurrency": {"free": 500, "paid": 0}}
        client._receive_achieved_missions = lambda log_callback=None: {}
        out = client.run_live_loop(PARAMS, boost=10)
        self.assertEqual(out["missionsReceived"], {})
        self.assertEqual(out["missionCrystals"], 0)


class TestLiveDMTextMissionCrystals(unittest.TestCase):
    def test_shows_mission_crystals_when_positive(self):
        text = bot_module._live_dm_text("ロキ", "expert", 10, 3, 30000, 5,
                                        mission_crystals=150)
        self.assertIn("ミッション報酬 +150 石", text)

    def test_hides_mission_line_when_zero(self):
        text = bot_module._live_dm_text("ロキ", "expert", 10, 3, 30000, 5)
        self.assertNotIn("ミッション報酬", text)

    def test_mission_reward_text(self):
        self.assertEqual(bot_module._mission_reward_text(150),
                         " / ミッション報酬 +150 石")
        self.assertEqual(bot_module._mission_reward_text(0), "")


class TestOwnedMusicCheck(unittest.TestCase):
    """v2.3.9: 未所持曲のライブ開始 404 対策。"""

    def test_get_owned_music_ids(self):
        client = SekaiClient()
        client.get_user = lambda user_id=None: {
            "userMusics": [{"musicId": 1}, {"musicId": 2}, {"musicId": None}]}
        self.assertEqual(client.get_owned_music_ids(), {1, 2})

    def test_unowned_song_raises_without_starting_live(self):
        client, calls, _ = _client_with_stock_and_missions(
            25, [25], [0])
        # 所持は musicId 1 のみ。musicId 48 (ワールドイズマイン) は未所持。
        client.get_user = lambda user_id=None: {
            "userMusics": [{"musicId": 1}],
            "userChargedCurrency": {"free": 1000, "paid": 0}}
        params = dict(PARAMS)
        params["musicId"] = 48
        with self.assertRaises(SekaiApiError) as cm:
            client.run_live_loop(params, boost=0)
        self.assertIn("持っていない", str(cm.exception))
        # ライブ開始は呼ばれていない (404 をサーバーに送っていない)。
        self.assertEqual(calls, [])

    def test_owned_song_runs_live(self):
        client, calls, receive_calls = _client_with_stock_and_missions(
            25, [25], [0])
        client.get_user = lambda user_id=None: {
            "userMusics": [{"musicId": 1}],
            "userChargedCurrency": {"free": 1000, "paid": 0}}
        out = client.run_live_loop(PARAMS, boost=0)
        self.assertEqual(calls, [0])
        self.assertEqual(len(out["lives"]), 1)
        self.assertEqual(len(receive_calls), 1)

    def test_ownership_check_failure_does_not_block_live(self):
        # 所持確認自体が失敗したら (通信エラー等) ライブは進む。
        client, calls, _ = _client_with_stock_and_missions(
            25, [25], [0])
        client.get_user = lambda user_id=None: (_ for _ in ()).throw(
            SekaiApiError("通信エラー", status=500))
        out = client.run_live_loop(PARAMS, boost=0)
        self.assertEqual(calls, [0])
        self.assertEqual(len(out["lives"]), 1)


class TestLiveStart404Message(unittest.TestCase):
    def test_live_start_404_mentions_unowned(self):
        client = SekaiClient()
        client.user_id = 111

        def fake_request(method, url, payload=None, **kwargs):
            raise SekaiApiError("HTTP 404", status=404)

        client._request = fake_request
        with self.assertRaises(SekaiApiError) as cm:
            client.live_start(music_id=48, music_difficulty_id=240)
        self.assertEqual(cm.exception.status, 404)
        self.assertIn("持っていない可能性", str(cm.exception))

    def test_live_start_other_errors_pass_through(self):
        client = SekaiClient()
        client.user_id = 111

        def fake_request(method, url, payload=None, **kwargs):
            raise SekaiApiError("HTTP 500", status=500)

        client._request = fake_request
        with self.assertRaises(SekaiApiError) as cm:
            client.live_start(music_id=1, music_difficulty_id=1)
        self.assertEqual(cm.exception.status, 500)
        self.assertNotIn("持っていない可能性", str(cm.exception))


if __name__ == "__main__":
    unittest.main()
