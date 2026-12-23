# -*- coding: utf-8 -*-
"""v2.3.21 (ブラウザ解題 solver) のモックテスト (実サーバーに接続しない)。

対象:
- captcha_solver.build_signed_url / extract_nav_token /
  extract_nav_error (署名付き URL と myapp 遷移トークンの抽出)
- captcha_solver.BrowserCaptchaSolver.solve_token の流れ
  (提示コールバック → タイル整形 → トークン取得、段階つき失敗)
- captcha_solver.pick_jp_proxy の候補フォールオーバー
- bot.CaptchaPuzzleView のトグル/決定/本人チェック
- bot._present_captcha_puzzle の提示→回答の往復
- bot._make_captcha_solver の優先順位 (ブラウザ解題が本線)
- sekai_client.register / execute_inherit: solver が付いている場合は
  solver の段階つきエラーを SekaiCaptchaBlocked で潰さない

実行: PYTHONPATH=~/workspace/pjsekai_bot:~/workspace/.deps
      python3 -m unittest discover -s tests
"""
import asyncio
import os
import sys
import tempfile
import unittest
from unittest import mock
from unittest.mock import AsyncMock, patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import captcha_solver  # noqa: E402
from captcha_solver import (  # noqa: E402
    BrowserCaptchaSolver, CaptchaSolveError, TILE_COORDS,
    build_signed_url, extract_nav_error, extract_nav_token,
)
import config  # noqa: E402
import sekai_client  # noqa: E402
from sekai_client import (  # noqa: E402
    SekaiClient, SekaiCaptchaBlocked, SekaiCaptchaRequired,
)
from test_v2313 import FakeResp, captcha_resp  # noqa: E402


class TestSignedUrl(unittest.TestCase):
    COOKIE = ("CloudFront-Policy=POLICY_VALUE; "
              "CloudFront-Signature=SIG+/=; "
              "CloudFront-Key-Pair-Id=KPID123")

    def test_build(self):
        url = build_signed_url(self.COOKIE)
        self.assertTrue(url.startswith(
            "https://production-game-api.sekai.colorfulpalette.org/"
            "5976531ca8df6f0921400589abb9abce?"))
        self.assertIn("Policy=POLICY_VALUE", url)
        # 署名の特殊文字はクエリ用にエンコードされる
        self.assertIn("Signature=SIG%2B%2F%3D", url)
        self.assertIn("Key-Pair-Id=KPID123", url)

    def test_missing_values_raise_cookie_stage(self):
        with self.assertRaises(CaptchaSolveError) as ctx:
            build_signed_url("CloudFront-Policy=only")
        self.assertEqual(ctx.exception.stage, "cookie")
        with self.assertRaises(CaptchaSolveError):
            build_signed_url("")
        with self.assertRaises(CaptchaSolveError):
            build_signed_url(None)


class TestNavExtraction(unittest.TestCase):
    def test_token(self):
        url = ("myapp://captcha?token="
               "40fd98e0-1dd2-4ebc-ab34-eafa8ea1f108%3ABAoA%3Axyz")
        self.assertEqual(
            extract_nav_token(url),
            "40fd98e0-1dd2-4ebc-ab34-eafa8ea1f108:BAoA:xyz")

    def test_token_with_trailing_params(self):
        url = "myapp://captcha?token=abc:def:ghi&other=1"
        self.assertEqual(extract_nav_token(url), "abc:def:ghi")

    def test_non_token_urls(self):
        self.assertIsNone(extract_nav_token("myapp://captcha?error=x"))
        self.assertIsNone(extract_nav_token("https://example.com/"))
        self.assertIsNone(extract_nav_token(""))
        self.assertIsNone(extract_nav_token(None))
        self.assertIsNone(extract_nav_token("myapp://captcha?token="))

    def test_error(self):
        url = "myapp://captcha?error=Error%3A%20Network%20error"
        self.assertEqual(extract_nav_error(url), "Error: Network error")
        self.assertIsNone(extract_nav_error("myapp://captcha?token=x"))


