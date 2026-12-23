# -*- coding: utf-8 -*-
"""v2.3.13 のモックテスト (実サーバーに接続しない)。

対象: AWS WAF CAPTCHA 対応。
- 全リクエストに x-aws-waf-token ヘッダが付くこと (未保持時は "none"、
  保持時はトークン)。
- HTTP 405 + x-amzn-waf-action: captcha/verify の検出
  (SekaiCaptchaRequired)。405 でもアクションが無い/違う場合は通常エラー。
- captcha_solver があればトークンを保持して 1 回だけ再送すること。
  solver が None を返す・再送でも CAPTCHA なら伝播すること。
- SekaiCaptchaRequired は bot 検知 (is_detection_error) とは別扱い。
- register / execute_inherit (検証) からの伝播。
- CAPTCHA ページの取得 (署名付き Cookie 必須) と遷移先の書き換え。
- 中継サーバー (captcha_relay) の配信・コールバック・トークン抽出。

実行: PYTHONPATH=~/workspace/pjsekai_bot:~/workspace/.deps
      python3 -m unittest discover -s tests
"""
import os
import sys
import unittest
import urllib.request
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sekai_crypt import encrypt  # noqa: E402
from sekai_client import (  # noqa: E402
    SekaiClient, SekaiApiError, SekaiCaptchaRequired,
    is_detection_error, is_captcha_error, _waf_captcha_action,
    fetch_captcha_page_html, rewrite_captcha_page,
    WAF_TOKEN_HEADER, CAPTCHA_PAGE_URL,
)
from captcha_relay import CaptchaRelayServer, extract_waf_token  # noqa: E402


class FakeResp:
    def __init__(self, status_code=200, content=b"", headers=None, text=None):
        self.status_code = status_code
        self.content = content
        self.headers = headers or {}
        self.text = text if text is not None else content.decode(
            "utf-8", "replace")


CAPTCHA_HEADERS = {"x-amzn-waf-action": "captcha"}
WAF_HTML = b"<!DOCTYPE html><title>Human Verification</title>"

# solver が返すダミートークン。v2.3.19 から token_validate が
# UUID:..:.. の形を要求するため、実物と同じ形にしてある
# (旧ダミー "waf-token-1" は形で落ちるようになった)。
DUMMY_WAF_TOKEN = (
    "40fd98e0-1dd2-4ebc-ab34-eafa8ea1f108:"
    "BAoAi2ZptLgHFQAA:KbYS3Uc1WHWJ6P81hf65aAQZ")


def captcha_resp():
    return FakeResp(405, WAF_HTML, dict(CAPTCHA_HEADERS))


class TestWafHeader(unittest.TestCase):
    def test_header_defaults_to_none(self):
        client = SekaiClient()
        headers = client._headers()
        self.assertEqual(headers[WAF_TOKEN_HEADER], "none")

    def test_header_uses_held_token(self):
        client = SekaiClient()
        client.waf_token = "tok-abc"
        headers = client._headers()
        self.assertEqual(headers[WAF_TOKEN_HEADER], "tok-abc")

    def test_action_parsing(self):
        self.assertEqual(_waf_captcha_action({"x-amzn-waf-action": "captcha"}),
                         "captcha")
        self.assertEqual(_waf_captcha_action({"X-Amzn-Waf-Action": "VERIFY"}),
                         "verify")
        self.assertIsNone(_waf_captcha_action({"x-amzn-waf-action": "block"}))
        self.assertIsNone(_waf_captcha_action({}))
        self.assertIsNone(_waf_captcha_action(None))


