# -*- coding: utf-8 -*-
"""V2328 (ページ単体更新 v6) のモックテスト (実サーバーに接続しない)。

対象: CAPTCHA 静的ページの第 6 段 (リロードループ対策と
トークンの即時確保)。経緯:
- 実機でページが再読み込みを繰り返し、「自動で取得できた
  トークン」のコピーボタンを押せなかった (ユーザーの動画で確認)。
  ユーザーは手動選択コピーをするしかなく、改行・余分な文字の
  混入が起きた (v2.3.18 の token_validate 失敗の一因)。
- challenge.js 実コードの解析 (V2328_PAGE_V6.md) で、リロードの
  発生源は統合ブートストラップ (gokuProps あり等のゲート条件を
  満たすと、トークン取得/確認の完了後に location.reload(true)
  を無条件で呼ぶ処理) と確定した。ユーザーの実機ページは
  gokuProps 埋め込み済みの V2325 テストページだったため毎回
  発火していた。Cookie の保存先ドメインは自ホスト名になるため
  「公式ドメイン固定で保存できない」という仮説は否定された。

v6 の対策:
- 早期スクリプト (CAPTCHA_STATIC_EARLY_HTML) をページ先頭に
  置く。document.cookie の setter をフックし、aws-waf-token が
  書かれた瞬間に sessionStorage (wafAutoToken) へ退避する
  (250ms ポーリング併用)。書き込みは元の setter へ透過する。
- 表示側は sessionStorage の退避トークンを最優先で読み、
  再読み込み直後でも SDK を待たずに即座に表示する。コピーは
  大きなボタン + ボックス全体のタップでもできる。
- 早期スクリプトの innerHTML に "AwsWafIntegration" を含ませ、
  ブートストラップのゲート (script の innerHTML にその文字列が
  あると自動実行しない) でリロードループを抑止する。

本テストは生成ページと各定数に上記のマーカーが入り、v4 までの
機能が壊れていないことを担保する。早期スクリプトと表示 JS の
実動作 (setter フックで即時退避される / sessionStorage のみ
残った状態で即時表示される) は node ハーネスで別途検証済み
(V2328_PAGE_V6.md 参照)。Bot 本体の版上げはしていない。

実行: PYTHONPATH=~/workspace/pjsekai_bot:~/workspace/.deps
      python3 -m unittest discover -s tests
"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sekai_client import (  # noqa: E402
    CAPTCHA_STATIC_DISPLAY_HTML, CAPTCHA_STATIC_EARLY_HTML,
    CAPTCHA_STATIC_INSTRUMENT_HTML, build_captcha_static_page,
)
from test_v2317 import REAL_PAGE_HTML  # noqa: E402

EARLY = CAPTCHA_STATIC_EARLY_HTML
DISP = CAPTCHA_STATIC_DISPLAY_HTML
INST = CAPTCHA_STATIC_INSTRUMENT_HTML


class TestEarlyCookieHook(unittest.TestCase):
    def test_hook_markers(self):
        self.assertIn("Object.getOwnPropertyDescriptor", EARLY)
        self.assertIn('Object.defineProperty(document, "cookie"', EARLY)
        self.assertIn("origSet.call(document, v)", EARLY)
        self.assertIn("origGet.call(document)", EARLY)

    def test_capture_markers(self):
        self.assertIn("function parseWafToken(cookieStr)", EARLY)
        self.assertIn('"aws-waf-token="', EARLY)
        self.assertIn("expires=Thu, 01 Jan 1970", EARLY)
        self.assertIn('SS_KEY = "wafAutoToken"', EARLY)
        self.assertIn("sessionStorage.setItem(SS_KEY, v)", EARLY)
        self.assertIn("function captureFromCookieString(cookieStr)", EARLY)
        self.assertIn("window.__wafCaptureAutoToken", EARLY)

    def test_polling_backup(self):
        self.assertIn("function readCookieToken()", EARLY)
        self.assertIn("}, 250);", EARLY)
        self.assertIn("tries >= 480", EARLY)

    def test_bootstrap_suppression_marker(self):
        # challenge.js のゲート: script の innerHTML に
        # "AwsWafIntegration" があると統合ブートストラップが
        # 自動実行されない
        self.assertIn('"AwsWafIntegration"', EARLY)
        self.assertIn("INTEGRATION_NAME", EARLY)


class TestEarlyPlacement(unittest.TestCase):
    def setUp(self):
        self.out = build_captcha_static_page(REAL_PAGE_HTML)

    def test_early_before_sdk(self):
        # 早期スクリプトは jsapi.js の script タグより前
        self.assertLess(self.out.find("wafAutoToken"),
                        self.out.find("jsapi.js"))

    def test_early_before_instrument_and_display(self):
        self.assertLess(self.out.find("wafAutoToken"),
                        self.out.find("__wafVerifyFetchWrapped"))
        self.assertLess(self.out.find("wafAutoToken"),
                        self.out.find('id="waf-token-box"'))

    def test_early_script_included_once(self):
        self.assertEqual(self.out.count("__wafCaptureAutoToken"), 1)


class TestImmediateDisplay(unittest.TestCase):
    def test_reads_captured_first(self):
        self.assertIn("function readCapturedAutoToken()", DISP)
        self.assertIn('sessionStorage.getItem("wafAutoToken")', DISP)
        # checkAutoToken は退避トークンを先に読み、無ければ
        # Cookie を読み、見つけたら退避もする
        self.assertIn("var t = readCapturedAutoToken();", DISP)
        self.assertIn("t = readWafCookieToken();", DISP)
        self.assertIn('sessionStorage.setItem("wafAutoToken", t)', DISP)

    def test_big_copy_button(self):
        self.assertIn('id="waf-auto-token-copy"', DISP)
        self.assertIn("padding: 14px 20px", DISP)
        self.assertIn("width: 100%", DISP)

    def test_box_tap_to_copy(self):
        self.assertIn("function copyAutoToken()", DISP)
        self.assertIn('getElementById("waf-auto-token-box")', DISP)
        self.assertIn("autoBox.addEventListener(\"click\"", DISP)
        self.assertIn("この枠全体をタップしてもコピーできます", DISP)
        # ボタンも同じ関数を使う
        self.assertIn(
            'autoCopyBtn.addEventListener("click", copyAutoToken)', DISP)


class TestV4FeaturesIntactInV6(unittest.TestCase):
    def setUp(self):
        self.out = build_captcha_static_page(REAL_PAGE_HTML)

    def test_instrument_kept(self):
        self.assertIn("function fixGokuProps(text)", self.out)
        self.assertIn('"wafVerifyBody"', self.out)
        self.assertIn('"wafFetchLog"', self.out)
        self.assertIn('"wafFlowBLog"', self.out)
        self.assertIn(INST, self.out)

    def test_puzzle_flow_kept(self):
        self.assertIn(
            'location.href = "?token=" + encodeURIComponent(token)',
            self.out)
        self.assertIn("AwsWafCaptcha.renderCaptcha", self.out)
        self.assertNotIn("myapp://", self.out)
        self.assertIn('id="waf-token-box"', self.out)
        self.assertIn('id="waf-auto-token-box"', self.out)
        self.assertIn('id="waf-error-box"', self.out)


class TestBundledIndexHtmlV2328(unittest.TestCase):
    def test_web_index_html_has_v6_markers(self):
        path = os.path.join(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
            "web", "index.html")
        self.assertTrue(os.path.exists(path), "web/index.html が無い")
        with open(path, encoding="utf-8") as f:
            content = f.read()
        self.assertIn("wafAutoToken", content)
        self.assertIn('Object.defineProperty(document, "cookie"',
                      content)
        self.assertIn("function readCapturedAutoToken()", content)
        self.assertIn("function copyAutoToken()", content)
        self.assertIn('"AwsWafIntegration"', content)
        self.assertLess(content.find("wafAutoToken"),
                        content.find("jsapi.js"))
        self.assertNotIn("myapp://", content)


if __name__ == "__main__":
    unittest.main()