class TestTileCoords(unittest.TestCase):
    def test_all_tiles_and_confirm(self):
        for n in range(1, 10):
            self.assertIn(str(n), TILE_COORDS)
        self.assertIn("confirm", TILE_COORDS)
        xs = {TILE_COORDS[str(n)][0] for n in range(1, 10)}
        ys = {TILE_COORDS[str(n)][1] for n in range(1, 10)}
        self.assertEqual(len(xs), 3)  # 3 列
        self.assertEqual(len(ys), 3)  # 3 行


class _FakeChrome:
    def __init__(self):
        self.stopped = False

    def stop(self):
        self.stopped = True


class _FakeFwd:
    def __init__(self):
        self.stopped = False

    def stop(self):
        self.stopped = True


class TestSolveTokenFlow(unittest.TestCase):
    def _solver(self):
        tmp = tempfile.mkdtemp()
        solver = BrowserCaptchaSolver(jp_proxies=[], work_dir=tmp)
        chrome = _FakeChrome()
        fwd = _FakeFwd()
        solver._open_puzzle = lambda url: (chrome, fwd, "/tmp/puzzle.png")
        solver._click_and_wait_token = \
            lambda c, tiles: "TOK:" + ",".join(str(t) for t in tiles)
        return solver, chrome, fwd

    def test_happy_path(self):
        solver, chrome, fwd = self._solver()
        token = solver.solve_token("https://signed", lambda p: [2, 4, 5])
        self.assertEqual(token, "TOK:2,4,5")
        self.assertTrue(chrome.stopped)
        self.assertTrue(fwd.stopped)

    def test_tiles_are_filtered(self):
        solver, _, _ = self._solver()
        token = solver.solve_token(
            "https://signed", lambda p: [0, 3, 10, "x", 9, "7"])
        self.assertEqual(token, "TOK:3,9,7")

    def test_no_answer_is_wait_tiles(self):
        solver, chrome, _ = self._solver()
        with self.assertRaises(CaptchaSolveError) as ctx:
            solver.solve_token("https://signed", lambda p: None)
        self.assertEqual(ctx.exception.stage, "wait_tiles")
        self.assertTrue(chrome.stopped)  # 後片付けされる

    def test_on_puzzle_exception_is_wait_tiles(self):
        solver, _, _ = self._solver()

        def _boom(path):
            raise RuntimeError("discord down")

        with self.assertRaises(CaptchaSolveError) as ctx:
            solver.solve_token("https://signed", _boom)
        self.assertEqual(ctx.exception.stage, "wait_tiles")

    def test_open_failure_before_present_retries_once(self):
        solver, _, _ = self._solver()
        calls = []

        def _open(url):
            calls.append(1)
            if len(calls) == 1:
                raise CaptchaSolveError("render", "描画されなかった")
            return _FakeChrome(), _FakeFwd(), "/tmp/puzzle.png"

        solver._open_puzzle = _open
        token = solver.solve_token("https://signed", lambda p: [1])
        self.assertEqual(token, "TOK:1")
        self.assertEqual(len(calls), 2)

    def test_open_failure_twice_raises(self):
        solver, _, _ = self._solver()

        def _open(url):
            raise CaptchaSolveError("proxy", "全滅")

        solver._open_puzzle = _open
        with self.assertRaises(CaptchaSolveError) as ctx:
            solver.solve_token("https://signed", lambda p: [1])
        self.assertEqual(ctx.exception.stage, "proxy")


class _FakeCdp:
    """_click_and_wait_token 用の CDP スタブ。"""

    def __init__(self, verify_status=(), cookie_after=""):
        self.nav_urls = []
        self.verify_status = list(verify_status)
        self.verify_requested = True
        self._cookie_after = cookie_after
        self._cookie_calls = 0

    def cmd(self, method, params=None, timeout=30):
        return {}

    def get_waf_cookie(self):
        self._cookie_calls += 1
        # 1 回目はクリック前の値、2 回目以降は変化後の値を返す
        return "A" * 494 if self._cookie_calls == 1 else self._cookie_after


