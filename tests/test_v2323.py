# -*- coding: utf-8 -*-
"""V2323 (ページ単体更新) のモックテスト (実サーバーに接続しない)。

対象: CAPTCHA 静的ページ計装の第 5 段 (統合フロー = フロー B の観測)。
経緯: V2322 のコード解析で、ページ内には 2 フローが同居している
ことが分かった:
- (A) 画像パズル → POST /verify (400 のまま未解決)
- (B) challenge.js の AwsWafIntegration が読み込み時に自動実行する
  統合フロー (GET /inputs → PoW 等の自動ソルバ → /verify または
  /mp_verify)。完走すると取得したトークンが document.cookie に
  `aws-waf-token` としてページのドメインへ保存される (成功時のみ)。
実機ログでは mp_verify: 200 が観測されており、フロー B が完走した
可能性がある (応答本文は未記録のため未確定だった)。

そこで V2323 では:
- 表示側が document.cookie を定期確認 (1 秒間隔で最大 120 回 +
  実行時 1 回) し、aws-waf-token が見つかったらパズルとは別枠の
  ボックスにトークン全文 + コピーボタンを出す。HttpOnly の場合は
  読めないので何も出ない。
- 計装 fetch ラップで /mp_verify / /verify / /voucher の応答に
  ついて、JSON に token キーが含まれていたかどうかだけを
  wafFlowBLog に記録する (値そのものは記録しない)。エラー表示に
  「統合フロー: token 取得あり/なし (未確定含む)」を出す。
- v4 までの機能 (goku_props 補正、全文表示、全送信記録、
  フィールド内訳) は全て維持する。

本テストは生成ページと計装・表示定数に上記のマーカーが入り、
従来の記録が壊れていないことを担保する。計装・表示 JS の実動作
(Cookie が現れたら表示される / token キーを含む応答で取得ありが
記録され、値が記録されない) は node ハーネスで別途検証済み
(V2323_PAGE_V5 ノート参照)。Bot 本体の版上げはしていない。

実行: PYTHONPATH=~/workspace/pjsekai_bot:~/workspace/.deps
      python3 -m unittest discover -s tests
"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sekai_client import (  # noqa: E402
    CAPTCHA_STATIC_DISPLAY_HTML, CAPTCHA_STATIC_INSTRUMENT_HTML,
    build_captcha_static_page,
)
from test_v2317 import REAL_PAGE_HTML  # noqa: E402

INST = CAPTCHA_STATIC_INSTRUMENT_HTML
DISP = CAPTCHA_STATIC_DISPLAY_HTML


class TestAutoTokenCookieDisplay(unittest.TestCase):
    def test_auto_box_present_and_separate(self):
        # パズルのトークンボックスとは別枠のボックス
        self.assertIn('id="waf-auto-token-box"', DISP)
        self.assertIn('id="waf-auto-token-value"', DISP)
        self.assertIn('id="waf-auto-token-copy"', DISP)
        self.assertIn("自動で取得できたトークン", DISP)
        self.assertIn('id="waf-token-box"', DISP)

    def test_cookie_polling(self):
        self.assertIn("function readWafCookieToken()", DISP)
        self.assertIn("document.cookie", DISP)
        self.assertIn('"aws-waf-token"', DISP)
        self.assertIn("function checkAutoToken()", DISP)
        # 実行時に 1 回確認し、無ければ 1 秒間隔で最大 120 回
        self.assertIn("if (!checkAutoToken())", DISP)
        self.assertIn("setInterval(function ()", DISP)
        self.assertIn("}, 1000);", DISP)
        self.assertIn("autoTries >= 120", DISP)
        self.assertIn("clearInterval(autoTimer)", DISP)

    def test_cookie_value_not_stored_in_storage(self):
        # 【V2328 で仕様変更】v5 では表示側は Cookie のトークンを
        # sessionStorage へ退避しなかったが、v6 ではリロードを
        # 跨いだ即時表示のため、早期スクリプトが書き込みの瞬間に
        # wafAutoToken へ退避し、表示側も Cookie で見つけたら
        # 退避する (詳細は test_v2328.py と V2328_PAGE_V6.md)。
        self.assertIn("area.value = t;", DISP)
        self.assertIn('sessionStorage.setItem("wafAutoToken", t)', DISP)
        self.assertIn("function readCapturedAutoToken()", DISP)


class TestFlowBRecording(unittest.TestCase):
    def test_record_functions_present(self):
        self.assertIn("function recordFlowB(endpoint, status, hasToken)",
                      INST)
        self.assertIn('"wafFlowBLog"', INST)
        self.assertIn("function hasTokenKey(text)", INST)
        self.assertIn("function captureFlowB(endpoint, resp)", INST)

    def test_token_presence_only_not_value(self):
        # token キーの有無だけを見る。値 (obj.token) は読まない
        self.assertIn('("token" in obj)', INST)
        self.assertNotIn("obj.token", INST)
        self.assertIn("hasToken: hasToken", INST)

    def test_targets_mp_verify_verify_voucher(self):
        self.assertIn('endpoint === "mp_verify"', INST)
        self.assertIn('endpoint === "voucher"', INST)
        self.assertIn("captureFlowB(endpoint, resp)", INST)
        # /verify は attachRecording 側で記録する
        self.assertIn('recordFlowB("verify", resp.status, hasToken)', INST)
        self.assertIn("finish(extractMessage(text), hasTokenKey(text))",
                      INST)

    def test_clone_only_reads(self):
        # 応答本文を読むのは clone 側だけ (SDK 本体に干渉しない)
        self.assertIn("resp.clone().text()", INST)
        self.assertNotIn("resp.text()", INST)

    def test_flowb_key_cleaned_on_fresh_open(self):
        self.assertIn('"wafVerifyBody", "wafFlowBLog"', INST)
        self.assertIn("sessionStorage.removeItem(KEYS[k])", INST)


class TestFlowBStatusDisplay(unittest.TestCase):
    def test_status_element_and_rendering(self):
        out = build_captcha_static_page(REAL_PAGE_HTML)
        self.assertIn('id="waf-flowb-status"', out)
        self.assertIn('ssGet("wafFlowBLog", [])', out)
        self.assertIn("統合フロー: token 取得あり", out)
        self.assertIn("統合フロー: token 取得なし", out)
        self.assertIn("統合フロー: まだ応答が記録されていません", out)


class TestV4RecordsIntact(unittest.TestCase):
    def test_goku_fix_kept(self):
        self.assertIn("function fixGokuProps(text)", INST)
        self.assertIn("obj.goku_props = null;", INST)
        self.assertIn('"wafVerifyFix"', INST)
        self.assertIn('"wafVerifyBody"', INST)

    def test_all_awswaf_recording_kept(self):
        self.assertIn('"wafFetchLog"', INST)
        self.assertIn('recordFetch(endpoint + ": " + resp.status)', INST)
        self.assertIn("recordVerify(resp.status, message)", INST)
        self.assertIn('"wafVerifyLog"', INST)
        self.assertIn('"wafVerifyFields"', INST)

    def test_non_awswaf_unchanged(self):
        self.assertIn('url.indexOf("awswaf.com") === -1', INST)
        self.assertIn("return result;", INST)
        self.assertIn("throw err;", INST)


class TestPreviousBehaviorIntact(unittest.TestCase):
    def setUp(self):
        self.out = build_captcha_static_page(REAL_PAGE_HTML)

    def test_redirects_and_sdk_unchanged(self):
        self.assertIn(
            'location.href = "?token=" + encodeURIComponent(token)',
            self.out)
        self.assertNotIn("myapp://", self.out)
        self.assertIn('apiKey: "DUMMY-API-KEY+/="', self.out)
        self.assertIn("AwsWafCaptcha.renderCaptcha", self.out)

    def test_boxes_present(self):
        self.assertIn('id="waf-token-box"', self.out)
        self.assertIn('id="waf-auto-token-box"', self.out)
        self.assertIn('id="waf-error-box"', self.out)
        self.assertIn("wafCaptchaToken", self.out)

    def test_instrument_before_display(self):
        self.assertLess(self.out.find("__wafVerifyFetchWrapped"),
                        self.out.find('id="waf-token-box"'))


class TestBundledIndexHtmlV2323(unittest.TestCase):
    def test_web_index_html_has_v2323_markers(self):
        path = os.path.join(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
            "web", "index.html")
        self.assertTrue(os.path.exists(path), "web/index.html が無い")
        with open(path, encoding="utf-8") as f:
            content = f.read()
        self.assertIn('id="waf-auto-token-box"', content)
        self.assertIn("function readWafCookieToken()", content)
        self.assertIn('"aws-waf-token"', content)
        self.assertIn("function recordFlowB(endpoint, status, hasToken)",
                      content)
        self.assertIn('"wafFlowBLog"', content)
        self.assertIn('id="waf-flowb-status"', content)
        self.assertIn("統合フロー: token 取得あり", content)
        self.assertIn("function fixGokuProps(text)", content)
        self.assertNotIn("myapp://", content)


if __name__ == "__main__":
    unittest.main()
