# -*- coding: utf-8 -*-
"""v2.3.8: 購入曲 AP フルコンボ周回 (clear_purchased_songs_ap) のモックテスト。

実サーバーに接続しない。SekaiClient の通信部分をフェイクで差し替える。
"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sekai_client import SekaiClient, SekaiApiError  # noqa: E402
from botlog import (  # noqa: E402
    apply_dm_progress_state, build_dm_progress_text,
    build_stone_summary_text,
)

FAKE_MASTER = {
    "musics": [
        {"id": 1, "title": "Tell Your World",
         "secForMusicScoreMaker": 122, "fillerSec": 9},
        {"id": 2, "title": "ロミオとシンデレラ",
         "secForMusicScoreMaker": 100, "fillerSec": 9},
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
        # musicId 2 は master が無い (4 難易度のみ)。
        {"id": 201, "musicId": 2, "musicDifficulty": "easy",
         "totalNoteCount": 150},
        {"id": 202, "musicId": 2, "musicDifficulty": "normal",
         "totalNoteCount": 280},
        {"id": 203, "musicId": 2, "musicDifficulty": "hard",
         "totalNoteCount": 420},
        {"id": 204, "musicId": 2, "musicDifficulty": "expert",
         "totalNoteCount": 600},
    ],
    "musicVocals": [
        {"id": 1, "musicId": 1, "musicVocalType": "original_song"},
        {"id": 2, "musicId": 2, "musicVocalType": "original_song"},
    ],
}


def fake_user(rank=2, total_exp=400, crystals=21000):
    return {"userGamedata": {"rank": rank, "exp": 0, "totalExp": total_exp,
                             "coin": 100},
            "userChargedCurrency": {"free": crystals, "paid": 0},
            "userBoost": {"current": 25}}


class FakeClient(SekaiClient):
    """通信をしない SekaiClient。"""

    def __init__(self, fail_on=(), user_calls=None):
        super().__init__()
        self.user_id = 123
        self.fail_on = set(fail_on)
        self.calls = []
        self.user_calls = user_calls or [fake_user()]
        self._user_idx = 0

    def get_user(self, user_id=None):
        idx = min(self._user_idx, len(self.user_calls) - 1)
        self._user_idx += 1
        return self.user_calls[idx]

    def run_live_once(self, wait_seconds=None, score=80000, sleep_fn=None,
                      music_id=1, music_difficulty_id=1, music_vocal_id=1,
                      total_note_count=220, boost_count=0, difficulty=None,
                      deck_power=None, master=None):
        self.calls.append({"music_id": music_id,
                           "difficulty_id": music_difficulty_id,
                           "difficulty": difficulty,
                           "score": score,
                           "total_note_count": total_note_count,
                           "boost_count": boost_count,
                           "deck_power": deck_power})
        if music_difficulty_id in self.fail_on:
            raise SekaiApiError("invalid_live", status=409)
        return {"userLiveId": 999, "score": score,
                "eventPointGain": 503, "expResult": {"rank": 2, "exp": 200},
                "response": {"fullComboFlg": True, "fullPerfectFlg": True,
                             "scoreRank": "rank_c"}}

    def _receive_achieved_missions(self, log_callback=None):
        return {"live_mission": 3}


class TestClearPurchasedSongsAp(unittest.TestCase):
    def test_one_song_all_difficulties_ap(self):
        client = FakeClient(user_calls=[
            fake_user(rank=2, total_exp=400, crystals=21000),
            fake_user(rank=3, total_exp=1400, crystals=21100),
            fake_user(rank=3, total_exp=1400, crystals=21150),
        ])
        progress = []
        out = client.clear_purchased_songs_ap(
            FAKE_MASTER, [1], progress_callback=progress.append,
            wait_seconds=0, sleep_fn=lambda s: None)
        self.assertEqual(out["songs"], 1)
        self.assertEqual(out["lives"], 5)
        self.assertEqual(out["cleared"], 5)
        self.assertEqual(out["failed"], 0)
        self.assertEqual(out["skipped"], 0)
        self.assertEqual(out["rankBefore"], 2)
        self.assertEqual(out["rankAfter"], 3)
        self.assertEqual(out["expGained"], 1000)
        self.assertEqual(out["crystalsGained"], 150)
        self.assertEqual(out["eventPointGained"], 503 * 5)
        self.assertEqual(out["missionsReceived"], {"live_mission": 3})
        # AP 送信値: スコアは難易度ごとに違う (v2.3.10)、
        # perfect=maxCombo=tap=総ノーツ数、boost 0。
        self.assertEqual(len(client.calls), 5)
        scores = [c["score"] for c in client.calls]
        ranges = [(60000, 80000), (80000, 100000), (100000, 120000),
                  (110000, 130000), (120000, 135000)]
        for s, (lo, hi) in zip(scores, ranges):
            self.assertGreaterEqual(s, lo)
            self.assertLessEqual(s, hi)
            self.assertLessEqual(s, 140000)
        self.assertEqual([c["total_note_count"] for c in client.calls],
                         [220, 350, 500, 700, 900])
        self.assertEqual([c["boost_count"] for c in client.calls], [0] * 5)
        # 進捗は 5 回、easy→master の順。
        self.assertEqual(len(progress), 5)
        self.assertEqual([p["difficulty"] for p in progress],
                         ["easy", "normal", "hard", "expert", "master"])
        self.assertEqual(progress[-1]["done"], 5)
        self.assertEqual(progress[-1]["total"], 5)
        self.assertEqual(progress[-1]["stage"], "song_clear")
        # perSong の中身。
        self.assertEqual(len(out["perSong"]), 1)
        self.assertEqual(out["perSong"][0]["title"], "Tell Your World")
        self.assertTrue(all(l["ok"] for l in out["perSong"][0]["lives"]))

    def test_missing_difficulty_is_skipped(self):
        client = FakeClient()
        out = client.clear_purchased_songs_ap(
            FAKE_MASTER, [2], wait_seconds=0, sleep_fn=lambda s: None)
        self.assertEqual(out["cleared"], 4)
        self.assertEqual(out["skipped"], 1)  # master が無い
        self.assertEqual(out["lives"], 4)

    def test_failed_live_continues(self):
        # hard (difficultyId 103) だけ 409 で失敗。
        client = FakeClient(fail_on={103})
        logs = []
        out = client.clear_purchased_songs_ap(
            FAKE_MASTER, [1], log_callback=logs.append,
            wait_seconds=0, sleep_fn=lambda s: None)
        self.assertEqual(out["cleared"], 4)
        self.assertEqual(out["failed"], 1)
        self.assertEqual(out["lives"], 5)
        self.assertTrue(any(l.get("stage") == "楽曲クリア"
                            for l in logs))
        # 失敗した難易度が perSong に残る。
        hard = [l for l in out["perSong"][0]["lives"]
                if l["difficulty"] == "hard"][0]
        self.assertFalse(hard["ok"])

    def test_no_bought_songs(self):
        client = FakeClient()
        out = client.clear_purchased_songs_ap(
            FAKE_MASTER, [], wait_seconds=0, sleep_fn=lambda s: None)
        self.assertEqual(out["songs"], 0)
        self.assertEqual(out["cleared"], 0)
        self.assertEqual(client.calls, [])


class TestSongClearDmPanel(unittest.TestCase):
    def test_progress_state_and_text(self):
        state = {"index": 1, "userId": 111, "status": "進行中",
                 "stage": "楽曲購入", "crystals_gained": 21000}
        apply_dm_progress_state(state, {"stage": "song_clear", "done": 3,
                                        "total": 5, "song": "Tell Your World",
                                        "difficulty": "hard"})
        self.assertEqual(state["stage"], "楽曲クリア")
        self.assertEqual(state["song_clear_done"], 3)
        text = build_dm_progress_text([state], 1)
        self.assertIn("楽曲クリア中… 3/5 ライブ", text)
        self.assertIn("Tell Your World", text)
        self.assertIn("hard", text)

    def test_completed_line_shows_song_clear(self):
        state = {"index": 1, "userId": 111, "status": "完了",
                 "crystals": 22000, "crystals_gained": 22000,
                 "inherit_id": "AbCd1234EfGh5678",
                 "music_bought": 1, "song_clear_cleared": 5,
                 "song_clear_crystals": 150}
        text = build_dm_progress_text([state], 1)
        self.assertIn("楽曲クリア 5ライブ", text)
        self.assertIn("獲得石 150", text)


class TestSongClearSummaryTxt(unittest.TestCase):
    def test_summary_includes_song_clear(self):
        made = [{"userId": 111, "inheritId": "AbCd1234EfGh5678",
                 "password": "abcd1234", "crystals": 22000,
                 "crystalsGained": 22000, "musicBought": 1, "musicSpent": 10,
                 "songClearCleared": 5, "songClearSongs": 1,
                 "songClearCrystals": 150}]
        text, filename = build_stone_summary_text(made, [])
        self.assertIn("楽曲クリア (AP): 合計 5 ライブ (獲得石 150)", text)
        self.assertIn("楽曲クリア (AP): 5 ライブ (1 曲・獲得石 150)", text)
        self.assertTrue(filename.startswith("石22000垢1個"))


if __name__ == "__main__":
    unittest.main()