class TestClickFallbackGate(unittest.TestCase):
    """Cookie 保険の条件: verify 200 が無ければ、Cookie が変わって
    いても成功扱いにしない (期限切れ時の統合トークン差し替えを
    掴んだ実測の再発防止)。"""

    def _solver(self):
        solver = BrowserCaptchaSolver(jp_proxies=[], work_dir="/tmp")
        solver.verify_timeout = 2
        return solver

    def _chrome(self, cdp):
        chrome = mock.MagicMock()
        chrome.cdp = cdp
        return chrome

    def test_changed_cookie_without_verify200_is_not_a_token(self):
        solver = self._solver()
        cdp = _FakeCdp(verify_status=(), cookie_after="B" * 506)
        with self.assertRaises(CaptchaSolveError) as ctx:
            solver._click_and_wait_token(self._chrome(cdp), [1])
        self.assertEqual(ctx.exception.stage, "token")

    def test_changed_cookie_with_verify200_is_used(self):
        solver = self._solver()
        cdp = _FakeCdp(verify_status=(200,), cookie_after="B" * 506)
        token = solver._click_and_wait_token(self._chrome(cdp), [1])
        self.assertEqual(token, "B" * 506)

    def test_nav_token_wins(self):
        solver = self._solver()
        cdp = _FakeCdp(verify_status=(200,), cookie_after="B" * 506)
        cdp.nav_urls = ["myapp://captcha?token=abc:def:ghi"]
        token = solver._click_and_wait_token(self._chrome(cdp), [1])
        self.assertEqual(token, "abc:def:ghi")

    def test_error_nav_raises_verify_stage(self):
        solver = self._solver()
        cdp = _FakeCdp()
        cdp.nav_urls = ["myapp://captcha?error=Error%3A%20bad"]
        with self.assertRaises(CaptchaSolveError) as ctx:
            solver._click_and_wait_token(self._chrome(cdp), [1])
        self.assertEqual(ctx.exception.stage, "verify")


class TestPickJpProxy(unittest.TestCase):
    def test_failover_to_second_candidate(self):
        made = []

        class FakeFwd:
            def __init__(self, host, port, **kwargs):
                self.host = host
                self.stopped = False
                made.append(self)

            def check_jp(self, **kwargs):
                return self.host == "good.example"

            def stop(self):
                self.stopped = True

        saved = []
        with patch.object(captcha_solver, "_Forwarder", FakeFwd), \
                patch.object(captcha_solver, "_load_last_good_proxy",
                             return_value=None), \
                patch.object(captcha_solver, "_save_last_good_proxy",
                             side_effect=saved.append):
            host, port, fwd = captcha_solver.pick_jp_proxy(
                ["bad.example:1111", "good.example:2222"])
        self.assertEqual((host, port), ("good.example", 2222))
        self.assertEqual(saved, ["good.example:2222"])
        self.assertTrue(made[0].stopped)   # ダメな候補は止める
        self.assertFalse(made[1].stopped)  # 使う候補は生かす

    def test_all_dead_raises_proxy_stage(self):
        class FakeFwd:
            def __init__(self, host, port, **kwargs):
                pass

            def check_jp(self, **kwargs):
                return False

            def stop(self):
                pass

        with patch.object(captcha_solver, "_Forwarder", FakeFwd), \
                patch.object(captcha_solver, "_load_last_good_proxy",
                             return_value=None):
            with self.assertRaises(CaptchaSolveError) as ctx:
                captcha_solver.pick_jp_proxy(["a.example:1", "b.example:2"])
        self.assertEqual(ctx.exception.stage, "proxy")

    def test_fastest_winner_is_picked(self):
        # v2.3.25: 並列チェックで最速の候補を選び、他は止める
        import time as _time
        made = {}

        class FakeFwd:
            def __init__(self, host, port, **kwargs):
                self.host = host
                self.stopped = False
                made[host] = self

            def check_jp(self, **kwargs):
                if self.host == "slow.example":
                    _time.sleep(0.3)
                return True

            def stop(self):
                self.stopped = True

        with patch.object(captcha_solver, "_Forwarder", FakeFwd), \
                patch.object(captcha_solver, "_load_last_good_proxy",
                             return_value=None), \
                patch.object(captcha_solver, "_save_last_good_proxy",
                             side_effect=lambda v: None):
            host, port, fwd = captcha_solver.pick_jp_proxy(
                ["slow.example:1111", "fast.example:2222"])
        self.assertEqual((host, port), ("fast.example", 2222))
        self.assertTrue(made["slow.example"].stopped)
        self.assertFalse(made["fast.example"].stopped)


