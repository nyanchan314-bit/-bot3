# -*- coding: utf-8 -*-
"""v2.3.12 のモックテスト (実サーバーに接続しない)。

対象:
- ライブ待機の 60〜63 秒ランダム化 (ユーザー指定の許容範囲)。
  省略時はライブごとに引く。明示した wait_seconds はそのまま使う。
- bot 検知・認証要求らしい応答の判定 (is_detection_error) と、
  通常エラー (session_error / invalid_live / 空) を誤判定しないこと。
- 検知エラーは _request でリトライしないこと。
- 検知エラーが各フローで握り潰されずに伝播すること
  (read_story の 403 変換、read_all_stories のエラー数え、
  _run_tutorial の中断して続行、buy_all_music の曲ごとスキップ)。

実行: PYTHONPATH=~/workspace/pjsekai_bot:~/workspace/.deps
      python3 -m unittest discover -s tests
"""
import os
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sekai_crypt import encrypt  # noqa: E402
from sekai_client import (  # noqa: E402
    SekaiClient, SekaiApiError, SekaiDetectionError,
    is_detection_error, _detection_reason,
    LIVE_WAIT_SECONDS, LIVE_WAIT_MAX_SECONDS,
)


class FakeResp:
    def __init__(self, status_code=200, content=b"", headers=None):
        self.status_code = status_code
        self.content = content
        self.headers = headers or {}


class StubRng:
    """uniform が固定値を返す rng スタブ。呼ばれた引数も記録する。"""

    def __init__(self, value):
        self.value = value
        self.calls = []

    def uniform(self, a, b):
        self.calls.append((a, b))
        return self.value


def detection_error(status=403, error_code="account_verification_required"):
    return SekaiDetectionError(
        "bot検知・認証要求の見込みのためフローを止める",
        status=status,
        body={"errorCode": error_code, "errorMessage": ""})


class TestLiveWaitRandom(unittest.TestCase):
    def test_range_constants(self):
        self.assertEqual(LIVE_WAIT_SECONDS, 60)
        self.assertEqual(LIVE_WAIT_MAX_SECONDS, 63)

    def test_live_wait_seconds_uses_rng_range(self):
        rng = StubRng(62.5)
        got = SekaiClient.live_wait_seconds(rng)
        self.assertEqual(got, 62.5)
        self.assertEqual(rng.calls, [(60, 63)])

    def test_live_wait_seconds_default_within_range(self):
        for _ in range(50):
            got = SekaiClient.live_wait_seconds()
            self.assertGreaterEqual(got, 60)
            self.assertLessEqual(got, 63)

    def _live_client(self):
        client = SekaiClient()
        client.user_id = 111
        return client

    def test_run_live_once_default_wait_is_random_draw(self):
        client = self._live_client()
        slept = []
        with patch.object(client, "live_start",
                          return_value={"userLiveId": "live-1"}), \
             patch.object(client, "live_clear",
                          return_value={"beforeEventPoint": 0,
                                        "afterEventPoint": 503}):
            client.run_live_once(sleep_fn=slept.append, rng=StubRng(61.25))
        self.assertEqual(slept, [61.25])

    def test_run_live_once_explicit_wait_is_respected(self):
        client = self._live_client()
        slept = []
        with patch.object(client, "live_start",
                          return_value={"userLiveId": "live-1"}), \
             patch.object(client, "live_clear",
                          return_value={"beforeEventPoint": 0,
                                        "afterEventPoint": 503}):
            client.run_live_once(wait_seconds=0, sleep_fn=slept.append,
                                 rng=StubRng(62.5))
        self.assertEqual(slept, [0])