class TestCaptchaDetection(unittest.TestCase):
    def _client(self):
        client = SekaiClient()
        client.user_id = 111
        return client

    def test_405_captcha_raises_captcha_required(self):
        client = self._client()
        with patch.object(client.session, "request",
                          return_value=captcha_resp()):
            with self.assertRaises(SekaiCaptchaRequired) as ctx:
                client._raw("POST", "https://example.invalid/user", {})
        self.assertEqual(ctx.exception.waf_action, "captcha")
        self.assertEqual(ctx.exception.status, 405)

    def test_405_verify_action_also_raises(self):
        client = self._client()
        resp = FakeResp(405, WAF_HTML, {"x-amzn-waf-action": "verify"})
        with patch.object(client.session, "request", return_value=resp):
            with self.assertRaises(SekaiCaptchaRequired) as ctx:
                client._raw("POST", "https://example.invalid/user", {})
        self.assertEqual(ctx.exception.waf_action, "verify")

    def test_405_without_action_is_normal_error(self):
        client = self._client()
        resp = FakeResp(405, WAF_HTML, {})
        with patch.object(client.session, "request", return_value=resp):
            with self.assertRaises(SekaiApiError) as ctx:
                client._raw("POST", "https://example.invalid/user", {})
        self.assertNotIsInstance(ctx.exception, SekaiCaptchaRequired)

    def test_captcha_is_not_detection_error(self):
        client = self._client()
        with patch.object(client.session, "request",
                          return_value=captcha_resp()):
            with self.assertRaises(SekaiCaptchaRequired) as ctx:
                client._raw("POST", "https://example.invalid/user", {})
        self.assertTrue(is_captcha_error(ctx.exception))
        self.assertFalse(is_detection_error(ctx.exception))

    def test_request_does_not_retry_captcha_without_solver(self):
        client = self._client()
        client.session_token = "tok"
        client.cookie = "cookie-value"
        calls = []

        def fake_request(method, url, data=None, headers=None, timeout=None):
            calls.append(headers)
            return captcha_resp()

        with patch.object(client.session, "request",
                          side_effect=fake_request):
            with self.assertRaises(SekaiCaptchaRequired):
                client._request("POST", "/user", {})
        self.assertEqual(len(calls), 1)


class TestCaptchaSolverRetry(unittest.TestCase):
    def _client(self):
        client = SekaiClient()
        client.user_id = 111
        return client

    def test_solver_token_retries_once_and_succeeds(self):
        client = self._client()
        seen_headers = []
        ok_body = {"userRegistration": {"userId": 999, "signature": "sig"},
                   "credential": "cred"}

        def fake_request(method, url, data=None, headers=None, timeout=None):
            seen_headers.append(dict(headers))
            if len(seen_headers) == 1:
                return captcha_resp()
            return FakeResp(200, encrypt(ok_body))

        solver_calls = []

        def solver(cli, err):
            solver_calls.append((cli, err))
            return DUMMY_WAF_TOKEN

        client.captcha_solver = solver
        with patch.object(client.session, "request",
                          side_effect=fake_request):
            resp = client._raw("POST", "https://example.invalid/user", {})
        self.assertEqual(resp, ok_body)
        self.assertEqual(len(seen_headers), 2)
        self.assertEqual(seen_headers[0][WAF_TOKEN_HEADER], "none")
        self.assertEqual(seen_headers[1][WAF_TOKEN_HEADER], DUMMY_WAF_TOKEN)
        self.assertEqual(client.waf_token, DUMMY_WAF_TOKEN)
        self.assertEqual(len(solver_calls), 1)
        self.assertIsInstance(solver_calls[0][1], SekaiCaptchaRequired)

    def test_solver_returning_none_propagates(self):
        client = self._client()
        calls = []

        def fake_request(method, url, data=None, headers=None, timeout=None):
            calls.append(1)
            return captcha_resp()

        client.captcha_solver = lambda cli, err: None
        with patch.object(client.session, "request",
                          side_effect=fake_request):
            with self.assertRaises(SekaiCaptchaRequired):
                client._raw("POST", "https://example.invalid/user", {})
        self.assertEqual(len(calls), 1)
        self.assertIsNone(client.waf_token)

    def test_second_captcha_after_retry_propagates(self):
        client = self._client()
        calls = []

        def fake_request(method, url, data=None, headers=None, timeout=None):
            calls.append(1)
            return captcha_resp()

        client.captcha_solver = lambda cli, err: DUMMY_WAF_TOKEN
        with patch.object(client.session, "request",
                          side_effect=fake_request):
            with self.assertRaises(SekaiCaptchaRequired):
                client._raw("POST", "https://example.invalid/user", {})
        # 再送は 1 回だけ (元 + 再送 = 2 回)。
        self.assertEqual(len(calls), 2)

    def test_register_propagates_captcha(self):
        client = SekaiClient()
        with patch.object(client.session, "request",
                          return_value=captcha_resp()):
            with self.assertRaises(SekaiCaptchaRequired):
                client.register()
        self.assertIsNone(client.user_id)

    def test_execute_inherit_verify_propagates_captcha(self):
        client = SekaiClient()
        with patch.object(client.session, "request",
                          return_value=captcha_resp()):
            with self.assertRaises(SekaiCaptchaRequired):
                client.execute_inherit("AAAAAAAAAAAAAAAA", "password1",
                                       cookie="c")