class TestRegisterBlockedCondition(unittest.TestCase):
    """solver 付きなら段階つきエラーをそのまま、無しなら Blocked。"""

    def _client_with_405(self):
        client = SekaiClient()
        patcher = patch.object(client.session, "request",
                               return_value=captcha_resp())
        patcher.start()
        self.addCleanup(patcher.stop)
        return client

    def test_solver_error_is_not_masked(self):
        client = self._client_with_405()

        def _solver(c, e):
            raise SekaiCaptchaRequired(
                "画像認証 (CAPTCHA) を完了できなかった (段階: chrome)。…",
                waf_action="captcha")

        client.captcha_solver = _solver
        with self.assertRaises(SekaiCaptchaRequired) as ctx:
            client.register()
        self.assertNotIsInstance(ctx.exception, SekaiCaptchaBlocked)
        self.assertIn("chrome", str(ctx.exception))

    def test_no_solver_still_blocked(self):
        client = self._client_with_405()
        with self.assertRaises(SekaiCaptchaBlocked):
            client.register()

    def test_inherit_solver_error_is_not_masked(self):
        client = self._client_with_405()

        def _solver(c, e):
            raise SekaiCaptchaRequired(
                "画像認証 (CAPTCHA) を完了できなかった (段階: proxy)。…",
                waf_action="captcha")

        client.captcha_solver = _solver
        with self.assertRaises(SekaiCaptchaRequired) as ctx:
            client.execute_inherit("ABCDEFGH12345678", "password123")
        self.assertNotIsInstance(ctx.exception, SekaiCaptchaBlocked)
        self.assertIn("proxy", str(ctx.exception))

    def test_inherit_no_solver_still_blocked(self):
        client = self._client_with_405()
        with self.assertRaises(SekaiCaptchaBlocked):
            client.execute_inherit("ABCDEFGH12345678", "password123")


def _interaction(user_id):
    inter = mock.MagicMock()
    inter.user.id = user_id
    inter.response.edit_message = AsyncMock()
    inter.response.send_message = AsyncMock()
    return inter


class TestPuzzleView(unittest.TestCase):
    def test_toggle_and_confirm(self):
        import bot as bot_module

        async def _run():
            view = bot_module.CaptchaPuzzleView(owner_id=42, timeout=60)
            await view._tile_buttons[2].callback(_interaction(42))
            await view._tile_buttons[5].callback(_interaction(42))
            self.assertEqual(view.selected, {2, 5})
            # もう一度押すと解除
            await view._tile_buttons[5].callback(_interaction(42))
            self.assertEqual(view.selected, {2})
            confirm = next(c for c in view.children
                           if c.custom_id == "captcha_puzzle_confirm")
            await confirm.callback(_interaction(42))
            self.assertEqual(view.result, [2])
            self.assertTrue(view.done_event.is_set())

        asyncio.run(_run())

    def test_confirm_without_selection_does_not_finish(self):
        import bot as bot_module

        async def _run():
            view = bot_module.CaptchaPuzzleView(owner_id=42, timeout=60)
            confirm = next(c for c in view.children
                           if c.custom_id == "captcha_puzzle_confirm")
            inter = _interaction(42)
            await confirm.callback(inter)
            self.assertIsNone(view.result)
            self.assertFalse(view.done_event.is_set())
            inter.response.send_message.assert_called()  # 注意が出る

        asyncio.run(_run())

    def test_non_owner_cannot_operate(self):
        import bot as bot_module

        async def _run():
            view = bot_module.CaptchaPuzzleView(owner_id=42, timeout=60)
            inter = _interaction(999)
            await view._tile_buttons[1].callback(inter)
            self.assertEqual(view.selected, set())
            inter.response.send_message.assert_called()

        asyncio.run(_run())

    def test_timeout_sets_done_without_result(self):
        import bot as bot_module

        async def _run():
            view = bot_module.CaptchaPuzzleView(owner_id=42, timeout=60)
            await view.on_timeout()
            self.assertIsNone(view.result)
            self.assertTrue(view.done_event.is_set())

        asyncio.run(_run())