class TestDetectionClassify(unittest.TestCase):
    def test_detection_error_instance(self):
        self.assertTrue(is_detection_error(detection_error()))

    def test_error_code_keywords(self):
        for code in ("captcha_required", "account_verification_required",
                     "challenge_required", "suspicious_activity"):
            e = SekaiApiError("HTTP 403", status=403,
                              body={"errorCode": code, "errorMessage": ""})
            self.assertTrue(is_detection_error(e), code)

    def test_error_message_japanese(self):
        e = SekaiApiError(
            "HTTP 403", status=403,
            body={"errorCode": "", "errorMessage": "不正アカウント対策のため認証が必要です"})
        self.assertTrue(is_detection_error(e))

    def test_verification_url_key(self):
        e = SekaiApiError("HTTP 403", status=403,
                          body={"errorCode": "",
                                "verificationUrl": "https://example.invalid/v"})
        self.assertTrue(is_detection_error(e))

    def test_normal_errors_are_not_detection(self):
        for body in ({"errorCode": "session_error", "errorMessage": ""},
                     {"errorCode": "invalid_live", "errorMessage": ""},
                     {"errorCode": "", "errorMessage": ""},
                     None, b"cloudfront html"):
            e = SekaiApiError("HTTP 403", status=403, body=body)
            self.assertFalse(is_detection_error(e), body)

    def test_non_api_exception_is_not_detection(self):
        self.assertFalse(is_detection_error(ValueError("captcha")))
        self.assertIsNone(_detection_reason({"errorCode": "session_error"}))

    def test_sanction_error_codes_are_detection(self):
        # 7.1.0 の ClientErrorInfomation に実在する制裁系コード (完全一致)。
        for code in ("cheat", "login_ban", "cs_ban", "cs_inspecting"):
            e = SekaiApiError("HTTP 403", status=403,
                              body={"errorCode": code, "errorMessage": ""})
            self.assertTrue(is_detection_error(e), code)

    def test_partial_sanction_code_is_not_detection(self):
        e = SekaiApiError("HTTP 400", status=400,
                          body={"errorCode": "cheat_check_pending",
                                "errorMessage": ""})
        self.assertFalse(is_detection_error(e))

    def test_login_with_verification_field_raises_detection(self):
        client = SekaiClient()
        client.user_id = 111
        client.credential = "cred"
        body = {"sessionToken": "tok123", "suiteMasterSplitPath": [],
                "verificationUrl": "https://example.invalid/verify"}

        def fake_request(method, url, data=None, headers=None, timeout=None):
            return FakeResp(200, encrypt(body))

        with patch.object(client.session, "request", side_effect=fake_request):
            with self.assertRaises(SekaiDetectionError):
                client.login()

    def test_login_normal_response_is_not_detection(self):
        client = SekaiClient()
        client.user_id = 111
        client.credential = "cred"
        body = {"sessionToken": "tok123",
                "suiteMasterSplitPath": ["suitemasterfile/7.1.0.100/00_abc"],
                "appVersion": "7.1.0", "userBanInfo": None}

        def fake_request(method, url, data=None, headers=None, timeout=None):
            return FakeResp(200, encrypt(body))

        with patch.object(client.session, "request", side_effect=fake_request):
            resp = client.login()
        self.assertEqual(resp["sessionToken"], "tok123")


class TestDetectionTransport(unittest.TestCase):
    def _authed_client(self):
        client = SekaiClient()
        client.user_id = 111
        client.credential = "cred"
        client.session_token = "tok"
        client.cookie = "cookie-value"
        return client

    def test_raw_raises_detection_on_error_code(self):
        client = self._authed_client()
        body = {"errorCode": "captcha_required", "errorMessage": ""}

        def fake_request(method, url, data=None, headers=None, timeout=None):
            return FakeResp(403, encrypt(body))

        with patch.object(client.session, "request", side_effect=fake_request):
            with self.assertRaises(SekaiDetectionError):
                client._raw("GET", "https://example.invalid/x")

    def test_raw_raises_detection_on_app_http_status(self):
        client = self._authed_client()
        body = {"httpStatus": 403, "errorCode": "",
                "errorMessage": "不正アカウント対策"}

        def fake_request(method, url, data=None, headers=None, timeout=None):
            return FakeResp(200, encrypt(body))

        with patch.object(client.session, "request", side_effect=fake_request):
            with self.assertRaises(SekaiDetectionError):
                client._raw("GET", "https://example.invalid/x")

    def test_request_does_not_retry_detection(self):
        client = self._authed_client()
        calls = []

        def fake_raw(*args, **kwargs):
            calls.append(1)
            raise detection_error()

        with patch.object(client, "_raw", side_effect=fake_raw), \
             patch.object(client, "ensure_login", return_value=None), \
             patch.object(client, "ensure_cookie", return_value=None):
            with self.assertRaises(SekaiDetectionError):
                client._request("GET", "/suite/user/111")
        self.assertEqual(len(calls), 1)


