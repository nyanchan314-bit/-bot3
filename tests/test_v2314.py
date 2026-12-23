# -*- coding: utf-8 -*-
"""v2.3.14 のモックテスト (実サーバーに接続しない)。

対象: CAPTCHA フロー実機失敗の修正。
- ログインなし署名付き Cookie 取得 (SekaiClient.get_signed_cookie_anonymous)。
  セッショントークンを送らず、ログインも要求せず、self.cookie に触らない。
- SekaiCaptchaRequired が 405 ボディ (page_html) を保持すること。
- bot.py の solver (_make_captcha_solver) が段階ごとに進み、失敗時は
  握り潰さず段階名つきの SekaiCaptchaRequired を送出すること。
  Cookie は「自分のセッション → ログインなし → マスター垢」の順。
- _present_captcha の提示結果コード (present_failed / relay / timeout) と
  DM 失敗時の extra_send 併用。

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

from sekai_client import (  # noqa: E402
    SekaiClient, SekaiApiError, SekaiCaptchaRequired,
)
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


def captcha_resp():
    return FakeResp(405, WAF_HTML, dict(CAPTCHA_HEADERS))


class TestAnonymousCookie(unittest.TestCase):
    def test_success_without_login_or_session_token(self):
        client = SekaiClient()  # user_id / credential 無し (登録中と同じ状態)
        seen = {}

        def fake_request(method, url, data=None, headers=None, timeout=None):
            seen["method"] = method
            seen["url"] = url
            seen["headers"] = headers
            return FakeResp(
                200, b"{}",
                headers={"Set-Cookie": "CloudFront-Policy=abc123; Path=/"})

        with patch.object(client.session, "request",
                          side_effect=fake_request):
            cookie = client.get_signed_cookie_anonymous()
        self.assertEqual(cookie, "CloudFront-Policy=abc123")
        self.assertEqual(seen["method"], "POST")
        self.assertTrue(seen["url"].endswith("api/signature"))
        # セッショントークンは送らない (ログインしていない)。
        self.assertNotIn("X-Session-Token", seen["headers"])
        # 副作用なし: 自分の Cookie / セッションには触らない。
        self.assertIsNone(client.cookie)
        self.assertIsNone(client.session_token)

    def test_non_200_raises_with_status(self):
        client = SekaiClient()
        with patch.object(client.session, "request",
                          return_value=FakeResp(403, b"denied")):
            with self.assertRaises(SekaiApiError) as ctx:
                client.get_signed_cookie_anonymous()
        self.assertEqual(ctx.exception.status, 403)

    def test_no_set_cookie_raises(self):
        client = SekaiClient()
        with patch.object(client.session, "request",
                          return_value=FakeResp(200, b"{}")):
            with self.assertRaises(SekaiApiError):
                client.get_signed_cookie_anonymous()


class TestCaptchaPageHtmlCarried(unittest.TestCase):
    def test_raw_once_carries_405_body(self):
        client = SekaiClient()
        with patch.object(client.session, "request",
                          return_value=captcha_resp()):
            with self.assertRaises(SekaiCaptchaRequired) as ctx:
                client._raw("POST", "https://example.invalid/user", {})
        self.assertIn("Human Verification", ctx.exception.page_html)

    def test_solver_receives_page_html(self):
        client = SekaiClient()
        captured = {}

        def solver(cli, err):
            captured["page_html"] = err.page_html
            return None

        client.captcha_solver = solver
        with patch.object(client.session, "request",
                          return_value=captcha_resp()):
            with self.assertRaises(SekaiCaptchaRequired):
                client._raw("POST", "https://example.invalid/user", {})
        self.assertIn("Human Verification", captured["page_html"])


PAGE_HTML = (
    '<script>AwsWafCaptcha.renderCaptcha(el, {apiKey: "KEY", '
    'onSuccess: function (token) { location.href = '
    '"myapp://captcha?token=" + encodeURIComponent(token); }});</script>')


class FakeRelay:
    running = True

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


class TestSolverStages(unittest.TestCase):
    """bot.py の solver。Discord 提示は _present_captcha を差し替えて検証する。"""

    def setUp(self):
        self.loop = asyncio.new_event_loop()
        self.thread = threading.Thread(target=self.loop.run_forever,
                                       daemon=True)
        self.thread.start()
        self.logs = []
        self._patches = [
            patch.object(bot_module, "log_event",
                         lambda *a, **k: self.logs.append((a, k))),
            patch.object(bot_module, "log_error",
                         lambda *a, **k: self.logs.append((a, k))),
            patch.object(bot_module, "_captcha_relay",
                         return_value=FakeRelay()),
            patch.object(bot_module, "_master_signed_cookie_sync",
                         return_value=None),
            # v2.3.20: 提示は既定で無効になったため、提示フローの
            # テストでは明示的に有効化する。
            patch.object(bot_module.config,
                         "CAPTCHA_PRESENTATION_ENABLED", True),
            # v2.3.21: ブラウザ解題が本線になったため、提示フローの
            # テストではブラウザ解題を切って従来経路を検証する。
            patch.object(bot_module.config,
                         "CAPTCHA_BROWSER_ENABLED", False),
        ]
        for p in self._patches:
            p.start()

    def tearDown(self):
        for p in self._patches:
            p.stop()
        self.loop.call_soon_threadsafe(self.loop.stop)
        self.thread.join(timeout=5)
        self.loop.close()

    def _client(self):
        return SekaiClient()  # 登録中 (user_id / credential 無し)

    def _error(self):
        return SekaiCaptchaRequired("captcha", waf_action="captcha")

    def _log_notes(self):
        return " ".join(str(k.get("note", "")) for _, k in self.logs)

    def test_anonymous_cookie_then_present_success(self):
        client = self._client()
        with patch.object(client, "get_signed_cookie_anonymous",
                          return_value="anon-cookie") as anon, \
                patch.object(bot_module, "fetch_captcha_page_html",
                             return_value=PAGE_HTML) as fetch, \
                patch.object(bot_module, "_present_captcha",
                             new=AsyncMock(return_value=("tok-1", "relay"))):
            solver = bot_module._make_captcha_solver(
                self.loop, 12345, "テスト")
            token = solver(client, self._error())
        self.assertEqual(token, "tok-1")
        anon.assert_called_once()
        fetch.assert_called_once()
        self.assertEqual(fetch.call_args[0][0], "anon-cookie")
        notes = self._log_notes()
        self.assertIn("cookie_anonymous", notes)
        self.assertIn("page_fetch", notes)
        self.assertIn("done", notes)

    def test_cookie_all_fail_raises_stage_cookie(self):
        client = self._client()
        with patch.object(client, "get_signed_cookie_anonymous",
                          side_effect=SekaiApiError("署名に失敗")):
            solver = bot_module._make_captcha_solver(
                self.loop, 12345, "テスト")
            with self.assertRaises(SekaiCaptchaRequired) as ctx:
                solver(client, self._error())
        self.assertIn("段階: cookie", str(ctx.exception))
        self.assertIn("cookie で確定", self._log_notes())

    def test_page_fetch_fail_raises_stage_page_fetch(self):
        client = self._client()
        with patch.object(client, "get_signed_cookie_anonymous",
                          return_value="anon-cookie"), \
                patch.object(bot_module, "fetch_captcha_page_html",
                             side_effect=SekaiApiError("ページ 403",
                                                        status=403)):
            solver = bot_module._make_captcha_solver(
                self.loop, 12345, "テスト")
            with self.assertRaises(SekaiCaptchaRequired) as ctx:
                solver(client, self._error())
        self.assertIn("段階: page_fetch", str(ctx.exception))

    def test_present_failed_raises_stage_present(self):
        client = self._client()
        with patch.object(client, "get_signed_cookie_anonymous",
                          return_value="anon-cookie"), \
                patch.object(bot_module, "fetch_captcha_page_html",
                             return_value=PAGE_HTML), \
                patch.object(bot_module, "_present_captcha",
                             new=AsyncMock(
                                 return_value=(None, "present_failed"))):
            solver = bot_module._make_captcha_solver(
                self.loop, 12345, "テスト")
            with self.assertRaises(SekaiCaptchaRequired) as ctx:
                solver(client, self._error())
        self.assertIn("段階: present", str(ctx.exception))

    def test_timeout_raises_stage_wait(self):
        client = self._client()
        with patch.object(client, "get_signed_cookie_anonymous",
                          return_value="anon-cookie"), \
                patch.object(bot_module, "fetch_captcha_page_html",
                             return_value=PAGE_HTML), \
                patch.object(bot_module, "_present_captcha",
                             new=AsyncMock(return_value=(None, "timeout"))):
            solver = bot_module._make_captcha_solver(
                self.loop, 12345, "テスト")
            with self.assertRaises(SekaiCaptchaRequired) as ctx:
                solver(client, self._error())
        self.assertIn("段階: wait", str(ctx.exception))
        # is_captcha_error として扱える (呼んだ側のフロー制御が従来通り)。
        from sekai_client import is_captcha_error
        self.assertTrue(is_captcha_error(ctx.exception))


class StubRelayWait:
    def __init__(self, result):
        self._result = result

    def wait_token(self, session_id, timeout):
        return self._result


class TestPresentCaptcha(unittest.TestCase):
    def setUp(self):
        self._patches = [
            patch.object(bot_module, "log_event", lambda *a, **k: None),
            patch.object(bot_module, "log_error", lambda *a, **k: None),
        ]
        for p in self._patches:
            p.start()

    def tearDown(self):
        for p in self._patches:
            p.stop()

    def test_dm_failure_without_extra_send_is_present_failed(self):
        async def run():
            with patch.object(bot_module.bot, "fetch_user",
                              new=AsyncMock(side_effect=Exception("DM不可"))):
                return await bot_module._present_captcha(
                    12345, "http://localhost:8765/captcha/x", "テスト",
                    StubRelayWait((None, None)), "sid")
        token, outcome = asyncio.run(run())
        self.assertIsNone(token)
        self.assertEqual(outcome, "present_failed")

    def test_dm_failure_with_extra_send_uses_relay_token(self):
        sent = []

        async def extra_send(text, view, file_factory=None):
            sent.append(text)

        async def run():
            with patch.object(bot_module.bot, "fetch_user",
                              new=AsyncMock(side_effect=Exception("DM不可"))):
                return await bot_module._present_captcha(
                    12345, "http://localhost:8765/captcha/x", "テスト",
                    StubRelayWait(("tok-relay", None)), "sid",
                    extra_send=extra_send)
        token, outcome = asyncio.run(run())
        self.assertEqual(token, "tok-relay")
        self.assertEqual(outcome, "relay")
        self.assertEqual(len(sent), 1)
        self.assertIn("画像認証 (CAPTCHA) のお願い", sent[0])

    def test_timeout_outcome(self):
        user = AsyncMock()
        user.send = AsyncMock()

        async def run():
            with patch.object(bot_module.bot, "fetch_user",
                              new=AsyncMock(return_value=user)):
                return await bot_module._present_captcha(
                    12345, "http://localhost:8765/captcha/x", "テスト",
                    StubRelayWait((None, None)), "sid")
        token, outcome = asyncio.run(run())
        self.assertIsNone(token)
        self.assertEqual(outcome, "timeout")


if __name__ == "__main__":
    unittest.main()
