# -*- coding: utf-8 -*-
"""v2.3.20 のモックテスト (実サーバーに接続しない)。

対象: CAPTCHA 提示の整理。
2026-11-30 の実機検証で、登録・引き継ぎログインの CAPTCHA について
「ブラウザで解いたトークンを Bot に渡す経路」が全て不成立と確定した
ため、成功見込みの無い認証提示 (中継リンク + トークン貼り付け待ち) を
既定で止め、対象操作は理由文つきで即停止するようにした。

- 提示が無効 (既定) な間、register / execute_inherit が 405 CAPTCHA に
  当たると、提示を行わず SekaiCaptchaBlocked で即停止すること。
  文面に対象の操作名 (新規登録 / 引き継ぎログイン) と
  「ゲーム側の画像認証 (CAPTCHA) の仕様により、現在この操作は
  Bot から完了できない」旨が入ること。再送・リトライをしないこと。
- bot.py の _make_captcha_solver が無効時に None を返すこと
  (呼んだ側は solver 無しで進み、即停止する)。
- CAPTCHA_PRESENTATION を有効化すると従来通り SekaiCaptchaRequired が
  そのまま上がること (提示フローへ戻せること)。
- ゲート外 (CAPTCHA が返らない通常の登録成功) は変わらないこと。

実行: PYTHONPATH=~/workspace/pjsekai_bot:~/workspace/.deps
      python3 -m unittest discover -s tests
"""
import os
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import config  # noqa: E402
import sekai_client  # noqa: E402
from sekai_client import (  # noqa: E402
    SekaiClient, SekaiCaptchaRequired, SekaiCaptchaBlocked,
    is_captcha_error, is_detection_error,
)
from sekai_crypt import encrypt  # noqa: E402
import bot as bot_module  # noqa: E402


class FakeResp:
    def __init__(self, status_code=200, content=b"", headers=None, text=None):
        self.status_code = status_code
        self.content = content
        self.headers = headers or {}
        self.text = text if text is not None else content.decode(
            "utf-8", "replace")


CAPTCHA_HEADERS = {"x-amzn-waf-action": "captcha"}
WAF_HTML = b"<!DOCTYPE html><title>Human Verification</title>"
BLOCKED_PHRASE = ("ゲーム側の画像認証 (CAPTCHA) の仕様により、"
                  "現在この操作は Bot から完了できない")


def captcha_resp():
    return FakeResp(405, WAF_HTML, dict(CAPTCHA_HEADERS))


class TestRegisterBlocked(unittest.TestCase):
    def test_register_stops_immediately_with_reason(self):
        client = SekaiClient()
        calls = []

        def fake_request(method, url, data=None, headers=None, timeout=None):
            calls.append(url)
            return captcha_resp()

        with patch.object(client.session, "request",
                          side_effect=fake_request):
            with self.assertRaises(SekaiCaptchaBlocked) as ctx:
                client.register()
        e = ctx.exception
        msg = str(e)
        # 理由文: 操作名 + 完了できない旨 + HTTP 405。
        self.assertIn("新規登録", msg)
        self.assertIn(BLOCKED_PHRASE, msg)
        self.assertIn("405", msg)
        self.assertEqual(e.operation, "新規登録")
        self.assertEqual(e.status, 405)
        # 既存の判定との互換 (captcha 扱い・検知扱いではない)。
        self.assertIsInstance(e, SekaiCaptchaRequired)
        self.assertTrue(is_captcha_error(e))
        self.assertFalse(is_detection_error(e))
        # 即停止: 再送・リトライなしで 1 回だけ。
        self.assertEqual(len(calls), 1)
        self.assertIsNone(client.user_id)

    def test_register_success_unaffected_when_no_captcha(self):
        client = SekaiClient()
        ok_body = {"userRegistration": {"userId": 999, "signature": "sig"},
                   "credential": "cred"}
        with patch.object(client.session, "request",
                          return_value=FakeResp(200, encrypt(ok_body))):
            resp = client.register()
        self.assertEqual(resp, ok_body)
        self.assertEqual(client.user_id, 999)
        self.assertEqual(client.credential, "cred")


class TestExecuteInheritBlocked(unittest.TestCase):
    def test_execute_inherit_stops_immediately_with_reason(self):
        client = SekaiClient()
        calls = []

        def fake_request(method, url, data=None, headers=None, timeout=None):
            calls.append(url)
            return captcha_resp()

        with patch.object(client.session, "request",
                          side_effect=fake_request):
            with self.assertRaises(SekaiCaptchaBlocked) as ctx:
                client.execute_inherit("AAAAAAAAAAAAAAAA", "password1")
        e = ctx.exception
        msg = str(e)
        self.assertIn("引き継ぎログイン", msg)
        self.assertIn(BLOCKED_PHRASE, msg)
        self.assertEqual(e.operation, "引き継ぎログイン")
        self.assertEqual(e.status, 405)
        self.assertTrue(is_captcha_error(e))
        self.assertFalse(is_detection_error(e))
        # 検証 (false) の 1 回で止まり、実行 (true) には進まない。
        self.assertEqual(len(calls), 1)
        self.assertIn("isExecuteInherit=false", calls[0])