class TestDetectionPropagation(unittest.TestCase):
    def _client(self):
        client = SekaiClient()
        client.user_id = 111
        return client

    def test_read_story_detection_is_not_converted_to_not_ready(self):
        client = self._client()
        with patch.object(client, "_request", side_effect=detection_error()):
            with self.assertRaises(SekaiDetectionError):
                client.read_story("unit_story", 1)

    def test_read_story_normal_403_still_not_ready(self):
        client = self._client()
        err = SekaiApiError("HTTP 403", status=403,
                            body={"errorCode": "", "errorMessage": ""})
        with patch.object(client, "_request", side_effect=err):
            out = client.read_story("unit_story", 1)
        self.assertEqual(out["result"], "not_ready")

    def test_read_all_stories_detection_propagates(self):
        client = self._client()
        master = {
            "unitStories": [{"chapters": [{"episodes": [
                {"id": 1, "releaseConditionId": None}]}]}],
            "specialStories": [], "eventStories": [],
            "releaseConditions": [],
        }
        with patch.object(client, "read_story", side_effect=detection_error()):
            with self.assertRaises(SekaiDetectionError):
                client.read_all_stories(master)

    def test_run_tutorial_detection_propagates(self):
        client = self._client()
        with patch.object(client, "tutorial_patch",
                          side_effect=detection_error()):
            with self.assertRaises(SekaiDetectionError):
                client._run_tutorial(None)

    def test_buy_all_music_detection_propagates(self):
        client = self._client()
        master = {
            "resourceBoxes": [{"id": 1, "details": [
                {"resourceType": "music", "resourceId": 10}]}],
            "shopItems": [{"id": 5, "shopId": 2, "resourceBoxId": 1,
                           "costs": [{"cost": {
                               "resourceType": "material",
                               "resourceId": 13, "quantity": 10}}]}],
        }
        user_data = {"userMusics": [],
                     "userMaterials": [{"materialId": 13, "quantity": 100}]}
        with patch.object(client, "buy_shop_item",
                          side_effect=detection_error()):
            with self.assertRaises(SekaiDetectionError):
                client.buy_all_music(master, user_data=user_data)


class TestInherit426Message(unittest.TestCase):
    """7.1.1 以降の引き継ぎ実行エンドポイント 426 を、原因つきの
    メッセージに変換すること (実サーバーで確認した仕様変更)。"""

    def test_execute_inherit_426_becomes_clear_error(self):
        client = SekaiClient()
        err = SekaiApiError("HTTP 426", status=426, body=None)
        with patch.object(client, "_raw", side_effect=err):
            with self.assertRaises(SekaiApiError) as ctx:
                client.execute_inherit("AAAAAAAAAAAAAAAA", "password1",
                                       cookie="c")
        self.assertEqual(ctx.exception.status, 426)
        self.assertIn("ExecuteInherit", str(ctx.exception))
        self.assertIn("426", str(ctx.exception))
        self.assertIn("setup_inherit", str(ctx.exception))

    def test_execute_inherit_other_errors_pass_through(self):
        client = SekaiClient()
        err = SekaiApiError("HTTP 404", status=404, body=None)
        with patch.object(client, "_raw", side_effect=err):
            with self.assertRaises(SekaiApiError) as ctx:
                client.execute_inherit("AAAAAAAAAAAAAAAA", "password1",
                                       cookie="c")
        self.assertEqual(str(ctx.exception), "HTTP 404")


if __name__ == "__main__":
    unittest.main()