class TestCaptchaPage(unittest.TestCase):
    PAGE = (
        '<script>function captchaFail(e){ location.href = '
        '"myapp://captcha?error=" + encodeURIComponent(String(e)); }</script>'
        '<script>AwsWafCaptcha.renderCaptcha(el, {apiKey: "KEY", '
        'onSuccess: function (token) { location.href = '
        '"myapp://captcha?token=" + encodeURIComponent(token); }});</script>')

    def test_rewrite_replaces_both_prefixes(self):
        out = rewrite_captcha_page(
            self.PAGE, "http://localhost:8765/captcha-done/abc")
        self.assertIn(
            '"http://localhost:8765/captcha-done/abc?token="', out)
        self.assertIn(
            '"http://localhost:8765/captcha-done/abc?error="', out)
        self.assertNotIn("myapp://captcha", out)
        # apiKey 等の他の部分は変えない。
        self.assertIn('apiKey: "KEY"', out)

    def test_fetch_requires_cookie(self):
        with self.assertRaises(SekaiApiError):
            fetch_captcha_page_html(None)
        with self.assertRaises(SekaiApiError):
            fetch_captcha_page_html("")

    def test_fetch_uses_cookie_and_returns_text(self):
        seen = {}

        class FakeSession:
            def request(self, method, url, headers=None, timeout=None):
                seen["method"] = method
                seen["url"] = url
                seen["headers"] = headers
                return FakeResp(200, b"<html>captcha</html>",
                                text="<html>captcha</html>")

        html = fetch_captcha_page_html("CloudFront-Key=abc",
                                       session=FakeSession())
        self.assertEqual(html, "<html>captcha</html>")
        self.assertEqual(seen["method"], "GET")
        self.assertEqual(seen["url"], CAPTCHA_PAGE_URL)
        self.assertEqual(seen["headers"]["Cookie"], "CloudFront-Key=abc")

    def test_fetch_failure_status(self):
        class FakeSession:
            def request(self, method, url, headers=None, timeout=None):
                return FakeResp(403, b"denied")

        with self.assertRaises(SekaiApiError) as ctx:
            fetch_captcha_page_html("stale-cookie", session=FakeSession())
        self.assertEqual(ctx.exception.status, 403)


class TestExtractWafToken(unittest.TestCase):
    def test_full_myapp_url(self):
        self.assertEqual(
            extract_waf_token("myapp://captcha?token=abcDEF123"),
            "abcDEF123")

    def test_url_with_extra_params(self):
        self.assertEqual(
            extract_waf_token("myapp://captcha?token=abc&other=1"), "abc")

    def test_url_encoded_token(self):
        self.assertEqual(
            extract_waf_token("myapp://captcha?token=a%2Bb%3D"), "a+b=")

    def test_plain_token(self):
        self.assertEqual(extract_waf_token("  plain-token  "), "plain-token")

    def test_empty(self):
        self.assertIsNone(extract_waf_token(""))
        self.assertIsNone(extract_waf_token(None))
        self.assertIsNone(extract_waf_token("myapp://captcha?token="))


class TestRelayServer(unittest.TestCase):
    def setUp(self):
        self.relay = CaptchaRelayServer(host="127.0.0.1", port=0)
        self.port = self.relay.start()
        self.base = f"http://127.0.0.1:{self.port}"

    def tearDown(self):
        self.relay.stop()

    def _get(self, path):
        with urllib.request.urlopen(self.base + path, timeout=5) as resp:
            return resp.status, resp.read().decode("utf-8")

    def test_page_served_and_token_callback(self):
        sid = self.relay.create_session("<html>challenge page</html>")
        status, body = self._get(self.relay.page_path(sid))
        self.assertEqual(status, 200)
        self.assertIn("challenge page", body)
        status, body = self._get(
            self.relay.done_path(sid) + "?token=tok-xyz")
        self.assertEqual(status, 200)
        self.assertIn("認証が完了しました", body)
        token, error = self.relay.wait_token(sid, 1)
        self.assertEqual(token, "tok-xyz")
        self.assertIsNone(error)

    def test_error_callback(self):
        sid = self.relay.create_session("<html>x</html>")
        self._get(self.relay.done_path(sid) + "?error=some_error")
        token, error = self.relay.wait_token(sid, 1)
        self.assertIsNone(token)
        self.assertEqual(error, "some_error")

    def test_unknown_session_404(self):
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            self._get("/captcha/deadbeef")
        self.assertEqual(ctx.exception.code, 404)

    def test_wait_token_timeout(self):
        sid = self.relay.create_session("<html>x</html>")
        token, error = self.relay.wait_token(sid, 0.1)
        self.assertIsNone(token)
        self.assertIsNone(error)

    def test_set_session_html_after_create(self):
        sid = self.relay.create_session()
        self.relay.set_session_html(sid, "<html>late</html>")
        status, body = self._get(self.relay.page_path(sid))
        self.assertEqual(status, 200)
        self.assertIn("late", body)


if __name__ == "__main__":
    unittest.main()
