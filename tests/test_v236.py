"""v2.3.6 (新規垢作成の同時並列化) のテスト。

逐次だと 1 垢約 17 分 × 個数かかる。並列 (ThreadPoolExecutor、
最大 5 並列) なら 5 個ずつ進む。各垢は自分専用の SekaiClient を使う。
保存庫への追加と結果一覧はロックで守る。3 回失敗したら新しい垢の
開始を止める (実行中の垢は最後まで作る)。結果は index 順に並べる。
"""
import os
import queue
import sys
import threading
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import bot as bot_module  # noqa: E402
from sekai_client import SekaiApiError, SekaiClient  # noqa: E402


def _fake_client_factory(start_times, sleep_s=0.3):
    """register / run_stone_flow / setup_inherit をモックした
    SekaiClient を作るファクトリ。user_id は作る順に割り振る。"""
    counter = {"n": 0}
    counter_lock = threading.Lock()

    class FakeClient(SekaiClient):
        def __init__(self):
            super().__init__()
            with counter_lock:
                counter["n"] += 1
                self._n = counter["n"]
            self.user_id = 820900000000000000 + self._n

        def register(self):
            return {"userId": self.user_id}

        def run_stone_flow(self, master=None, progress_callback=None,
                           log_callback=None, master_cache_path=None,
                           stop_event=None):
            start_times.append((self._n, time.monotonic()))
            time.sleep(sleep_s)
            if progress_callback is not None:
                progress_callback({"stage": "story", "done": 423,
                                   "total": 423, "crystals": 21040})
            return {"crystals": 21040, "crystalsGained": 21040,
                    "music": {"bought": 162, "spentCards": 1620},
                    "stopped": False}

        def setup_inherit(self, password=None, user_id=None):
            return {"inheritId": f"INHERIT{self._n:010d}",
                    "password": password, "response": {}}

        def account_dict(self):
            return {"userId": self.user_id, "credential": "cred"}

    return FakeClient


class TestParallelCreate(unittest.TestCase):
    def test_three_accounts_run_in_parallel(self):
        start_times = []
        fake_cls = _fake_client_factory(start_times, sleep_s=0.3)
        saved = []
        q = queue.Queue()
        with patch.object(bot_module, "SekaiClient", fake_cls), \
             patch.object(bot_module.store, "add",
                          side_effect=lambda a: saved.append(a)):
            made, stopped, errors = bot_module._create_stone_accounts_sync(
                3, master={"musics": []}, progress_queue=q)
        self.assertEqual(len(made), 3)
        self.assertEqual(stopped, [])
        self.assertEqual(errors, [])
        # 3 垢とも保存庫に追加された。
        self.assertEqual(len(saved), 3)
        # 並列の証拠: 3 垢の開始時刻がほぼ同時 (逐次なら 0.3 秒ずつずれる)。
        starts = sorted(t for _, t in start_times)
        self.assertEqual(len(starts), 3)
        self.assertLess(starts[-1] - starts[0], 0.5)
        # made は index 順 (userId の若い順) に並んでいる。
        self.assertEqual([m["userId"] for m in made],
                         [820900000000000001, 820900000000000002,
                          820900000000000003])

    def test_failures_stop_new_starts(self):
        class FailingClient(SekaiClient):
            def __init__(self):
                super().__init__()
                self.user_id = 999

            def register(self):
                raise SekaiApiError("登録に失敗", status=500)

        q = queue.Queue()
        with patch.object(bot_module, "SekaiClient", FailingClient):
            made, stopped, errors = bot_module._create_stone_accounts_sync(
                5, master={"musics": []}, progress_queue=q)
        self.assertEqual(made, [])
        # 5 個頼んでも 3 回失敗で新しい垢の開始が止まるため、止まった垢は
        # 3 個以上 5 個以下 (実行中の分だけ増える)。
        self.assertGreaterEqual(len(stopped), 3)
        self.assertLessEqual(len(stopped), 5)
        self.assertTrue(any("3 回失敗" in e for e in errors))


if __name__ == "__main__":
    unittest.main()
