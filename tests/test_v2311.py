# -*- coding: utf-8 -*-
"""v2.3.11: ライブスコアをデッキ総パワーに連動させるモックテスト。

実サーバーに接続しない。SekaiClient の通信部分をフェイクで差し替える。
- deck_total_power / card_power: マスターの cardParameters から計算。
  実データの値で固定する (カード 82/1/5/9/13 と 81/89/93/97/101 の
  レベル 1・2・8 の param1/2/3 は本物マスターから取った値)。
- score_for_difficulty: デッキが基準 (18,908) より強ければ上限だけ上がる
  (比例値の 90%)。下限は変わらない。基準以下では v2.3.10 と同じ。
- run_live_once / clear_purchased_songs_ap / run_live_loop:
  デッキ総パワーを取ってスコアに渡すこと、取れなければ従来通り。
"""
import os
import random
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sekai_client import (  # noqa: E402
    DECK_POWER_BASELINE, SekaiApiError, SekaiClient)


def _card(card_id, params_by_level, st_bonus=(0, 0, 0)):
    """params_by_level は {level: (param1, param2, param3)}。"""
    params = []
    for level, (p1, p2, p3) in sorted(params_by_level.items()):
        params.append({"cardId": card_id, "cardLevel": level,
                       "cardParameterType": "param1", "power": p1})
        params.append({"cardId": card_id, "cardLevel": level,
                       "cardParameterType": "param2", "power": p2})
        params.append({"cardId": card_id, "cardLevel": level,
                       "cardParameterType": "param3", "power": p3})
    return {"id": card_id, "cardParameters": params,
            "specialTrainingPower1BonusFixed": st_bonus[0],
            "specialTrainingPower2BonusFixed": st_bonus[1],
            "specialTrainingPower3BonusFixed": st_bonus[2]}


# 実データ (本物マスターの cardParameters から。レベル 1・2・8)。
FAKE_CARDS = [
    _card(82, {1: (2218, 2016, 2554), 2: (2332, 2120, 2686),
               8: (3020, 2746, 3478)}, st_bonus=(100, 200, 300)),
    _card(1, {1: (1065, 930, 1035), 2: (1149, 1003, 1116),
              8: (1653, 1443, 1606)}),
    _card(5, {1: (999, 1137, 894), 2: (1077, 1226, 964),
              8: (1551, 1765, 1388)}),
    _card(9, {1: (948, 1011, 1071), 2: (1022, 1090, 1155),
              8: (1471, 1569, 1663)}),
    _card(13, {1: (1074, 1011, 945), 2: (1158, 1090, 1019),
               8: (1667, 1569, 1467)}),
    _card(81, {1: (993, 951, 1086)}),
    _card(89, {1: (1119, 975, 936)}),
    _card(93, {1: (963, 1068, 999)}),
    _card(97, {1: (948, 969, 1113)}),
    _card(101, {1: (1086, 936, 1008)}),
]

FAKE_MASTER = {
    "musics": [{"id": 1, "title": "Tell Your World",
                "secForMusicScoreMaker": 122, "fillerSec": 9}],
    "musicDifficulties": [
        {"id": 101, "musicId": 1, "musicDifficulty": "easy",
         "totalNoteCount": 220},
        {"id": 105, "musicId": 1, "musicDifficulty": "master",
         "totalNoteCount": 900},
    ],
    "musicVocals": [{"id": 1, "musicId": 1,
                     "musicVocalType": "original_song"}],
    "cards": FAKE_CARDS,
}


def _user_card(card_id, level=1, master_rank=0, status="not_doing"):
    return {"cardId": card_id, "level": level, "masterRank": master_rank,
            "specialTrainingStatus": status}