class TestPresentPuzzle(unittest.TestCase):
    def test_dm_roundtrip(self):
        import bot as bot_module

        async def _run():
            fd, path = tempfile.mkstemp(suffix=".png")
            os.write(fd, b"\x89PNG")
            os.close(fd)
            fake_user = mock.MagicMock()
            fake_user.send = AsyncMock()
            with patch.object(bot_module.bot, "fetch_user",
                              new=AsyncMock(return_value=fake_user)):
                task = asyncio.create_task(
                    bot_module._present_captcha_puzzle(42, path, "テスト"))
                # 提示されるまで少し待って view を取り出す
                for _ in range(50):
                    if fake_user.send.call_args:
                        break
                    await asyncio.sleep(0.05)
                view = fake_user.send.call_args.kwargs["view"]
                await view._tile_buttons[3].callback(_interaction(42))
                confirm = next(c for c in view.children
                               if c.custom_id == "captcha_puzzle_confirm")
                await confirm.callback(_interaction(42))
                tiles, outcome = await task
            os.unlink(path)
            self.assertEqual(tiles, [3])
            self.assertEqual(outcome, "buttons")

        asyncio.run(_run())

    def test_present_failed(self):
        import bot as bot_module

        async def _run():
            fd, path = tempfile.mkstemp(suffix=".png")
            os.close(fd)
            with patch.object(bot_module.bot, "fetch_user",
                              new=AsyncMock(side_effect=RuntimeError("dm"))):
                tiles, outcome = await bot_module._present_captcha_puzzle(
                    42, path, "テスト")
            os.unlink(path)
            self.assertIsNone(tiles)
            self.assertEqual(outcome, "present_failed")

        asyncio.run(_run())


class TestSolverFactoryPrecedence(unittest.TestCase):
    def test_browser_solver_is_default(self):
        import bot as bot_module
        with patch.object(config, "CAPTCHA_BROWSER_ENABLED", True):
            solver = bot_module._make_captcha_solver(None, 42, "テスト")
        self.assertTrue(callable(solver))

    def test_all_disabled_returns_none(self):
        import bot as bot_module
        with patch.object(config, "CAPTCHA_BROWSER_ENABLED", False), \
                patch.object(config, "CAPTCHA_PRESENTATION_ENABLED", False):
            solver = bot_module._make_captcha_solver(None, 42, "テスト")
        self.assertIsNone(solver)

    def test_config_defaults(self):
        self.assertTrue(config.CAPTCHA_BROWSER_ENABLED)
        self.assertIn("158.101.152.7:7890", config.CAPTCHA_JP_PROXIES)
        self.assertEqual(config.BOT_VERSION, "v2.3.29")


class TestPrewarm(unittest.TestCase):
    """起動時 prewarm が例外で落ちないこと (v2.3.26 回帰テスト:
    log_event の引数不足で MWS 実機のスレッドが落ちた)。"""

    def test_prewarm_completes(self):
        import bot as bot_module
        fwd = mock.MagicMock()
        with mock.patch.object(bot_module, "ensure_chrome",
                               return_value="/x/chrome"), \
                mock.patch.object(bot_module, "pick_jp_proxy",
                                  return_value=("h", 1234, fwd)), \
                mock.patch.object(bot_module, "log_event") as log:
            bot_module._prewarm_captcha_chrome()  # 例外が出ないこと
        self.assertEqual(log.call_count, 2)
        fwd.stop.assert_called_once()

    def test_prewarm_survives_failures(self):
        import bot as bot_module
        with mock.patch.object(bot_module, "ensure_chrome",
                               side_effect=OSError("no net")), \
                mock.patch.object(bot_module, "pick_jp_proxy",
                                  side_effect=OSError("no proxy")), \
                mock.patch.object(bot_module, "log_event") as log:
            bot_module._prewarm_captcha_chrome()  # 例外が出ないこと
        self.assertEqual(log.call_count, 2)


