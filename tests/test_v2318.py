# -*- coding: utf-8 -*-
"""v2.3.18 のモックテスト (実サーバーに接続しない)。

対象: 貼り付けトークンの空白混入対策。
- 実機障害 (2026-11-30): ページが自動取得したトークンを Discord の
  「トークンを貼る」に貼ったところ、トークン文字列に改行が混入して
  おり、登録 POST が requests の InvalidHeader でローカルで落ちた
  (status=None の通信エラー扱いで石垢 0 個で停止)。トークン自体の
  期限切れではなく、リクエストはサーバーに届いていなかった。
- extract_waf_token が改行・スペース・タブ入りの貼り付け (トークン
  単体 / アドレス形式) から空白なしのトークンを取り出せること。
- sanitize_waf_token / is_valid_waf_token の単体挙動。
- solver が空白入りトークンを返しても整形されてヘッダに載り、
  再送が成功すること。保持中トークンの空白も _headers で除去される
  こと (二重化)。整形後のヘッダ値が requests 自身の検証を通ること。
- 整形後も不正な文字が残るトークンは、通信エラーではなく
  「トークンの形式が不正 (段階: token_validate)」の SekaiApiError で
  失敗し、再送リクエスト自体が送られないこと。
- BOT_VERSION が v2.3.18 であること。

実行: PYTHONPATH=~/workspace/pjsekai_bot:~/workspace/.deps
      python3 -m unittest discover -s tests
"""
import os
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import config  # noqa: E402
from sekai_crypt import encrypt  # noqa: E402
from sekai_client import (  # noqa: E402
    SekaiClient, SekaiApiError, SekaiCaptchaRequired, WAF_TOKEN_HEADER,
)
from captcha_relay import (  # noqa: E402
    extract_waf_token, sanitize_waf_token, is_valid_waf_token,
)


class FakeResp:
    def __init__(self, status_code=200, content=b"", headers=None, text=None):
        self.status_code = status_code
        self.content = content
        self.headers = headers or {}
        self.text = text if text is not None else content.decode(
            "utf-8", "replace")


CAPTCHA_HEADERS = {"x-amzn-waf-action": "captcha"}
WAF_HTML = b"<!DOCTYPE html><title>Human Verification</title>"


def captcha_resp():
    return FakeResp(405, WAF_HTML, dict(CAPTCHA_HEADERS))


# 実物と同じ形 (UUID + ":" 区切りの base64) のダミートークン。
CLEAN_TOKEN = (
    "40fd98e0-1dd2-4ebc-ab34-eafa8ea1f108:"
    "BAoAi2ZptLgHFQAA:"
    "KbYS3Uc1WHWJ6P81hf65aAQZ+Wnyrd70iye4jgllqPxm2bPDEJC+"
    "u9bJuen1R2s1TD5+UkrMKHV4wXsyNKhSTm4KBDmcCgr55i0qWK/jPjuiA==")

# 実機で混入した形: テキストエリアの折り返し位置に改行とスペース。
MANGLED_TOKEN = (
    "40fd98e0-1dd2-4ebc-ab34-\n"
    "eafa8ea1f108:BAoAi2ZptLgH\n"
    "FQAA:KbYS3Uc1WHWJ6P81hf65aAQZ+Wnyrd70iye4jgllqP xm2bPDEJC+\n"
    "u9bJuen1R2s1TD5+UkrMKHV4wXsyNKhSTm4KBDmcCgr55i0qWK/\tjPjuiA==\r\n")


class TestSanitize(unittest.TestCase):
    def test_removes_all_whitespace(self):
        self.assertEqual(sanitize_waf_token(MANGLED_TOKEN), CLEAN_TOKEN)
        self.assertEqual(sanitize_waf_token(" a b\tc\nd\r\ne "), "abcde")

    def test_empty_inputs(self):
        self.assertEqual(sanitize_waf_token(None), "")
        self.assertEqual(sanitize_waf_token(""), "")
        self.assertEqual(sanitize_waf_token("  \n\t "), "")

    def test_is_valid(self):
        self.assertTrue(is_valid_waf_token(CLEAN_TOKEN))
        self.assertTrue(is_valid_waf_token("tok-XYZ_789"))
        self.assertTrue(is_valid_waf_token("ABC/123="))
        self.assertFalse(is_valid_waf_token(""))
        self.assertFalse(is_valid_waf_token(None))
        self.assertFalse(is_valid_waf_token("abc|def"))
        self.assertFalse(is_valid_waf_token("abc def"))
        self.assertFalse(is_valid_waf_token("あいうえお"))