def _user_data(card_levels, deck_card_ids=(82, 1, 5, 9, 13)):
    """card_levels は {cardId: level}。デッキ 1 の member1-5 を作る。"""
    return {
        "userDecks": [{"deckId": 1, "name": "ユニット01",
                       "leader": deck_card_ids[0],
                       "subLeader": deck_card_ids[1],
                       "member1": deck_card_ids[0],
                       "member2": deck_card_ids[1],
                       "member3": deck_card_ids[2],
                       "member4": deck_card_ids[3],
                       "member5": deck_card_ids[4]}],
        "userCards": [_user_card(cid, card_levels.get(cid, 1))
                      for cid in deck_card_ids],
        "userGamedata": {"rank": 8, "totalExp": 57000},
        "userChargedCurrency": {"free": 910, "paid": 0},
        "userBoost": {"current": 0},
        "userMusics": [{"musicId": 1}],
    }


class TestCardPower(unittest.TestCase):
    def test_level_sums(self):
        """カード 82 のレベルごとのパワー (3 系統合計)。"""
        card82 = FAKE_CARDS[0]
        self.assertEqual(
            SekaiClient.card_power(card82, _user_card(82, 1)), 6788)
        self.assertEqual(
            SekaiClient.card_power(card82, _user_card(82, 2)), 7138)
        self.assertEqual(
            SekaiClient.card_power(card82, _user_card(82, 8)), 9244)

    def test_unknown_level_falls_back_to_nearest(self):
        """定義の無いレベルは一番近いレベル (以下で最大) の値を使う。"""
        card82 = FAKE_CARDS[0]
        # レベル 99 は定義無し -> 一番上 (レベル 8) の 9244。
        self.assertEqual(
            SekaiClient.card_power(card82, _user_card(82, 99)), 9244)

    def test_special_training_bonus(self):
        """特訓済みなら固定ボーナスを足す。未特訓なら足さない。"""
        card82 = FAKE_CARDS[0]
        done = _user_card(82, 1, status="done")
        self.assertEqual(SekaiClient.card_power(card82, done),
                         6788 + 100 + 200 + 300)
        self.assertEqual(
            SekaiClient.card_power(card82, _user_card(82, 1)), 6788)

    def test_no_params_is_zero(self):
        """cardParameters が無ければ 0。"""
        self.assertEqual(SekaiClient.card_power({"id": 999}, None), 0)


class TestDeckTotalPower(unittest.TestCase):
    def test_ban_deck_level1_is_baseline(self):
        """バン実験垢のデッキ [82,1,5,9,13] レベル 1 = 18,908 (基準値)。"""
        user = _user_data({cid: 1 for cid in (82, 1, 5, 9, 13)})
        self.assertEqual(
            SekaiClient.deck_total_power(FAKE_MASTER, user),
            DECK_POWER_BASELINE)
        self.assertEqual(DECK_POWER_BASELINE, 18908)

    def test_story_deck_level1(self):
        """ストーリー検証垢のデッキ [81,89,93,97,101] レベル 1 = 15,150。
        (旧メモの 5109 はこの 5 枚の param1 だけの合計。)"""
        user = _user_data({cid: 1 for cid in (81, 89, 93, 97, 101)},
                          deck_card_ids=(81, 89, 93, 97, 101))
        self.assertEqual(
            SekaiClient.deck_total_power(FAKE_MASTER, user), 15150)

    def test_ban_deck_level8(self):
        """同じデッキがレベル 8 まで育つと 28,056 (1.48 倍)。"""
        user = _user_data({cid: 8 for cid in (82, 1, 5, 9, 13)})
        self.assertEqual(
            SekaiClient.deck_total_power(FAKE_MASTER, user), 28056)

    def test_ban_deck_level2(self):
        """レベル 2 では 20,207。"""
        user = _user_data({cid: 2 for cid in (82, 1, 5, 9, 13)})
        self.assertEqual(
            SekaiClient.deck_total_power(FAKE_MASTER, user), 20207)

    def test_missing_deck_is_none(self):
        """デッキが無ければ None (従来通りの範囲で続行)。"""
        self.assertIsNone(
            SekaiClient.deck_total_power(FAKE_MASTER, {"userDecks": []}))
        self.assertIsNone(SekaiClient.deck_total_power(FAKE_MASTER, None))
        self.assertIsNone(SekaiClient.deck_total_power(None, _user_data({})))

    def test_partial_deck(self):
        """member が None の分は飛ばす (過小評価方向 = 安全側)。"""
        user = _user_data({cid: 1 for cid in (82, 1, 5, 9, 13)},
                          deck_card_ids=(82, None, None, None, None))
        # member2-5 が None でも member1 (カード 82) だけは計算される。
        # _user_data は deck_card_ids の None を userCards にも入れるが、
        # deck_power_for_card_ids は None のカード ID を飛ばす。
        self.assertEqual(
            SekaiClient.deck_total_power(FAKE_MASTER, user), 6788)

    def test_unknown_card_skipped(self):
        """マスターに無いカードは飛ばす。全部無ければ None。"""
        self.assertIsNone(
            SekaiClient.deck_power_for_card_ids(
                FAKE_MASTER, [99991, 99992], []))
        self.assertEqual(
            SekaiClient.deck_power_for_card_ids(
                FAKE_MASTER, [82, 99991], [_user_card(82, 1)]), 6788)