class TestEnsureDisplayV2329(unittest.TestCase):
    """v2.3.29 回帰: Xvfb が無い環境で _ensure_display が env を
    None で返し、_Chrome.__init__ の env.get で落ちていた
    (MWS 実機の AttributeError の真因、captcha_solver.py:829)。"""

    def test_no_xvfb_returns_env_not_none(self):
        env = {"PATH": "/usr/bin"}
        with mock.patch.object(captcha_solver.shutil, "which",
                               return_value=None):
            out_env, proc = captcha_solver._ensure_display(env)
        self.assertIs(out_env, env)
        self.assertIsNone(proc)

    def test_existing_display_passes_through(self):
        env = {"DISPLAY": ":0"}
        out_env, proc = captcha_solver._ensure_display(env)
        self.assertIs(out_env, env)
        self.assertIsNone(proc)


class TestViewportV2328(unittest.TestCase):
    """v2.3.28: setup_page が viewport を 1280x1000 に固定すること。
    800 のままだと確認ボタン (y=878) が外れて verify が飛ばない。"""

    def test_setup_page_sets_device_metrics(self):
        chrome = captcha_solver._Chrome.__new__(captcha_solver._Chrome)
        calls = []

        class FakeCdp:
            def cmd(self, method, params=None, timeout=30):
                calls.append((method, params))
                return {}

        chrome.cdp = FakeCdp()
        chrome.setup_page()
        metrics = [p for m, p in calls
                   if m == "Emulation.setDeviceMetricsOverride"]
        self.assertEqual(len(metrics), 1)
        self.assertEqual(metrics[0]["width"], 1280)
        self.assertEqual(metrics[0]["height"], 1000)


class TestProxyAuthV2328(unittest.TestCase):
    """v2.3.28: 認証つきプロキシ候補 (http://user:pass@host:port)。"""

    def test_parse_url_candidate(self):
        self.assertEqual(
            captcha_solver._parse_proxy_candidate(
                "http://user:niroha@13.140.249.169:25956/"),
            ("13.140.249.169", 25956, "user", "niroha"))

    def test_parse_plain_candidate(self):
        self.assertEqual(
            captcha_solver._parse_proxy_candidate("1.2.3.4:8080"),
            ("1.2.3.4", 8080, "", ""))
        self.assertIsNone(captcha_solver._parse_proxy_candidate("garbage"))
        self.assertIsNone(captcha_solver._parse_proxy_candidate(""))

    def test_forwarder_passes_auth_env(self):
        captured = {}

        class FakeProc:
            def poll(self):
                return None

        def fake_popen(cmd, env=None, **kwargs):
            captured["env"] = env
            return FakeProc()

        with mock.patch.object(captcha_solver.subprocess, "Popen",
                               fake_popen), \
                mock.patch.object(captcha_solver, "_wait_port",
                                  return_value=True):
            captcha_solver._Forwarder("h", 1, jp_user="u", jp_pass="p")
        self.assertEqual(captured["env"]["JP_PROXY_USER"], "u")
        self.assertEqual(captured["env"]["JP_PROXY_PASS"], "p")


class TestDiagnosticsV2327(unittest.TestCase):
    """v2.3.27: 失敗に発生箇所を出す + check_jp の null 応答耐性。"""

    def test_exception_location_names_deepest_frame(self):
        import botlog
        try:
            raise AttributeError("'NoneType' object has no attribute 'get'")
        except AttributeError as e:
            loc = botlog.exception_location(e)
            tb = botlog.format_traceback(e)
        self.assertIn("test_v2321_solver.py:", loc)
        self.assertIn("test_exception_location_names_deepest_frame", loc)
        self.assertIn("test_v2321_solver.py:", tb)

    def test_check_jp_tolerates_null_json(self):
        # geo API が JSON null を返しても AttributeError にしない
        fwd = captcha_solver._Forwarder.__new__(captcha_solver._Forwarder)
        fwd.port = 1
        fwd.proc = None

        class Resp:
            status_code = 200

            def json(self):
                return None

        class Resp404:
            status_code = 404

        with mock.patch.object(captcha_solver.requests, "get",
                               side_effect=[Resp(), Resp(), Resp404()]):
            # null が続いた後は疎通フォールバック (404 でも応答あり)
            self.assertTrue(fwd.check_jp(timeout=1, attempts=2))


