"""v2.3 (マスター取得の選択取得 + ストリーミング進捗) のテスト。

- 要約に必要なのは分割ファイル 01〜05 の 5 件だけ (00 は costume3d 系 68MB、
  06 は要約キー無し)。7 件全部ではなく 5 件だけ取れば約 40% 削減。
- 選択取得で 14 キーが揃わなければ残りも取って補う (バージョン違い対策)。
- 並列経路はストリーミングで受け取り、1MB ごとに bytes 進捗を出す。
"""
import os
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import requests  # noqa: E402
from sekai_crypt import encrypt  # noqa: E402
from sekai_client import (  # noqa: E402
    MASTER_SUMMARY_KEYS, SekaiClient, SekaiApiError,
    _split_file_needed, _has_all_summary_keys,
)


def split_entries(n=7):
    return [f"suitemasterfile/7.1.0.95/0{i}_hash{i}" for i in range(n)]


class FakeResp:
    def __init__(self, status_code=200, content=b"", headers=None):
        self.status_code = status_code
        self.content = content
        self.headers = headers or {}

    def iter_content(self, chunk_size=1024 * 1024):
        for i in range(0, len(self.content), chunk_size):
            yield self.content[i:i + chunk_size]


def make_fake_session(parts, status=200, record=None):
    """requests.Session の代用。parts は {entry: dict}。"""

    class FakeSession:
        def request(self, method, url, headers=None, timeout=None, **kwargs):
            if record is not None:
                record.append(url.split("/api/", 1)[1])
            entry = url.split("/api/", 1)[1]
            part = parts.get(entry)
            if part is None or status != 200:
                return FakeResp(status, b"")
            body = encrypt(part)
            return FakeResp(200, body, {"Content-Length": str(len(body))})

        def close(self):
            pass

    return FakeSession


def summary_parts():
    """14 キーを 01〜05 に分けた分割ファイル (7.1.0.95 の実測配置通り)。"""
    entries = split_entries()
    parts = {
        entries[0]: {"costume3ds": [1]},
        entries[1]: {"cards": [1]},
        entries[2]: {"musics": [1], "musicDifficulties": [1],
                     "musicVocals": [1], "events": [1],
                     "eventDeckBonuses": [1], "gameCharacterUnits": [1],
                     "eventRarityBonusRates": [1], "resourceBoxes": [1],
                     "unitStories": [1]},
        entries[3]: {"releaseConditions": [1]},
        entries[4]: {"shopItems": [1], "eventStories": [1]},
        entries[5]: {"specialStories": [1]},
        entries[6]: {"otherKey": [1]},
    }
    return entries, parts


class TestSplitFileNeeded(unittest.TestCase):
    def test_00_and_06_not_needed(self):
        self.assertFalse(_split_file_needed(
            "suitemasterfile/7.1.0.95/00_ee60e7fc0697f15850c7bd305b3863b80"))
        self.assertFalse(_split_file_needed(
            "suitemasterfile/7.1.0.95/06_ee60e7fc0697f15850c7bd305b3863b80"))

    def test_01_to_05_needed(self):
        for n in range(1, 6):
            self.assertTrue(_split_file_needed(
                f"suitemasterfile/7.1.0.95/0{n}_hash{n}"))

    def test_unparsable_is_needed(self):
        # 番号が読めない・未知の形は安全側で取る。
        self.assertTrue(_split_file_needed("weird-entry"))
        self.assertTrue(_split_file_needed(
            "suitemasterfile/7.1.0.95/xx_hash"))


class TestHasAllSummaryKeys(unittest.TestCase):
    def test_all_present(self):
        merged = {k: [] for k in MASTER_SUMMARY_KEYS}
        self.assertTrue(_has_all_summary_keys(merged))

    def test_one_missing(self):
        merged = {k: [] for k in MASTER_SUMMARY_KEYS}
        del merged["cards"]
        self.assertFalse(_has_all_summary_keys(merged))

    def test_non_dict(self):
        self.assertFalse(_has_all_summary_keys(None))
        self.assertFalse(_has_all_summary_keys([1]))