class TestScoreForDifficultyDeckPower(unittest.TestCase):
    def test_baseline_or_weaker_is_unchanged(self):
        """基準 (18,908) 以下では v2.3.10 と同じ範囲。"""
        rng = random.Random(0)
        for power in (None, 18908, 15150, 10000):
            for _ in range(100):
                s = SekaiClient.score_for_difficulty(
                    "master", 900, rng=rng, deck_power=power)
                self.assertGreaterEqual(s, 120000)
                self.assertLessEqual(s, 135000)

    def test_slightly_stronger_is_unchanged(self):
        """比率が 1/0.9 ≒ 1.111 以下では上限は上がらない (安全マージン)。"""
        rng = random.Random(1)
        for _ in range(100):
            s = SekaiClient.score_for_difficulty(
                "master", 900, rng=rng, deck_power=20000)
            self.assertLessEqual(s, 135000)

    def test_double_power_scales_max_by_1_8(self):
        """パワー 2 倍 (37,816) なら上限は 1.8 倍 (比例値の 90%)。
        master 135,000 -> 243,000。easy 80,000 -> 144,000。
        下限は変わらない。"""
        rng = random.Random(2)
        master_vals = [SekaiClient.score_for_difficulty(
            "master", 900, rng=rng, deck_power=37816) for _ in range(200)]
        self.assertTrue(all(120000 <= s <= 243000 for s in master_vals))
        self.assertTrue(any(s > 135000 for s in master_vals))
        easy_vals = [SekaiClient.score_for_difficulty(
            "easy", 220, rng=rng, deck_power=37816) for _ in range(200)]
        self.assertTrue(all(60000 <= s <= 144000 for s in easy_vals))

    def test_level8_deck_scales(self):
        """レベル 8 デッキ (28,056、1.48 倍) なら master 上限は 180,283。"""
        rng = random.Random(3)
        vals = [SekaiClient.score_for_difficulty(
            "master", 900, rng=rng, deck_power=28056) for _ in range(200)]
        self.assertTrue(all(120000 <= s <= 180283 for s in vals))
        self.assertTrue(any(s > 135000 for s in vals))

    def test_unknown_difficulty_still_80000(self):
        """難易度不明はデッキが強くても LIVE_SCORE (80000) のまま。"""
        self.assertEqual(
            SekaiClient.score_for_difficulty(
                "unknown", 900, deck_power=37816), 80000)
        self.assertEqual(
            SekaiClient.score_for_difficulty(None, 900,
                                             deck_power=37816), 80000)

    def test_per_note_cap_scales(self):
        """ノーツ数上限も比例して上がる (2 倍なら 600 -> 1,080/ノーツ)。
        master 100 ノーツなら上限 108,000。"""
        rng = random.Random(4)
        for _ in range(50):
            s = SekaiClient.score_for_difficulty(
                "master", 100, rng=rng, deck_power=37816)
            self.assertLessEqual(s, 108000)


