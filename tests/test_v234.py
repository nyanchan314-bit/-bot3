"""v2.3.4 (ライブパネル: 代行完了後に引き継ぎ ID を回転させる) のテスト。

代行完了後に setup_inherit で新しい引き継ぎ ID・パスワードを発行し、
古いコードを無効化する。新しい認証情報は保存庫の垢にも反映する。
回転は実サーバーで確認済み (古いパスワードは 404、新しいのは 200、
inheritId も変わる)。
"""
import os
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import bot as bot_module  # noqa: E402


class FakeClient:
    def __init__(self, account):
        self.account = account
        self.user_id = account.get("userId")

    def setup_inherit(self, password=None):
        # 新しい inheritId を返す (サーバー発行の想定)。
        return {"inheritId": "NEWINHERITID12345", "password": password,
                "response": {}}


class TestRotateInherit(unittest.TestCase):
    def test_rotate_returns_new_creds_and_updates_store(self):
        account = {"userId": "820900000000000001", "credential": "cred",
                   "inheritId": "OLDINHERITID12345",
                   "inherit_password": "oldpw123"}
        saved = []
        with patch.object(bot_module.SekaiClient, "from_account",
                          return_value=FakeClient(account)), \
             patch.object(bot_module.store, "upsert_user_account",
                          side_effect=lambda a: saved.append(a)):
            got = bot_module._rotate_inherit_sync(account)
        self.assertEqual(got["inheritId"], "NEWINHERITID12345")
        self.assertEqual(len(got["password"]), 8)
        # 古いパスワードと違うものになっている。
        self.assertNotEqual(got["password"], "oldpw123")
        # 保存庫の垢が新しい認証情報で更新されている。
        self.assertEqual(len(saved), 1)
        self.assertEqual(saved[0]["inheritId"], "NEWINHERITID12345")
        self.assertEqual(saved[0]["inherit_password"], got["password"])
        self.assertEqual(saved[0]["userId"], "820900000000000001")

    def test_rotate_failure_propagates(self):
        account = {"userId": "820900000000000001", "credential": "cred"}

        class FailingClient:
            def setup_inherit(self, password=None):
                from sekai_client import SekaiApiError
                raise SekaiApiError("引き継ぎ設定に失敗", status=500)

        with patch.object(bot_module.SekaiClient, "from_account",
                          return_value=FailingClient()):
            from sekai_client import SekaiApiError
            with self.assertRaises(SekaiApiError):
                bot_module._rotate_inherit_sync(account)


if __name__ == "__main__":
    unittest.main()