class TestSelectiveGetMaster(unittest.TestCase):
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
        cookie_patcher = patch.object(
            client, "ensure_cookie",
            side_effect=lambda: setattr(client, "cookie", "CloudFront-Test=abc"))
        cookie_patcher.start()
        self.addCleanup(cookie_patcher.stop)
        return client

    def test_selective_fetches_only_5_files(self):
        entries, parts = summary_parts()
        client = self._client_with_entries(entries)
        record = []
        seen = []
        with patch.object(requests, "Session",
                          make_fake_session(parts, record=record)), \
             patch.object(client, "_request",
                          side_effect=AssertionError("sequential に行かないこと")):
            merged = client.get_master(progress_callback=seen.append)
        self.assertEqual(set(merged.keys()), set(MASTER_SUMMARY_KEYS))
        # 00 と 06 は取らない。取ったのは 01〜05 の 5 件だけ。
        self.assertEqual(len(record), 5)
        self.assertEqual(set(record), set(entries[1:6]))
        final = [s for s in seen if s.get("stage") == "master_done"]
        self.assertEqual(len(final), 1)
        self.assertEqual(final[0]["mode"], "parallel-cookie")
        self.assertEqual(final[0]["keys"], 14)
        self.assertGreater(final[0]["bytes"], 0)
        # 進捗表示の total は 5 件。
        masters = [s for s in seen if s.get("stage") == "master"]
        self.assertTrue(masters)
        self.assertEqual(masters[-1]["total"], 5)

    def test_missing_key_fetches_remaining_files(self):
        # cards を 06 に移す (バージョン違いの想定)。選択取得では揃わず、
        # 残り (00, 06) も取って補う。
        entries, parts = summary_parts()
        parts[entries[6]] = {"otherKey": [1], "cards": [1]}
        del parts[entries[1]]["cards"]
        parts[entries[1]] = {}
        client = self._client_with_entries(entries)
        record = []
        seen = []
        with patch.object(requests, "Session",
                          make_fake_session(parts, record=record)), \
             patch.object(client, "_request",
                          side_effect=AssertionError("sequential に行かないこと")):
            merged = client.get_master(progress_callback=seen.append)
        self.assertTrue(set(MASTER_SUMMARY_KEYS) <= set(merged.keys()))
        self.assertEqual(len(record), 7)
        self.assertEqual(set(record[:5]), set(entries[1:6]))
        self.assertEqual(set(record[5:]), {entries[0], entries[6]})
        final = [s for s in seen if s.get("stage") == "master_done"]
        self.assertEqual(final[0]["mode"], "parallel-cookie")

    def test_selective_failure_falls_back_to_auth(self):
        entries, parts = summary_parts()
        client = self._client_with_entries(entries)
        seen = []
        auth_calls = []

        def fake_request(method, path, body=None, need_auth=False,
                         need_cookie=False):
            auth_calls.append(path)
            return parts[path.lstrip("/")]

        with patch.object(requests, "Session",
                          make_fake_session(parts, status=403)), \
             patch.object(client, "_request", side_effect=fake_request):
            merged = client.get_master(progress_callback=seen.append)
        self.assertTrue(set(MASTER_SUMMARY_KEYS) <= set(merged.keys()))
        self.assertEqual(len(auth_calls), 7)
        final = [s for s in seen if s.get("stage") == "master_done"]
        self.assertEqual(final[0]["mode"], "sequential-auth")

    def test_unparsable_entries_fetch_all(self):
        # 番号が読めない entry は全部取る。
        entries = ["suitemasterfile/7.1.0.95/aa_hash0",
                   "suitemasterfile/7.1.0.95/bb_hash1"]
        parts = {entries[0]: {"musics": [1]}, entries[1]: {"cards": [1]}}
        client = self._client_with_entries(entries)
        record = []
        with patch.object(requests, "Session",
                          make_fake_session(parts, record=record)), \
             patch.object(client, "_request",
                          side_effect=AssertionError("sequential に行かないこと")):
            merged = client.get_master()
        self.assertEqual(merged, {"musics": [1], "cards": [1]})
        self.assertEqual(len(record), 2)


class TestStreamingProgress(unittest.TestCase):
    def test_bytes_increase_per_chunk(self):
        # 1 ファイルをストリーミングで受け取り、bytes が増えていくこと。
        entries = split_entries(1)
        big = {"musics": ["x" * 11_000_000]}
        parts = {entries[0]: big}
        client = SekaiClient()
        client.cookie = "CloudFront-Test=abc"
        seen = []
        with patch.object(requests, "Session", make_fake_session(parts)):
            merged, total_bytes = client._fetch_master_parts_cookie(
                entries, progress_callback=lambda d, b, t: seen.append((d, b, t)))
        self.assertEqual(merged, big)
        self.assertGreater(total_bytes, 11_000_000)
        # bytes が単調に増え、最後に total_bytes が付く。
        byte_values = [b for (_, b, _) in seen]
        self.assertEqual(byte_values, sorted(byte_values))
        self.assertGreater(len(byte_values), 1)
        self.assertEqual(byte_values[-1], total_bytes)
        self.assertIsNotNone(seen[-1][2])


