# -*- coding: utf-8 -*-
"""v2.3.19 のモックテスト (実サーバーに接続しない)。

対象: トークン抽出の堅牢化 + 不正文字の可視化。
- 実機障害 (2026-11-30、v2.3.18): 再試行が新設した検証
  「CAPTCHA トークンの形式が不正 (段階: token_validate)」で停止した
  が、失敗文に「どの文字が不正だったか」が出ず、何が貼られたのか
  (コピーボタンのトークンそのまま / 手動選択で文言ごと / URL 全体)
  を切り分けできなかった。
- extract_waf_token: 日本語の説明文が混ざった貼り付けからも
  UUID:..:.. の形の部分文字列だけを抜けること。token= を含む
  URL が貼られた場合は URL デコード (%2B→+ 等) してから抽出する
  こと。改行で分割されたトークンは連結してから照合すること。
- validate_waf_token: 印字可能 ASCII のみ + UUID:..:.. の形なら
  通し (検証の緩和)、落とす場合は理由 (形が合わない / 不正文字の
  distinct な一覧) を返し、トークン本体は理由に含めないこと。
- _raw: solver のトークンが不正な場合、失敗文に不正文字が含まれ、
  再送リクエストが送られないこと。
- BOT_VERSION が現行版であること (v2.3.20 で追随)。

実行: PYTHONPATH=~/workspace/pjsekai_bot:~/workspace/.deps
      python3 -m unittest discover -s tests
"""
import os
import sys
import unittest
import urllib.parse
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import config  # noqa: E402
from sekai_crypt import encrypt  # noqa: E402
from sekai_client import (  # noqa: E402
    SekaiClient, SekaiApiError, SekaiCaptchaRequired, WAF_TOKEN_HEADER,
)
from captcha_relay import (  # noqa: E402
    extract_waf_token, find_waf_token, validate_waf_token,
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


class TestExtractRobust(unittest.TestCase):
    def test_japanese_text_mixed(self):
        pasted = (
            "🔑 自動で取得できたトークン\n"
            "下の文字列 (トークン) をコピーして、Discord の"
            "「トークンを貼る」ボタンに貼ってください。\n"
            + CLEAN_TOKEN + "\n"
            "パズルを解く必要はありません。")
        self.assertEqual(extract_waf_token(pasted), CLEAN_TOKEN)

    def test_japanese_heading_same_line(self):
        pasted = "トークン: " + CLEAN_TOKEN + " (これを貼る)"
        self.assertEqual(extract_waf_token(pasted), CLEAN_TOKEN)

    def test_url_encoded_token_param(self):
        encoded = urllib.parse.quote(CLEAN_TOKEN, safe="")
        # 前提確認: ':' '+' '/' '=' がエンコードされていること。
        self.assertIn("%3A", encoded)
        self.assertIn("%2B", encoded)
        pasted = "myapp://captcha?token=" + encoded
        self.assertEqual(extract_waf_token(pasted), CLEAN_TOKEN)

    def test_static_page_url_with_encoded_token(self):
        encoded = urllib.parse.quote(CLEAN_TOKEN, safe="")
        pasted = "https://proseka-aaohv.puratya.com/?token=" + encoded
        self.assertEqual(extract_waf_token(pasted), CLEAN_TOKEN)

    def test_done_url_plain_token(self):
        pasted = "https://captcha-done.invalid/done?token=" + CLEAN_TOKEN
        self.assertEqual(extract_waf_token(pasted), CLEAN_TOKEN)

    def test_split_token_joined(self):
        split = (CLEAN_TOKEN[:20] + "\n" + CLEAN_TOKEN[20:60] + " \n"
                 + CLEAN_TOKEN[60:])
        self.assertEqual(extract_waf_token(split), CLEAN_TOKEN)

    def test_split_token_with_japanese(self):
        split = ("取得できたトークンはこちら\n" + CLEAN_TOKEN[:30]
                 + "\n" + CLEAN_TOKEN[30:] + "\n以上です")
        self.assertEqual(extract_waf_token(split), CLEAN_TOKEN)

    def test_no_token_like_text_returns_candidate(self):
        # 形に合う部分が無い場合は整形した全体が候補として返り、
        # 可否は validate_waf_token 側で判定される。
        self.assertEqual(extract_waf_token("ただの文章です"), "ただの文章です")
        self.assertIsNone(extract_waf_token(""))
        self.assertIsNone(extract_waf_token(None))
        self.assertIsNone(extract_waf_token("myapp://captcha?token=%20"))

    def test_find_waf_token(self):
        self.assertEqual(find_waf_token("前" + CLEAN_TOKEN + "後"),
                         CLEAN_TOKEN)
        self.assertIsNone(find_waf_token("トークンはありません"))
        self.assertIsNone(find_waf_token(""))


class TestValidate(unittest.TestCase):
    def test_clean_token_ok(self):
        ok, detail = validate_waf_token(CLEAN_TOKEN)
        self.assertTrue(ok)
        self.assertEqual(detail, "")

    def test_empty(self):
        ok, detail = validate_waf_token("")
        self.assertFalse(ok)
        self.assertIn("空", detail)

    def test_invalid_chars_are_listed(self):
        # '%' (ASCII だがトークンの文字種に無い)、'あ' (非 ASCII)、
        # '"' (同) が distinct に列挙されること。
        ok, detail = validate_waf_token("%あ\"" + CLEAN_TOKEN)
        self.assertFalse(ok)
        self.assertIn("不正文字:", detail)
        self.assertIn("'%'", detail)
        self.assertIn("'あ'", detail)
        self.assertIn("'\"'", detail)
        # トークン本体は理由に含めない。
        self.assertNotIn(CLEAN_TOKEN, detail)

    def test_invalid_chars_distinct(self):
        ok, detail = validate_waf_token("%%%###")
        self.assertFalse(ok)
        self.assertEqual(detail.count("'%'"), 1)
        self.assertEqual(detail.count("'#'"), 1)

    def test_wrong_shape_ascii(self):
        ok, detail = validate_waf_token("abc|def")
        self.assertFalse(ok)
        self.assertIn("形に合わない", detail)
        self.assertIn("'|'", detail)

    def test_wrong_shape_no_alien_chars(self):
        ok, detail = validate_waf_token("abc-def")
        self.assertFalse(ok)
        self.assertIn("形に合わない", detail)
        self.assertNotIn("不正文字", detail)

    def test_control_char_rejected(self):
        ok, detail = validate_waf_token(CLEAN_TOKEN + "\x01")
        self.assertFalse(ok)
        self.assertIn("ヘッダに使えない文字", detail)
        self.assertIn("'\\x01'", detail)

    def test_extra_segment_passes(self):
        # 検証の緩和: セグメントが 3 つある形でも通す (実際に使える
        # かはサーバーの応答で判定する)。
        ok, detail = validate_waf_token(CLEAN_TOKEN + ":extraSegment123")
        self.assertTrue(ok)
        self.assertEqual(detail, "")

    def test_non_token_charset_char_fails_shape(self):
        # '~' は印字可能 ASCII だがセグメントの文字種に無いため、
        # 「ヘッダに使えない」ではなく形の不一致として落ち、
        # 不正文字として併記される。
        token = ("123e4567-e89b-12d3-a456-426614174000:"
                 "BAoAi2ZptLgHFQAA:KbYS3Uc1WHWJ6P81hf65aAQZ~")
        ok, detail = validate_waf_token(token)
        self.assertFalse(ok)
        self.assertIn("形に合わない", detail)
        self.assertIn("'~'", detail)


class TestRawValidationMessages(unittest.TestCase):
    def _client(self):
        client = SekaiClient()
        client.user_id = 111
        return client

    def _run_with_solver(self, solver_token):
        client = self._client()
        calls = []

        def fake_request(method, url, data=None, headers=None, timeout=None):
            calls.append(1)
            return captcha_resp()

        client.captcha_solver = lambda cli, err: solver_token
        with patch.object(client.session, "request",
                          side_effect=fake_request):
            with self.assertRaises(SekaiApiError) as ctx:
                client._raw("POST", "https://example.invalid/user", {})
        return ctx.exception, calls, client

    def test_invalid_chars_in_failure_message(self):
        exc, calls, client = self._run_with_solver("%あ\"" + CLEAN_TOKEN)
        msg = str(exc)
        self.assertNotIsInstance(exc, SekaiCaptchaRequired)
        self.assertIn("トークンの形式が不正", msg)
        self.assertIn("token_validate", msg)
        self.assertIn("不正文字:", msg)
        self.assertIn("'%'", msg)
        self.assertIn("'あ'", msg)
        self.assertNotIn(CLEAN_TOKEN, msg)
        self.assertEqual(len(calls), 1)  # 再送は送られていない
        self.assertIsNone(client.waf_token)

    def test_wrong_shape_in_failure_message(self):
        exc, calls, client = self._run_with_solver("just-ascii-text")
        msg = str(exc)
        self.assertIn("トークンの形式が不正", msg)
        self.assertIn("形に合わない", msg)
        self.assertEqual(len(calls), 1)
        self.assertIsNone(client.waf_token)

    def test_valid_token_still_retries(self):
        client = self._client()
        seen_headers = []
        ok_body = {"userRegistration": {"userId": 999, "signature": "sig"},
                   "credential": "cred"}

        def fake_request(method, url, data=None, headers=None, timeout=None):
            seen_headers.append(dict(headers))
            if len(seen_headers) == 1:
                return captcha_resp()
            return FakeResp(200, encrypt(ok_body))

        client.captcha_solver = lambda cli, err: CLEAN_TOKEN
        with patch.object(client.session, "request",
                          side_effect=fake_request):
            resp = client._raw("POST", "https://example.invalid/user", {})
        self.assertEqual(resp, ok_body)
        self.assertEqual(seen_headers[1][WAF_TOKEN_HEADER], CLEAN_TOKEN)


class TestBotVersion(unittest.TestCase):
    def test_version(self):
        self.assertEqual(config.BOT_VERSION, "v2.3.29")


if __name__ == "__main__":
    unittest.main()
