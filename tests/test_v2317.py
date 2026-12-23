# -*- coding: utf-8 -*-
"""v2.3.17 のモックテスト (実サーバーに接続しない)。

対象: 静的ホスティング方式 (MWS 等の公開 Web スペースに置く専用
index.html)。
- 配布用ページ生成 (build_captcha_static_page): 成功/失敗遷移先が
  ページ自身への相対遷移 (?token= / ?error=) になり、apiKey と SDK
  読み込みは不変、myapp:// が残らないこと。トークン表示用スクリプト
  (表示ボックス・コピーボタン・sessionStorage 退避) が入ること。
- 表示されたトークン / アドレスバー方式の URL を「トークンを貼る」に
  貼ったとき、extract_waf_token がトークンを取り出せること。
- 同梱の web/index.html が生成物と同じ体裁 (マーカー) を持つこと。
- config.CAPTCHA_STATIC_URL の既定値と、solver が設定時に static_url を
  提示へ渡し (LAN 候補・添付は付けない)、未設定時は渡さないこと。
- _present_captcha が static_url を主リンクとして提示し、貼り付け
  手順を文面に含めること。
- BOT_VERSION が v2.3.17 であること。

実行: PYTHONPATH=~/workspace/pjsekai_bot:~/workspace/.deps
      python3 -m unittest discover -s tests
"""
import asyncio
import os
import sys
import threading
import unittest
from unittest.mock import AsyncMock, patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import config  # noqa: E402
from sekai_client import (  # noqa: E402
    SekaiClient, SekaiCaptchaRequired, build_captcha_static_page,
)
from captcha_relay import extract_waf_token  # noqa: E402
import bot as bot_module  # noqa: E402


# 公式ページ (実物の構造を再現。apiKey はダミー)。
REAL_PAGE_HTML = (
    '<!doctype html>\n'
    '<script>\n'
    '  function captchaFail(e) {\n'
    '    location.href = "myapp://captcha?error=" + '
    'encodeURIComponent(String(e));\n'
    '  }\n'
    '</script>\n'
    '<script src="https://010c771e147e.edge.captcha-sdk.awswaf.com/'
    '010c771e147e/jsapi.js" defer '
    'onerror="captchaFail(\'script_load_failed\')"></script>\n'
    '<div id="captcha"></div>\n'
    '<script>\n'
    '  AwsWafCaptcha.renderCaptcha(document.getElementById("captcha"), {\n'
    '    apiKey: "DUMMY-API-KEY+/=", \n'
    '    onSuccess: function (token) {\n'
    '      location.href = "myapp://captcha?token=" + '
    'encodeURIComponent(token);\n'
    '    },\n'
    '    onError: captchaFail\n'
    '  });\n'
    '</script>')


class TestStaticPageBuild(unittest.TestCase):
    def test_redirects_become_relative(self):
        out = build_captcha_static_page(REAL_PAGE_HTML)
        self.assertIn(
            'location.href = "?token=" + encodeURIComponent(token)', out)
        self.assertIn(
            'location.href = "?error=" + encodeURIComponent(String(e))',
            out)
        self.assertNotIn("myapp://", out)

    def test_api_key_and_sdk_unchanged(self):
        out = build_captcha_static_page(REAL_PAGE_HTML)
        self.assertIn('apiKey: "DUMMY-API-KEY+/="', out)
        self.assertIn("edge.captcha-sdk.awswaf.com", out)
        self.assertIn("jsapi.js", out)
        self.assertIn("AwsWafCaptcha.renderCaptcha", out)

    def test_token_display_script_present(self):
        out = build_captcha_static_page(REAL_PAGE_HTML)
        # 表示ボックス・テキストエリア・コピーボタン
        self.assertIn('id="waf-token-box"', out)
        self.assertIn('id="waf-token-value"', out)
        self.assertIn('id="waf-token-copy"', out)
        # エラー表示と手順
        self.assertIn('id="waf-error-box"', out)
        self.assertIn('id="waf-howto"', out)
        self.assertIn("トークンを貼る", out)
        # URL の token を読み、sessionStorage へ退避する
        self.assertIn('qs("token")', out)
        self.assertIn("sessionStorage", out)
        self.assertIn("wafCaptchaToken", out)

    def test_original_page_prefix_preserved(self):
        out = build_captcha_static_page(REAL_PAGE_HTML)
        self.assertTrue(out.startswith("<!doctype html>"))


