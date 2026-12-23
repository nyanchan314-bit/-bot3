# -*- coding: utf-8 -*-
"""V2320 (ページ単体更新) のモックテスト (実サーバーに接続しない)。

対象: CAPTCHA 静的ページ計装の第 3 段。
経緯: V2319 の計装で、ユーザー実機でもクラウドブラウザでも
/verify が **400** を返し続けることが確定した (試行 6 回全て 400)。
ドメイン判定 (403) ではなくペイロードが弾かれている。400 の内訳は
応答 JSON の message でしか分からず、また /inputs /voucher が
verify の前に失敗している可能性も潰せていない。そこで計装を
強化した:

- 記録対象を awswaf.com への全 fetch に拡大 (エンドポイント名 +
  ステータスを試行順に wafFetchLog へ)
- /verify の応答は clone して本文を読み、message を表示
  (wafVerifyLog、SDK 本体の読み取りには干渉しない)
- /verify のリクエストボディについて、jsapi.js 実コードの
  フィールド構成 (V2318_VERIFY_DIAGNOSIS §2) と突き合わせ、
  各フィールドの あり / 空 / 欠落 を記録 (wafVerifyFields、
  値そのものは記録しない)

本テストは生成ページと計装定数に上記のマーカーが入り、従来の
書き換えが壊れていないことを担保する。Bot 本体の版上げは
していない。

実行: PYTHONPATH=~/workspace/pjsekai_bot:~/workspace/.deps
      python3 -m unittest discover -s tests
"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sekai_client import (  # noqa: E402
    CAPTCHA_STATIC_INSTRUMENT_HTML, build_captcha_static_page,
)
from test_v2317 import REAL_PAGE_HTML  # noqa: E402

INST = CAPTCHA_STATIC_INSTRUMENT_HTML


class TestAllAwsWafFetchesRecorded(unittest.TestCase):
    def test_gate_is_awswaf_domain(self):
        # awswaf.com 以外の fetch には一切干渉しない
        self.assertIn('url.indexOf("awswaf.com") === -1', INST)
        self.assertIn("return result;", INST)

    def test_endpoint_name_extracted(self):
        self.assertIn("function endpointName(url)", INST)
        self.assertIn('url.split("?")[0]', INST)

    def test_non_verify_endpoints_recorded_in_order(self):
        # /inputs /voucher /report 等もエンドポイント名 + ステータスで記録
        self.assertIn('recordFetch(endpoint + ": " + resp.status)', INST)
        self.assertIn('"wafFetchLog"', INST)
        self.assertIn("recordFetch(", INST)

    def test_reject_recorded_for_all_endpoints(self):
        self.assertIn('recordFetch(endpoint + ": " + label)', INST)
        self.assertIn("throw err;", INST)


class TestVerifyResponseMessage(unittest.TestCase):
    def test_response_read_via_clone_only(self):
        # SDK 本体の応答読み取りに干渉しない: 読むのは clone 側だけ
        self.assertIn("resp.clone().text()", INST)
        self.assertNotIn("resp.text()", INST)

    def test_message_extracted_from_json(self):
        self.assertIn("function extractMessage(text)", INST)
        self.assertIn("obj.message", INST)
        self.assertIn("recordVerify(resp.status, message)", INST)
        self.assertIn('"wafVerifyLog"', INST)

    def test_display_shows_status_and_message(self):
        out = build_captcha_static_page(REAL_PAGE_HTML)
        self.assertIn("verify HTTP ステータス: ", out)
        self.assertIn('" / message: "', out)
        self.assertIn('id="waf-verify-status"', out)


class TestVerifyRequestFields(unittest.TestCase):
    def test_expected_fields_match_sdk_body(self):
        # V2318_VERIFY_DIAGNOSIS §2: jsapi.js 実コードの verify ボディ
        for name in ("state", "key", "hmac_tag", "client_solution",
                     "metrics", "goku_props", "api_key", "locale"):
            self.assertIn('"%s"' % name, INST)
        self.assertIn("metrics.solve_time_millis", INST)

    def test_field_states_described_without_values(self):
        self.assertIn("function fieldState(obj, name)", INST)
        self.assertIn('"欠落"', INST)
        self.assertIn('"空(null)"', INST)
        self.assertIn('"空(空文字)"', INST)
        self.assertIn('"空(undefined)"', INST)
        self.assertIn('"あり"', INST)
        self.assertIn("function describeBody(body)", INST)
        self.assertIn("function captureVerifyFields(input, init)", INST)
        self.assertIn('"wafVerifyFields"', INST)

    def test_fields_shown_in_error_box(self):
        out = build_captcha_static_page(REAL_PAGE_HTML)
        self.assertIn('id="waf-verify-fields"', out)
        self.assertIn("verify 送信フィールド: ", out)
        self.assertIn('id="waf-fetch-log"', out)
        self.assertIn("AWS への送信記録 (順番どおり): ", out)


class TestRecordsSurviveReload(unittest.TestCase):
    def test_all_keys_saved_and_cleared(self):
        for key in ("wafFetchLog", "wafVerifyLog", "wafVerifyFields"):
            self.assertIn('"%s"' % key, INST)
        # 新規に開いたときは前回の記録を消す (旧キーも掃除対象)
        self.assertIn("sessionStorage.removeItem(KEYS[k])", INST)
        self.assertIn('"wafVerifyStatuses"', INST)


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

    def test_token_display_unchanged(self):
        self.assertIn('id="waf-token-box"', self.out)
        self.assertIn('id="waf-error-box"', self.out)
        self.assertIn("wafCaptchaToken", self.out)

    def test_instrument_before_display(self):
        self.assertLess(self.out.find("__wafVerifyFetchWrapped"),
                        self.out.find('id="waf-token-box"'))


class TestBundledIndexHtmlV2320(unittest.TestCase):
    def test_web_index_html_has_v2320_markers(self):
        path = os.path.join(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
            "web", "index.html")
        self.assertTrue(os.path.exists(path), "web/index.html が無い")
        with open(path, encoding="utf-8") as f:
            content = f.read()
        self.assertIn("__wafVerifyFetchWrapped", content)
        self.assertIn('"wafFetchLog"', content)
        self.assertIn("resp.clone().text()", content)
        self.assertIn("metrics.solve_time_millis", content)
        self.assertIn('id="waf-verify-fields"', content)
        self.assertIn('id="waf-fetch-log"', content)
        self.assertIn(" / message: ", content)
        self.assertNotIn("myapp://", content)


if __name__ == "__main__":
    unittest.main()
