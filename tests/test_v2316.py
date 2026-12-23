# -*- coding: utf-8 -*-
"""v2.3.16 のモックテスト (実サーバーに接続しない)。

対象: CAPTCHA リンク到達性の解消。
- 添付ファイル用ページの書き換え (rewrite_captcha_page_for_file):
  成功/失敗遷移先が https://captcha-done.invalid/done?token= / ?error=
  になり、apiKey と SDK 読み込みは不変、myapp:// が残らないこと。
- 添付方式で解題後にアドレスバーに残る URL を「トークンを貼る」に
  貼ったとき、extract_waf_token がトークンを取り出せること。
- LAN 候補アドレスの列挙 (_lan_ipv4_addresses) と、localhost 判定
  (_captcha_base_is_local)。
- solver が BASE_URL 未設定時に file_bytes と extra_urls を提示へ
  渡し、BASE_URL が到達可能な場合は付けないこと。
- _present_captcha が captcha.html を添付し、候補リンクと添付手順を
  文面に含めること。添付付き送信が失敗したら本文のみで再送すること。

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
    SekaiClient, SekaiCaptchaRequired, CAPTCHA_FILE_DONE_URL,
    rewrite_captcha_page_for_file,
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


class TestFilePageRewrite(unittest.TestCase):
    def test_redirects_go_to_invalid_domain(self):
        out = rewrite_captcha_page_for_file(REAL_PAGE_HTML)
        self.assertIn(
            f'location.href = "{CAPTCHA_FILE_DONE_URL}?token=" + '
            'encodeURIComponent(token)', out)
        self.assertIn(
            f'location.href = "{CAPTCHA_FILE_DONE_URL}?error=" + '
            'encodeURIComponent(String(e))', out)
        self.assertNotIn("myapp://", out)

    def test_api_key_and_sdk_unchanged(self):
        out = rewrite_captcha_page_for_file(REAL_PAGE_HTML)
        self.assertIn('apiKey: "DUMMY-API-KEY+/="', out)
        self.assertIn("edge.captcha-sdk.awswaf.com", out)
        self.assertIn("jsapi.js", out)

    def test_done_url_is_invalid_https(self):
        self.assertTrue(
            CAPTCHA_FILE_DONE_URL.startswith("https://captcha-done.invalid/"))


class TestExtractTokenFromFileFlow(unittest.TestCase):
    def test_pasted_done_url_yields_token(self):
        pasted = ("https://captcha-done.invalid/done"
                  "?token=ABC%2F123%3D")
        self.assertEqual(extract_waf_token(pasted), "ABC/123=")

    def test_pasted_done_url_with_extra_params(self):
        pasted = "https://captcha-done.invalid/done?token=XYZ789&foo=bar"
        self.assertEqual(extract_waf_token(pasted), "XYZ789")


class TestLanAddresses(unittest.TestCase):
    def test_filters_loopback_and_linklocal_and_dedupes(self):
        infos = [
            (2, 1, 6, "", ("127.0.0.1", 0)),
            (2, 1, 6, "", ("192.168.1.20", 0)),
            (2, 1, 6, "", ("192.168.1.20", 0)),
            (2, 1, 6, "", ("169.254.9.9", 0)),
        ]

        class FakeSock:
            def connect(self, addr):
                pass

            def getsockname(self):
                return ("10.0.0.5", 0)

            def close(self):
                pass

        with patch.object(bot_module.socket, "getaddrinfo",
                          return_value=infos), \
                patch.object(bot_module.socket, "socket",
                             return_value=FakeSock()):
            addrs = bot_module._lan_ipv4_addresses()
        self.assertEqual(addrs, ["192.168.1.20", "10.0.0.5"])

    def test_no_addresses(self):
        with patch.object(bot_module.socket, "getaddrinfo",
                          side_effect=OSError("no host")), \
                patch.object(bot_module.socket, "socket",
                             side_effect=OSError("no net")):
            self.assertEqual(bot_module._lan_ipv4_addresses(), [])


class TestBaseIsLocal(unittest.TestCase):
    def _check(self, base):
        with patch.object(config, "CAPTCHA_BASE_URL", base):
            return bot_module._captcha_base_is_local()

    def test_unset_is_local(self):
        self.assertTrue(self._check(""))

    def test_localhost_is_local(self):
        self.assertTrue(self._check("http://localhost:8765"))
        self.assertTrue(self._check("http://127.0.0.1:8765"))

    def test_lan_or_public_is_not_local(self):
        self.assertFalse(self._check("http://192.168.1.10:8765"))
        self.assertFalse(self._check("https://captcha.example.com"))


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


class TestSolverFileAndLan(unittest.TestCase):
    """solver が提示へ file_bytes / extra_urls を渡す条件の検証。"""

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

    def _run_solver(self, base_url):
        client = SekaiClient()  # 登録中 (user_id / credential 無し)
        captured = {}

        async def fake_present(user_id, url, purpose, relay, session_id,
                               **kwargs):
            captured.update(kwargs)
            captured["url"] = url
            return "tok-1", "modal"

        with patch.object(config, "CAPTCHA_BASE_URL", base_url), \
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

    def test_local_base_attaches_file_and_lan_urls(self):
        captured = self._run_solver("")
        file_bytes = captured.get("file_bytes")
        self.assertIsNotNone(file_bytes)
        self.assertIn(b"captcha-done.invalid", file_bytes)
        self.assertNotIn(b"myapp://", file_bytes)
        self.assertIn(b"DUMMY-API-KEY", file_bytes)
        self.assertEqual(
            captured.get("extra_urls"),
            ["http://192.168.1.20:8765/captcha/sid-test"])

    def test_public_base_has_no_file_no_lan(self):
        captured = self._run_solver("https://captcha.example.com")
        self.assertIsNone(captured.get("file_bytes"))
        self.assertEqual(captured.get("extra_urls"), [])


class StubRelayWait:
    def __init__(self, result):
        self._result = result

    def wait_token(self, session_id, timeout):
        return self._result


class TestPresentCaptchaFile(unittest.TestCase):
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

    def test_dm_send_includes_file_and_instructions(self):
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
                    extra_urls=["http://192.168.1.20:8765/captcha/sid"],
                    file_bytes=b"<html>captcha</html>")
        token, outcome = asyncio.run(run())
        self.assertEqual((token, outcome), ("tok-relay", "relay"))
        self.assertEqual(len(sent), 1)
        args, kwargs = sent[0]
        text = args[0] if args else kwargs.get("content", "")
        self.assertIn("captcha.html", text)
        self.assertIn("http://192.168.1.20:8765/captcha/sid", text)
        self.assertIn("トークンを貼る", text)
        self.assertIn("CAPTCHA_BASE_URL", text)
        sent_file = kwargs.get("file")
        self.assertIsNotNone(sent_file)
        self.assertEqual(sent_file.filename, "captcha.html")

    def test_file_send_failure_falls_back_to_text_only(self):
        calls = []
        user = AsyncMock()

        async def flaky_send(*args, **kwargs):
            calls.append(kwargs)
            if "file" in kwargs:
                raise Exception("添付不可")

        user.send = AsyncMock(side_effect=flaky_send)

        async def run():
            with patch.object(bot_module.bot, "fetch_user",
                              new=AsyncMock(return_value=user)):
                return await bot_module._present_captcha(
                    12345, "http://localhost:8765/captcha/sid", "テスト",
                    StubRelayWait(("tok-relay", None)), "sid",
                    file_bytes=b"<html>captcha</html>")
        token, outcome = asyncio.run(run())
        self.assertEqual((token, outcome), ("tok-relay", "relay"))
        self.assertEqual(len(calls), 2)
        self.assertIn("file", calls[0])
        self.assertNotIn("file", calls[1])


class TestBotVersion(unittest.TestCase):
    def test_version_constant(self):
        # 版の固定は最新版のテスト (test_v2317) 側で担保する
        self.assertTrue(config.BOT_VERSION.startswith("v2.3."))


if __name__ == "__main__":
    unittest.main()