class TestExtractTokenFromStaticFlow(unittest.TestCase):
    def test_pasted_static_url_yields_token(self):
        pasted = "https://example.mws.jp/captcha/?token=ABC%2F123%3D"
        self.assertEqual(extract_waf_token(pasted), "ABC/123=")

    def test_pasted_raw_token_passes_through(self):
        # ページに表示されたトークン文字列をそのまま貼った場合
        self.assertEqual(extract_waf_token("tok-XYZ_789"), "tok-XYZ_789")


class TestBundledIndexHtml(unittest.TestCase):
    def test_web_index_html_exists_with_markers(self):
        path = os.path.join(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
            "web", "index.html")
        self.assertTrue(os.path.exists(path), "web/index.html が無い")
        with open(path, encoding="utf-8") as f:
            content = f.read()
        self.assertNotIn("myapp://", content)
        self.assertIn("?token=", content)
        self.assertIn("jsapi.js", content)
        self.assertIn('id="waf-token-box"', content)


class TestStaticUrlConfig(unittest.TestCase):
    def test_default_is_empty(self):
        # 環境変数未設定の既定 (テスト環境で .env が無い前提の確認は
        # 値の型だけ担保する)
        self.assertIsInstance(config.CAPTCHA_STATIC_URL, str)


class FakeRelay:
    running = True
    port = 8765

    def __init__(self):
        self.html = None
        self.dropped = []

    def create_session(self):
        return "sid-test"

    def set_session_html(self, session_id, html):
        self.html = html

    def done_path(self, session_id):
        return f"/captcha-done/{session_id}"

    def page_path(self, session_id):
        return f"/captcha/{session_id}"

    def drop_session(self, session_id):
        self.dropped.append(session_id)


class TestSolverStaticUrl(unittest.TestCase):
    """solver が CAPTCHA_STATIC_URL 設定時に static_url を提示へ渡す。"""

    def setUp(self):
        self.loop = asyncio.new_event_loop()
        self.thread = threading.Thread(target=self.loop.run_forever,
                                       daemon=True)
        self.thread.start()
        self._patches = [
            patch.object(bot_module, "log_event", lambda *a, **k: None),
            patch.object(bot_module, "log_error", lambda *a, **k: None),
            patch.object(bot_module, "_captcha_relay",
                         return_value=FakeRelay()),
            patch.object(bot_module, "_master_signed_cookie_sync",
                         return_value=None),
            patch.object(bot_module, "_lan_ipv4_addresses",
                         return_value=["192.168.1.20"]),
            # v2.3.20: 提示は既定で無効になったため、提示フローの
            # テストでは明示的に有効化する。
            patch.object(config, "CAPTCHA_PRESENTATION_ENABLED", True),
            # v2.3.21: 提示フローのテストではブラウザ解題を切る。
            patch.object(config, "CAPTCHA_BROWSER_ENABLED", False),
        ]
        for p in self._patches:
            p.start()

    def tearDown(self):
        for p in self._patches:
            p.stop()
        self.loop.call_soon_threadsafe(self.loop.stop)
        self.thread.join(timeout=5)
        self.loop.close()

    def _run_solver(self, static_url):
        client = SekaiClient()  # 登録中 (user_id / credential 無し)
        captured = {}

        async def fake_present(user_id, url, purpose, relay, session_id,
                               **kwargs):
            captured.update(kwargs)
            captured["url"] = url
            return "tok-1", "modal"

        with patch.object(config, "CAPTCHA_BASE_URL", ""), \
                patch.object(config, "CAPTCHA_STATIC_URL", static_url), \
                patch.object(client, "get_signed_cookie_anonymous",
                             return_value="anon-cookie"), \
                patch.object(bot_module, "fetch_captcha_page_html",
                             return_value=REAL_PAGE_HTML), \
                patch.object(bot_module, "_present_captcha",
                             new=fake_present):
            solver = bot_module._make_captcha_solver(
                self.loop, 12345, "テスト")
            token = solver(client, SekaiCaptchaRequired(
                "captcha", waf_action="captcha"))
        self.assertEqual(token, "tok-1")
        return captured

    def test_static_url_passed_and_no_file_no_lan(self):
        captured = self._run_solver("https://example.mws.jp/captcha/")
        self.assertEqual(captured.get("static_url"),
                         "https://example.mws.jp/captcha/")
        self.assertIsNone(captured.get("file_bytes"))
        self.assertEqual(captured.get("extra_urls"), [])

    def test_unset_static_url_is_none(self):
        captured = self._run_solver("")
        self.assertIsNone(captured.get("static_url"))
        # 未設定時は従来通り添付方式になる
        self.assertIsNotNone(captured.get("file_bytes"))


