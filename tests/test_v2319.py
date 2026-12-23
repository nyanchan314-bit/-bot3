# -*- coding: utf-8 -*-
"""V2319 (ページ単体更新) のモックテスト (実サーバーに接続しない)。

対象: CAPTCHA 静的ページの計装版。
診断 (V2318_VERIFY_DIAGNOSIS) で、ユーザー環境では /verify が
非 200 を返し続け SDK が固定文言 "Network error" しか出さない
ことが判明した。対策分岐 (403=ドメイン判定 / 400=ペイロード /
429=レート制限) には実ステータスが要るため、配布ページに
- window.fetch のラップ (/verify の応答ステータスと reject を
  sessionStorage に記録し、エラー表示に「verify HTTP ステータス:
  ○○○」を出す)
- Referer 復活の試行 (<meta name="referrer"
  content="strict-origin-when-cross-origin">)
を追加した。本テストは生成ページに計装と meta が入り、従来の
書き換え (相対遷移・apiKey・SDK・トークン表示) が壊れていない
ことを担保する。Bot 本体の版上げはしていない。

実行: PYTHONPATH=~/workspace/pjsekai_bot:~/workspace/.deps
      python3 -m unittest discover -s tests
"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sekai_client import (  # noqa: E402
    CAPTCHA_REFERRER_META, build_captcha_static_page,
)
from test_v2317 import REAL_PAGE_HTML  # noqa: E402


class TestReferrerMeta(unittest.TestCase):
    def test_meta_inserted_after_doctype(self):
        out = build_captcha_static_page(REAL_PAGE_HTML)
        self.assertIn(CAPTCHA_REFERRER_META, out)
        # 公式ページは <head> が無いため doctype の直後に入る。
        # 先頭が doctype のままであることもあわせて確認する。
        self.assertTrue(out.startswith("<!doctype html>"))
        doctype_end = out.find(">")
        meta_pos = out.find(CAPTCHA_REFERRER_META)
        self.assertGreater(meta_pos, doctype_end)
        # SDK の読み込みより前に置かれること
        self.assertLess(meta_pos, out.find("jsapi.js"))

    def test_meta_inserted_after_head_when_present(self):
        html = ("<!doctype html>\n<html>\n<head>\n<title>t</title>\n"
                "</head>\n<body></body>\n</html>")
        out = build_captcha_static_page(html)
        self.assertIn(CAPTCHA_REFERRER_META, out)
        self.assertLess(out.find("<head>"),
                        out.find(CAPTCHA_REFERRER_META))
        self.assertLess(out.find(CAPTCHA_REFERRER_META),
                        out.find("<title>"))


class TestFetchInstrumentation(unittest.TestCase):
    def setUp(self):
        self.out = build_captcha_static_page(REAL_PAGE_HTML)

    def test_fetch_wrap_present(self):
        self.assertIn("window.__wafVerifyFetchWrapped", self.out)
        self.assertIn("var origFetch = window.fetch;", self.out)
        self.assertIn("window.fetch = function (input, init)", self.out)

    def test_only_verify_is_recorded(self):
        # V2320 で記録対象は awswaf.com への全 fetch に拡大した。
        # ここでは V2319 時点の核 (verify のステータス記録) が
        # 残っていることだけを確認し、拡大分は test_v2320 で担保する。
        self.assertIn('url.indexOf("awswaf.com") === -1', self.out)
        self.assertIn('endpoint === "verify"', self.out)
        self.assertIn("recordVerify(resp.status, message)", self.out)

    def test_reject_is_recorded(self):
        self.assertIn("通信エラー (", self.out)
        self.assertIn("throw err;", self.out)

    def test_records_survive_reload_via_session_storage(self):
        # V2320 の記録キー (旧 wafVerifyStatuses は掃除対象として残る)
        self.assertIn('sessionStorage.getItem(key)', self.out)
        self.assertIn('"wafFetchLog", "wafVerifyLog", "wafVerifyFields"',
                      self.out)
        self.assertIn('"wafVerifyStatuses"', self.out)
        # 新規に開いたときは前回の記録を消す
        self.assertIn('sessionStorage.removeItem(KEYS[k])', self.out)

    def test_status_shown_in_error_box(self):
        self.assertIn('id="waf-verify-status"', self.out)
        self.assertIn("verify HTTP ステータス: ", self.out)
        self.assertIn("window.__wafRenderVerifyStatus", self.out)
        self.assertIn("renderVerifyStatus();", self.out)


class TestPreviousRewriteIntact(unittest.TestCase):
    def setUp(self):
        self.out = build_captcha_static_page(REAL_PAGE_HTML)

    def test_redirects_still_relative(self):
        self.assertIn(
            'location.href = "?token=" + encodeURIComponent(token)',
            self.out)
        self.assertIn(
            'location.href = "?error=" + encodeURIComponent(String(e))',
            self.out)
        self.assertNotIn("myapp://", self.out)

    def test_api_key_and_sdk_unchanged(self):
        self.assertIn('apiKey: "DUMMY-API-KEY+/="', self.out)
        self.assertIn("edge.captcha-sdk.awswaf.com", self.out)
        self.assertIn("jsapi.js", self.out)
        self.assertIn("AwsWafCaptcha.renderCaptcha", self.out)

    def test_token_display_still_present(self):
        self.assertIn('id="waf-token-box"', self.out)
        self.assertIn('id="waf-token-value"', self.out)
        self.assertIn('id="waf-token-copy"', self.out)
        self.assertIn('id="waf-error-box"', self.out)
        self.assertIn("wafCaptchaToken", self.out)

    def test_instrument_before_display(self):
        # 計装スクリプトが表示用 HTML より前に置かれる
        self.assertLess(self.out.find("__wafVerifyFetchWrapped"),
                        self.out.find('id="waf-token-box"'))


class TestBundledIndexHtmlInstrumented(unittest.TestCase):
    def test_web_index_html_has_instrumentation(self):
        path = os.path.join(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
            "web", "index.html")
        self.assertTrue(os.path.exists(path), "web/index.html が無い")
        with open(path, encoding="utf-8") as f:
            content = f.read()
        self.assertIn(CAPTCHA_REFERRER_META, content)
        self.assertIn("__wafVerifyFetchWrapped", content)
        self.assertIn('id="waf-verify-status"', content)
        self.assertIn("verify HTTP ステータス: ", content)
        self.assertNotIn("myapp://", content)


if __name__ == "__main__":
    unittest.main()
