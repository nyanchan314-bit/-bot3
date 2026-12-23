# -*- coding: utf-8 -*-
"""v2.3.15 のモックテスト (実サーバーに接続しない)。

対象:
1. 事象 1 の再現テスト (恒常化): HTTP トランスポートをスタブして登録に
   405 を返し、bot.py の実 solver (presenter は即 timeout / 実 presenter)
   を通して _register_master_sync を呼び、コマンドハンドラへ届く最終例外の
   文面に「段階」と BOT_VERSION が含まれ、生メッセージがそのまま出ない
   ことを確認する。v2.3.14 の実機では生メッセージが出たが、実コードの
   全経路では段階つきになることを再現テストで確定させた (原因は実行中
   プロセスが旧版だったことと切り分け。版数を文面に出して判別可能にした)。
2. 事象 2: _login_with_inherit_sync の Cookie リトライが、まずログインなし
   署名付き Cookie で行われ、マスター垢が無いこと自体を失敗理由にしない
   こと。匿名でダメな場合のみマスター垢経由に落ちること。
3. BOT_VERSION が config にあり、CAPTCHA 提示文面に含まれること。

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

import requests  # noqa: E402
import bot as bot_module  # noqa: E402
import config  # noqa: E402
from sekai_client import (  # noqa: E402
    SekaiApiError, CAPTCHA_PAGE_URL,
)

RAW_PHRASE = "制限時間内に完了しなかった場合はこのエラーで止まる"


class FakeResp:
    def __init__(self, status_code=200, content=b"", headers=None, text=None):
        self.status_code = status_code
        self.content = content
        self.headers = headers or {}
        self.text = text if text is not None else content.decode(
            "utf-8", "replace")


PAGE_HTML = (
    '<script>AwsWafCaptcha.renderCaptcha(el, {apiKey: "KEY", '
    'onSuccess: function (token) { location.href = '
    '"myapp://captcha?token=" + encodeURIComponent(token); }});</script>')
WAF_HTML = b"<!DOCTYPE html><title>Human Verification</title>"


def fake_session_request(self, method, url, data=None, headers=None,
                         timeout=None, **kw):
    if url.endswith("/api/user") and method == "POST":
        return FakeResp(405, WAF_HTML, {"x-amzn-waf-action": "captcha"})
    if "api/signature" in url:
        return FakeResp(200, b"{}", headers={
            "Set-Cookie": "CloudFront-Policy=abc123; Path=/"})
    if url == CAPTCHA_PAGE_URL:
        return FakeResp(200, PAGE_HTML.encode(), text=PAGE_HTML)
    raise AssertionError(f"unexpected request: {method} {url}")


class FakeRelay:
    running = True

    def create_session(self):
        return "sid-test"

    def set_session_html(self, session_id, html):
        pass

    def done_path(self, session_id):
        return f"/captcha-done/{session_id}"

    def page_path(self, session_id):
        return f"/captcha/{session_id}"

    def drop_session(self, session_id):
        pass

    def wait_token(self, session_id, timeout):
        return None, None


class LoopMixin:
    def make_loop(self):
        loop = asyncio.new_event_loop()
        thread = threading.Thread(target=loop.run_forever, daemon=True)
        thread.start()
        self.addCleanup(self._stop_loop, loop, thread)
        return loop

    @staticmethod
    def _stop_loop(loop, thread):
        loop.call_soon_threadsafe(loop.stop)
        thread.join(timeout=5)
        loop.close()


class TestRegisterChainKeepsStage(LoopMixin, unittest.TestCase):
    """事象 1 の再現: 登録 405 → 実 solver → 最終例外に段階と版数が入る。"""

    def setUp(self):
        self._patches = [
            patch.object(bot_module, "log_event", lambda *a, **k: None),
            patch.object(bot_module, "log_error", lambda *a, **k: None),
            patch.object(bot_module, "_captcha_relay",
                         return_value=FakeRelay()),
            patch.object(requests.Session, "request", fake_session_request),
            # v2.3.20: 提示は既定で無効になったため、提示フローの
            # テストでは config と sekai_client の両方を有効化する
            # (無効だと register が SekaiCaptchaBlocked へ変換する)。
            patch.object(config, "CAPTCHA_PRESENTATION_ENABLED", True),
            patch.object(bot_module.sekai_client,
                         "CAPTCHA_PRESENTATION_ENABLED", True),
            # v2.3.21: 提示フローのテストではブラウザ解題を切る。
            patch.object(config, "CAPTCHA_BROWSER_ENABLED", False),
        ]
        for p in self._patches:
            p.start()
            self.addCleanup(p.stop)

    def test_presenter_timeout_final_message_has_stage_and_version(self):
        loop = self.make_loop()
        solver = bot_module._make_captcha_solver(
            loop, 12345, "マスター取得用垢の登録")
        with patch.object(bot_module, "_present_captcha",
                          new=AsyncMock(return_value=(None, "timeout"))):
            with self.assertRaises(SekaiApiError) as ctx:
                bot_module._register_master_sync(solver)
        msg = str(ctx.exception)
        self.assertIn("段階: wait", msg)
        self.assertIn(config.BOT_VERSION, msg)
        self.assertNotIn(RAW_PHRASE, msg)

    def test_presenter_failed_final_message_has_stage_and_version(self):
        loop = self.make_loop()
        solver = bot_module._make_captcha_solver(
            loop, 12345, "マスター取得用垢の登録")
        with patch.object(bot_module, "_present_captcha",
                          new=AsyncMock(
                              return_value=(None, "present_failed"))):
            with self.assertRaises(SekaiApiError) as ctx:
                bot_module._register_master_sync(solver)
        msg = str(ctx.exception)
        self.assertIn("段階: present", msg)
        self.assertIn(config.BOT_VERSION, msg)
        self.assertNotIn(RAW_PHRASE, msg)

    def test_real_presenter_dm_timeout_has_stage_and_version(self):
        loop = self.make_loop()
        user = AsyncMock()
        user.send = AsyncMock()
        solver = bot_module._make_captcha_solver(
            loop, 12345, "マスター取得用垢の登録")
        with patch.object(config, "CAPTCHA_TIMEOUT_SECONDS", 2), \
                patch.object(bot_module.bot, "fetch_user",
                             new=AsyncMock(return_value=user)):
            with self.assertRaises(SekaiApiError) as ctx:
                bot_module._register_master_sync(solver)
        msg = str(ctx.exception)
        self.assertIn("段階: wait", msg)
        self.assertIn(config.BOT_VERSION, msg)
        self.assertNotIn(RAW_PHRASE, msg)
        # 提示文面にも版数が入っている。
        sent_text = user.send.call_args[0][0]
        self.assertIn(config.BOT_VERSION, sent_text)


class FakeInheritClient:
    """_login_with_inherit_sync 用の SekaiClient スタブ。

    plan: cookie 値 (None / "anon-cookie" / "master-cookie") -> "ok" か
    HTTP ステータス (例外にする)。"""
    plan = {}
    anon_error = None
    anon_calls = 0
    inherit_cookies = []

    def __init__(self, account=None):
        self.captcha_solver = None
        self.captcha_purpose = None
        self.user_id = None

    @classmethod
    def reset(cls):
        cls.plan = {}
        cls.anon_error = None
        cls.anon_calls = 0
        cls.inherit_cookies = []

    @classmethod
    def from_account(cls, account):
        return cls(account)

    def get_signed_cookie_anonymous(self):
        FakeInheritClient.anon_calls += 1
        if FakeInheritClient.anon_error is not None:
            raise FakeInheritClient.anon_error
        return "anon-cookie"

    def get_signed_cookie(self):
        return "master-cookie"

    def execute_inherit(self, inherit_id, password, cookie=None):
        FakeInheritClient.inherit_cookies.append(cookie)
        action = FakeInheritClient.plan.get(cookie, "ok")
        if action == "ok":
            self.user_id = 424242
            return {"userId": 424242}
        raise SekaiApiError(f"HTTP {action}", status=action)

    def account_dict(self):
        return {"userId": self.user_id or 424242, "credential": "cred"}


class StubStore:
    def __init__(self, master):
        self._master = master
        self.upserted = []

    def find_master(self):
        return self._master

    def upsert_user_account(self, account):
        self.upserted.append(account)


class TestInheritLoginCookieRetry(unittest.TestCase):
    def setUp(self):
        FakeInheritClient.reset()
        self.store = StubStore(None)
        self._patches = [
            patch.object(bot_module, "SekaiClient", FakeInheritClient),
            patch.object(bot_module, "store", self.store),
            patch.object(bot_module, "log_event", lambda *a, **k: None),
            patch.object(bot_module, "log_error", lambda *a, **k: None),
        ]
        for p in self._patches:
            p.start()
            self.addCleanup(p.stop)

    def test_first_try_success_needs_no_cookie(self):
        FakeInheritClient.plan = {None: "ok"}
        account = bot_module._login_with_inherit_sync("id", "pw", 999)
        self.assertEqual(account["userId"], 424242)
        self.assertEqual(FakeInheritClient.anon_calls, 0)
        self.assertEqual(FakeInheritClient.inherit_cookies, [None])

    def test_anonymous_cookie_retry_without_master(self):
        # マスター垢が無くても、匿名 Cookie でリトライして成功する。
        FakeInheritClient.plan = {None: 403, "anon-cookie": "ok"}
        account = bot_module._login_with_inherit_sync("id", "pw", 999)
        self.assertEqual(account["userId"], 424242)
        self.assertEqual(FakeInheritClient.anon_calls, 1)
        self.assertEqual(FakeInheritClient.inherit_cookies,
                         [None, "anon-cookie"])
        self.assertEqual(len(self.store.upserted), 1)

    def test_anonymous_403_and_no_master_fails_with_anon_reason(self):
        FakeInheritClient.plan = {None: 403, "anon-cookie": 403}
        with self.assertRaises(SekaiApiError) as ctx:
            bot_module._login_with_inherit_sync("id", "pw", 999)
        self.assertEqual(ctx.exception.status, 403)
        msg = str(ctx.exception)
        # 失敗理由は「匿名 Cookie でも通らなかった」であり、旧文面の
        # 「マスター垢が無いためリトライできない」ではない。
        self.assertIn("ログインなし署名付き", msg)
        self.assertNotIn("マスター取得用垢が無いため", msg)
        self.assertIn(config.BOT_VERSION, msg)

    def test_anonymous_403_falls_back_to_master_cookie(self):
        self.store._master = {"userId": 111, "credential": "mc"}
        FakeInheritClient.plan = {None: 403, "anon-cookie": 403,
                                  "master-cookie": "ok"}
        account = bot_module._login_with_inherit_sync("id", "pw", 999)
        self.assertEqual(account["userId"], 424242)
        self.assertEqual(FakeInheritClient.inherit_cookies,
                         [None, "anon-cookie", "master-cookie"])

    def test_anonymous_fetch_failure_falls_back_to_master_cookie(self):
        self.store._master = {"userId": 111, "credential": "mc"}
        FakeInheritClient.anon_error = SekaiApiError("signature 失敗",
                                                     status=500)
        FakeInheritClient.plan = {None: 403, "master-cookie": "ok"}
        account = bot_module._login_with_inherit_sync("id", "pw", 999)
        self.assertEqual(account["userId"], 424242)
        self.assertEqual(FakeInheritClient.inherit_cookies,
                         [None, "master-cookie"])

    def test_non_403_error_is_not_retried(self):
        FakeInheritClient.plan = {None: 404}
        with self.assertRaises(SekaiApiError) as ctx:
            bot_module._login_with_inherit_sync("id", "pw", 999)
        self.assertEqual(ctx.exception.status, 404)
        self.assertEqual(FakeInheritClient.anon_calls, 0)


class TestBotVersion(unittest.TestCase):
    def test_version_constant(self):
        # 版数は版が上がるたびに変わる。ここでは「版数が出る」ことだけ担保し、
        # 現在の版数の一致は test_v2316 側で確認する (v2.3.16 で変更)。
        self.assertTrue(config.BOT_VERSION.startswith("v2.3."))


if __name__ == "__main__":
    unittest.main()
