# -*- coding: utf-8 -*-
"""V2321 (ページ単体更新) のモックテスト (実サーバーに接続しない)。

対象: CAPTCHA 静的ページ計装の第 4 段 (自動補正 + 全文診断)。
経緯: V2320 の計装でユーザー実機の結果が出た:
- verify の応答は **400 / message: "Bad request"** (フィールド
  検証の "Found one or more invalid fields in request." とは別の、
  後段の汎用エラー)。
- 送信記録は problem/telemetry が 200、verify だけ 400。
- 送信フィールドは state/key/hmac_tag/client_solution/metrics/
  metrics.solve_time_millis/api_key/locale が全て「あり」で、
  **goku_props だけが「欠落」** だった。
- 公式ページ実物の renderCaptcha オプションに key/iv/context は
  無く、公式フローでも goku_props は **null でキーあり** が正規の
  形 (V2318 §2)。つまり「キー自体が無い」のは公式フローとの
  具体的な差分であり、400 の原因候補として最も具体的。

そこで V2321 では:
- fetch ラップで /verify の JSON ボディを parse し、goku_props
  キーが欠落している場合のみ `goku_props: null` を追加して再送
  する (公式フローの形式に揃える)。他のフィールド・他の
  リクエストには一切触らない。補正したかどうかを wafVerifyFix
  に記録し、エラー表示に出す。
- 実際に送信した /verify のリクエストボディ全文 (補正後) を
  wafVerifyBody に保存し、エラー表示エリアの details 内の
  テキストエリアに出す (コピーして共有できる形)。
- v3 の記録 (全 awswaf リクエストのステータス列、verify の
  status + message、フィールド内訳) は維持する。

本テストは生成ページと計装定数に上記のマーカーが入り、従来の
書き換え・記録が壊れていないことを担保する。計装 JS の実動作
(補正されて送られる/既にある場合は無変更/非 verify は無変更) は
node ハーネスで別途検証済み (V2321_PAGE_V4 ノート参照)。
Bot 本体の版上げはしていない。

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


class TestGokuPropsFix(unittest.TestCase):
    def test_fix_function_present(self):
        self.assertIn("function fixGokuProps(text)", INST)
        self.assertIn("JSON.parse(text)", INST)
        # キーの有無を見て、欠落している場合のみ null を追加する
        # (「既にある場合は無変更」の実動作は node ハーネスで検証)
        self.assertIn('if ("goku_props" in obj)', INST)
        self.assertIn("obj.goku_props = null;", INST)
        self.assertIn("JSON.stringify(obj)", INST)

    def test_fix_states_recorded(self):
        self.assertIn("function recordVerifyFix(state)", INST)
        self.assertIn('"wafVerifyFix"', INST)
        self.assertIn("goku_props を補正しました", INST)
        self.assertIn("goku_props の補正なし", INST)
        self.assertIn("recordVerifyFix(r.state)", INST)

    def test_verify_intercepted_before_send(self):
        # /verify は送信前に handleVerify へ回す。それ以外は従来通り
        self.assertIn("function handleVerify(input, init, self)", INST)
        self.assertIn('if (endpoint === "verify")', INST)
        self.assertIn("return handleVerify(input, init, this);", INST)
        # init.body (文字列) 形式と Request オブジェクト形式の両対応
        self.assertIn('typeof init.body === "string"', INST)
        self.assertIn("new Request(input, { body: r2.text })", INST)
        self.assertIn("newInit.body = r.text;", INST)

    def test_fix_shown_in_error_box(self):
        out = build_captcha_static_page(REAL_PAGE_HTML)
        self.assertIn('id="waf-verify-fix"', out)
        self.assertIn('sessionStorage.getItem("wafVerifyFix")', out)
        self.assertIn("goku_props 補正", out)


class TestVerifyBodyFullText(unittest.TestCase):
    def test_body_recorded(self):
        self.assertIn("function recordVerifyBody(text)", INST)
        self.assertIn('"wafVerifyBody"', INST)
        # 記録するのは実際に送るボディ (補正後): 補正結果 r.text /
        # r2.text を渡していること
        self.assertIn("recordVerifyBody(r.text)", INST)
        self.assertIn("recordVerifyBody(r2.text)", INST)

    def test_body_shown_in_details_textarea(self):
        out = build_captcha_static_page(REAL_PAGE_HTML)
        self.assertIn('id="waf-verify-body-details"', out)
        self.assertIn('id="waf-verify-body"', out)
        self.assertIn("verify リクエストボディ全文", out)
        self.assertIn('id="waf-verify-body-copy"', out)
        self.assertIn('ssGet("wafVerifyBody", [])', out)

    def test_new_keys_cleaned_on_fresh_open(self):
        # 新規に開いたときは新キーも含めて前回の記録を消す
        self.assertIn('"wafVerifyFix", "wafVerifyBody"', INST)
        self.assertIn("sessionStorage.removeItem(KEYS[k])", INST)


class TestV3RecordsIntact(unittest.TestCase):
    def test_all_awswaf_recording_kept(self):
        self.assertIn('"wafFetchLog"', INST)
        self.assertIn('recordFetch(endpoint + ": " + resp.status)', INST)
        self.assertIn('recordFetch(endpoint + ": " + label)', INST)

    def test_verify_status_message_kept(self):
        self.assertIn("recordVerify(resp.status, message)", INST)
        self.assertIn("resp.clone().text()", INST)
        self.assertNotIn("resp.text()", INST)
        self.assertIn('"wafVerifyLog"', INST)

    def test_field_breakdown_kept(self):
        self.assertIn("function captureVerifyFields(input, init)", INST)
        self.assertIn('"wafVerifyFields"', INST)
        for name in ("state", "key", "hmac_tag", "client_solution",
                     "metrics", "goku_props", "api_key", "locale"):
            self.assertIn('"%s"' % name, INST)

    def test_non_verify_flow_unchanged(self):
        # awswaf 以外は元の promise をそのまま返す (従来通り)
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

    def test_token_display_unchanged(self):
        self.assertIn('id="waf-token-box"', self.out)
        self.assertIn('id="waf-error-box"', self.out)
        self.assertIn("wafCaptchaToken", self.out)

    def test_instrument_before_display(self):
        self.assertLess(self.out.find("__wafVerifyFetchWrapped"),
                        self.out.find('id="waf-token-box"'))


class TestBundledIndexHtmlV2321(unittest.TestCase):
    def test_web_index_html_has_v2321_markers(self):
        path = os.path.join(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
            "web", "index.html")
        self.assertTrue(os.path.exists(path), "web/index.html が無い")
        with open(path, encoding="utf-8") as f:
            content = f.read()
        self.assertIn("function fixGokuProps(text)", content)
        self.assertIn("obj.goku_props = null;", content)
        self.assertIn('"wafVerifyFix"', content)
        self.assertIn('"wafVerifyBody"', content)
        self.assertIn('id="waf-verify-fix"', content)
        self.assertIn('id="waf-verify-body"', content)
        self.assertIn("verify HTTP ステータス: ", content)
        self.assertNotIn("myapp://", content)


if __name__ == "__main__":
    unittest.main()