class TestWaitForMasterSummary(unittest.TestCase):
    """v2.3: /マスター取得の完了を待って要約を使い回す (二重ダウンロード防止)。"""

    def setUp(self):
        from sekai_client import MASTER_FETCH_EVENT, invalidate_cached_master
        MASTER_FETCH_EVENT.clear()
        invalidate_cached_master()

    def tearDown(self):
        from sekai_client import MASTER_FETCH_EVENT, invalidate_cached_master
        MASTER_FETCH_EVENT.clear()
        invalidate_cached_master()

    def test_uses_summary_when_fetch_finishes(self):
        """取得中に要約ファイルが現れたら、それを読んで返す (自分で取らない)。"""
        import json
        import tempfile
        import threading
        from sekai_client import MASTER_FETCH_EVENT, wait_for_master_summary
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "master_summary.json")
            stages = []

            def _finish_fetch():
                # 少し後に要約ファイルを置いて取得完了を通知する。
                import time
                time.sleep(0.05)
                with open(path, "w", encoding="utf-8") as f:
                    json.dump({"musics": [{"id": 1}]}, f)
                MASTER_FETCH_EVENT.clear()

            MASTER_FETCH_EVENT.set()
            t = threading.Thread(target=_finish_fetch)
            t.start()
            got = wait_for_master_summary(
                path, progress_callback=lambda i: stages.append(i["stage"]),
                timeout=5)
            t.join()
            self.assertEqual(got, {"musics": [{"id": 1}]})
            self.assertIn("master_wait", stages)

    def test_returns_none_when_no_summary(self):
        """取得が終わっても要約が無ければ None (呼んだ側が自分で取る)。"""
        import tempfile
        from sekai_client import MASTER_FETCH_EVENT, wait_for_master_summary
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "master_summary.json")
            MASTER_FETCH_EVENT.set()
            MASTER_FETCH_EVENT.clear()
            self.assertIsNone(wait_for_master_summary(path, timeout=5))


class TestMasterSyncEvent(unittest.TestCase):
    """v2.3: _master_sync は取得中に MASTER_FETCH_EVENT を立てる。
    v2.3.3: 取得は別プロセス (fetch_master_worker.py) のため、
    subprocess.Popen をモックしてワーカーの stdout を再現する。"""

    def test_event_set_during_fetch_and_cleared_after(self):
        import json
        import tempfile
        import bot as bot_module
        from sekai_client import MASTER_FETCH_EVENT
        seen = []

        class FakeStderr:
            def read(self):
                return ""

        class FakePopen:
            def __init__(self, lines):
                self._lines = lines
                self.stdout = self._gen()
                self.stderr = FakeStderr()
                self.returncode = 0

            def _gen(self):
                # stdout を読む時点でフラグが立っていることを記録する。
                seen.append(MASTER_FETCH_EVENT.is_set())
                yield from self._lines

            def wait(self):
                return 0

            def poll(self):
                return 0

            def kill(self):
                self.returncode = -9

        lines = [
            json.dumps({"stage": "master", "done": 1, "total": 5,
                        "bytes": 100, "total_bytes": 500, "elapsed": 1.0,
                        "mode": "parallel-cookie"}),
            json.dumps({"ok": True, "keys": 2,
                        "key_counts": {"musics": 1, "cards": 0}}),
        ]
        with tempfile.TemporaryDirectory() as d:
            tmp_summary = os.path.join(d, "master_summary.json")
            with open(tmp_summary, "w", encoding="utf-8") as f:
                json.dump({"musics": [{"id": 1}]}, f)
            with patch.object(bot_module, "SUMMARY_PATH", tmp_summary), \
                 patch.object(bot_module.store, "find_master",
                              return_value={"userId": "1"}), \
                 patch.object(bot_module.subprocess, "Popen",
                              return_value=FakePopen(lines)):
                top_keys, _counts = bot_module._master_sync()
        self.assertTrue(seen and seen[0])
        self.assertFalse(MASTER_FETCH_EVENT.is_set())
        self.assertEqual(top_keys, 2)


class TestMasterWaitStage(unittest.TestCase):
    """v2.3: DM パネルに「マスター取得待ち」を出す。"""

    def test_master_wait_stage(self):
        from botlog import apply_dm_progress_state, build_dm_progress_text
        state = {"index": 1, "userId": None, "stage": "登録",
                 "status": "進行中", "story_done": 0, "story_total": 423,
                 "crystals_gained": 0, "crystals": None, "inherit_id": None,
                 "cause": None, "stage_started_at": None}
        apply_dm_progress_state(state, {"stage": "master_wait"})
        self.assertEqual(state["stage"], "マスター取得待ち")
        text = build_dm_progress_text([state], 1)
        self.assertIn("マスター取得待ち", text)


if __name__ == "__main__":
    unittest.main()