class _PowerLiveClient(SekaiClient):
    """run_live_once のデッキ連動テスト用。live_start/live_clear をフェイク。"""

    def __init__(self, user_data=None, raise_on_user=False):
        super().__init__()
        self.user_id = 111
        self._user_data = user_data
        self._raise_on_user = raise_on_user
        self.user_calls = 0
        self.clear_scores = []

    def get_user(self, user_id=None):
        self.user_calls += 1
        if self._raise_on_user:
            raise SekaiApiError("auth failed", status=403)
        return self._user_data

    def live_start(self, **kwargs):
        return {"userLiveId": 1001}

    def live_clear(self, user_live_id, score=80000, **kwargs):
        self.clear_scores.append(score)
        return {"beforeEventPoint": 0, "afterEventPoint": 503,
                "userExpResult": {}}


class TestRunLiveOnceDeckPower(unittest.TestCase):
    def test_master_param_fetches_deck_power(self):
        """master を渡すと get_user してデッキ総パワーを取って決める。
        レベル 8 デッキなら master のスコアは 120,000〜180,277。"""
        user = _user_data({cid: 8 for cid in (82, 1, 5, 9, 13)})
        client = _PowerLiveClient(user)
        out = client.run_live_once(wait_seconds=0, sleep_fn=lambda s: None,
                                   total_note_count=900, difficulty="master",
                                   master=FAKE_MASTER)
        self.assertEqual(client.user_calls, 1)
        self.assertGreaterEqual(out["score"], 120000)
        self.assertLessEqual(out["score"], 180283)

    def test_explicit_deck_power_used(self):
        """deck_power を明示すれば get_user は呼ばない。"""
        client = _PowerLiveClient(_user_data({}))
        out = client.run_live_once(wait_seconds=0, sleep_fn=lambda s: None,
                                   total_note_count=900, difficulty="master",
                                   deck_power=37816)
        self.assertEqual(client.user_calls, 0)
        self.assertGreaterEqual(out["score"], 120000)
        self.assertLessEqual(out["score"], 243000)

    def test_user_fetch_failure_falls_back(self):
        """get_user が失敗しても従来通りの範囲でライブする (例外にしない)。"""
        client = _PowerLiveClient(_user_data({}), raise_on_user=True)
        out = client.run_live_once(wait_seconds=0, sleep_fn=lambda s: None,
                                   total_note_count=900, difficulty="master",
                                   master=FAKE_MASTER)
        self.assertLessEqual(out["score"], 135000)


class _SongClearClient(SekaiClient):
    """clear_purchased_songs_ap のデッキ連動テスト用。"""

    def __init__(self, user_data):
        super().__init__()
        self.user_id = 111
        self._user_data = user_data
        self.recorded = []

    def get_user(self, user_id=None):
        return self._user_data

    def run_live_once(self, wait_seconds=None, score=None, sleep_fn=None,
                      music_id=1, music_difficulty_id=1, music_vocal_id=1,
                      total_note_count=220, boost_count=0, difficulty=None,
                      deck_power=None, master=None):
        self.recorded.append({"score": score, "deck_power": deck_power,
                              "difficulty": difficulty})
        return {"userLiveId": 999, "score": score, "eventPointGain": 503,
                "expResult": {}, "response": {"fullComboFlg": True,
                                              "fullPerfectFlg": True,
                                              "scoreRank": "rank_c"}}

    def _receive_achieved_missions(self, log_callback=None):
        return {}