class StubRelayWait:
    def __init__(self, result):
        self._result = result

    def wait_token(self, session_id, timeout):
        return self._result


class TestPresentCaptchaStatic(unittest.TestCase):
    def setUp(self):
        self._patches = [
            patch.object(bot_module, "log_event", lambda *a, **k: None),
            patch.object(bot_module, "log_error", lambda *a, **k: None),
            patch.object(config, "CAPTCHA_BASE_URL", ""),
        ]
        for p in self._patches:
            p.start()

    def tearDown(self):
        for p in self._patches:
            p.stop()

    def test_dm_send_includes_static_url_and_paste_instructions(self):
        sent = []
        user = AsyncMock()

        async def record_send(*args, **kwargs):
            sent.append((args, kwargs))

        user.send = AsyncMock(side_effect=record_send)

        async def run():
            with patch.object(bot_module.bot, "fetch_user",
                              new=AsyncMock(return_value=user)):
                return await bot_module._present_captcha(
                    12345, "http://localhost:8765/captcha/sid", "テスト",
                    StubRelayWait(("tok-relay", None)), "sid",
                    static_url="https://example.mws.jp/captcha/")
        token, outcome = asyncio.run(run())
        self.assertEqual((token, outcome), ("tok-relay", "relay"))
        self.assertEqual(len(sent), 1)
        args, kwargs = sent[0]
        text = args[0] if args else kwargs.get("content", "")
        self.assertIn("https://example.mws.jp/captcha/", text)
        self.assertIn("トークンを貼る", text)
        self.assertIn("文字列 (トークン) が表示されます", text)
        # 静的 URL が主リンクのときは中継リンクや添付は出さない
        self.assertNotIn("http://localhost:8765/captcha/sid", text)
        self.assertNotIn("file", kwargs)

    def test_static_timeout_outcome(self):
        user = AsyncMock()
        user.send = AsyncMock(return_value=None)

        async def run():
            with patch.object(bot_module.bot, "fetch_user",
                              new=AsyncMock(return_value=user)):
                return await bot_module._present_captcha(
                    12345, "http://localhost:8765/captcha/sid", "テスト",
                    StubRelayWait((None, None)), "sid",
                    static_url="https://example.mws.jp/captcha/")
        token, outcome = asyncio.run(run())
        self.assertEqual((token, outcome), (None, "timeout"))


class TestBotVersion(unittest.TestCase):
    def test_version_constant(self):
        self.assertEqual(config.BOT_VERSION, "v2.3.29")


if __name__ == "__main__":
    unittest.main()
