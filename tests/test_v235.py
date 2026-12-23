"""v2.3.5 (ライブ代行 DM パネル + 「代行終了」ボタン) のテスト。

DM に「代行を開始しました」パネルを置き、現在の状態と「代行終了」
ボタンを載せる。ボタンを押すと stop_event がセットされ、実行中の
ライブが終わったところでループが止まる (stoppedReason="stopped_by_user")。
終了時 (ブースト切れ・1 回のみ・ユーザーによる終了のどれでも)
新しい引き継ぎ ID・パスワードが発行される (v2.3.4 の回転)。
"""
import os
import sys
import threading
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import bot as bot_module  # noqa: E402
from sekai_client import SekaiClient  # noqa: E402


def _client_with_stock(stock, clear_stocks):
    client = SekaiClient()
    client.user_id = 111
    calls = []

    def fake_get_boost_state():
        return stock, {}

    def fake_run_live_once(**kwargs):
        calls.append(kwargs.get("boost_count"))
        next_stock = clear_stocks.pop(0) if clear_stocks else 0
        return {"userLiveId": f"live-{len(calls)}",
                "eventPointGain": 503,
                "response": {"updatedResources": {
                    "userBoost": {"current": next_stock}}}}

    client.get_boost_state = fake_get_boost_state
    client.run_live_once = fake_run_live_once
    return client, calls


PARAMS = {"musicId": 1, "musicDifficultyId": 1, "musicVocalId": 1,
          "totalNoteCount": 220, "title": "Tell Your World"}


class TestLiveLoopStopEvent(unittest.TestCase):
    def test_stop_before_start_runs_zero_lives(self):
        client, calls = _client_with_stock(25, [15, 5, 0])
        stop = threading.Event()
        stop.set()
        out = client.run_live_loop(PARAMS, boost=10, stop_event=stop)
        self.assertEqual(calls, [])
        self.assertEqual(out["lives"], [])
        self.assertEqual(out["stoppedReason"], "stopped_by_user")

    def test_stop_after_one_live(self):
        client, calls = _client_with_stock(25, [15, 5, 0])
        stop = threading.Event()
        progress = []

        def _cb(info):
            progress.append(info)
            stop.set()  # 1 回目が終わったら止める

        out = client.run_live_loop(PARAMS, boost=10, stop_event=stop,
                                   progress_callback=_cb)
        self.assertEqual(calls, [10])
        self.assertEqual(len(out["lives"]), 1)
        self.assertEqual(out["stoppedReason"], "stopped_by_user")
        self.assertEqual(out["finalBoost"], 15)

    def test_no_stop_event_behaves_as_before(self):
        client, calls = _client_with_stock(25, [15, 5, 0])
        out = client.run_live_loop(PARAMS, boost=10)
        self.assertEqual(calls, [10, 10, 5])
        self.assertEqual(out["stoppedReason"], "boost_empty")


class TestLiveDMText(unittest.TestCase):
    def test_progress_text(self):
        text = bot_module._live_dm_text("ロキ", "expert", 10, 3, 30000, 5)
        self.assertIn("ライブ代行中", text)
        self.assertIn("ロキ", text)
        self.assertIn("3 回目", text)
        self.assertIn("+30000P", text)
        self.assertIn("残りブースト 5", text)
        self.assertNotIn("終了します", text)

    def test_stopping_text(self):
        text = bot_module._live_dm_text("ロキ", "expert", 10, 3, 30000, 5,
                                        stopping=True)
        self.assertIn("終了します", text)

    def test_dm_view_holds_stop_event(self):
        stop = threading.Event()
        view = bot_module.LiveServiceDMView(stop)
        self.assertIs(view.stop_event, stop)
        self.assertFalse(view.stopped)
        # ボタンが 1 つ (代行終了) ある。
        self.assertEqual(len(view.children), 1)
        self.assertEqual(view.children[0].label, "代行終了")


if __name__ == "__main__":
    unittest.main()
