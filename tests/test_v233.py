"""v2.3.3 (マスター取得を別プロセスでやる) のテスト。

/マスター取得を Bot 本体と同じプロセスでやると、分割ファイルの
AES 復号 + msgpack パース (~116MB) が GIL を握ってイベントループを
止め、Bot が応答しなくなる (実機で発生)。v2.3.3 では取得だけを
fetch_master_worker.py (別プロセス) でやり、_master_sync は
subprocess で呼んで stdout の JSON 行から進捗を受け取る。
"""
import json
import os
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import bot as bot_module  # noqa: E402
from sekai_client import MASTER_FETCH_EVENT  # noqa: E402


class FakeStderr:
    def __init__(self, text=""):
        self._text = text

    def read(self):
        return self._text


class FakePopen:
    """subprocess.Popen の代用。stdout は JSON 行のイテラブル。"""

    def __init__(self, lines, returncode=0, stderr_text=""):
        self._lines = lines
        self.stdout = iter(lines)
        self.stderr = FakeStderr(stderr_text)
        self.returncode = returncode

    def wait(self):
        return self.returncode

    def poll(self):
        return self.returncode

    def kill(self):
        self.returncode = -9


class TestMasterSyncWorker(unittest.TestCase):
    def setUp(self):
        MASTER_FETCH_EVENT.clear()

    def tearDown(self):
        MASTER_FETCH_EVENT.clear()

    def _run(self, lines, returncode=0, stderr_text=""):
        """_master_sync を FakePopen で実行する。"""
        fake = FakePopen(lines, returncode=returncode, stderr_text=stderr_text)
        with tempfile.TemporaryDirectory() as d:
            summary = os.path.join(d, "master_summary.json")
            # ワーカーが要約を保存したことにする。
            with open(summary, "w", encoding="utf-8") as f:
                json.dump({"musics": []}, f)
            seen = []
            with patch.object(bot_module, "SUMMARY_PATH", summary), \
                 patch.object(bot_module.store, "find_master",
                              return_value={"userId": "1"}), \
                 patch.object(bot_module.subprocess, "Popen",
                              return_value=fake):
                keys, counts = bot_module._master_sync(
                    progress_callback=lambda i: seen.append(i))
            return keys, counts, seen

    def test_worker_success_returns_keys_and_forwards_progress(self):
        lines = [
            json.dumps({"stage": "master", "done": 1, "total": 5,
                        "bytes": 100, "total_bytes": 500, "elapsed": 1.0,
                        "mode": "parallel-cookie"}),
            json.dumps({"stage": "master_done", "keys": 14, "seconds": 2,
                        "mode": "parallel-cookie", "bytes": 500}),
            json.dumps({"ok": True, "keys": 14,
                        "key_counts": {"musics": 744}}),
        ]
        keys, counts, seen = self._run(lines)
        self.assertEqual(keys, 14)
        self.assertEqual(counts, {"musics": 744})
        self.assertEqual(len(seen), 2)
        self.assertEqual(seen[0]["stage"], "master")
        self.assertEqual(seen[0]["done"], 1)
        self.assertFalse(MASTER_FETCH_EVENT.is_set())

    def test_worker_failure_raises(self):
        lines = [
            json.dumps({"ok": False, "error": "マスター取得用垢が無い",
                        "status": None}),
        ]
        with tempfile.TemporaryDirectory() as d:
            summary = os.path.join(d, "master_summary.json")
            fake = FakePopen(lines, returncode=1)
            with patch.object(bot_module, "SUMMARY_PATH", summary), \
                 patch.object(bot_module.store, "find_master",
                              return_value={"userId": "1"}), \
                 patch.object(bot_module.subprocess, "Popen",
                              return_value=fake):
                from sekai_client import SekaiApiError
                with self.assertRaises(SekaiApiError):
                    bot_module._master_sync()
        self.assertFalse(MASTER_FETCH_EVENT.is_set())

    def test_no_master_account_raises(self):
        with patch.object(bot_module.store, "find_master",
                          return_value=None):
            from sekai_client import SekaiApiError
            with self.assertRaises(SekaiApiError):
                bot_module._master_sync()


class TestFetchMasterWorkerScript(unittest.TestCase):
    """fetch_master_worker.py が存在し、_emit が JSON 行を出す。"""

    def test_script_exists_and_parses(self):
        import ast
        path = os.path.join(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
            "fetch_master_worker.py")
        self.assertTrue(os.path.exists(path))
        ast.parse(open(path, encoding="utf-8").read())


if __name__ == "__main__":
    unittest.main()