class TestExtractSanitizes(unittest.TestCase):
    def test_plain_token_with_whitespace(self):
        self.assertEqual(extract_waf_token(MANGLED_TOKEN), CLEAN_TOKEN)

    def test_url_with_mangled_token(self):
        pasted = "myapp://captcha?token=" + MANGLED_TOKEN
        self.assertEqual(extract_waf_token(pasted), CLEAN_TOKEN)

    def test_done_url_with_mangled_token(self):
        pasted = ("https://captcha-done.invalid/done?token="
                  + MANGLED_TOKEN)
        self.assertEqual(extract_waf_token(pasted), CLEAN_TOKEN)

    def test_whitespace_only_is_none(self):
        self.assertIsNone(extract_waf_token(" \n\t "))
        self.assertIsNone(extract_waf_token("myapp://captcha?token=%20"))


class TestSolverTokenSanitize(unittest.TestCase):
    def _client(self):
        client = SekaiClient()
        client.user_id = 111
        return client

    def test_mangled_solver_token_retries_and_succeeds(self):
        from requests.models import PreparedRequest
        client = self._client()
        seen_headers = []
        ok_body = {"userRegistration": {"userId": 999, "signature": "sig"},
                   "credential": "cred"}

        def fake_request(method, url, data=None, headers=None, timeout=None):
            seen_headers.append(dict(headers))
            if len(seen_headers) == 1:
                return captcha_resp()
            return FakeResp(200, encrypt(ok_body))

        client.captcha_solver = lambda cli, err: MANGLED_TOKEN
        with patch.object(client.session, "request",
                          side_effect=fake_request):
            resp = client._raw("POST", "https://example.invalid/user", {})
        self.assertEqual(resp, ok_body)
        self.assertEqual(len(seen_headers), 2)
        sent = seen_headers[1][WAF_TOKEN_HEADER]
        self.assertEqual(sent, CLEAN_TOKEN)
        self.assertEqual(client.waf_token, CLEAN_TOKEN)
        # 整形後の値は requests 自身のヘッダ検証を通る (InvalidHeader に
        # ならない) こと。
        pr = PreparedRequest()
        pr.prepare(method="POST", url="https://example.invalid/",
                   headers={WAF_TOKEN_HEADER: sent})
        self.assertEqual(pr.headers[WAF_TOKEN_HEADER], CLEAN_TOKEN)

    def test_invalid_token_fails_with_stage_not_network_error(self):
        client = self._client()
        calls = []

        def fake_request(method, url, data=None, headers=None, timeout=None):
            calls.append(1)
            return captcha_resp()

        client.captcha_solver = lambda cli, err: "abc|def\nghi"
        with patch.object(client.session, "request",
                          side_effect=fake_request):
            with self.assertRaises(SekaiApiError) as ctx:
                client._raw("POST", "https://example.invalid/user", {})
        self.assertNotIsInstance(ctx.exception, SekaiCaptchaRequired)
        self.assertIn("トークンの形式が不正", str(ctx.exception))
        self.assertIn("token_validate", str(ctx.exception))
        # 再送リクエストは送られていない (最初の 405 の 1 回だけ)。
        self.assertEqual(len(calls), 1)
        self.assertIsNone(client.waf_token)

    def test_whitespace_only_solver_token_propagates_captcha(self):
        client = self._client()
        calls = []

        def fake_request(method, url, data=None, headers=None, timeout=None):
            calls.append(1)
            return captcha_resp()

        client.captcha_solver = lambda cli, err: " \n\t "
        with patch.object(client.session, "request",
                          side_effect=fake_request):
            with self.assertRaises(SekaiCaptchaRequired):
                client._raw("POST", "https://example.invalid/user", {})
        self.assertEqual(len(calls), 1)
        self.assertIsNone(client.waf_token)


class TestHeadersSanitize(unittest.TestCase):
    def test_held_token_is_sanitized_in_headers(self):
        client = SekaiClient()
        client.waf_token = MANGLED_TOKEN
        headers = client._headers()
        self.assertEqual(headers[WAF_TOKEN_HEADER], CLEAN_TOKEN)

    def test_no_token_still_none_sentinel(self):
        client = SekaiClient()
        self.assertEqual(client._headers()[WAF_TOKEN_HEADER], "none")


class TestBotVersion(unittest.TestCase):
    def test_version(self):
        self.assertEqual(config.BOT_VERSION, "v2.3.29")


if __name__ == "__main__":
    unittest.main()