class TestEnsureChrome(unittest.TestCase):
    """ensure_chrome の自動取得経路 (ネットワークには出ない)。"""

    def setUp(self):
        self._state = dict(captcha_solver._AUTO_DL_STATE)
        captcha_solver._AUTO_DL_STATE.update(
            {"done": False, "path": None, "error": ""})

    def tearDown(self):
        captcha_solver._AUTO_DL_STATE.update(self._state)

    def test_existing_chrome_short_circuits(self):
        with mock.patch.object(captcha_solver, "find_chrome",
                               return_value="/x/chrome"), \
                mock.patch.object(captcha_solver,
                                  "_find_playwright_chromium",
                                  side_effect=AssertionError("呼ばない")):
            self.assertEqual(captcha_solver.ensure_chrome(), "/x/chrome")

    def test_playwright_cache_hit(self):
        with mock.patch.object(captcha_solver, "find_chrome",
                               return_value=None), \
                mock.patch.object(captcha_solver,
                                  "_find_playwright_chromium",
                                  return_value="/pw/chrome"):
            self.assertEqual(captcha_solver.ensure_chrome(), "/pw/chrome")

    def test_auto_download_disabled(self):
        with mock.patch.object(captcha_solver, "find_chrome",
                               return_value=None), \
                mock.patch.object(captcha_solver,
                                  "_find_playwright_chromium",
                                  return_value=None), \
                mock.patch.dict(os.environ,
                                {"CAPTCHA_CHROME_AUTO_DOWNLOAD": "0"}), \
                mock.patch.object(captcha_solver, "_download_chrome",
                                  side_effect=AssertionError("呼ばない")):
            self.assertIsNone(captcha_solver.ensure_chrome())

    def test_playwright_install_route(self):
        with mock.patch.object(captcha_solver, "find_chrome",
                               return_value=None), \
                mock.patch.object(captcha_solver,
                                  "_find_playwright_chromium",
                                  return_value=None), \
                mock.patch.object(captcha_solver,
                                  "_ensure_playwright_chromium",
                                  return_value="/pw/chrome") as pw:
            self.assertEqual(captcha_solver.ensure_chrome(), "/pw/chrome")
            pw.assert_called_once()

    def test_direct_download_fallback(self):
        def fake_download(dest_dir):
            binary = os.path.join(dest_dir, "chrome-linux64", "chrome")
            os.makedirs(os.path.dirname(binary), exist_ok=True)
            with open(binary, "w") as f:
                f.write("#!/bin/sh\n")
            os.chmod(binary, 0o755)
            return binary

        with tempfile.TemporaryDirectory() as td, \
                mock.patch.object(captcha_solver, "find_chrome",
                                  return_value=None), \
                mock.patch.object(captcha_solver,
                                  "_find_playwright_chromium",
                                  return_value=None), \
                mock.patch.object(captcha_solver,
                                  "_ensure_playwright_chromium",
                                  return_value=None), \
                mock.patch.object(captcha_solver, "BASE_DIR", td), \
                mock.patch("shutil.disk_usage",
                           return_value=mock.Mock(free=2 << 30)), \
                mock.patch.object(captcha_solver, "_download_chrome",
                                  side_effect=fake_download):
            got = captcha_solver.ensure_chrome()
            self.assertTrue(got and got.endswith(
                os.path.join("chrome-linux64", "chrome")))
            # 2 回目は試行しない (done キャッシュ)
            self.assertEqual(captcha_solver.ensure_chrome(), got)

    def test_all_routes_fail_records_error(self):
        with mock.patch.object(captcha_solver, "find_chrome",
                               return_value=None), \
                mock.patch.object(captcha_solver,
                                  "_find_playwright_chromium",
                                  return_value=None), \
                mock.patch.object(captcha_solver,
                                  "_ensure_playwright_chromium",
                                  return_value=None), \
                mock.patch.object(captcha_solver, "_download_chrome",
                                  side_effect=OSError("net down")):
            self.assertIsNone(captcha_solver.ensure_chrome())
            self.assertIn("net down",
                          captcha_solver._AUTO_DL_STATE["error"])


if __name__ == "__main__":
    unittest.main()