class TestClearPurchasedSongsApDeckPower(unittest.TestCase):
    def test_deck_power_passed_through(self):
        """購入曲クリアは開始時のデッキ総パワーを全ライブに渡す。
        レベル 8 デッキ (28,056) なら easy のスコアは 60,000〜106,830。"""
        user = _user_data({cid: 8 for cid in (82, 1, 5, 9, 13)})
        client = _SongClearClient(user)
        out = client.clear_purchased_songs_ap(
            FAKE_MASTER, [1], wait_seconds=0, sleep_fn=lambda s: None)
        # easy + master の 2 ライブ (normal/hard/expert はマスターに無い)。
        self.assertEqual(out["cleared"], 2)
        self.assertEqual(len(client.recorded), 2)
        for rec in client.recorded:
            self.assertEqual(rec["deck_power"], 28056)
        easy_rec, master_rec = client.recorded
        self.assertEqual(easy_rec["difficulty"], "easy")
        self.assertGreaterEqual(easy_rec["score"], 60000)
        self.assertLessEqual(easy_rec["score"], 106834)
        self.assertEqual(master_rec["difficulty"], "master")
        self.assertGreaterEqual(master_rec["score"], 120000)
        self.assertLessEqual(master_rec["score"], 180283)

    def test_no_deck_falls_back(self):
        """デッキが取れなければ deck_power=None で従来通り。"""
        user = {"userGamedata": {"rank": 2, "totalExp": 400},
                "userChargedCurrency": {"free": 21000, "paid": 0}}
        client = _SongClearClient(user)
        out = client.clear_purchased_songs_ap(
            FAKE_MASTER, [1], wait_seconds=0, sleep_fn=lambda s: None)
        self.assertEqual(out["cleared"], 2)
        self.assertIsNone(client.recorded[0]["deck_power"])
        self.assertLessEqual(client.recorded[0]["score"], 80000)


class _LoopClient(SekaiClient):
    """run_live_loop のデッキ連動テスト用。"""

    def __init__(self, user_data):
        super().__init__()
        self.user_id = 111
        self._user_data = user_data
        self.recorded = []

    def get_user(self, user_id=None):
        return self._user_data

    def run_live_once(self, wait_seconds=None, score=None, sleep_fn=None,
                      music_id=1, music_difficulty_id=1, music_vocal_id=1,
                      total_note_count=220, boost_count=0, difficulty=None,
                      deck_power=None, master=None):
        self.recorded.append({"score": score, "deck_power": deck_power})
        return {"userLiveId": 999, "score": score, "eventPointGain": 503,
                "expResult": {}, "response": {"userBoost": {"current": 0}}}

    def _receive_achieved_missions(self, log_callback=None):
        return {}


class TestRunLiveLoopDeckPower(unittest.TestCase):
    def test_master_param_gives_deck_power(self):
        """master を渡すとデッキ総パワーを取って返す。
        レベル 8 デッキなら master スコアは 120,000〜180,277。"""
        user = _user_data({cid: 8 for cid in (82, 1, 5, 9, 13)})
        client = _LoopClient(user)
        params = {"musicId": 1, "musicDifficultyId": 105,
                  "musicVocalId": 1, "totalNoteCount": 900,
                  "difficulty": "master", "title": "Tell Your World"}
        out = client.run_live_loop(params, boost=0, master=FAKE_MASTER,
                                   arrange_deck=False, wait_seconds=0,
                                   sleep_fn=lambda s: None)
        self.assertEqual(out["deckPower"], 28056)
        self.assertEqual(len(client.recorded), 1)
        self.assertEqual(client.recorded[0]["deck_power"], 28056)
        self.assertGreaterEqual(client.recorded[0]["score"], 120000)
        self.assertLessEqual(client.recorded[0]["score"], 180283)

    def test_no_master_falls_back(self):
        """master が無ければ deckPower=None で従来通り。"""
        user = _user_data({cid: 8 for cid in (82, 1, 5, 9, 13)})
        client = _LoopClient(user)
        params = {"musicId": 1, "musicDifficultyId": 105,
                  "musicVocalId": 1, "totalNoteCount": 900,
                  "difficulty": "master", "title": "Tell Your World"}
        out = client.run_live_loop(params, boost=0, master=None,
                                   wait_seconds=0, sleep_fn=lambda s: None)
        self.assertIsNone(out["deckPower"])
        self.assertIsNone(client.recorded[0]["deck_power"])
        self.assertLessEqual(client.recorded[0]["score"], 135000)


if __name__ == "__main__":
    unittest.main()
