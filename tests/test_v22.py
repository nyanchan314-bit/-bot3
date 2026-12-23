"""v2.2 (プロスピ方式のマスター handling) のテスト。

- 要約は Bot が読む 14 キーだけ (全 417 キー・約 279MB ではない)。
- 要約は 1 プロセスで 1 回だけパースしてメモリにキャッシュする。
- 起動時にマスターは取らない・読まない (_startup_master_fetch は廃止)。
"""
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import bot as bot_module
import config
from sekai_client import (MASTER_SUMMARY_KEYS, extract_master_summary,
                          load_cached_master, invalidate_cached_master)


class TestExtractMasterSummary(unittest.TestCase):
    def test_only_14_keys(self):
        """全マスターから 14 キーだけ抜き、値はそのまま。"""
        merged = {k: [{"id": 1}] for k in MASTER_SUMMARY_KEYS}
        merged["extra_key"] = [{"id": 2}]
        merged["gachas"] = [{"id": 3}]
        summary = extract_master_summary(merged)
        self.assertEqual(set(summary.keys()), set(MASTER_SUMMARY_KEYS))
        self.assertEqual(summary["musics"], [{"id": 1}])
        self.assertNotIn("extra_key", summary)
        self.assertNotIn("gachas", summary)

    def test_missing_keys_are_skipped(self):
        """無いキーは入れない (古いマスターでも落ちない)。"""
        summary = extract_master_summary({"musics": [{"id": 1}]})
        self.assertEqual(summary, {"musics": [{"id": 1}]})

    def test_non_dict_returns_empty(self):
        self.assertEqual(extract_master_summary(None), {})
        self.assertEqual(extract_master_summary([1, 2]), {})


class TestLoadCachedMasterCache(unittest.TestCase):
    def setUp(self):
        invalidate_cached_master()

    def tearDown(self):
        invalidate_cached_master()

    def test_second_call_returns_same_object(self):
        """2 回目はファイルを読み直さず、同じ dict オブジェクトを返す。"""
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "master_summary.json")
            with open(path, "w", encoding="utf-8") as f:
                json.dump({"musics": [{"id": 1}]}, f)
            first = load_cached_master(path)
            # ファイルを書き換えても、キャッシュが返る (読み直さない)。
            with open(path, "w", encoding="utf-8") as f:
                json.dump({"musics": [{"id": 2}]}, f)
            second = load_cached_master(path)
            self.assertIs(first, second)
            self.assertEqual(second["musics"], [{"id": 1}])

    def test_invalidate_rereads(self):
        """破棄したら次はファイルを読み直す。"""
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "master_summary.json")
            with open(path, "w", encoding="utf-8") as f:
                json.dump({"musics": [{"id": 1}]}, f)
            first = load_cached_master(path)
            with open(path, "w", encoding="utf-8") as f:
                json.dump({"musics": [{"id": 2}]}, f)
            invalidate_cached_master()
            second = load_cached_master(path)
            self.assertIsNot(first, second)
            self.assertEqual(second["musics"], [{"id": 2}])

    def test_missing_file_returns_none(self):
        self.assertIsNone(load_cached_master(
            os.path.join(tempfile.gettempdir(), "no_such_summary.json")))


class TestSummaryPath(unittest.TestCase):
    def test_summary_path(self):
        """要約の保存先は data/master_summary.json。"""
        self.assertTrue(config.SUMMARY_PATH.endswith("master_summary.json"))
        self.assertFalse(hasattr(config, "MASTER_PATH"))
        self.assertEqual(bot_module.SUMMARY_PATH, config.SUMMARY_PATH)


class TestNoStartupMasterFetch(unittest.TestCase):
    def test_startup_fetch_removed(self):
        """起動時のマスター取得は廃止 (v2.2)。Bot は起動時にマスターを読まない。"""
        self.assertFalse(hasattr(bot_module, "_startup_master_fetch"))
        self.assertFalse(hasattr(bot_module, "_startup_master_started"))


if __name__ == "__main__":
    unittest.main()