class TestPresentationFlagOnRestoresOldBehavior(unittest.TestCase):
    """CAPTCHA_PRESENTATION_ENABLED=True では従来通り
    SekaiCaptchaRequired がそのまま上がる (提示フローへ戻せる)。"""

    def test_register_propagates_plain_captcha_required(self):
        client = SekaiClient()
        with patch.object(sekai_client, "CAPTCHA_PRESENTATION_ENABLED",
                          True), \
                patch.object(client.session, "request",
                             return_value=captcha_resp()):
            with self.assertRaises(SekaiCaptchaRequired) as ctx:
                client.register()
        self.assertNotIsInstance(ctx.exception, SekaiCaptchaBlocked)
        self.assertIn("ブラウザで認証を解くとトークンが得られ",
                      str(ctx.exception))

    def test_execute_inherit_propagates_plain_captcha_required(self):
        client = SekaiClient()
        with patch.object(sekai_client, "CAPTCHA_PRESENTATION_ENABLED",
                          True), \
                patch.object(client.session, "request",
                             return_value=captcha_resp()):
            with self.assertRaises(SekaiCaptchaRequired) as ctx:
                client.execute_inherit("AAAAAAAAAAAAAAAA", "password1")
        self.assertNotIsInstance(ctx.exception, SekaiCaptchaBlocked)


class TestBotSolverFactory(unittest.TestCase):
    def test_solver_is_none_when_presentation_disabled(self):
        # 全方式が無効なときは solver を作らない。
        # v2.3.21: ブラウザ解題が既定で有効になったため、このテスト
        # ではブラウザ解題も切って「全無効 → None」を検証する。
        self.assertFalse(config.CAPTCHA_PRESENTATION_ENABLED)
        with patch.object(config, "CAPTCHA_BROWSER_ENABLED", False):
            solver = bot_module._make_captcha_solver(None, 12345, "テスト")
        self.assertIsNone(solver)

    def test_solver_created_when_presentation_enabled(self):
        # v2.3.21: 提示フローの生成を検証するためブラウザ解題は切る
        # (ブラウザ解題が有効でも solver は作られる)。
        with patch.object(config, "CAPTCHA_PRESENTATION_ENABLED", True), \
                patch.object(config, "CAPTCHA_BROWSER_ENABLED", False):
            solver = bot_module._make_captcha_solver(None, 12345, "テスト")
        self.assertTrue(callable(solver))

    def test_bot_syncs_flag_into_sekai_client(self):
        # bot.py 起動時 (import 時) に config の値が sekai_client へ
        # 反映されていること。
        self.assertEqual(sekai_client.CAPTCHA_PRESENTATION_ENABLED,
                         config.CAPTCHA_PRESENTATION_ENABLED)


class TestBotFlowsBlocked(unittest.TestCase):
    """bot.py の同期フロー経由でも、提示せず即停止し理由文が出ること。"""

    def test_register_master_sync_blocked_without_presenting(self):
        with patch("requests.Session.request",
                   return_value=captcha_resp()), \
                patch.object(bot_module, "_present_captcha") as present, \
                patch.object(bot_module, "_captcha_relay") as relay:
            with self.assertRaises(SekaiCaptchaBlocked) as ctx:
                bot_module._register_master_sync()
        msg = str(ctx.exception)
        self.assertIn("新規登録", msg)
        self.assertIn(BLOCKED_PHRASE, msg)
        # 提示まわりに一切触っていない。
        present.assert_not_called()
        relay.assert_not_called()

    def test_login_with_inherit_sync_blocked_without_presenting(self):
        with patch("requests.Session.request",
                   return_value=captcha_resp()), \
                patch.object(bot_module, "_present_captcha") as present, \
                patch.object(bot_module, "_captcha_relay") as relay:
            with self.assertRaises(SekaiCaptchaBlocked) as ctx:
                bot_module._login_with_inherit_sync(
                    "AAAAAAAAAAAAAAAA", "password1", 12345)
        msg = str(ctx.exception)
        self.assertIn("引き継ぎログイン", msg)
        self.assertIn(BLOCKED_PHRASE, msg)
        present.assert_not_called()
        relay.assert_not_called()


class TestBotVersion(unittest.TestCase):
    def test_version(self):
        self.assertEqual(config.BOT_VERSION, "v2.3.29")


if __name__ == "__main__":
    unittest.main()
