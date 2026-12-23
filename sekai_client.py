# -*- coding: utf-8 -*-
"""プロセカ (プロジェクトセカイ) 7.1.0 ゲーム API クライアント (同期・requests ベース)。

実サーバーで確認済みのフロー (詳細は README.md と pjsekai_apk/PROBE_NOTES.md):
  登録: POST /api/user {platform, deviceModel, operatingSystem}
        -> 200、userRegistration {userId, signature} + credential + updatedResources
  ログイン: PUT /api/user/{userId}/auth?refreshUpdatedResources=False
        {credential, authTriggerType: "normal"}
        -> 200、LoginResponse {sessionToken, suiteMasterSplitPath (7 件), ...}
  X-Session-Token: auth レスポンスボディの sessionToken を入れる。
  署名付き Cookie: POST https://issue.sekai.colorfulpalette.org/api/signature
        (空の msgpack {} を AES-128-CBC 暗号化 + ゲーム用ヘッダ + X-Session-Token)
        -> 200、Set-Cookie に CloudFront 署名付き Cookie。
        以後のゲーム API 呼び出しに Cookie ヘッダとして付ける。
  マスター: GET suite/master は 404。auth の suiteMasterSplitPath 7 件
        (suitemasterfile/7.1.0.95/NN_<hash>) を GET してマージ (417 トップキー)。
  ユーザー状態: GET suite/user/{userId} -> 200、161 トップキー。
  引き継ぎ設定: PUT user/{userId}/inherit {password}
        -> 200、{userInherit {inheritId (16 文字英数字・サーバー発行)}}。POST は 405。

暗号化: AES-128-CBC + PKCS7 + MessagePack (sekai_crypt.py)。
認証情報 (signature / credential / sessionToken / Cookie / パスワード /
inheritId の実値) はログ・例外メッセージに出さないこと。
"""

import base64
import concurrent.futures
import hashlib
import hmac
import json
import os
import random
import secrets
import string
import threading
import time
import uuid
from http.cookies import SimpleCookie

import requests

from sekai_crypt import encrypt, decrypt, KEY, IV
from captcha_relay import sanitize_waf_token, validate_waf_token

API_BASE = "https://production-game-api.sekai.colorfulpalette.org/api"
ISSUE_BASE = "https://issue.sekai.colorfulpalette.org/"

APP_VERSION = "7.1.1"
# v2.3.12 (2026-11-30): 7.1.1 アプデ (「不正アカウントの作成制限」を含む) で
# 旧定数は登録・auth とも HTTP 426 になった。新値は実サーバーで確定済み
# (V2312_APP711.md): 切り分け実測で 426 の主因は新 APP_HASH 必須と確定し、
# 新 APP_HASH + 新バージョンで auth 200 + suite/user 200 を確認。
# DATA_VERSION は LoginResponse が返す現行値 7.1.0.102 に揃える
# (マスター分割パスも suitemasterfile/7.1.0.102/ 系)。ASSET_VERSION は据え置き。
DATA_VERSION = "7.1.0.102"
ASSET_VERSION = "7.1.0.100"
APP_HASH = "6db704c5-ef80-4920-b7a4-bbddb7478093"
DEVICE_MODEL = "Pixel 8"
OPERATING_SYSTEM = "Android 14"
PLATFORM = "Android"
UNITY_VERSION = "2022.3.62f2"
USER_AGENT = "UnityPlayer/2022.3.62f2 (UnityWebRequest/1.0, libcurl/8.5.0-DEV)"

DEFAULT_TIMEOUT = 120  # 登録レスポンスは 7.2MB、マスター分割は最大 68MB。サーバーが遅い。

# チュートリアルの進行順 (実サーバーで全段階 200 を確認)。
TUTORIAL_ORDER = ["opening_1", "gameplay", "opening_2", "unit_select",
                  "light_sound_opening", "summary", "end"]

# ライブの待機・スコア (実サーバーで確定)。開始直後のクリアは 409 invalid_live、
# 5 秒後の再送は 500、60 秒後の再送で 200 (2026-11-29 14:31 に実サーバーで確認)。
# スコア 80000 が安全な既知値。
# v2.3.12: 待機は毎回ちょうど 60 秒ではなく 60〜63 秒の範囲でランダムにする
# (ユーザーが 2026-11-29 14:30 に指定した許容範囲「60〜63 秒のランダム」。
# 毎回同一の待機時間は機械的な挙動として目立つため)。
LIVE_WAIT_SECONDS = 60
LIVE_WAIT_MAX_SECONDS = 63
LIVE_SCORE = 80000
# 難易度別スコア範囲 (v2.3.10)。easy は低く、master は 409 閾値
# (~140,000〜150,000、初期デッキ) の手前まで。140,000 は超えない。
# 多少のランダム性を持たせるため、範囲内で一様ランダムに決める。
# スコアランクは C 止まりの見込み (B には 40 万点いる) だが、
# 難易度ごとに自然な値にすることでアチーブメントの取りこぼしを減らす。
DIFFICULTY_SCORE_RANGES = {
    "easy": (60000, 80000),
    "normal": (80000, 100000),
    "hard": (100000, 120000),
    "expert": (110000, 130000),
    "master": (120000, 135000),
}
# 1 ノーツあたりのスコア上限 (409 防止)。80000/220 ノーツ ≒ 363/ノーツが
# 安全な実績値。600/ノーツは 409 閾値 (~640/ノーツ、初期デッキ) の手前。
# ノーツ数が極端に少ない曲 (easy で 100 ノーツ未満など) で、範囲の上限が
# 高すぎて 409 になるのを防ぐ。
SCORE_PER_NOTE_CAP = 600
# スコアの絶対上限。409 閾値 140,000〜150,000 を超えないよう 135,000 に抑える
# (master の範囲上限と同じ)。どんな難易度でもこれを超えない。
SCORE_ABSOLUTE_CAP = 135000
# デッキ総パワーの基準 (v2.3.11)。409 閾値 ~140,000〜150,000 は
# バン実験垢のデッキ [82, 1, 5, 9, 13] レベル 1 (3 系統合計 18,908) で
# 測った値。総パワーがこの基準より強ければ、スコアの上限を比例して上げる。
# 注意: 旧メモの「初期デッキ・合計パワー 5109」は別垢 (ストーリー検証垢)
# のデッキ [81, 89, 93, 97, 101] の param1 (performance) だけの合計で、
# 3 系統合計は 15,150。閾値を測ったデッキの param1 合計は 6,304。
# 5109 を 3 系統合計の基準にすると、閾値を測ったデッキ自体で上限が
# 3.7 倍になり 409 を連発するため、基準は 18,908 を使う。
DECK_POWER_BASELINE = 18908
# デッキ連動の安全マージン。比例値の 90% に抑える (409 を避けるため)。
# 比率が 1/0.9 ≒ 1.111 以下のデッキでは上限は上がらない
# (max(1.0, ratio * 0.9) で下限を 1.0 にする)。
DECK_POWER_SAFETY = 0.9
BOOST_MAX_USE = 10
BOOST_OPTIONS = (0, 1, 5, 10)
# 楽曲ショップ: shopId=2、全 550 件のコストは material 13
# (ミュージックカード) × 10。バーチャルコインでもクリスタルでもない。
# 「1 曲 = 1 枚」ではなくマスター上は 10 枚/曲のため、コストは
# マスターから読む (music_shop_items 参照)。
MUSIC_SHOP_ID = 2
MUSIC_CARD_MATERIAL_ID = 13
# マスター boosts テーブルの eventPointRate (costBoost -> 倍率)。
BOOST_EVENT_POINT_RATE = {0: 1, 1: 5, 2: 10, 3: 15, 4: 20, 5: 25,
                          6: 27, 7: 29, 8: 31, 9: 33, 10: 35}

# 引き継ぎ実行 (ExecuteInherit) の検証トークン (HS256 JWT) の署名鍵。
# PostUserInheritAPI.CreateVerifyToken() (dump.cs RVA 0x6199424) の逆アセンブルと
# 文字列テーブル (stringliteral.json) から特定: payload は
# {"inheritId": <引き継ぎID>, "password": <パスワード>}、アルゴリズムは HS256
# (JwtHashAlgorithm.HS256 = 0)。APK から抽出した定数で、AES の鍵と同じ扱い。
INHERIT_JWT_KEY = ("dRmS5U3jP9XJDFzoI7eeXhzT826v2qJRO9n14h9JR1phTL6so3v7YBiODRdrrf"
                   "MOl3Y8FOI3pS5UTYC5")
INHERIT_VERIFY_TOKEN_HEADER = "X-Inherit-Id-Verify-Token"

# AWS WAF CAPTCHA (v2.3.13、2026-11-30 実サーバー + 7.1.1 バイナリ解析で確定。
# V2313_APK711_ANALYSIS.md)。7.1.1 で Sekai.WafCaptchaUtility が追加され、
# 全 API リクエストに x-aws-waf-token ヘッダを付けるようになった。
# ヘッダ自体が無いリクエストは WAF がボディ空 426 で落とす (登録・
# ExecuteInherit で実測)。未取得時のセンチネル値 "none" を送ると、
# 認証が必要な場合は HTTP 405 + 応答ヘッダ x-amzn-waf-action: captcha
# (または verify) が返る。正規クライアントは WebView で公式 CAPTCHA
# ページを開き、成功で得たトークンを保持して、元のリクエストを
# ヘッダ付きで 1 回だけ再送する (APICoreParam.CaptchaRetried)。
# 429 はレート制限扱い (MSG_API_RATE_LIMITED)。
WAF_TOKEN_HEADER = "x-aws-waf-token"
WAF_TOKEN_NONE = "none"
WAF_ACTION_HEADER = "x-amzn-waf-action"
WAF_CAPTCHA_ACTIONS = frozenset(("captcha", "verify"))
WAF_STATUS_CAPTCHA_REQUIRED = 405
# 公式 CAPTCHA ページ (ゲーム API ドメイン上の静的 HTML、S3 配信)。
# 署名付き Cookie が無いと CloudFront が 403 を返す。ページ内の
# AwsWafCaptcha.renderCaptcha が成功時に myapp://captcha?token=<token>
# へ遷移させる (CaptchaWebviewDialog の定数と一致)。
CAPTCHA_PAGE_URL = ("https://production-game-api.sekai.colorfulpalette.org/"
                    "5976531ca8df6f0921400589abb9abce?lang=ja-JP")
CAPTCHA_CALLBACK_TOKEN_PREFIX = "myapp://captcha?token="
CAPTCHA_CALLBACK_ERROR_PREFIX = "myapp://captcha?error="

# CAPTCHA 提示 (ユーザーにブラウザで解いてもらう) の有効フラグ (v2.3.20)。
# 既定は無効。2026-11-30 の実機検証で、解題トークンを Bot に渡す経路が
# 全て不成立と確定したため (公式ドメインで解題は通るがトークンを
# ブラウザ外に出せず、自動取得トークンは即貼りでも 405 で拒否)。
# 無効の間、CAPTCHA ゲート対象の操作 (新規登録・引き継ぎログイン) は
# 提示を行わず SekaiCaptchaBlocked (理由文つき) で即停止する。
# bot.py が config.CAPTCHA_PRESENTATION_ENABLED (環境変数
# CAPTCHA_PRESENTATION=1) を起動時にここへ反映する。経路が復活したら
# True に戻すだけで従来の提示フロー (captcha_solver) が戻る。
CAPTCHA_PRESENTATION_ENABLED = False

# 難易度名 (マスター musicDifficulties.musicDifficulty)。append はパネルに出さない。
DIFFICULTY_NAMES = ["easy", "normal", "hard", "expert", "master"]


def _b64url(data):
    """base64url エンコード (パディング無し、JWT 用)。"""
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def create_inherit_verify_token(inherit_id, password):
    """ExecuteInherit 用の検証トークン (HS256 JWT) を作る。
    PostUserInheritAPI.CreateVerifyToken() の再実装。
    header {"typ": "JWT", "alg": "HS256"}、payload は
    {"inheritId": ..., "password": ...}。
    (API 定義は dump.cs から特定。実サーバーでの end-to-end 証明が済むまでは
    要実機確認。)"""
    header = {"typ": "JWT", "alg": "HS256"}
    payload = {"inheritId": inherit_id, "password": password}
    signing_input = (
        _b64url(json.dumps(header, separators=(",", ":")).encode("utf-8"))
        + "." +
        _b64url(json.dumps(payload, separators=(",", ":")).encode("utf-8")))
    sig = hmac.new(INHERIT_JWT_KEY.encode("ascii"),
                   signing_input.encode("ascii"), hashlib.sha256).digest()
    return signing_input + "." + _b64url(sig)


def _cause_parts(e):
    """例外から (メッセージ, HTTP ステータス, errorCode) を取り出す。
    SekaiApiError は status / body (復号済み dict) を持つ。"""
    message = str(e) if str(e) else repr(e)
    status = getattr(e, "status", None)
    body = getattr(e, "body", None)
    error_code = None
    if isinstance(body, dict):
        error_code = body.get("errorCode") or None
    return message, status, error_code


class SekaiApiError(Exception):
    """ゲーム API のエラー。status は HTTP ステータス。body は復号済みの中身 (あれば)。"""

    def __init__(self, message, status=None, body=None):
        super().__init__(message)
        self.status = status
        self.body = body


# ----------------------------------------------------------------------
# bot 検知・認証要求の判定 (v2.3.12)
# 2026-11-30 に実機で「不正アカウント対策のため、ご協力をお願いいたします。
# すべてのバケツを選択」という画像選択認証が表示された事象を受けた対策。
# ゲーム API 側が同じ趣旨の応答 (認証・チャレンジ要求) を返してきたら、
# 通常エラーとして読み飛ばしたりリトライしたりせず、フローを止めて
# 原因つきで通知する (失敗メッセージを空にしないルールの延長)。
# 判定はエラーパスでのみ使う。errorCode / errorMessage / 応答キーの中に
# 認証要求らしい語が含まれている場合だけを対象にし、既知の通常エラー
# (session_error / invalid_live / 条件未達 403 等) には一致しない。
# ----------------------------------------------------------------------
_DETECTION_TEXT_KEYWORDS = (
    "captcha", "recaptcha", "hcaptcha",
    "verification_required", "verify_required", "account_verification",
    "authentication_required", "additional_authentication",
    "challenge_required", "human_verification", "bot_detection",
    "suspicious_activity", "fraud_detection", "unauthorized_account",
    "不正アカウント", "画像認証", "本人確認", "追加認証", "認証が必要",
)
# 応答 dict のキー名にこれらが含まれていたら認証・チャレンジ要求とみなす。
_DETECTION_KEY_KEYWORDS = ("captcha", "challengeurl", "verificationurl",
                           "verifyurl", "authenticationurl")
# 7.1.0 のクライアントに実在する制裁系 errorCode (ClientErrorInfomation の
# 定数、V2312_APK.md §3)。認証チャレンジではないが、アカウントへの制裁を
# 示すため、通常エラーとして送り続けずフロー停止の対象にする。
# 部分一致ではなく errorCode の完全一致でのみ判定する (誤爆防止)。
_DETECTION_ERROR_CODES = frozenset(
    ("cheat", "login_ban", "cs_ban", "cs_inspecting"))


def _detection_reason(body):
    """エラーボディが bot 検知・認証要求らしい理由を返す。違えば None。
    body は復号済み dict か文字列 (CloudFront の HTML 等) を想定する。"""
    if isinstance(body, dict):
        error_code = body.get("errorCode")
        if isinstance(error_code, str) and error_code in _DETECTION_ERROR_CODES:
            return f"制裁系 errorCode '{error_code}'"
    texts = []
    if isinstance(body, dict):
        for key, value in body.items():
            key_l = str(key).lower()
            if any(k in key_l for k in _DETECTION_KEY_KEYWORDS):
                return f"応答に認証要求キー {key} が含まれている"
            if isinstance(value, str):
                texts.append(value)
            elif isinstance(value, dict):
                for sub in value.values():
                    if isinstance(sub, str):
                        texts.append(sub)
    elif isinstance(body, str):
        texts.append(body)
    elif isinstance(body, (bytes, bytearray)):
        texts.append(bytes(body[:500]).decode("utf-8", "replace"))
    for text in texts:
        low = text.lower()
        for kw in _DETECTION_TEXT_KEYWORDS:
            if kw in low or kw in text:
                return f"エラー内容に '{kw}' が含まれている"
    return None


class SekaiDetectionError(SekaiApiError):
    """bot 検知・認証要求と判断したエラー。フローは即停止する。"""


class SekaiCaptchaRequired(SekaiApiError):
    """AWS WAF CAPTCHA が必要 (HTTP 405 + x-amzn-waf-action: captcha/verify)。

    v2.3.13。SekaiDetectionError とは別物: こちらはユーザーがブラウザで
    画像認証を解けば続行できる。waf_action は応答ヘッダの値
    ("captcha" / "verify")。トークンが得られれば、呼んだリクエストを
    x-aws-waf-token 付きで 1 回だけ再送する (クライアント側で処理)。
    認証情報は文面に含めない。"""

    def __init__(self, message, waf_action=None, status=WAF_STATUS_CAPTCHA_REQUIRED,
                 page_html=None):
        super().__init__(message, status=status, body=None)
        self.waf_action = waf_action
        # 405 応答のボディ (WAF の Human Verification ページ HTML)。
        # 診断用に保持する (v2.3.14)。トークンや認証情報は含まない。
        self.page_html = page_html


class SekaiCaptchaBlocked(SekaiCaptchaRequired):
    """CAPTCHA ゲートで即停止するエラー (v2.3.20)。

    CAPTCHA_PRESENTATION_ENABLED が無効な間、ゲート対象の操作
    (新規登録・引き継ぎログイン) で SekaiCaptchaRequired が出たら、
    認証提示を行わずにこのエラーへ変換して即停止する。文面には
    「現在この操作は Bot から完了できない」旨と対象の操作名を含める。
    SekaiCaptchaRequired のサブクラスなので、is_captcha_error /
    is_detection_error 等の既存の判定は従来通り (captcha 扱い・
    検知扱いではない)。operation は対象操作名 ("新規登録" 等)。"""

    def __init__(self, message, operation=None, waf_action=None,
                 page_html=None):
        super().__init__(message, waf_action=waf_action, page_html=page_html)
        self.operation = operation


def _waf_captcha_action(headers):
    """応答ヘッダから WAF CAPTCHA のアクション値を返す。対象でなければ None。
    ヘッダ名・値とも大文字小文字を無視する (WafCaptchaUtility.IsCaptchaRequired
    と同じ判定: 405 は呼んだ側で確認する)。"""
    if not headers:
        return None
    value = None
    try:
        value = headers.get(WAF_ACTION_HEADER)
    except Exception:  # noqa: BLE001 - dict でないヘッダでも落とさない
        value = None
    if value is None:
        for key, val in dict(headers).items():
            if str(key).lower() == WAF_ACTION_HEADER:
                value = val
                break
    if isinstance(value, str) and value.strip().lower() in WAF_CAPTCHA_ACTIONS:
        return value.strip().lower()
    return None


def _captcha_required_error(action, context="", page_html=None):
    """SekaiCaptchaRequired を作る。理由と次にすべきことを文面に含める。"""
    msg = (f"AWS WAF の画像認証 (CAPTCHA) が必要になった "
           f"(HTTP 405, x-amzn-waf-action: {action})。{context}"
           "ブラウザで認証を解くとトークンが得られ、元の処理を 1 回だけ"
           "再試行して続行する。認証が制限時間内に完了しなかった場合は"
           "このエラーで止まる。")
    return SekaiCaptchaRequired(msg, waf_action=action, page_html=page_html)


def is_captcha_error(e):
    """例外が AWS WAF CAPTCHA 要求 (SekaiCaptchaRequired) かどうか。"""
    return isinstance(e, SekaiCaptchaRequired)


def _captcha_blocked_error(operation, original):
    """SekaiCaptchaBlocked を作る (v2.3.20)。提示を行わず即停止する
    理由を文面に含める。original は元の SekaiCaptchaRequired で、
    waf_action / page_html は引き継ぐ (認証情報は含めない)。"""
    action = getattr(original, "waf_action", None) or "captcha"
    msg = (f"{operation}がゲーム側の画像認証 (CAPTCHA) で止まった "
           f"(HTTP 405, x-amzn-waf-action: {action})。"
           "ゲーム側の画像認証 (CAPTCHA) の仕様により、現在この操作は "
           "Bot から完了できない。ブラウザで解いた認証トークンを Bot に "
           "渡す経路が無いため、認証の提示は行わず即停止した。"
           "保存済みログインでの代行・ライブ・ストーリー等の他の機能は "
           "影響しない。")
    return SekaiCaptchaBlocked(
        msg, operation=operation, waf_action=action,
        page_html=getattr(original, "page_html", None))


def rewrite_captcha_page(html, done_url):
    """公式 CAPTCHA ページの成功/失敗遷移先を Bot のコールバックに差し替える。

    公式ページは成功時に location.href = "myapp://captcha?token=" + token、
    失敗時に "myapp://captcha?error=" + ... へ遷移する (実物で確認)。
    その接頭辞だけを done_url + "?token=" / "?error=" に置換し、
    apiKey や SDK の読み込みは一切変えない。done_url は
    "https://.../captcha-done/<session_id>" 形を想定する。"""
    html = html.replace(CAPTCHA_CALLBACK_TOKEN_PREFIX, done_url + "?token=")
    html = html.replace(CAPTCHA_CALLBACK_ERROR_PREFIX, done_url + "?error=")
    return html


# 添付ファイル方式 (v2.3.16) の成功/失敗遷移先。CAPTCHA ページを Discord の
# 添付ファイル (captcha.html) として渡し、スマホのブラウザで直接開く経路では
# 中継サーバーにコールバックできないため、遷移先を「実在しないドメイン」に
# 向ける。.invalid は RFC 2606 で解決不能が保証されるため、ブラウザは
# エラーページになり、アドレスバーに ?token=... を含む完全な URL が残る。
# ユーザーはそのアドレス全体をコピーして「トークンを貼る」に貼る。
# トークンが実在サーバーへ送信されることもない。
# myapp:// のままでは、iOS Safari / Android Chrome とも未登録スキームの
# 遷移で警告ダイアログが出るだけでアドレスバーに URL が残らず、コピー
# できないため採用しない (選択理由の詳細は V2316_NOTES.md)。
CAPTCHA_FILE_DONE_URL = "https://captcha-done.invalid/done"


def rewrite_captcha_page_for_file(html):
    """添付ファイル (captcha.html) 用に公式 CAPTCHA ページを書き換える。

    成功/失敗遷移先を CAPTCHA_FILE_DONE_URL に差し替えるだけで、
    apiKey や SDK (jsapi.js) の読み込みは一切変えない
    (rewrite_captcha_page と同じ置換機構)。"""
    return rewrite_captcha_page(html, CAPTCHA_FILE_DONE_URL)


# 静的ホスティング方式 v6 (V2328) の早期スクリプト。ページ先頭
# (jsapi.js / challenge.js より前) に置き、2 つの仕事をする。
#
# 1) トークンの即時確保: 統合フロー (フロー B) が取得したトークンは
#    challenge.js が document.cookie へ `aws-waf-token=...` を
#    書き込む形で保存される (V2322 / V2328 で実コード確認)。
#    その setter をフックし、書かれた瞬間に値を sessionStorage
#    (キー wafAutoToken) へ退避する。書き込み自体は元の setter に
#    そのまま渡す (透過) ので SDK の動作は変えない。フックが
#    使えない環境向けに、250ms 間隔のポーリングでも document.cookie
#    を確認して退避する。退避先が sessionStorage なのは、ページが
#    リロードされても同じタブ内では残り、表示側が再読み込み直後に
#    即座にトークンを描画できるようにするため。
#
# 2) リロードループ対策: 実機ではページが再読み込みを繰り返し、
#    コピーボタンを押せなかった。発生源は challenge.js 末尾の
#    統合ブートストラップで、ゲート条件 (gokuProps あり /
#    window.CaptchaScript 未設定 / script の innerHTML に
#    "AwsWafIntegration" を含むものが無い / devo フラグ無し) を
#    満たすと checkForceRefresh → getToken (または
#    forceRefreshToken) の完了後に location.reload(true) を
#    無条件で呼ぶ (トークンが保存済みでもリロードする。
#    V2328 で実コード確認)。ユーザーの実機ページは gokuProps
#    埋め込み済みのテストページ (V2325) だったため毎回発火して
#    いた。通常の生成ページは gokuProps を埋め込まないので
#    ゲートは成立しないが、保険として、この早期スクリプト自体の
#    innerHTML に "AwsWafIntegration" の文字列を含ませておく:
#    ブートストラップはページ内の script の innerHTML にその
#    文字列があると「ホスト側が統合済み」と判断して自動実行
#    しない (実コードのゲート条件)。パズル側 (jsapi) からの
#    AwsWafIntegration.getToken() 呼び出しはブートストラップと
#    独立なので、トークン取得自体は妨げない。
#    なお Cookie の保存先ドメインは、ドメインリストが無い環境
#    では自ホスト名になる (domain=.<hostname>) ため、puratya
#    配置でも保存・読み戻しは成立する (V2328 で実コード確認)。
#    「公式ドメインに固定されて保存できていない」という仮説は
#    このビルドでは否定された。
CAPTCHA_STATIC_EARLY_HTML = """
<script>
(function () {
  // AwsWafIntegration (統合フロー) のトークン即時確保 (v6 / V2328)。
  // 上記の通り、この文字列が script 内にあること自体が
  // challenge.js の自動リロード抑止として働く。
  var INTEGRATION_NAME = "AwsWafIntegration";
  var SS_KEY = "wafAutoToken";
  function ltrim(s) {
    var i = 0;
    while (i < s.length) {
      var c = s.charAt(i);
      if (c !== " " && c !== "\\t") { break; }
      i++;
    }
    return s.substring(i);
  }
  function rtrim(s) {
    var i = s.length;
    while (i > 0) {
      var c = s.charAt(i - 1);
      if (c !== " " && c !== "\\t") { break; }
      i--;
    }
    return s.substring(0, i);
  }
  function parseWafToken(cookieStr) {
    // "aws-waf-token=<値>; expires=..." から値だけを取り出す。
    // 削除書き込み (空値 / 1970 年 expiry) は null。
    if (!cookieStr || typeof cookieStr !== "string") { return null; }
    var s = ltrim(cookieStr);
    var prefix = "aws-waf-token=";
    if (s.indexOf(prefix) !== 0) { return null; }
    if (s.indexOf("expires=Thu, 01 Jan 1970") !== -1) { return null; }
    var rest = s.substring(prefix.length);
    var semi = rest.indexOf(";");
    var v = rtrim((semi === -1) ? rest : rest.substring(0, semi));
    if (!v) { return null; }
    return v;
  }
  function captureValue(v) {
    if (!v) { return; }
    try {
      if (sessionStorage.getItem(SS_KEY) !== v) {
        sessionStorage.setItem(SS_KEY, v);
      }
    } catch (e) { /* 保存できなくてもページの動作は妨げない */ }
  }
  function captureFromCookieString(cookieStr) {
    captureValue(parseWafToken(cookieStr));
  }
  function readCookieToken() {
    var c = "";
    try { c = document.cookie || ""; } catch (e) { return; }
    var parts = c.split(";");
    for (var i = 0; i < parts.length; i++) {
      var part = ltrim(parts[i]);
      if (part.indexOf("aws-waf-token=") === 0) {
        captureValue(rtrim(part.substring("aws-waf-token=".length)));
      }
    }
  }
  window.__wafCaptureAutoToken = captureFromCookieString;
  window.__wafIntegrationName = INTEGRATION_NAME;
  // document.cookie の setter フック (透過: 元の setter に必ず渡す)
  try {
    var node = document, desc = null;
    while (node && !desc) {
      desc = Object.getOwnPropertyDescriptor(node, "cookie");
      if (!desc) { node = Object.getPrototypeOf(node); }
    }
    if (desc && desc.get && desc.set && desc.configurable) {
      var origGet = desc.get, origSet = desc.set;
      Object.defineProperty(document, "cookie", {
        configurable: true,
        get: function () { return origGet.call(document); },
        set: function (v) {
          try { captureFromCookieString(v); } catch (e) {}
          return origSet.call(document, v);
        }
      });
    }
  } catch (e) { /* フックできなくてもポーリングで拾う */ }
  // ポーリング (フックの保険 + 読み込み時点で既に Cookie が
  // ある場合の即時退避)。見つけたときだけ書き、消去はしない。
  readCookieToken();
  var tries = 0;
  var timer = setInterval(function () {
    tries++;
    readCookieToken();
    if (tries >= 480) { clearInterval(timer); }
  }, 250);
})();
</script>
"""


# 静的ホスティング方式 (v2.3.17) のトークン表示用 HTML/JS。
# 公式 CAPTCHA ページはセッション非依存の静的 HTML であることを実測で
# 確認した (異なる匿名 Cookie 2 回で取得したページがバイト単位で同一、
# probe_v2317_page)。そのため、遷移先をそのページ自身への相対遷移
# (?token= / ?error=) に書き換えたものを、MWS 等の公開 Web スペースに
# index.html として置いて配布できる。静的ホスティングからは Bot へ
# コールバックできないため、解題後の遷移で戻ってきた token をこの
# スクリプトが画面に大きく表示し、ユーザーがコピーして Discord の
# 「トークンを貼る」に貼る (captcha_relay.extract_waf_token で抽出可能)。
# トークンは sessionStorage にも退避する: 遷移後の再読み込みで SDK の
# 読み込みに失敗して ?error= へ飛ばされても、退避したトークンを
# 表示できるようにするため (アドレスバー方式も手順に残す)。
CAPTCHA_STATIC_DISPLAY_HTML = """
<div id="waf-token-box" style="display:none; margin: 16px auto; max-width: 640px; text-align: left;">
  <p style="font-weight: bold; font-size: 1.1em;">✅ 認証が解けました。下の文字列 (トークン) をコピーして、Discord の「トークンを貼る」ボタンに貼ってください。</p>
  <textarea id="waf-token-value" readonly rows="4" style="width: 100%; box-sizing: border-box; font-size: 13px; word-break: break-all;"></textarea>
  <p><button id="waf-token-copy" type="button" style="font-size: 1em; padding: 8px 16px;">トークンをコピー</button>
  <span id="waf-token-copied" style="display:none;">コピーしました</span></p>
  <p style="color: #666; font-size: 0.9em;">うまくいかない場合は、このページのアドレスバーに表示されているアドレス全体 (?token=... を含む) をコピーして貼っても進められます。</p>
</div>
<div id="waf-auto-token-box" style="display:none; margin: 16px auto; max-width: 640px; text-align: left; cursor: pointer; border: 2px solid #4caf50; border-radius: 8px; padding: 12px;">
  <p style="font-weight: bold; font-size: 1.1em;">🔑 自動で取得できたトークン</p>
  <p>パズルを解く前に、裏側の自動処理 (統合フロー) でトークンが取得できました。下の文字列 (トークン) をコピーして、Discord の「トークンを貼る」ボタンに貼ってください。パズルを解く必要はありません。<strong>この枠全体をタップしてもコピーできます。</strong></p>
  <textarea id="waf-auto-token-value" readonly rows="4" style="width: 100%; box-sizing: border-box; font-size: 13px; word-break: break-all;"></textarea>
  <p><button id="waf-auto-token-copy" type="button" style="font-size: 1.15em; padding: 14px 20px; width: 100%; box-sizing: border-box;">トークンをコピー</button>
  <span id="waf-auto-token-copied" style="display:none;">コピーしました</span></p>
</div>
<div id="waf-error-box" style="display:none; margin: 16px auto; max-width: 640px; text-align: left;">
  <p style="font-weight: bold;">⚠️ 認証でエラーが発生しました。</p>
  <p id="waf-error-value" style="word-break: break-all;"></p>
  <p id="waf-verify-status" style="word-break: break-all; font-weight: bold;"></p>
  <p id="waf-verify-fields" style="word-break: break-all; font-size: 0.9em;"></p>
  <p id="waf-fetch-log" style="word-break: break-all; font-size: 0.9em;"></p>
  <p id="waf-flowb-status" style="word-break: break-all; font-size: 0.9em;"></p>
  <p id="waf-verify-fix" style="word-break: break-all; font-weight: bold;"></p>
  <details id="waf-verify-body-details" style="display:none; margin-top: 8px;">
    <summary>verify リクエストボディ全文 (診断用・タップで開く)</summary>
    <textarea id="waf-verify-body" readonly rows="8" style="width: 100%; box-sizing: border-box; font-size: 11px; word-break: break-all;"></textarea>
    <p><button id="waf-verify-body-copy" type="button">ボディ全文をコピー</button>
    <span id="waf-verify-body-copied" style="display:none;">コピーしました</span></p>
  </details>
  <p>Discord に戻って、もう一度リンクを開き直してください。その際、この「verify HTTP ステータス」の数字と message の文言、「verify 送信フィールド」と「goku_props 補正」の内容も一緒に教えてください。うまくいかない場合は上の「verify リクエストボディ全文」をコピーして共有してください。</p>
</div>
<p id="waf-howto" style="max-width: 640px; margin: 16px auto; text-align: left; color: #444;">手順: 表示される画像認証を解いてください。解けると、このページに文字列 (トークン) が表示されます。その文字列をコピーして、Discord の「トークンを貼る」ボタンに貼ると処理が進みます。</p>
<script>
(function () {
  function qs(name) {
    var m = new RegExp("[?&]" + name + "=([^&]*)").exec(location.search);
    return m ? decodeURIComponent(m[1].replace(/\\+/g, " ")) : null;
  }
  var token = qs("token");
  var error = qs("error");
  function ssGet(key, fallback) {
    try {
      var v = sessionStorage.getItem(key);
      return v ? JSON.parse(v) : fallback;
    } catch (e) { return fallback; }
  }
  function renderVerifyStatus() {
    var el = document.getElementById("waf-verify-status");
    if (el) {
      var vlog = ssGet("wafVerifyLog", []);
      if (!vlog.length) { el.textContent = ""; }
      else {
        var last = vlog[vlog.length - 1];
        var line = "verify HTTP ステータス: " + last.status +
          " / message: " +
          (last.message ? last.message : "(本文なし・読めず)");
        if (vlog.length > 1) {
          var sts = [];
          for (var i = 0; i < vlog.length; i++) {
            sts.push(vlog[i].status);
          }
          line += " (試行 " + vlog.length + " 回: " +
            sts.join(", ") + ")";
        }
        el.textContent = line;
      }
    }
    var fel = document.getElementById("waf-verify-fields");
    if (fel) {
      var fields = "";
      try { fields = sessionStorage.getItem("wafVerifyFields") || ""; }
      catch (e) { fields = ""; }
      fel.textContent = fields
        ? ("verify 送信フィールド: " + fields) : "";
    }
    var lel = document.getElementById("waf-fetch-log");
    if (lel) {
      var flog = ssGet("wafFetchLog", []);
      lel.textContent = flog.length
        ? ("AWS への送信記録 (順番どおり): " + flog.join(" → "))
        : "";
    }
    var bel = document.getElementById("waf-flowb-status");
    if (bel) {
      var blog = ssGet("wafFlowBLog", []);
      if (!blog.length) {
        bel.textContent =
          "統合フロー: まだ応答が記録されていません (未確定)";
      } else {
        var foundEp = "";
        for (var bi = 0; bi < blog.length; bi++) {
          if (blog[bi] && blog[bi].hasToken === true) {
            foundEp = blog[bi].endpoint || "";
          }
        }
        if (foundEp) {
          bel.textContent = "統合フロー: token 取得あり (" +
            foundEp + " の応答に token が含まれていました)";
        } else {
          bel.textContent = "統合フロー: token 取得なし " +
            "(記録された応答 " + blog.length +
            " 件に token は含まれていませんでした・未確定)";
        }
      }
    }
    var xel = document.getElementById("waf-verify-fix");
    if (xel) {
      var fixText = "";
      try { fixText = sessionStorage.getItem("wafVerifyFix") || ""; }
      catch (e) { fixText = ""; }
      xel.textContent = fixText;
    }
    var bdet = document.getElementById("waf-verify-body-details");
    var barea = document.getElementById("waf-verify-body");
    if (bdet && barea) {
      var bodies = ssGet("wafVerifyBody", []);
      if (bodies.length) {
        var bparts = [];
        for (var j = 0; j < bodies.length; j++) {
          bparts.push("--- 試行 " + (j + 1) + " ---\\n" + bodies[j]);
        }
        barea.value = bparts.join("\\n\\n");
        bdet.style.display = "block";
      } else {
        bdet.style.display = "none";
      }
    }
  }
  window.__wafRenderVerifyStatus = renderVerifyStatus;
  try {
    if (token) { sessionStorage.setItem("wafCaptchaToken", token); }
    else { token = sessionStorage.getItem("wafCaptchaToken"); }
  } catch (e) { /* sessionStorage が使えない環境では URL の表示のみ */ }
  function show() {
    if (token) {
      var box = document.getElementById("waf-token-box");
      var area = document.getElementById("waf-token-value");
      if (box && area) {
        area.value = token;
        document.body.insertBefore(box, document.body.firstChild);
        box.style.display = "block";
        var cap = document.getElementById("captcha");
        if (cap) { cap.style.display = "none"; }
        var title = document.getElementById("title");
        if (title) { title.style.display = "none"; }
        var howto = document.getElementById("waf-howto");
        if (howto) { howto.style.display = "none"; }
        var btn = document.getElementById("waf-token-copy");
        if (btn) {
          btn.addEventListener("click", function () {
            area.select();
            var done = function () {
              document.getElementById("waf-token-copied").style.display = "inline";
            };
            if (navigator.clipboard && navigator.clipboard.writeText) {
              navigator.clipboard.writeText(area.value).then(done, function () {
                document.execCommand("copy"); done();
              });
            } else {
              document.execCommand("copy"); done();
            }
          });
        }
      }
    } else if (error) {
      var ebox = document.getElementById("waf-error-box");
      var ev = document.getElementById("waf-error-value");
      if (ebox && ev) { ev.textContent = error; ebox.style.display = "block"; }
      renderVerifyStatus();
    }
  }
  var bodyCopyBtn = document.getElementById("waf-verify-body-copy");
  if (bodyCopyBtn) {
    bodyCopyBtn.addEventListener("click", function () {
      var area = document.getElementById("waf-verify-body");
      if (!area) { return; }
      area.select();
      var done = function () {
        var s = document.getElementById("waf-verify-body-copied");
        if (s) { s.style.display = "inline"; }
      };
      if (navigator.clipboard && navigator.clipboard.writeText) {
        navigator.clipboard.writeText(area.value).then(done, function () {
          document.execCommand("copy"); done();
        });
      } else {
        document.execCommand("copy"); done();
      }
    });
  }
  // フロー B (統合フロー、V2322 解析) が裏側でトークンを取得すると、
  // document.cookie に aws-waf-token としてページのドメインへ保存
  // される (成功時のみ書かれる)。保存されたらパズルとは別枠の
  // ボックスに全文を表示する。HttpOnly で付いていたら読めない
  // ので、その場合は何も出ない (従来通りパズル経路で進める)。
  // v6 (V2328) では、早期スクリプトが退避した sessionStorage の
  // トークンを最優先で読み、再読み込み直後でも即座に表示する。
  function decodeTokenValue(v) {
    if (!v) { return null; }
    try { v = decodeURIComponent(v); } catch (e) { /* そのまま使う */ }
    return v || null;
  }
  function readWafCookieToken() {
    var c = "";
    try { c = document.cookie || ""; } catch (e) { return null; }
    var parts = c.split(";");
    for (var i = 0; i < parts.length; i++) {
      var part = parts[i].trim();
      var eq = part.indexOf("=");
      if (eq === -1) { continue; }
      if (part.substring(0, eq) !== "aws-waf-token") { continue; }
      var v = part.substring(eq + 1);
      if (!v) { return null; }
      return decodeTokenValue(v);
    }
    return null;
  }
  // v6 (V2328): ページ先頭の早期スクリプトが Cookie 書き込みの
  // 瞬間に退避したトークン (sessionStorage の wafAutoToken) を
  // 読む。リロードを跨いで残るため、再読み込み直後の描画でも
  // SDK の読み込みを待たずに即座に表示できる。
  function readCapturedAutoToken() {
    var v = null;
    try { v = sessionStorage.getItem("wafAutoToken"); }
    catch (e) { v = null; }
    return decodeTokenValue(v);
  }
  var autoTokenShown = false;
  function checkAutoToken() {
    if (autoTokenShown) { return true; }
    var t = readCapturedAutoToken();
    if (!t) {
      t = readWafCookieToken();
      if (t) {
        // Cookie で見つけた場合も退避しておく (以降のリロードで
        // 即座に表示できるように)。
        try { sessionStorage.setItem("wafAutoToken", t); }
        catch (e) { /* 保存できなくても表示は続ける */ }
      }
    }
    if (!t) { return false; }
    autoTokenShown = true;
    var box = document.getElementById("waf-auto-token-box");
    var area = document.getElementById("waf-auto-token-value");
    if (box && area) {
      area.value = t;
      document.body.insertBefore(box, document.body.firstChild);
      box.style.display = "block";
      var cap = document.getElementById("captcha");
      if (cap) { cap.style.display = "none"; }
      var title = document.getElementById("title");
      if (title) { title.style.display = "none"; }
      var howto = document.getElementById("waf-howto");
      if (howto) { howto.style.display = "none"; }
    }
    return true;
  }
  // v6 (V2328): コピーはボタンだけでなくボックス全体のタップ
  // でも行う。ページがリロードされやすい環境でも、表示直後の
  // 大きな面のどこかを押せばコピーできるようにするため。
  function copyAutoToken() {
    var area = document.getElementById("waf-auto-token-value");
    if (!area || !area.value) { return; }
    try { area.select(); } catch (e) {}
    var done = function () {
      var s = document.getElementById("waf-auto-token-copied");
      if (s) { s.style.display = "inline"; }
    };
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(area.value).then(done, function () {
        try { document.execCommand("copy"); } catch (e) {}
        done();
      });
    } else {
      try { document.execCommand("copy"); } catch (e) {}
      done();
    }
  }
  var autoCopyBtn = document.getElementById("waf-auto-token-copy");
  if (autoCopyBtn) {
    autoCopyBtn.addEventListener("click", copyAutoToken);
  }
  var autoBox = document.getElementById("waf-auto-token-box");
  if (autoBox) {
    autoBox.addEventListener("click", function (ev) {
      // テキストエリア自体のタップは手動選択のために残す
      var area = document.getElementById("waf-auto-token-value");
      if (area && ev && ev.target === area) { return; }
      copyAutoToken();
    });
  }
  // このスクリプトの実行時点 (load 相当) で 1 回確認し、無ければ
  // 1 秒間隔で最大 120 回まで確認する。見つかったら止める。
  if (!checkAutoToken()) {
    var autoTries = 0;
    var autoTimer = setInterval(function () {
      autoTries++;
      if (checkAutoToken() || autoTries >= 120) {
        clearInterval(autoTimer);
      }
    }, 1000);
  }
  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", show);
  } else { show(); }
  window.addEventListener("load", show);
})();
</script>
"""


# 計装版 (ページ単体更新、V2319 で導入し V2320 で強化): AWS WAF への
# 送信の実像をユーザーに見える形で出すための fetch ラップ。SDK
# (jsapi.js) は /verify が 200 以外を返し続けると固定文言
# "Network error" しか表示しない。V2319 の計装で実ステータスが
# 400 (試行 6 回全て 400) と判明し、クラウドブラウザ (Chromium)
# でも同じ 400 が再現したため、ドメイン判定 (403) ではなく
# ペイロードが弾かれていることが確定した (V2320)。400 の内訳は
# 応答 JSON の message でしか分からず、どの段階で何が返っているか
# (/inputs /voucher が先に失敗していないか) と、verify に実際に
# 送られたフィールドの過不足も要るため、V2320 では:
# - 記録対象を awswaf.com への全 fetch に広げ、エンドポイント名 +
#   ステータスを試行順に記録する (wafFetchLog)。
# - /verify の応答は clone して本文を読み、JSON の message
#   (無ければ本文冒頭) をステータスと一緒に記録する
#   (wafVerifyLog)。SDK 本体の読み取りには干渉しない
#   (clone は SDK のハンドラより先に作り、消費は clone 側のみ)。
# - /verify のリクエストボディについて、jsapi.js の実コードで
#   verify ボディに含まれるフィールド (state / key / hmac_tag /
#   client_solution / metrics / metrics.solve_time_millis /
#   goku_props / api_key / locale、V2318_VERIFY_DIAGNOSIS §2) と
#   突き合わせ、各フィールドが「あり / 空 (null・空文字等) /
#   欠落」のどれかを記録する (wafVerifyFields)。値そのものは
#   記録しない。goku_props は公式ページでも null が正規の形。
# 記録は sessionStorage に残す: エラー時は ?error= へ遷移して
# ページが再読み込みされるため、メモリ上の記録では再読み込み後に
# 表示できない。成功時 (トークン表示) の邪魔はしない (表示先は
# エラー表示エリア内だけ)。
# V2321 では計装に「補正」と「全文持ち帰り」を足した:
# - ユーザー実機の結果は verify 400 / message "Bad request"
#   (フィールド検証の文言とは別の後段エラー) で、送信フィールドは
#   goku_props だけが「欠落」だった。公式フローでは goku_props は
#   「null でキーあり」が正規の形のため、/verify の JSON ボディで
#   goku_props キーが欠落している場合のみ null を追加して再送する
#   (handleVerify / fixGokuProps)。他のフィールド・他のリクエスト
#   には一切触らない。補正したかどうかは wafVerifyFix に記録して
#   エラー表示に出す。
# - 実際に送信した /verify のリクエストボディ全文 (補正後) を
#   wafVerifyBody に保存し、エラー表示エリアの details 内の
#   テキストエリアに出す (コピーして共有できる形)。これでも
#   400 が続く場合は全文を持ち帰って解析する。
# V2323 ではフロー B (統合フロー、V2322 解析) の観測を足した:
# ページ内には画像パズル (フロー A) とは別に、challenge.js の
# AwsWafIntegration が読み込み時に自動実行する統合フロー
# (フロー B: /inputs → 自動ソルバ → /verify または /mp_verify)
# が同居している。フロー B が完走するとトークンが document.cookie
# に aws-waf-token として保存される (成功時のみ)。そこで:
# - /mp_verify / /verify / /voucher の応答について、JSON に
#   token キーが含まれていたかどうかだけを wafFlowBLog に記録
#   する (値そのものは記録しない)。エラー表示に「統合フロー:
#   token 取得あり/なし」を出す。
# - 表示側 (CAPTCHA_STATIC_DISPLAY_HTML) は document.cookie を
#   定期確認し、aws-waf-token が見つかったらパズルとは別枠の
#   ボックスにトークン全文を表示する。HttpOnly の場合は読め
#   ないので何も出ない。
CAPTCHA_STATIC_INSTRUMENT_HTML = """
<script>
(function () {
  var KEYS = ["wafFetchLog", "wafVerifyLog", "wafVerifyFields",
              "wafVerifyFix", "wafVerifyBody", "wafFlowBLog",
              "wafVerifyStatuses"];
  try {
    if (!/[?&](token|error)=/.test(location.search)) {
      for (var k = 0; k < KEYS.length; k++) {
        sessionStorage.removeItem(KEYS[k]);
      }
    }
  } catch (e) { /* sessionStorage が使えない環境では記録しない */ }
  if (!window.fetch || window.__wafVerifyFetchWrapped) { return; }
  window.__wafVerifyFetchWrapped = true;
  var origFetch = window.fetch;
  var EXPECTED_FIELDS = ["state", "key", "hmac_tag", "client_solution",
                         "metrics", "goku_props", "api_key", "locale"];
  function ssArr(key) {
    try {
      var v = JSON.parse(sessionStorage.getItem(key) || "[]");
      return (v && typeof v.length === "number") ? v : [];
    } catch (e) { return []; }
  }
  function ssSave(key, value) {
    try { sessionStorage.setItem(key, JSON.stringify(value)); }
    catch (e) { /* 記録できなくても認証の動作は妨げない */ }
  }
  function notify() {
    if (window.__wafRenderVerifyStatus) {
      try { window.__wafRenderVerifyStatus(); } catch (e) {}
    }
  }
  function recordFetch(entry) {
    var arr = ssArr("wafFetchLog");
    arr.push(entry);
    if (arr.length > 30) { arr = arr.slice(arr.length - 30); }
    ssSave("wafFetchLog", arr);
    notify();
  }
  function recordVerify(status, message) {
    recordFetch("verify: " + status);
    var arr = ssArr("wafVerifyLog");
    arr.push({status: String(status),
              message: message ? String(message) : ""});
    if (arr.length > 10) { arr = arr.slice(arr.length - 10); }
    ssSave("wafVerifyLog", arr);
    notify();
  }
  function fieldState(obj, name) {
    if (!obj || typeof obj !== "object" || !(name in obj)) {
      return "欠落";
    }
    var v = obj[name];
    if (v === undefined) { return "空(undefined)"; }
    if (v === null) { return "空(null)"; }
    if (typeof v === "string" && v.length === 0) { return "空(空文字)"; }
    if (Object.prototype.toString.call(v) === "[object Array]" &&
        v.length === 0) { return "空(空配列)"; }
    if (typeof v === "object" && Object.keys(v).length === 0) {
      return "空(空オブジェクト)";
    }
    return "あり";
  }
  function describeBodyObject(obj) {
    var parts = [];
    for (var i = 0; i < EXPECTED_FIELDS.length; i++) {
      var name = EXPECTED_FIELDS[i];
      parts.push(name + "=" + fieldState(obj, name));
      if (name === "metrics") {
        var m = obj ? obj.metrics : null;
        parts.push("metrics.solve_time_millis=" +
          ((m && typeof m === "object")
            ? fieldState(m, "solve_time_millis") : "欠落"));
      }
    }
    return parts.join(", ");
  }
  function describeBody(body) {
    if (body === undefined || body === null) { return "ボディなし"; }
    if (typeof body === "string") {
      try { return describeBodyObject(JSON.parse(body)); }
      catch (e) {
        return "JSON として読めない文字列 (長さ " + body.length + ")";
      }
    }
    return "未対応の形式のボディ (" +
      Object.prototype.toString.call(body) + ")";
  }
  function recordVerifyFields(text) {
    try { sessionStorage.setItem("wafVerifyFields", text); }
    catch (e) { /* 記録できなくても認証の動作は妨げない */ }
    notify();
  }
  function captureVerifyFields(input, init) {
    try {
      if (init && typeof init === "object" && "body" in init) {
        recordVerifyFields(describeBody(init.body));
        return;
      }
      if (input && typeof input === "object" &&
          typeof input.clone === "function") {
        input.clone().text().then(function (text) {
          var desc;
          try { desc = describeBodyObject(JSON.parse(text)); }
          catch (e) {
            desc = "JSON として読めない文字列 (長さ " +
              text.length + ")";
          }
          recordVerifyFields(desc);
        }, function () { /* 読めなければ記録しない */ });
      }
    } catch (e) { /* 記録できなくても認証の動作は妨げない */ }
  }
  function recordVerifyFix(state) {
    try { sessionStorage.setItem("wafVerifyFix", state); }
    catch (e) { /* 記録できなくても認証の動作は妨げない */ }
    notify();
  }
  function recordVerifyBody(text) {
    // 実際に送信した /verify のリクエストボディ全文 (補正後) を
    // 残す。400 が続く場合に全文を持ち帰って解析するため。
    var arr = ssArr("wafVerifyBody");
    arr.push(String(text));
    if (arr.length > 5) { arr = arr.slice(arr.length - 5); }
    ssSave("wafVerifyBody", arr);
    notify();
  }
  function recordFlowB(endpoint, status, hasToken) {
    // フロー B (統合フロー) の応答に token キーが含まれていたかを
    // 記録する (V2323)。**値そのものは記録しない** (有無だけ)。
    // hasToken: true = 含まれていた / false = 含まれていなかった /
    // null = 判定できなかった (JSON として読めなかった等)。
    var arr = ssArr("wafFlowBLog");
    arr.push({endpoint: String(endpoint), status: String(status),
              hasToken: hasToken});
    if (arr.length > 10) { arr = arr.slice(arr.length - 10); }
    ssSave("wafFlowBLog", arr);
    notify();
  }
  function hasTokenKey(text) {
    // 応答 JSON に token キーがあるかだけを返す (値は見ない)。
    if (!text) { return null; }
    var obj;
    try { obj = JSON.parse(text); }
    catch (e) { return null; }
    if (!obj || typeof obj !== "object") { return null; }
    return ("token" in obj) ? true : false;
  }
  function captureFlowB(endpoint, resp) {
    // mp_verify / voucher の応答を clone で読み、token キーの
    // 有無だけを記録する。SDK 本体の読み取りには干渉しない
    // (clone は SDK のハンドラより先に作り、消費は clone 側のみ)。
    var done = false;
    var finish = function (hasToken) {
      if (done) { return; }
      done = true;
      recordFlowB(endpoint, resp.status, hasToken);
    };
    try {
      resp.clone().text().then(function (text) {
        finish(hasTokenKey(text));
      }, function () { finish(null); });
    } catch (e) { finish(null); }
    // clone の読み取りが万一終わらない場合の保険 (記録だけの問題)。
    setTimeout(function () { finish(null); }, 3000);
  }
  function fixGokuProps(text) {
    // 公式フローでは goku_props は「null でキーあり」が正規の形
    // (公式ページの renderCaptcha オプションに key/iv/context が
    // 無いため、SDK は goku_props: null を送る)。キー自体が欠落
    // している場合のみ null を追加して公式フローの形式に揃える。
    // 他のフィールドには一切触らない。戻り値は {text, state} で、
    // state は「補正した/しなかった」をユーザーに見せる文言。
    var notJson = {
      text: text,
      state: "goku_props の補正なし " +
        "(ボディが JSON オブジェクトとして読めませんでした)" };
    var obj;
    try { obj = JSON.parse(text); }
    catch (e) { return notJson; }
    if (!obj || typeof obj !== "object" ||
        Object.prototype.toString.call(obj) !== "[object Object]") {
      return notJson;
    }
    if ("goku_props" in obj) {
      return { text: text,
               state: "goku_props の補正なし " +
                 "(最初から含まれていました)" };
    }
    obj.goku_props = null;
    return { text: JSON.stringify(obj),
             state: "goku_props を補正しました " +
               "(欠落していたため null を追加して送信)" };
  }
  function attachRecording(promise) {
    // /verify 専用: 応答 (ステータス + message) と reject を記録
    // する。応答本文を読むのは clone 側だけで、SDK 本体の読み
    // 取りには干渉しない。
    return promise.then(function (resp) {
      var done = false;
      var finish = function (message, hasToken) {
        if (done) { return; }
        done = true;
        recordVerify(resp.status, message);
        // フロー B は /verify (JSON) を使うこともあるため、
        // token キーの有無も併せて記録する (V2323、値は見ない)。
        recordFlowB("verify", resp.status, hasToken);
      };
      try {
        resp.clone().text().then(function (text) {
          finish(extractMessage(text), hasTokenKey(text));
        }, function () { finish("", null); });
      } catch (e) { finish("", null); }
      // clone の読み取りが万一終わらない場合の保険。記録だけの
      // 問題で、SDK への応答の返却は遅らせない。
      setTimeout(function () { finish("", null); }, 3000);
      return resp;
    }, function (err) {
      var label = "通信エラー (" +
        (err && err.message ? err.message : String(err)) + ")";
      recordVerify(label, "");
      recordFlowB("verify", label, null);
      throw err;
    });
  }
  function callOrig(self, input, init) {
    if (init === undefined) { return origFetch.call(self, input); }
    return origFetch.call(self, input, init);
  }
  function handleVerify(input, init, self) {
    // フィールド内訳の記録 (従来通り、値そのものは記録しない)
    captureVerifyFields(input, init);
    if (init && typeof init === "object" &&
        typeof init.body === "string") {
      var r = fixGokuProps(init.body);
      recordVerifyFix(r.state);
      recordVerifyBody(r.text);
      if (r.text !== init.body) {
        var newInit = {};
        for (var k in init) {
          if (Object.prototype.hasOwnProperty.call(init, k)) {
            newInit[k] = init[k];
          }
        }
        newInit.body = r.text;
        return attachRecording(origFetch.call(self, input, newInit));
      }
      return attachRecording(callOrig(self, input, init));
    }
    if (input && typeof input === "object" &&
        typeof input.clone === "function" &&
        !(init && typeof init === "object" && "body" in init)) {
      // Request オブジェクト形式: ボディを読んでから補正を判定
      // する (読むのは clone 側で、本体はまだ消費されていない)。
      return input.clone().text().then(function (text) {
        var r2 = fixGokuProps(text);
        recordVerifyFix(r2.state);
        recordVerifyBody(r2.text);
        if (r2.text !== text) {
          try {
            var newReq = new Request(input, { body: r2.text });
            return attachRecording(origFetch.call(self, newReq));
          } catch (e) { /* 作り直せなければ元のまま送る */ }
        }
        return attachRecording(callOrig(self, input, init));
      }, function () {
        return attachRecording(callOrig(self, input, init));
      });
    }
    return attachRecording(callOrig(self, input, init));
  }
  function endpointName(url) {
    var path = url.split("?")[0].split("#")[0];
    var segs = path.split("/");
    for (var i = segs.length - 1; i >= 0; i--) {
      if (segs[i]) { return segs[i]; }
    }
    return "(unknown)";
  }
  function extractMessage(text) {
    if (!text) { return ""; }
    try {
      var obj = JSON.parse(text);
      if (obj && typeof obj.message === "string" && obj.message) {
        return obj.message.slice(0, 200);
      }
    } catch (e) { /* JSON でなければ本文冒頭を使う */ }
    return text.slice(0, 200);
  }
  window.fetch = function (input, init) {
    var url = "";
    try {
      url = (typeof input === "string") ? input
        : (input && input.url) ? input.url : String(input);
    } catch (e) { url = ""; }
    var endpoint = "";
    if (url.indexOf("awswaf.com") !== -1) {
      endpoint = endpointName(url);
    }
    if (endpoint === "verify") {
      // /verify はボディの補正判定 (goku_props) が要るため、
      // 送信前に横取りして handleVerify に任せる。
      return handleVerify(input, init, this);
    }
    var result = origFetch.apply(this, arguments);
    if (url.indexOf("awswaf.com") === -1) { return result; }
    return result.then(function (resp) {
      recordFetch(endpoint + ": " + resp.status);
      if (endpoint === "mp_verify" || endpoint === "voucher") {
        captureFlowB(endpoint, resp);
      }
      return resp;
    }, function (err) {
      var label = "通信エラー (" +
        (err && err.message ? err.message : String(err)) + ")";
      recordFetch(endpoint + ": " + label);
      if (endpoint === "mp_verify" || endpoint === "voucher") {
        recordFlowB(endpoint, label, null);
      }
      throw err;
    });
  };
})();
</script>
"""


# Referer 復活の試行 (計装版、V2319)。MWS (Cloudflare) がページ応答に
# referrer-policy: no-referrer を付けるため、ページからの fetch では
# Referer が送られていない。/verify が Referer をドメイン判定に
# 使っている場合はこれで通る可能性がある。配信側ヘッダが meta より
# 優先される場合は効かないが、無害な試行として入れる
# (V2318_VERIFY_DIAGNOSIS §5-1 / §7-2)。
CAPTCHA_REFERRER_META = (
    '<meta name="referrer" content="strict-origin-when-cross-origin">')


def _insert_referrer_meta(page):
    """ページ先頭に Referer ポリシーの meta を入れる。

    <head> があればその直後、無ければ doctype の直後 (公式ページは
    <head> を持たず doctype の後に meta / script が並ぶ形) に入れる。
    それも無ければ先頭に置く。"""
    lower = page.lower()
    idx = lower.find("<head")
    if idx != -1:
        gt = page.find(">", idx)
        if gt != -1:
            return page[:gt + 1] + "\n" + CAPTCHA_REFERRER_META + page[gt + 1:]
    if lower.startswith("<!doctype"):
        gt = page.find(">")
        if gt != -1:
            return page[:gt + 1] + "\n" + CAPTCHA_REFERRER_META + page[gt + 1:]
    return CAPTCHA_REFERRER_META + "\n" + page


def _insert_early_script(page):
    """ページ先頭 (Referer meta の直後) に v6 早期スクリプトを入れる。

    早期スクリプトは jsapi.js / challenge.js より前に実行される
    必要があるため、公式ページ自身の script 群より前に置く。
    Referer meta が見つからなければページ先頭に置く。"""
    idx = page.find(CAPTCHA_REFERRER_META)
    if idx != -1:
        end = idx + len(CAPTCHA_REFERRER_META)
        return page[:end] + "\n" + CAPTCHA_STATIC_EARLY_HTML + page[end:]
    return CAPTCHA_STATIC_EARLY_HTML + "\n" + page


def build_captcha_static_page(html):
    """静的ホスティング配布用 index.html を生成する (v2.3.17、計装は V2319/V2320)。

    公式 CAPTCHA ページ (セッション非依存であることを実測済み) の
    成功/失敗遷移先を、そのページ自身への相対遷移 (?token= / ?error=)
    に書き換え、トークン表示用の HTML/JS (CAPTCHA_STATIC_DISPLAY_HTML)
    を末尾に追加する。apiKey や SDK (jsapi.js) の読み込みは一切変えない。
    MWS 等の公開 Web スペースに index.html として配置して使う。
    V2319 の計装: Referer ポリシーの meta を先頭に入れ、/verify の
    HTTP ステータスを記録・表示する fetch ラップ
    (CAPTCHA_STATIC_INSTRUMENT_HTML) を表示用 HTML の前に追加する。
    V2320 で計装を強化: 記録対象を awswaf.com への全 fetch に広げ、
    /verify は応答 message とリクエストボディのフィールド内訳
    (あり / 空 / 欠落) も記録・表示する。
    V2321 で /verify ボディの自動補正 (goku_props 欠落時のみ
    null を追加) と、送信ボディ全文の保存・表示を追加した。
    V2323 でフロー B (統合フロー) の観測を追加: /mp_verify /
    /verify / /voucher の応答の token キー有無を記録し、
    document.cookie の aws-waf-token を定期確認して見つかれば
    パズルとは別枠にトークン全文を表示する。
    V2328 で v6 早期スクリプト (CAPTCHA_STATIC_EARLY_HTML) を
    ページ先頭に追加: document.cookie の setter をフックして
    aws-waf-token を書かれた瞬間に sessionStorage へ退避し、
    表示側はそれを最優先で読んで再読み込み直後でも即座に表示
    する。併せて、早期スクリプトの innerHTML に
    "AwsWafIntegration" を含ませることで challenge.js の統合
    ブートストラップ (取得後に無条件で location.reload する
    処理) の自動実行を抑止する (詳細は V2328_PAGE_V6.md)。"""
    page = rewrite_captcha_page(html, "")
    page = _insert_referrer_meta(page)
    page = _insert_early_script(page)
    return page + CAPTCHA_STATIC_INSTRUMENT_HTML + CAPTCHA_STATIC_DISPLAY_HTML


def fetch_captcha_page_html(cookie, session=None, timeout=DEFAULT_TIMEOUT):
    """公式 CAPTCHA ページの HTML を署名付き Cookie で取得する。

    ページはゲーム API ドメイン上の静的 HTML で、署名付き Cookie が
    無いと CloudFront が 403 を返す (実測)。cookie は Cookie ヘッダ値。
    戻り値は HTML 文字列。失敗は SekaiApiError。"""
    if not cookie:
        raise SekaiApiError("CAPTCHA ページの取得には署名付き Cookie が必要")
    sess = session if session is not None else requests.Session()
    try:
        resp = sess.request(
            "GET", CAPTCHA_PAGE_URL,
            headers={"Cookie": cookie, "User-Agent": USER_AGENT},
            timeout=timeout)
    except requests.RequestException as e:
        raise SekaiApiError(f"通信エラー (GET CAPTCHA ページ): {e!r}") from e
    if resp.status_code != 200:
        raise SekaiApiError(
            f"CAPTCHA ページの取得に失敗: HTTP {resp.status_code}"
            " (署名付き Cookie が切れている見込み)",
            status=resp.status_code)
    return resp.text


def is_detection_error(e):
    """例外が bot 検知・認証要求らしいエラーかどうか。
    SekaiDetectionError は常に True。通常の SekaiApiError はボディを
    見て判定する。それ以外の例外は False。
    SekaiCaptchaRequired (AWS WAF CAPTCHA、v2.3.13) はユーザーが解けば
    続行できる別フローなので、検知としては扱わない (常に False)。"""
    if isinstance(e, SekaiCaptchaRequired):
        return False
    if isinstance(e, SekaiDetectionError):
        return True
    if isinstance(e, SekaiApiError):
        return _detection_reason(getattr(e, "body", None)) is not None
    return False


def _detection_error(body, status, context=""):
    """検知らしいボディから SekaiDetectionError を作る。理由と
    status / errorCode / errorMessage を文面に含める (認証情報は含めない)。"""
    reason = _detection_reason(body) or "認証要求らしい応答"
    error_code = body.get("errorCode") if isinstance(body, dict) else None
    error_message = body.get("errorMessage") if isinstance(body, dict) else None
    msg = (f"bot検知・認証要求の見込みのためフローを止める ({reason})。"
           f"{context}status={status}"
           f"{', errorCode=' + str(error_code) if error_code else ''}"
           f"{', errorMessage=' + str(error_message) if error_message else ''}")
    return SekaiDetectionError(msg, status=status, body=body)


def gen_inherit_password(length=8):
    """引き継ぎパスワード生成 (8 文字の英小文字+数字、数字と英字を最低 1 つずつ含む)。"""
    alphabet = string.ascii_lowercase + string.digits
    while True:
        pw = "".join(secrets.choice(alphabet) for _ in range(length))
        if any(c.isdigit() for c in pw) and any(c.isalpha() for c in pw):
            return pw


def _cookie_header_from_set_cookie(set_cookie_value):
    """Set-Cookie ヘッダ値 -> Cookie ヘッダ値 (name=value を '; ' で連結。属性は落とす)。"""
    jar = SimpleCookie()
    jar.load(set_cookie_value)
    return "; ".join(f"{name}={morsel.value}" for name, morsel in jar.items())


# Bot が実際に読むマスターのキーだけ (プロスピ方式の要約スナップショット)。
# 全 417 キー・約 279MB のうち Bot が使うのはこの 14 キー (約 52MB) だけ。
# /マスター取得と石垢作成フローは全マスターを取ったあとこの要約だけを保存し、
# Bot は以後この要約だけを読む。起動時・垢ごとに 279MB を読まない。
MASTER_SUMMARY_KEYS = (
    "musics", "musicDifficulties", "musicVocals", "events",
    "eventDeckBonuses", "gameCharacterUnits", "eventRarityBonusRates",
    "cards", "resourceBoxes", "shopItems",
    "unitStories", "specialStories", "eventStories", "releaseConditions",
)


# 要約 (MASTER_SUMMARY_KEYS の 14 キー) を含む分割ファイルの番号。
# 7.1.0.95 で実測した配置 (probe_master_result.json の分割ファイルごとの
# キー配置と、master_data_fresh.json のキー順を数で切り分けた結果が一致):
# 00 は costume3d 系 4 キーのみ (68MB)、06 は 177 キーあるが要約キーを
# 含まない (11MB)。要約だけなら 01〜05 の 5 件 (約 116MB / 全体約 192MB、
# 約 40% 削減) で足りる。配置はバージョンで変わりうるため、取った後に
# 14 キー全有無を確認し、足りなければ残りも取って補う (get_master)。
MASTER_SUMMARY_SPLIT_NUMBERS = frozenset((1, 2, 3, 4, 5))


def _split_file_needed(entry):
    """分割ファイル entry が要約キーを含む可能性があるか。
    entry は 'suitemasterfile/7.1.0.95/NN_<hash>' 形。NN が読めなければ
    True (安全側で取る)。"""
    try:
        num = int(entry.rsplit("/", 1)[-1].split("_", 1)[0])
    except (ValueError, IndexError):
        return True
    return num in MASTER_SUMMARY_SPLIT_NUMBERS


def _has_all_summary_keys(merged):
    """マージ済みマスターに要約の 14 キーが全部あるか。"""
    return isinstance(merged, dict) and all(
        k in merged for k in MASTER_SUMMARY_KEYS)


def extract_master_summary(merged):
    """マージ済みマスター (417 キー) から Bot が使う 14 キーだけを抜く。
    抜いた dict が要約スナップショット (data/master_summary.json の中身)。
    キーが無ければ入れない (古いマスターでも落ちない)。"""
    if not isinstance(merged, dict):
        return {}
    return {k: merged[k] for k in MASTER_SUMMARY_KEYS if k in merged}


# 要約のメモリキャッシュ。1 プロセスで 1 回だけパースして使い回す。
# 垢ごとにパースし直すと 1 垢ごとに GIL を握ってコマンドが止まるため (実機で発生)。
# 要約は読むだけで書き換えないため共有して安全。/マスター取得で上書きしたら
# invalidate_cached_master() で破棄すること。
_CACHED_MASTER = None
_CACHED_MASTER_PATH = None

# /マスター取得が実行中かどうか (v2.3)。_master_sync (bot.py) が立てる。
# 石垢作成フローは要約が無くてこのフラグが立っているとき、二重にダウンロード
# せずに取得の完了を待って要約を使い回す (実機で発生: /マスター取得の裏で
# 垢作成したらまたマスターデータを取りに行った)。
MASTER_FETCH_EVENT = threading.Event()
# 取得完了を待つ上限 (秒)。低速回線で 5 件・約 116MB を取る時間を想定。
# これを超えたら自分でダウンロードする (取得が死んでいてもフローは止めない)。
MASTER_FETCH_WAIT_SECONDS = 600


def load_cached_master(path):
    """data/master_summary.json が読める dict なら返す。無ければ None。
    壊れたファイル (json.load 失敗・dict でない・空) も None。
    1 プロセスで 1 回だけパースし、以後はメモリの dict を返す。
    石垢作成フロー・ライブパネル・/新規垢作成のキャッシュ再利用で使う。"""
    global _CACHED_MASTER, _CACHED_MASTER_PATH
    if _CACHED_MASTER is not None and _CACHED_MASTER_PATH == path:
        return _CACHED_MASTER
    if not path or not os.path.exists(path):
        return None
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return None
    if not (isinstance(data, dict) and data):
        return None
    _CACHED_MASTER = data
    _CACHED_MASTER_PATH = path
    return data


def invalidate_cached_master():
    """要約のメモリキャッシュを破棄する (/マスター取得で上書きしたときに呼ぶ)。"""
    global _CACHED_MASTER, _CACHED_MASTER_PATH
    _CACHED_MASTER = None
    _CACHED_MASTER_PATH = None


def wait_for_master_summary(master_cache_path, progress_callback=None,
                            log_callback=None, user_id=None,
                            timeout=MASTER_FETCH_WAIT_SECONDS):
    """/マスター取得の完了を待って要約キャッシュを読み直す (v2.3)。
    MASTER_FETCH_EVENT が立っているときだけ待ち、クリアされたら
    メモリキャッシュを破棄してファイルを読み直す。待っても要約が無ければ
    None を返す (呼んだ側が自分でダウンロードする)。
    進捗は {"stage": "master_wait"} で出す。"""
    if progress_callback is not None:
        progress_callback({"stage": "master_wait"})
    # threading.Event.wait() はフラグが True (set) だと即返るため、clear を
    # 待つには is_set() をポーリングする (wait(timeout) では待てない)。
    deadline = time.monotonic() + timeout
    while MASTER_FETCH_EVENT.is_set() and time.monotonic() < deadline:
        time.sleep(0.1)
    invalidate_cached_master()
    cached = load_cached_master(master_cache_path)
    if cached is not None and log_callback is not None:
        log_callback({"userId": user_id, "stage": "マスター",
                      "result": "成功",
                      "note": "/マスター取得の完了を待って要約を使い回した"})
    return cached


def _save_cached_master(master, path):
    """要約を data/master_summary.json に保存する (次の垢のキャッシュ用)。
    master は extract_master_summary() で抜いた要約 dict を渡すこと。"""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(master, f, ensure_ascii=False)


class SekaiClient:
    """1 アカウント分のセッションを持つクライアント。"""

    def __init__(self, install_id=None, device_model=DEVICE_MODEL,
                 operating_system=OPERATING_SYSTEM, timeout=DEFAULT_TIMEOUT):
        self.session = requests.Session()
        # アカウントごとに install_id を分ける (登録時に新規発行する)。
        self.install_id = install_id or str(uuid.uuid4())
        self.device_model = device_model
        self.operating_system = operating_system
        self.timeout = timeout
        self.user_id = None
        self.signature = None
        self.credential = None
        self.session_token = None
        self.cookie = None  # CloudFront 署名付き Cookie (Cookie ヘッダ値)
        self.suite_master_split_path = []
        # AWS WAF CAPTCHA (v2.3.13)。waf_token は認証成功で得たトークン
        # (未保持なら None で、ヘッダにはセンチネル値 "none" を送る)。
        # 垢/セッション単位で保持し、再利用できる間は使い回す
        # (正規クライアントの CaptchaCoordinator と同じ持ち方)。
        self.waf_token = None
        # CAPTCHA が必要になったときにトークンを得るためのコールバック
        # (bot.py が設定する)。署名は solver(client, SekaiCaptchaRequired)
        # -> トークン文字列 or None。None を返すか未設定なら再送せず
        # SekaiCaptchaRequired をそのまま上げる。
        self.captcha_solver = None
        # Discord 通知の文面に出す用途 ("登録" / "引き継ぎログイン" 等)。
        self.captcha_purpose = None

    # ------------------------------------------------------------------
    # ヘッダ・低レベル送受信
    # ------------------------------------------------------------------
    def _headers(self, session_token=None, cookie=None):
        # v2.3.18: ヘッダに渡す直前にも空白除去を効かせる (二重化)。
        # 保持中のトークンに改行等が混ざっていても InvalidHeader で
        # ローカルで落ちないようにする。
        waf_value = sanitize_waf_token(self.waf_token) \
            if self.waf_token else ""
        h = {
            "Content-Type": "application/octet-stream",
            "Accept": "application/octet-stream",
            "User-Agent": USER_AGENT,
            "X-Platform": PLATFORM,
            "X-DeviceModel": self.device_model,
            "X-OperatingSystem": self.operating_system,
            "X-Install-Id": self.install_id,
            "X-Request-Id": str(uuid.uuid4()),
            "X-App-Version": APP_VERSION,
            "X-Data-Version": DATA_VERSION,
            "X-Asset-Version": ASSET_VERSION,
            "X-App-Hash": APP_HASH,
            "X-Unity-Version": UNITY_VERSION,
            # AWS WAF CAPTCHA (v2.3.13): 全リクエストに必須。ヘッダが無いと
            # WAF がボディ空 426 で落とす (実測)。未保持時は "none"。
            WAF_TOKEN_HEADER: waf_value or WAF_TOKEN_NONE,
        }
        if session_token:
            h["X-Session-Token"] = session_token
        if cookie:
            h["Cookie"] = cookie
        return h

    def _decode_response(self, resp):
        """レスポンスボディを復号して返す。空なら None。
        CloudFront エラー (暗号化されていない 403 等) は SekaiApiError。"""
        if not resp.content:
            return None
        try:
            return decrypt(resp.content, KEY, IV)
        except Exception:
            # 暗号化されていないレスポンス (CloudFront 403 MissingKey 等)
            head = resp.content[:200].decode("utf-8", "replace")
            raise SekaiApiError(
                f"HTTP {resp.status_code}: レスポンスを復号できない (CloudFront エラー等の見込み): {head}",
                status=resp.status_code, body=head)

    @staticmethod
    def _check_app_status(decoded, status):
        """アプリ側の httpStatus が入っていたら確認する (例: suite/master の 404)。"""
        if isinstance(decoded, dict) and "httpStatus" in decoded:
            code = decoded.get("httpStatus")
            if code and code != 200:
                if _detection_reason(decoded) is not None:
                    raise _detection_error(decoded, code)
                raise SekaiApiError(
                    f"アプリ側エラー httpStatus={code} "
                    f"errorCode={decoded.get('errorCode')} "
                    f"errorMessage={decoded.get('errorMessage')}",
                    status=code, body=decoded)

    def _raw(self, method, url, payload=None, session_token=None, cookie=None,
             extra_headers=None):
        """1 回の送受信 (AWS WAF CAPTCHA の再送ラッパー、v2.3.13)。

        _raw_once が SekaiCaptchaRequired を上げたら、captcha_solver が
        設定されていればトークンを取得して保持し、元のリクエストを
        1 回だけ再送する (正規クライアントの CaptchaRetried と同じ)。
        solver が無い・トークンが得られない・再送でも CAPTCHA 要求なら
        SekaiCaptchaRequired をそのまま上げる。"""
        try:
            return self._raw_once(method, url, payload,
                                  session_token=session_token, cookie=cookie,
                                  extra_headers=extra_headers)
        except SekaiCaptchaRequired as e:
            if self.captcha_solver is None:
                raise
            token = self.captcha_solver(self, e)
            if not token:
                raise
            # v2.3.18: 貼り付け経由のトークンには改行等の空白が混入する
            # ことがある (実機で確認)。ヘッダに載せる前に空白を全除去し、
            # それでもヘッダに使えない文字が残る場合は通信エラーでは
            # なく「トークンの形式が不正」として段階名つきで失敗させる。
            token = sanitize_waf_token(token)
            if not token:
                raise
            # v2.3.19: 検証を緩和。印字可能 ASCII のみで UUID:..:.. の
            # 形に合えば通し、実際に使えるかはサーバーの応答で判定する
            # (厳密なホワイトリストは形式の異なる正規トークンを弾く)。
            # 落とす場合は理由 (形が合わない / 不正文字の一覧) を文面に
            # 出す (トークン本体は出さない)。v2.3.18 の実機では理由が
            # 分からず切り分けできなかったための可視化。
            ok, detail = validate_waf_token(token)
            if not ok:
                raise SekaiApiError(
                    "CAPTCHA トークンの形式が不正 (段階: token_validate): "
                    f"{detail}ため再送しなかった。ページに表示された"
                    "トークンをそのままコピーして貼り直すこと。")
            self.waf_token = token
            return self._raw_once(method, url, payload,
                                  session_token=session_token, cookie=cookie,
                                  extra_headers=extra_headers)

    def _raw_once(self, method, url, payload=None, session_token=None, cookie=None,
                  extra_headers=None):
        """1 回の送受信。payload が dict なら暗号化して送る。復号済みの中身を返す。
        HTTP エラーは SekaiApiError。extra_headers は追加の HTTP ヘッダ
        (ExecuteInherit の X-Inherit-Id-Verify-Token 等)。
        AWS WAF CAPTCHA 要求 (405 + x-amzn-waf-action: captcha/verify) は
        SekaiCaptchaRequired にする (v2.3.13)。"""
        data = encrypt(payload, KEY, IV) if payload is not None else None
        headers = self._headers(session_token, cookie)
        if extra_headers:
            headers.update(extra_headers)
        try:
            resp = self.session.request(
                method, url, data=data,
                headers=headers,
                timeout=self.timeout)
        except requests.RequestException as e:
            raise SekaiApiError(f"通信エラー ({method} {url}): {e!r}") from e
        if resp.status_code == WAF_STATUS_CAPTCHA_REQUIRED:
            action = _waf_captcha_action(resp.headers)
            if action is not None:
                # AWS WAF CAPTCHA 要求。ボディは WAF の HTML ページで
                # 復号対象ではない。検知エラーとは分けて上げる (v2.3.13)。
                # ボディ全文は診断用に例外へ保持する (v2.3.14)。
                try:
                    page_html = resp.text
                except Exception:  # noqa: BLE001 - 取れなくても本体は上げる
                    page_html = None
                raise _captcha_required_error(action, page_html=page_html)
        if resp.status_code != 200:
            # 403 は 2 種類ある。復号できて errorCode が入っていればアプリ側エラー
            # (session_error / 条件未達 403 等)。復号できなければ CloudFront 403。
            decoded = None
            try:
                decoded = self._decode_response(resp)
            except SekaiApiError:
                decoded = None
            if resp.status_code == 403 and not isinstance(decoded, dict):
                raise SekaiApiError("HTTP 403 (CloudFront の見込み)",
                                    status=403, body=resp.content[:200])
            if _detection_reason(decoded) is not None:
                # bot 検知・認証要求らしい応答は通常エラーと区別する
                # (v2.3.12)。呼んだ側はリトライせずフロー停止する。
                raise _detection_error(decoded, resp.status_code)
            raise SekaiApiError(f"HTTP {resp.status_code}",
                                status=resp.status_code, body=decoded)
        decoded = self._decode_response(resp)
        if decoded is None:
            # 200 なのにボディが空 (中間のプロキシや WAF が空応答を
            # 返した等)。この API で空の成功応答は無いので、呼んだ側で
            # AttributeError になる前に理由つきで止める (v2.3.24:
            # MWS 実機で register が 'NoneType' object has no
            # attribute 'get' になった実測の対策)。
            diag = {k: resp.headers.get(k) for k in (
                "Content-Type", "Content-Length", "Server",
                "x-amzn-waf-action", "X-Cache") if resp.headers.get(k)}
            raise SekaiApiError(
                f"HTTP 200 だがレスポンスが空だった ({method} {url})。"
                f"応答ヘッダ: {diag}",
                status=resp.status_code, body=None)
        self._check_app_status(decoded, resp.status_code)
        return decoded

    @staticmethod
    def _is_session_error(e):
        """SekaiApiError がアプリ側 session_error かどうか。
        body が復号済み dict で errorCode == "session_error" のときだけ True。
        CloudFront 403 (body は復号できないバイト列) とは別扱いにする。"""
        return (e.status == 403 and isinstance(e.body, dict)
                and e.body.get("errorCode") == "session_error")

    def _request(self, method, path, payload=None, need_auth=True, need_cookie=True,
                 extra_headers=None):
        """認証・Cookie 付きの送受信。セッション維持あり。
        - session_token が無ければ login() する。
        - cookie が無ければ取得する。
        - アプリ側 403 session_error (sessionToken は 1 回のゲーム API 呼び出しで
          無効化される) なら auth + 署名付き Cookie を取り直して 1 回だけリトライ。
        - CloudFront 403 (復号できない) なら Cookie を取り直して 1 回リトライ。
        - 401 なら再ログインして 1 回リトライ。
        リトライは session_error のときだけに限定する (以前は 1 トークンで
        複数回通ったこともあり、挙動が変わった可能性があるため)。
        path は '/suite/user/...' 形かフル URL。"""
        url = path if path.startswith("http") else API_BASE + path
        if need_auth:
            self.ensure_login()
        if need_cookie:
            self.ensure_cookie()
        try:
            return self._raw(method, url, payload,
                             session_token=self.session_token if need_auth else None,
                             cookie=self.cookie if need_cookie else None,
                             extra_headers=extra_headers)
        except SekaiApiError as e:
            if is_detection_error(e):
                # bot 検知・認証要求にはリトライしない (v2.3.12)。
                # Cookie やセッションを取り直して送り直しても通らず、
                # 送り続けること自体が機械的挙動になるため即座に投げる。
                raise
            if self._is_session_error(e) and need_auth:
                # sessionToken 1 回使い切り: auth し直して Cookie も取り直す。
                self.session_token = None
                self.cookie = None
                self.ensure_login()
                if need_cookie:
                    self.ensure_cookie()
                return self._raw(method, url, payload,
                                 session_token=self.session_token,
                                 cookie=self.cookie if need_cookie else None,
                                 extra_headers=extra_headers)
            if e.status == 403 and need_cookie:
                # CloudFront 403 の見込み。Cookie を取り直して 1 回だけリトライ。
                self.cookie = None
                self.ensure_cookie()
                return self._raw(method, url, payload,
                                 session_token=self.session_token if need_auth else None,
                                 cookie=self.cookie,
                                 extra_headers=extra_headers)
            if e.status == 401 and need_auth:
                # セッション切れの見込み。再ログインして 1 回だけリトライ。
                self.session_token = None
                self.ensure_login()
                return self._raw(method, url, payload,
                                 session_token=self.session_token,
                                 cookie=self.cookie if need_cookie else None,
                                 extra_headers=extra_headers)
            raise

    # ------------------------------------------------------------------
    # 認証フロー
    # ------------------------------------------------------------------
    def register(self):
        """新規登録。POST /api/user。成功すると user_id / signature / credential が入る。
        戻り値は復号済みレスポンス全体 (userRegistration / credential / updatedResources)。
        CAPTCHA ゲート (405) に当たった場合、提示が無効な間は
        SekaiCaptchaBlocked (理由文つき) で即停止する (v2.3.20)。"""
        # 登録はアカウントごとに新しい install_id を使う。
        self.install_id = str(uuid.uuid4())
        payload = {
            "platform": PLATFORM,
            "deviceModel": self.device_model,
            "operatingSystem": self.operating_system,
        }
        try:
            resp = self._raw("POST", API_BASE + "/user", payload)
        except SekaiCaptchaRequired as e:
            if not CAPTCHA_PRESENTATION_ENABLED \
                    and self.captcha_solver is None:
                # v2.3.20: 解題トークンを Bot に渡す経路が無いため、
                # 提示を行わず理由文つきで即停止する。
                # v2.3.21: solver が付いている場合は、solver 側の
                # 段階名つきエラーをそのまま出す (汎用の Blocked 文面で
                # 潰すと、どこで止まったか分からなくなるため)。
                raise _captcha_blocked_error("新規登録", e) from e
            raise
        if not isinstance(resp, dict):
            raise SekaiApiError(
                f"登録レスポンスが dict でない ({type(resp).__name__})",
                body=resp)
        reg = resp.get("userRegistration") or {}
        self.user_id = reg.get("userId")
        self.signature = reg.get("signature")
        self.credential = resp.get("credential")
        if not self.user_id or not self.credential:
            raise SekaiApiError("登録レスポンスに userId / credential が無い", body=resp)
        return resp

    def login(self, credential=None, user_id=None):
        """ログイン (auth)。PUT /api/user/{userId}/auth。
        sessionToken と suiteMasterSplitPath を保持する。戻り値は LoginResponse 全体。"""
        if user_id is not None:
            self.user_id = user_id
        if credential is not None:
            self.credential = credential
        if not self.user_id or not self.credential:
            raise SekaiApiError("login には user_id と credential が必要")
        payload = {"credential": self.credential, "authTriggerType": "normal"}
        url = API_BASE + f"/user/{self.user_id}/auth?refreshUpdatedResources=False"
        # auth は Cookie 不要・セッショントークン不要 (credential で認証する)。
        resp = self._raw("PUT", url, payload)
        if isinstance(resp, dict) and _detection_reason(resp) is not None:
            # 成功応答に認証要求フィールドが混ざっていたら検知として止める
            # (v2.3.12。7.1.1 の対策で auth 応答に新フィールドが付く可能性が
            # APK 調査から示唆されている。通常の auth 応答のキー・値には
            # 検知キーワードは含まれない)。
            raise _detection_error(resp, 200)
        token = resp.get("sessionToken") if isinstance(resp, dict) else None
        if not token:
            raise SekaiApiError("auth レスポンスに sessionToken が無い", body=resp)
        self.session_token = token
        self.suite_master_split_path = list(resp.get("suiteMasterSplitPath") or [])
        return resp

    def ensure_login(self):
        """session_token が無ければ login() する。"""
        if not self.session_token:
            self.login()
        return self.session_token

    def get_signed_cookie(self):
        """CloudFront 署名付き Cookie を取得する。
        POST https://issue.sekai.colorfulpalette.org/api/signature
        (空の msgpack {} を暗号化 + X-Session-Token)。
        Set-Cookie ヘッダから Cookie ヘッダ値を組み立て、保持して返す。"""
        self.ensure_login()
        data = encrypt({}, KEY, IV)
        try:
            resp = self.session.request(
                "POST", ISSUE_BASE + "api/signature", data=data,
                headers=self._headers(session_token=self.session_token),
                timeout=self.timeout)
        except requests.RequestException as e:
            raise SekaiApiError(f"通信エラー (POST {ISSUE_BASE}api/signature): {e!r}") from e
        if resp.status_code != 200:
            raise SekaiApiError(f"署名付き Cookie の取得に失敗: HTTP {resp.status_code}",
                                status=resp.status_code)
        set_cookie = resp.headers.get("Set-Cookie")
        if not set_cookie:
            raise SekaiApiError("署名付き Cookie の取得に失敗: Set-Cookie が無い")
        self.cookie = _cookie_header_from_set_cookie(set_cookie)
        return self.cookie

    def get_signed_cookie_anonymous(self):
        """ログインなしで署名付き Cookie を取得する (v2.3.14)。

        POST https://issue.sekai.colorfulpalette.org/api/signature は
        X-Session-Token 無しでも 200 + CloudFront 署名付き Cookie を返し、
        その Cookie で公式 CAPTCHA ページを取得できることを実サーバーで
        確認した (2026-11-30、probe_v2314_repro2)。CAPTCHA ページの取得は
        静的ページへのアクセスで、垢のセッションとは無関係なため、
        新規登録中 (まだ user_id / credential が無い) のクライアントでも
        認証ページを用意できる。self.cookie / session_token には触らず、
        Cookie ヘッダ値だけを返す。失敗は SekaiApiError (理由つき)。"""
        data = encrypt({}, KEY, IV)
        try:
            resp = self.session.request(
                "POST", ISSUE_BASE + "api/signature", data=data,
                headers=self._headers(session_token=None),
                timeout=self.timeout)
        except requests.RequestException as e:
            raise SekaiApiError(
                f"通信エラー (POST {ISSUE_BASE}api/signature、ログインなし): "
                f"{e!r}") from e
        if resp.status_code != 200:
            raise SekaiApiError(
                "署名付き Cookie の取得に失敗 (ログインなし): "
                f"HTTP {resp.status_code}",
                status=resp.status_code)
        set_cookie = resp.headers.get("Set-Cookie")
        if not set_cookie:
            raise SekaiApiError(
                "署名付き Cookie の取得に失敗 (ログインなし): Set-Cookie が無い")
        cookie = _cookie_header_from_set_cookie(set_cookie)
        if not cookie:
            raise SekaiApiError(
                "署名付き Cookie の取得に失敗 (ログインなし): "
                "Set-Cookie を解釈できなかった")
        return cookie

    def ensure_cookie(self):
        """Cookie が無ければ取得する。"""
        if not self.cookie:
            self.get_signed_cookie()
        return self.cookie

    # ------------------------------------------------------------------
    # データ取得
    # ------------------------------------------------------------------
    def get_master(self, progress_callback=None, parallel=True):
        """マスターデータを分割ファイル 7 件から取得してマージする。
        GET suite/master は 404 なので使わない。戻り値はマージ済み dict (417 トップキー)。
        取得方法 (v1.2.1、v2.3 で選択取得を追加):
        - まず署名付き Cookie 付き・並列で取る。Cookie は sessionToken と
          違って使い回せるため、7 件を並列で取れる。X-Session-Token は付けない
          (1 回使い切りのため並列では使えない)。Cookie が無ければ先に取得する。
          認証なし並列は実サーバーで常に 403 MissingKey になることが確定したため
          (2026-11-29 の実サーバー検証、V12_VERIFY_NOTES.md)、v1.2.1 で廃止した。
        - v2.3: 要約に必要なのは 01〜05 の 5 件だけなので、まずその 5 件だけ
          並列で取る。00 (costume3d 系 68MB) と 06 (要約キー無し 11MB) は
          要約には要らない。取った後に 14 キーが全部あるか確認し、足りな
          ければ (バージョン違い等) 残りも並列で取って補う。
        - Cookie 付き並列で取れなければ従来の認証付き・逐次取得にフォールバックする。
          並列で 1 件でも失敗したら逐次取得にフォールバックする。
        progress_callback があれば 1 件ごとに
        {"stage": "master", "done", "total", "bytes", "total_bytes",
        "elapsed", "mode"} を、最後に {"stage": "master_done", "keys", "seconds",
        "mode", "bytes"} を渡す。mode は "parallel-cookie" /
        "sequential-auth"。並列経路では bytes も返す (実バイト数)。
        v2.3: 並列経路はストリーミングで受け取り、5MB ごとに bytes を進める
        ため、1 ファイルが数分かかる低速回線でも進捗が動いて見える。"""
        started = time.monotonic()
        self.ensure_login()
        if not self.suite_master_split_path:
            raise SekaiApiError("suiteMasterSplitPath が無い (auth レスポンスを確認すること)")
        entries = list(self.suite_master_split_path)
        total = len(entries)
        mode_holder = [None]
        total_holder = [total]
        done_base = [0]
        bytes_base = [0]

        def _emit(done, nbytes, total_bytes):
            if progress_callback is None:
                return
            progress_callback({"stage": "master",
                               "done": done_base[0] + done,
                               "total": total_holder[0],
                               "bytes": bytes_base[0] + nbytes,
                               "total_bytes": (bytes_base[0] + total_bytes
                                               if total_bytes is not None
                                               else None),
                               "elapsed": time.monotonic() - started,
                               "mode": mode_holder[0]})

        merged = None
        mode = None
        total_bytes = 0
        if parallel:
            mode_holder[0] = "parallel-cookie"
            selected = [e for e in entries if _split_file_needed(e)]
            if not selected:
                selected = entries
            total_holder[0] = len(selected)
            try:
                merged, total_bytes = self._fetch_master_parts_cookie(
                    selected, progress_callback=_emit)
                mode = "parallel-cookie"
                if not _has_all_summary_keys(merged):
                    # 選択取得では 14 キーが揃わない (バージョン違い等)。
                    # 残りも並列で取って補う。
                    skipped = [e for e in entries if e not in selected]
                    if skipped:
                        done_base[0] = len(selected)
                        bytes_base[0] = total_bytes
                        total_holder[0] = total
                        extra, extra_bytes = self._fetch_master_parts_cookie(
                            skipped, progress_callback=_emit)
                        merged.update(extra)
                        total_bytes += extra_bytes
            except Exception:
                merged = None
        if merged is None:
            done_base[0] = 0
            bytes_base[0] = 0
            total_holder[0] = total
            mode_holder[0] = "sequential-auth"
            merged, total_bytes = self._fetch_master_parts_auth(
                entries, progress_callback=_emit)
            mode = "sequential-auth"
        if progress_callback is not None:
            progress_callback({"stage": "master_done", "keys": len(merged),
                               "seconds": time.monotonic() - started,
                               "mode": mode, "bytes": total_bytes})
        return merged

    def _fetch_master_parts_cookie(self, entries, progress_callback=None):
        """分割ファイルを署名付き Cookie 付き・並列で取る。全部取れなければ例外を投げる
        (呼び出し側が認証付き・逐次取得にフォールバックする)。
        X-Session-Token は付けない (1 回使い切りのため並列では使えない)。
        Cookie は使い回せるため 7 件を並列で取れる。Cookie が無ければ先に取得する。
        レスポンスは AES 暗号化 msgpack のため復号は行う。
        v2.3: ストリーミングで受け取り、5MB ごとに進捗 (bytes) を出す。
        戻り値は (マージ済み dict, 合計バイト数)。"""
        self.ensure_cookie()
        cookie = self.cookie
        results = {}
        lengths = {}
        done_bytes = [0]
        last_stream_emit = [0]
        lock = threading.Lock()

        def _one(entry):
            url = API_BASE + "/" + entry
            session = requests.Session()
            try:
                resp = session.request(
                    "GET", url,
                    headers=self._headers(cookie=cookie),
                    timeout=self.timeout, stream=True)
                if resp.status_code != 200:
                    raise SekaiApiError(
                        f"マスター分割ファイルの Cookie 付き取得に失敗: {entry} "
                        f"HTTP {resp.status_code}", status=resp.status_code)
                try:
                    content_length = int(resp.headers.get("Content-Length") or 0)
                except (TypeError, ValueError):
                    content_length = 0
                # ストリーミングで受け取り、5MB ごとに進捗を出す。1 ファイルが
                # 数分かかる低速回線でも「止まって見える」ことが無くなる (v2.3)。
                # timeout は read ごとのため、流れていれば途中で切れない。
                buf = bytearray()
                for chunk in resp.iter_content(chunk_size=1024 * 1024):
                    if not chunk:
                        continue
                    buf += chunk
                    with lock:
                        done_bytes[0] += len(chunk)
                        if (progress_callback is not None
                                and done_bytes[0] - last_stream_emit[0]
                                >= 5 * 1024 * 1024):
                            last_stream_emit[0] = done_bytes[0]
                            progress_callback(len(results), done_bytes[0], None)
                content = bytes(buf)
            finally:
                session.close()
            part = decrypt(content, KEY, IV)
            if not isinstance(part, dict):
                raise SekaiApiError(
                    f"マスター分割ファイルの形が想定外: {entry} -> {type(part)}")
            with lock:
                results[entry] = part
                lengths[entry] = content_length or len(content)
                total_bytes = (sum(lengths.values())
                               if len(lengths) == len(entries) else None)
                if progress_callback is not None:
                    progress_callback(len(results), done_bytes[0], total_bytes)
            return entry

        with concurrent.futures.ThreadPoolExecutor(
                max_workers=min(7, len(entries))) as ex:
            futs = [ex.submit(_one, e) for e in entries]
            for f in concurrent.futures.as_completed(futs):
                f.result()  # 例外があればここで投げ、呼び出し側がフォールバックする
        merged = {}
        overlap = []
        for entry in entries:
            for k, v in results[entry].items():
                if k in merged:
                    overlap.append(k)
                merged[k] = v
        if overlap:
            raise SekaiApiError(
                f"マスター分割ファイル間でキーが重複: {sorted(set(overlap))}")
        return merged, done_bytes[0]

    def _fetch_master_parts_auth(self, entries, progress_callback=None):
        """分割ファイルを認証付き・逐次で取る (従来の経路)。
        戻り値は (マージ済み dict, 合計バイト数 (不明のため 0))。"""
        merged = {}
        overlap = []
        for i, entry in enumerate(entries):
            # entry は 'suitemasterfile/7.1.0.95/NN_<hash>' 形。そのまま使う。
            part = self._request("GET", "/" + entry, need_auth=True, need_cookie=True)
            if not isinstance(part, dict):
                raise SekaiApiError(
                    f"マスター分割ファイルの形が想定外: {entry} -> {type(part)}")
            for k, v in part.items():
                if k in merged:
                    overlap.append(k)
                merged[k] = v
            if progress_callback is not None:
                progress_callback(i + 1, 0, None)
        if overlap:
            raise SekaiApiError(
                f"マスター分割ファイル間でキーが重複: {sorted(set(overlap))}")
        return merged, 0

    def get_user(self, user_id=None):
        """ユーザー状態の一括取得。GET suite/user/{userId} -> 161 トップキー。"""
        uid = user_id if user_id is not None else self.user_id
        if not uid:
            raise SekaiApiError("get_user には user_id が必要")
        return self._request("GET", f"/suite/user/{uid}", need_auth=True, need_cookie=True)

    def get_owned_music_ids(self, user_data=None):
        """所持曲の musicId 一覧を返す (get_user の userMusics)。
        user_data を渡せばその場の get_user を呼ばない。
        ライブパネルの曲セレクト絞り込みとライブ開始前の所持確認で使う。
        未所持の曲は live_start が 404 で落ちるため (実サーバーで確認)。"""
        user = user_data if user_data is not None else self.get_user()
        return {m.get("musicId") for m in user.get("userMusics") or []
                if m.get("musicId") is not None}

    def check_music_owned(self, music_id, user_data=None):
        """ライブ開始前の所持確認。未所持なら分かりやすい文面で SekaiApiError。
        確認自体が失敗したとき (通信エラー等) は何もせずライブを進める
        (live_start 側の 404 メッセージが原因を伝える)。"""
        try:
            owned = self.get_owned_music_ids(user_data)
        except Exception:
            return
        if music_id not in owned:
            raise SekaiApiError(
                f"この曲を持っていないためライブできない (musicId={music_id})。"
                " 所持曲から選んでください。")

    def setup_inherit(self, password=None, user_id=None):
        """引き継ぎ ID・パスワード設定。PUT user/{userId}/inherit {password}。
        inheritId は 16 文字の英数字でサーバー発行 (自分では決められない)。
        password を省略すると 8 文字のランダムなものを生成する。
        戻り値は {userInherit {inheritId}, updatedResources}。"""
        uid = user_id if user_id is not None else self.user_id
        if not uid:
            raise SekaiApiError("setup_inherit には user_id が必要")
        pw = password if password is not None else gen_inherit_password()
        resp = self._request("PUT", f"/user/{uid}/inherit", {"password": pw},
                             need_auth=True, need_cookie=True)
        inherit = resp.get("userInherit") or {}
        inherit_id = inherit.get("inheritId")
        if not inherit_id:
            raise SekaiApiError("引き継ぎ設定のレスポンスに inheritId が無い", body=resp)
        return {"inheritId": inherit_id, "password": pw, "response": resp}

    def execute_inherit(self, inherit_id, password, verify_first=True, cookie=None):
        """引き継ぎID・パスワードでログイン (ExecuteInherit)。
        POST inherit/user/{inheritId}?isExecuteInherit={false|true}、
        空ボディ {}、ヘッダ X-Inherit-Id-Verify-Token に HS256 JWT
        (create_inherit_verify_token) を付ける。セッショントークンは不要
        (ログイン前の呼び出し)。
        cookie: CloudFront 署名付き Cookie。ゲーム API の大半のパスは
        Cookie 必須 (register/auth は公開パスで不要) のため、Cookie 無しで
        403 になる場合はログイン済みセッションの Cookie を渡すこと。
        検証 (false) -> 実行 (true) の順に呼ぶ (アプリのダイアログと同じ流れ)。
        実行のレスポンスは PlatformInheritResponse {beforeUserGamedata,
        afterUserGamedata, credential, userEventDeviceTransferRestrict}。
        credential を保持し、afterUserGamedata.userId で login() する。
        戻り値は {credential, userId, beforeUserGamedata, afterUserGamedata,
        response}。
        (API 定義は dump.cs の PostUserInheritAPI / InheritIPassExecuteDialog
        から特定。実サーバーでの end-to-end 証明が済むまでは要実機確認。)
        v2.3.20: CAPTCHA ゲート (405) に当たった場合、提示が無効な間は
        SekaiCaptchaBlocked (理由文つき) で即停止する。"""
        token = create_inherit_verify_token(inherit_id, password)
        headers = {INHERIT_VERIFY_TOKEN_HEADER: token}
        path_base = f"/inherit/user/{inherit_id}"

        def _inherit_post(query):
            try:
                return self._raw("POST", API_BASE + path_base + query,
                                 {}, extra_headers=headers, cookie=cookie)
            except SekaiCaptchaRequired as e:
                if not CAPTCHA_PRESENTATION_ENABLED \
                        and self.captcha_solver is None:
                    # v2.3.20: 解題トークンを Bot に渡す経路が無いため、
                    # 提示を行わず理由文つきで即停止する。
                    # v2.3.21: solver が付いている場合はその段階名つき
                    # エラーをそのまま出す (register と同じ)。
                    raise _captcha_blocked_error(
                        "引き継ぎログイン", e) from e
                raise
            except SekaiApiError as e:
                if e.status == 426:
                    # v2.3.12 実サーバー確認 (2026-11-30、V2312_NOTES.md):
                    # x-aws-waf-token ヘッダが無いと POST inherit/user/{id} は
                    # 検証・実行とも応答ボディなしの HTTP 426 で、ID 参照前の
                    # ゲートで弾かれた (ダミー ID でも同じ)。
                    # v2.3.13: ヘッダを常時送るようになったため、通常は
                    # 405 CAPTCHA 要求 (SekaiCaptchaRequired) になり、
                    # この 426 はヘッダが届かない場合の予備の文面。
                    raise SekaiApiError(
                        "引き継ぎログイン (ExecuteInherit) が HTTP 426 で"
                        "弾かれた。7.1.1 以降、引き継ぎ実行エンドポイント"
                        " (POST inherit/user) は API から到達できない"
                        " (応答ボディなし、引き継ぎ ID の照合前で遮断)。"
                        "引き継ぎの発行 (setup_inherit) は今も可能。"
                        "この垢への引き継ぎログインは現在できない。",
                        status=426, body=e.body) from e
                raise

        if verify_first:
            _inherit_post("?isExecuteInherit=false")
        resp = _inherit_post("?isExecuteInherit=true")
        if not isinstance(resp, dict):
            raise SekaiApiError("ExecuteInherit のレスポンスの形が想定外", body=resp)
        credential = resp.get("credential")
        after = resp.get("afterUserGamedata") or {}
        user_id = after.get("userId")
        if not credential or not user_id:
            raise SekaiApiError(
                "ExecuteInherit のレスポンスに credential / userId が無い",
                body=resp)
        self.credential = credential
        self.user_id = user_id
        self.session_token = None
        self.cookie = None
        self.login()
        return {"credential": credential, "userId": user_id,
                "beforeUserGamedata": resp.get("beforeUserGamedata"),
                "afterUserGamedata": after, "response": resp}

    # ------------------------------------------------------------------
    # チュートリアル・ライブ・ストーリー・石回収 (実サーバーで検証済み)
    # 詳細は pjsekai_apk/LIVE_NOTES.md。
    # ------------------------------------------------------------------
    def tutorial_patch(self, status, user_id=None):
        """チュートリアル進行。PATCH user/{userId}/tutorial。
        ボディは {"tutorialStatus": "<status>"} (プローブで全段階 200 を確認)。
        順序: opening_1 -> gameplay -> opening_2 -> unit_select ->
              light_sound_opening -> summary -> end。
        同じステータスへの再 PATCH は 409。"""
        uid = user_id if user_id is not None else self.user_id
        if not uid:
            raise SekaiApiError("tutorial_patch には user_id が必要")
        return self._request("PATCH", f"/user/{uid}/tutorial",
                             {"tutorialStatus": status},
                             need_auth=True, need_cookie=True)

    def live_start(self, music_id=1, music_difficulty_id=1, music_vocal_id=1,
                   deck_id=1, boost_count=0, music_category="image", user_id=None):
        """ライブ開始。POST user/{userId}/live。
        musicCategoryName="image" + customMusicScoreId 省略で 200。
        ("original" + customMusicScoreId: null では 404。)
        isAuto=true での開始は 409。戻り値に userLiveId が入る。"""
        uid = user_id if user_id is not None else self.user_id
        if not uid:
            raise SekaiApiError("live_start には user_id が必要")
        payload = {
            "musicId": music_id,
            "musicDifficultyId": music_difficulty_id,
            "musicVocalId": music_vocal_id,
            "deckId": deck_id,
            "boostCount": boost_count,
            "isAuto": False,
            "musicCategoryName": music_category,
        }
        resp = None
        try:
            resp = self._request("POST", f"/user/{uid}/live", payload,
                                 need_auth=True, need_cookie=True)
        except SekaiApiError as e:
            if is_detection_error(e):
                raise
            if e.status == 404:
                # 未所持の曲が最も多い原因 (実サーバーで確認: 所持 21 曲の垢で
                # 未所持の musicId=48 を開始したら 404、所持曲は通る)。
                # "HTTP 404" だけではユーザーが原因を分からないため文面に入れる。
                raise SekaiApiError(
                    f"ライブ開始が 404 (musicId={music_id} の曲を持って"
                    "いない可能性が高い。所持曲から選んでください)",
                    status=404, body=e.body) from e
            raise
        if not isinstance(resp, dict) or not resp.get("userLiveId"):
            raise SekaiApiError("ライブ開始のレスポンスに userLiveId が無い", body=resp)
        return resp

    def live_clear(self, user_live_id, score=80000, perfect_count=220,
                   great_count=0, good_count=0, bad_count=0, miss_count=0,
                   max_combo=220, life=1000, tap_count=220,
                   music_category="image", user_id=None):
        """ライブクリア。PUT user/{userId}/live/{userLiveId}。
        スコア 80000 (Tell Your World easy、220 ノーツ、全 PERFECT) が安全な既知値。
        注意: 開始直後に送ると 409 invalid_live、5 秒後の再送は 500。
        必ず run_live_once() 経由で 60 秒以上待ってから送ること。"""
        uid = user_id if user_id is not None else self.user_id
        if not uid:
            raise SekaiApiError("live_clear には user_id が必要")
        payload = {
            "score": score,
            "perfectCount": perfect_count,
            "greatCount": great_count,
            "goodCount": good_count,
            "badCount": bad_count,
            "missCount": miss_count,
            "maxCombo": max_combo,
            "life": life,
            "tapCount": tap_count,
            "musicCategoryName": music_category,
            "isMirrored": False,
            "ingameCutinCharacterArchiveVoiceGroupIds": [],
        }
        return self._request("PUT", f"/user/{uid}/live/{user_live_id}", payload,
                             need_auth=True, need_cookie=True)

    @staticmethod
    def resolve_live_params(master, music_id, difficulty):
        """曲・難易度名からライブ開始パラメータを決める。
        戻り値は {musicId, musicDifficultyId, musicVocalId, totalNoteCount,
        title, songSeconds, difficulty}。
        - musicDifficultyId は musicDifficulties の行 id (難易度名ではない)。
        - musicVocalId はその曲の最初の original_song ボーカル
          (無ければその曲の最初のボーカル)。
        - songSeconds は曲の正規の秒数 (secForMusicScoreMaker + fillerSec)。
        - difficulty は渡された難易度名 (スコア決定用、v2.3.10)。
        曲・難易度がマスターに無ければ SekaiApiError。
        (musicDifficulties / musicVocals / musics は master_summary.json。)"""
        title = None
        song_seconds = None
        for m in master.get("musics") or []:
            if m.get("id") == music_id:
                title = m.get("title")
                try:
                    song_seconds = (float(m.get("secForMusicScoreMaker") or 0)
                                    + float(m.get("fillerSec") or 0))
                except (TypeError, ValueError):
                    song_seconds = None
                break
        if title is None:
            raise SekaiApiError(f"マスターに musicId={music_id} の曲が無い")
        difficulty_id = None
        total_notes = None
        for d in master.get("musicDifficulties") or []:
            if d.get("musicId") == music_id and d.get("musicDifficulty") == difficulty:
                difficulty_id = d.get("id")
                total_notes = d.get("totalNoteCount")
                break
        if difficulty_id is None or total_notes is None:
            raise SekaiApiError(
                f"musicId={music_id} に難易度 {difficulty} が無い")
        vocal_id = None
        fallback_vocal_id = None
        for v in master.get("musicVocals") or []:
            if v.get("musicId") != music_id:
                continue
            if fallback_vocal_id is None:
                fallback_vocal_id = v.get("id")
            if v.get("musicVocalType") == "original_song":
                vocal_id = v.get("id")
                break
        vocal_id = vocal_id if vocal_id is not None else fallback_vocal_id
        if vocal_id is None:
            raise SekaiApiError(f"musicId={music_id} のボーカルがマスターに無い")
        return {"musicId": music_id, "musicDifficultyId": difficulty_id,
                "musicVocalId": vocal_id, "totalNoteCount": total_notes,
                "title": title, "songSeconds": song_seconds,
                "difficulty": difficulty}

    @staticmethod
    def card_power(card, user_card):
        """カード 1 枚のパワー = param1+param2+param3 (そのレベル) + 特訓ボーナス。
        card はマスターの cards 行、user_card は userCards 行。
        レベルに一致する cardParameters が無ければ、そのカードで一番近い
        レベル (以下で最大、無ければ最小) の値を使う。
        特訓済み (specialTrainingStatus == "done") なら
        specialTrainingPower{1,2,3}BonusFixed を足す。
        マスターランクのボーナスは要約 (master_summary.json) に
        masterLessons が無いため含めない。過小評価方向なので上限は
        低めに出る (安全側)。"""
        level = (user_card or {}).get("level") or 1
        params = {}
        for p in card.get("cardParameters") or []:
            lv = p.get("cardLevel")
            if lv is None:
                continue
            params[lv] = params.get(lv, 0) + (p.get("power") or 0)
        if not params:
            return 0
        if level in params:
            total = params[level]
        else:
            below = [lv for lv in params if lv <= level]
            use = max(below) if below else min(params)
            total = params[use]
        if (user_card or {}).get("specialTrainingStatus") == "done":
            total += (card.get("specialTrainingPower1BonusFixed") or 0)
            total += (card.get("specialTrainingPower2BonusFixed") or 0)
            total += (card.get("specialTrainingPower3BonusFixed") or 0)
        return total

    @classmethod
    def deck_power_for_card_ids(cls, master, card_ids, user_cards):
        """カード ID のリストの総パワー。user_cards は userCards 行のリスト。
        見つからないカードは飛ばす (過小評価方向 = 安全側)。
        1 枚も解決できなければ None。"""
        if not master or not card_ids:
            return None
        cards = {c.get("id"): c for c in master.get("cards") or []}
        uc_map = {u.get("cardId"): u for u in user_cards or []}
        total = 0
        found = 0
        for cid in card_ids:
            if cid is None:
                continue
            card = cards.get(cid)
            if card is None:
                continue
            total += cls.card_power(card, uc_map.get(cid))
            found += 1
        return total if found else None

    @classmethod
    def deck_total_power(cls, master, user_data, deck_id=1):
        """デッキ (既定はデッキ 1) の総パワー。userDecks の member1-5 と
        userCards のレベルから計算する。デッキが無い・カードが 1 枚も
        解決できなければ None。"""
        if not master or not user_data:
            return None
        for d in user_data.get("userDecks") or []:
            if d.get("deckId") == deck_id:
                card_ids = [d.get(f"member{i}") for i in range(1, 6)]
                return cls.deck_power_for_card_ids(
                    master, card_ids, user_data.get("userCards") or [])
        return None

    @staticmethod
    def score_for_difficulty(difficulty, total_note_count=None, rng=None,
                             deck_power=None):
        """難易度からライブのクリアスコアを決める (v2.3.10、v2.3.11 でデッキ連動)。
        - 難易度ごとに範囲が違う (easy 低く、master 高く)。範囲内で一様ランダム
          (毎回違う値になる)。
        - deck_power (デッキ総パワー) が基準 (DECK_POWER_BASELINE = 18,908)
          より強ければ、上限 (hi)・ノーツ数上限・絶対上限を比例して上げる
          (上げるのは上限だけ。下限は変えない)。上げる幅は比例値の 90%
          (DECK_POWER_SAFETY) に抑える。基準以下のデッキでは v2.3.10 と同じ。
        - total_note_count が分かれば 1 ノーツあたり 600 (デッキが強ければ
          比例して上げる) を上限に抑える (ノーツ数が極端に少ない曲で
          スコアが高すぎて 409 になるのを防ぐ)。
        - 絶対上限 135,000 (デッキが強ければ比例して上げる)。これを超えない。
        - difficulty が不明 (None や未知の名前) なら LIVE_SCORE (80000) を返す。
        rng は random.Random 互換 (テストで固定シードを渡す)。省略時は
        random モジュール (毎回違う値)。"""
        if rng is None:
            rng = random
        if difficulty not in DIFFICULTY_SCORE_RANGES:
            return LIVE_SCORE
        factor = 1.0
        if deck_power:
            ratio = deck_power / DECK_POWER_BASELINE
            if ratio > 1:
                factor = max(1.0, ratio * DECK_POWER_SAFETY)
        lo, hi = DIFFICULTY_SCORE_RANGES[difficulty]
        hi = int(hi * factor)
        score = rng.randint(lo, hi)
        if total_note_count is not None and total_note_count > 0:
            cap = int(total_note_count * SCORE_PER_NOTE_CAP * factor)
            if score > cap:
                score = cap
        abs_cap = int(SCORE_ABSOLUTE_CAP * factor)
        if score > abs_cap:
            score = abs_cap
        return score

    @staticmethod
    def live_wait_seconds(rng=None):
        """ライブ開始→クリアの待機秒数を 60〜63 秒でランダムに決める (v2.3.12)。
        60 秒で 200 になることは実サーバーで確定済みで、60〜63 秒のランダムは
        ユーザー指定の許容範囲 (2026-11-29 14:30)。毎回ちょうど 60 秒だと
        機械的な均一さになるため、ライブごとに引き直す。
        rng は random.Random 互換 (テストで固定値を渡す)。省略時は
        random モジュール (毎回違う値)。"""
        if rng is None:
            rng = random
        return rng.uniform(LIVE_WAIT_SECONDS, LIVE_WAIT_MAX_SECONDS)

    def run_live_once(self, wait_seconds=None, score=None, sleep_fn=None,
                      music_id=1, music_difficulty_id=1, music_vocal_id=1,
                      total_note_count=220, boost_count=0, difficulty=None,
                      deck_power=None, master=None, rng=None):
        """ライブ 1 回: 開始 -> 最低 60 秒待機 -> クリア。
        サーバーは開始〜クリアの経過時間 (曲の演奏時間) を検証しているため、
        待機なしでクリアを送ると 409 invalid_live になる。
        music_id / music_difficulty_id (musicDifficulties の行 id) /
        music_vocal_id で曲・難易度を指定する (既定は Tell Your World easy)。
        boost_count は使うブースト (0〜10。11 は開始時 500 で拒否)。
        クリア時の perfectCount / maxCombo / tapCount は total_note_count
        (その難易度の総ノーツ数) を使う。
        スコア: 明示指定があればそれを使う。無ければ難易度から決める
        (score_for_difficulty、v2.3.10)。難易度も無ければ LIVE_SCORE (80000)。
        deck_power (デッキ総パワー) を渡すと、デッキが強いほどスコアの
        上限が上がる (v2.3.11)。master を渡すと、ここで get_user して
        デッキ総パワーを取ってから決める (取れなければ従来通り)。
        クリアが 409 なら、スコアが高すぎる見込みのため、スコアを下げて
        (半分、最低 25,000) 新しいライブで 1 回だけやり直す (同じ liveId の
        再送ではなく、新しいライブでやり直す)。再送も 409 ならそのまま失敗。
        待機秒数: wait_seconds を明示した場合はその値をそのまま使う。
        省略時は live_wait_seconds() で 60〜63 秒をライブごとに引く (v2.3.12)。
        戻り値は {userLiveId, score, beforeEventPoint, afterEventPoint,
        eventPointGain, expResult, response}。score は実際に使った値
        (再送した場合は再送時の値)。"""
        wait = (self.live_wait_seconds(rng) if wait_seconds is None
                else wait_seconds)
        sleep = time.sleep if sleep_fn is None else sleep_fn
        if score is None:
            dp = deck_power
            if dp is None and master is not None:
                # デッキ総パワーを取ってスコアに反映する (v2.3.11)。
                # 取れなければ従来通り (base 範囲)。
                try:
                    dp = self.deck_total_power(master, self.get_user())
                except Exception:  # noqa: BLE001 - パワー取得の失敗は無視
                    dp = None
            score = self.score_for_difficulty(difficulty, total_note_count,
                                              deck_power=dp)
        started = self.live_start(music_id=music_id,
                                  music_difficulty_id=music_difficulty_id,
                                  music_vocal_id=music_vocal_id,
                                  boost_count=boost_count)
        user_live_id = started.get("userLiveId")
        sleep(wait)
        try:
            cleared = self.live_clear(user_live_id, score=score,
                                      perfect_count=total_note_count,
                                      max_combo=total_note_count,
                                      tap_count=total_note_count)
        except SekaiApiError as e:
            if getattr(e, "status", None) != 409:
                raise
            # 409 (スコアが高すぎる見込み)。スコアを下げて新しいライブで
            # 1 回だけやり直す。同じ liveId の再送ではない。
            retry_score = max(25000, score // 2)
            started = self.live_start(music_id=music_id,
                                      music_difficulty_id=music_difficulty_id,
                                      music_vocal_id=music_vocal_id,
                                      boost_count=boost_count)
            user_live_id = started.get("userLiveId")
            # やり直し側も待機を引き直す (省略時のみ。明示時は同じ値)。
            sleep(self.live_wait_seconds(rng) if wait_seconds is None
                  else wait_seconds)
            cleared = self.live_clear(user_live_id, score=retry_score,
                                      perfect_count=total_note_count,
                                      max_combo=total_note_count,
                                      tap_count=total_note_count)
            score = retry_score
        before = cleared.get("beforeEventPoint")
        after = cleared.get("afterEventPoint")
        gain = None
        if isinstance(after, (int, float)):
            # 新規垢では beforeEventPoint が返らない (0 の見込み) ことがある。
            gain = after - (before if isinstance(before, (int, float)) else 0)
        return {
            "userLiveId": user_live_id,
            "score": score,
            "beforeEventPoint": before,
            "afterEventPoint": after,
            "eventPointGain": gain,
            "expResult": cleared.get("userExpResult"),
            "response": cleared,
        }

    @staticmethod
    def boost_stock_of(user_data):
        """suite/user からブースト在庫 (userBoost.current) を取る。"""
        return (user_data.get("userBoost") or {}).get("current") or 0

    @staticmethod
    def boost_items_of(user_data):
        """suite/user からドリンク所持数 {boostItemId: quantity} を取る。
        (v1.1 では回復に使わない。表示用。)"""
        items = {}
        for it in user_data.get("userBoostItems") or []:
            items[it.get("boostItemId")] = it.get("quantity") or 0
        return items

    def get_boost_state(self):
        """現在のブースト在庫とドリンク所持数を返す (stock, items)。"""
        user_data = self.get_user()
        return self.boost_stock_of(user_data), self.boost_items_of(user_data)

    @staticmethod
    def _boost_stock_from_response(resp, fallback):
        """クリア応答の updatedResources.userBoost.current から在庫を取る。
        無ければ fallback (想定の残り) を使う。ランクアップの +10 回復が
        あるため、消費分を引くだけでは合わない。"""
        if isinstance(resp, dict):
            current = ((resp.get("updatedResources") or {}).get("userBoost")
                       or {}).get("current")
            if isinstance(current, int):
                return current
        return fallback

    # ------------------------------------------------------------------
    # イベントボーナスデッキ (実サーバーで式まで確定。EVENT_BONUS_NOTES.md)
    # イベントポイント = 基礎値 × (1 + デッキボーナス率) × ブースト倍率。
    # カード 1 枚のボーナス = キャラボーナス (75 or 25) + レアリティボーナス。
    # ------------------------------------------------------------------
    @staticmethod
    def current_event(master, now_ms=None):
        """現在開催中のイベントを返す (無ければ None)。
        startAt <= now <= aggregateAt (無ければ closedAt) のもの。
        複数あれば aggregateAt が最も遅いもの。"""
        now = now_ms if now_ms is not None else int(time.time() * 1000)
        best = None
        best_end = None
        for ev in master.get("events") or []:
            start = ev.get("startAt")
            end = ev.get("aggregateAt") or ev.get("closedAt")
            if start is None or end is None:
                continue
            if start <= now <= end:
                if best_end is None or end > best_end:
                    best = ev
                    best_end = end
        return best

    @staticmethod
    def event_bonus_rates(master, event_id):
        """eventDeckBonuses から {(gameCharacterUnitId or None, cardAttr):
        bonusRate} を作る。gameCharacterUnitId が無い行は全キャラ共通
        (その属性のカード全てに適用されるボーナス)。"""
        out = {}
        for e in master.get("eventDeckBonuses") or []:
            if e.get("eventId") != event_id:
                continue
            out[(e.get("gameCharacterUnitId"), e.get("cardAttr"))] = (
                e.get("bonusRate") or 0)
        return out

    @staticmethod
    def _char_unit_map(master):
        """{gameCharacterId: gameCharacterUnitId} (gameCharacterUnits から)。"""
        return {g.get("gameCharacterId"): g.get("id")
                for g in master.get("gameCharacterUnits") or []
                if g.get("gameCharacterId") is not None}

    @staticmethod
    def _rarity_bonus_map(master):
        """{(cardRarityType, masterRank): bonusRate}
        (eventRarityBonusRates から)。"""
        return {(r.get("cardRarityType"), r.get("masterRank")):
                r.get("bonusRate") or 0
                for r in master.get("eventRarityBonusRates") or []}

    @classmethod
    def card_bonus_rate(cls, card, master, event_id, user_card=None):
        """カード 1 枚のイベントボーナス (%) を計算する。
        card はマスターの cards 行、user_card は userCards 行
        (masterRank 用。省略時は masterRank 0)。
        キャラボーナス (gameCharacterUnitId + attr で引く。無ければ attr のみ)
        + レアリティボーナス (cardRarityType + masterRank)。"""
        rates = cls.event_bonus_rates(master, event_id)
        unit_id = cls._char_unit_map(master).get(card.get("characterId"))
        bonus = rates.get((unit_id, card.get("attr")))
        if bonus is None:
            bonus = rates.get((None, card.get("attr")), 0)
        mr = (user_card or {}).get("masterRank") or 0
        bonus += cls._rarity_bonus_map(master).get(
            (card.get("cardRarityType"), mr), 0)
        return round(float(bonus), 1)

    @classmethod
    def best_bonus_deck(cls, master, user_cards, event_id=None):
        """所持カードから最良ボーナスデッキを選ぶ。
        user_cards は userCards 行のリスト。event_id 省略時は開催中のイベント。
        戻り値は {"eventId", "cardIds": [5 枚], "bonusRate": 合計%}。
        ボーナス上位 5 枚・キャラ重複なし (同じキャラはボーナスが高い方だけ)。
        イベントが無い・カードが 5 枚未満なら None。"""
        if event_id is None:
            ev = cls.current_event(master)
            if ev is None:
                return None
            event_id = ev.get("id")
        cards = {c.get("id"): c for c in master.get("cards") or []}
        rates = cls.event_bonus_rates(master, event_id)
        char_unit = cls._char_unit_map(master)
        rarity = cls._rarity_bonus_map(master)
        by_char = {}
        for uc in user_cards or []:
            card = cards.get(uc.get("cardId"))
            if card is None:
                continue
            unit_id = char_unit.get(card.get("characterId"))
            bonus = rates.get((unit_id, card.get("attr")))
            if bonus is None:
                bonus = rates.get((None, card.get("attr")), 0)
            mr = uc.get("masterRank") or 0
            bonus += rarity.get((card.get("cardRarityType"), mr), 0)
            bonus = round(float(bonus), 1)
            ch = card.get("characterId")
            cur = by_char.get(ch)
            if cur is None or bonus > cur[0]:
                by_char[ch] = (bonus, uc.get("cardId"))
        ranked = sorted(by_char.values(), key=lambda x: -x[0])
        if len(ranked) < 5:
            return None
        top = ranked[:5]
        return {"eventId": event_id,
                "cardIds": [cid for _b, cid in top],
                "bonusRate": round(sum(b for b, _cid in top), 1)}

    @classmethod
    def deck_bonus_rate(cls, master, card_ids, event_id=None, user_cards=None):
        """指定デッキ (cardId 5 枚) のボーナス率合計 (%)。
        user_cards があれば masterRank を反映する (無ければ 0 として計算)。"""
        if event_id is None:
            ev = cls.current_event(master)
            if ev is None:
                return None
            event_id = ev.get("id")
        cards = {c.get("id"): c for c in master.get("cards") or []}
        uc_map = {u.get("cardId"): u for u in user_cards or []}
        total = 0
        for cid in card_ids:
            card = cards.get(cid)
            if card is None:
                continue
            total += cls.card_bonus_rate(card, master, event_id,
                                        uc_map.get(cid))
        return round(float(total), 1)

    @classmethod
    def current_deck_bonus(cls, master, user_data, event_id=None):
        """現在のデッキ 1 のボーナスを計算する。
        戻り値は {"eventId", "cardIds", "bonusRate"} (イベントが無い場合 None)。"""
        if event_id is None:
            ev = cls.current_event(master)
            if ev is None:
                return None
            event_id = ev.get("id")
        for d in user_data.get("userDecks") or []:
            if d.get("deckId") == 1:
                card_ids = [d.get(f"member{i}") for i in range(1, 6)]
                card_ids = [c for c in card_ids if c is not None]
                if len(card_ids) != 5:
                    return None
                rate = cls.deck_bonus_rate(master, card_ids, event_id,
                                           user_data.get("userCards") or [])
                return {"eventId": event_id, "cardIds": card_ids,
                        "bonusRate": rate}
        return None

    @staticmethod
    def bonus_rate_text(bonus_rate):
        """「ボーナス 325% (x4.25)」の表示文。bonus_rate が None なら ""。"""
        if bonus_rate is None:
            return ""
        rate = round(float(bonus_rate), 1)
        rate_s = str(int(rate)) if rate == int(rate) else str(rate)
        mult = 1 + rate / 100
        return f"ボーナス {rate_s}% (x{mult:.2f})"

    def set_deck(self, card_ids, user_data=None, deck_id=1):
        """デッキを指定カードで編成する。PUT user/{userId}/deck。
        leader は 1 枚目、subLeader は 2 枚目 (メンバー内にする)。
        デッキ名は現在のものを維持する。戻り値はレスポンス。"""
        if len(card_ids) != 5:
            raise SekaiApiError("デッキは 5 枚で指定すること")
        if user_data is None:
            user_data = self.get_user()
        name = "ユニット01"
        for d in user_data.get("userDecks") or []:
            if d.get("deckId") == deck_id:
                name = d.get("name") or name
                break
        deck = {"userId": self.user_id, "deckId": deck_id, "name": name,
                "leader": card_ids[0], "subLeader": card_ids[1],
                "member1": card_ids[0], "member2": card_ids[1],
                "member3": card_ids[2], "member4": card_ids[3],
                "member5": card_ids[4]}
        return self._request(
            "PUT", f"/user/{self.user_id}/deck",
            {"userDeckUpdates": [{"isDeleted": False, "userDeck": deck}]},
            need_auth=True, need_cookie=True)

    def arrange_best_bonus_deck(self, master, event_id=None, user_data=None):
        """最良ボーナスデッキに自動編成する。失敗しても例外は投げない。
        戻り値は {"arranged": bool, "eventId", "cardIds", "bonusRate",
        "reason"/"error"}。既に最良 (同じ 5 枚) なら arranged=False
        (reason="already_best")。デッキ PUT に失敗したら元のデッキのまま
        arranged=False (error に原因)。呼び出し側はライブを続行すること。"""
        try:
            if user_data is None:
                user_data = self.get_user()
            best = self.best_bonus_deck(
                master, user_data.get("userCards") or [], event_id)
            if best is None:
                return {"arranged": False, "reason": "no_event_or_cards"}
            current = None
            for d in user_data.get("userDecks") or []:
                if d.get("deckId") == 1:
                    current = [d.get(f"member{i}") for i in range(1, 6)]
                    break
            if current is not None and set(current) == set(best["cardIds"]):
                return {"arranged": False, "reason": "already_best",
                        "eventId": best["eventId"], "cardIds": best["cardIds"],
                        "bonusRate": best["bonusRate"]}
            self.set_deck(best["cardIds"], user_data=user_data)
            return {"arranged": True, "eventId": best["eventId"],
                    "cardIds": best["cardIds"], "bonusRate": best["bonusRate"]}
        except SekaiApiError as e:
            if is_detection_error(e):
                # bot 検知・認証要求を「編成失敗」として握り潰さない (v2.3.12)。
                raise
            message, status, error_code = _cause_parts(e)
            return {"arranged": False,
                    "error": f"{message} (status={status}"
                             f"{', errorCode=' + error_code if error_code else ''})"}
        except Exception as e:  # noqa: BLE001 - 編成失敗はライブを妨げない
            return {"arranged": False, "error": f"{e!r}"}

    # ------------------------------------------------------------------
    # 楽曲購入 (ミュージックカード) — 静的解析のみ、実サーバー未検証
    # 楽曲ショップ shopId=2、全 550 件のコストは material 13
    # (ミュージックカード) × 10。バーチャルコインでもクリスタルでもない。
    # ユーザーの「1 曲 = 1 枚」とは食い違う (マスター上は 10 枚/曲) ため、
    # コストはマスターから読む (ハードコードしない)。
    # ------------------------------------------------------------------
    @staticmethod
    def music_shop_items(master):
        """楽曲ショップ (shopId=2) の購入対象一覧をマスター順に返す。
        各要素は {"shopItemId", "musicId", "costCards"}。
        コストに material 13 以外 (クリスタル等) が含まれる物は除外する
        (石を減らさないため)。"""
        boxes = {b.get("id"): b for b in master.get("resourceBoxes") or []}
        out = []
        for item in master.get("shopItems") or []:
            if item.get("shopId") != MUSIC_SHOP_ID:
                continue
            costs = item.get("costs") or []
            if not costs:
                continue
            card_cost = None
            ok = True
            for c in costs:
                cost = c.get("cost") or {}
                if (cost.get("resourceType") == "material"
                        and cost.get("resourceId") == MUSIC_CARD_MATERIAL_ID):
                    card_cost = cost.get("quantity") or 0
                else:
                    ok = False  # ミュージックカード以外の支払いはしない
            if not ok or card_cost is None:
                continue
            details = (boxes.get(item.get("resourceBoxId")) or {}).get(
                "details") or []
            music_id = None
            for d in details:
                if d.get("resourceType") == "music":
                    music_id = d.get("resourceId")
                    break
            if music_id is None:
                continue
            out.append({"shopItemId": item.get("id"), "musicId": music_id,
                        "costCards": card_cost})
        return out

    def buy_shop_item(self, shop_id, shop_item_id):
        """ショップ購入。POST user/{userId}/shop/{shopId}/item/{shopItemId}。
        ボディは UserShopRequest {shopId, shopItemId}。戻り値はレスポンス。
        (PostUserShopAPI、dump.cs:140467。実サーバー未検証)"""
        return self._request(
            "POST", f"/user/{self.user_id}/shop/{shop_id}/item/{shop_item_id}",
            {"shopId": shop_id, "shopItemId": shop_item_id},
            need_auth=True, need_cookie=True)

    def buy_all_music(self, master, user_data=None, progress_callback=None,
                      log_callback=None):
        """購入可能な全楽曲をミュージックカードで購入する。
        - 所持済みの曲はスキップ。残りカードで買える分だけ買い、
          足りない曲はスキップ。マスターの並び順。
        - クリスタルは使わない (コストに material 13 以外が含まれる物は
          music_shop_items() で除外済み)。
        - 失敗しても止めない (log に原因を記録して次へ進む)。
          ただし連続 3 回失敗したら API 自体がおかしいとみて打ち切る。
        戻り値は {bought, boughtMusicIds, skippedOwned, skippedPoor,
        spentCards, cardsLeft, failed, aborted}。
        購入 API は静的解析のみ (実サーバー未検証)。"""
        if user_data is None:
            user_data = self.get_user()
        owned = {m.get("musicId") for m in user_data.get("userMusics") or []}
        cards = 0
        for um in user_data.get("userMaterials") or []:
            if um.get("materialId") == MUSIC_CARD_MATERIAL_ID:
                cards = um.get("quantity") or 0
                break
        items = self.music_shop_items(master)
        bought = []
        skipped_owned = 0
        skipped_poor = 0
        failed = 0
        consecutive_failures = 0
        aborted = False
        spent = 0
        for it in items:
            if it["musicId"] in owned:
                skipped_owned += 1
                continue
            if cards < it["costCards"]:
                skipped_poor += 1
                continue
            try:
                self.buy_shop_item(MUSIC_SHOP_ID, it["shopItemId"])
            except SekaiApiError as e:
                if is_detection_error(e):
                    # bot 検知・認証要求では購入を続けない (v2.3.12)。
                    raise
                failed += 1
                consecutive_failures += 1
                if log_callback is not None:
                    message, status, error_code = _cause_parts(e)
                    log_callback({"userId": self.user_id, "stage": "楽曲購入",
                                  "result": "失敗",
                                  "cause": f"shopItemId {it['shopItemId']} "
                                           f"(musicId {it['musicId']}): {message}",
                                  "status": status, "error_code": error_code,
                                  "note": "この曲だけ失敗。次の曲へ進む"})
                if consecutive_failures >= 3:
                    aborted = True
                    break
                continue
            consecutive_failures = 0
            cards -= it["costCards"]
            spent += it["costCards"]
            bought.append(it["musicId"])
            owned.add(it["musicId"])
            if progress_callback is not None:
                progress_callback({"stage": "music_shop", "done": len(bought),
                                   "total": len(items), "spentCards": spent,
                                   "cardsLeft": cards})
        return {"bought": len(bought), "boughtMusicIds": bought,
                "skippedOwned": skipped_owned, "skippedPoor": skipped_poor,
                "spentCards": spent, "cardsLeft": cards, "failed": failed,
                "aborted": aborted}

    def clear_purchased_songs_ap(self, master, bought_music_ids,
                                 progress_callback=None, log_callback=None,
                                 score=None, wait_seconds=None, sleep_fn=None,
                                 stop_event=None):
        """購入済み楽曲を easy→normal→hard→expert→master の順に
        AP フルコンボでクリアする (石垢作成フローの追加工程)。
        - bought_music_ids は buy_all_music() の戻り値 boughtMusicIds。
        - 1 曲ずつ、5 難易度を回す。1 ライブ = 開始 -> 60 秒待機 -> クリア
          (run_live_once)。AP 送信値は perfectCount=総ノーツ数、
          他 0、maxCombo=総ノーツ数、life=1000、tapCount=総ノーツ数
          (総ノーツ数は musicDifficulties の totalNoteCount)。
          スコアは難易度ごとに決める (score_for_difficulty、v2.3.10)。
          score を明示指定した場合は全難易度でその値を使う。
          ブーストは使わない (0)。ライブボーナスの消費も 0。
        - 個別の失敗は記録して次へ進む (中断しない)。マスターに無い難易度は
          スキップ。失敗しても垢作成は完了扱い (楽曲全購入と同じ扱い)。
        - stop_event (threading.Event) がセットされたら、その場で止めて
          ここまでの部分結果を返す (v2.3.10 の作成停止)。
        戻り値は {songs, lives, cleared, failed, skipped, crystalsGained,
        expGained, eventPointGained, rankBefore, rankAfter,
        missionsReceived, missionCrystals, perSong}。
        perSong は 1 曲ずつ {musicId, title, lives: [{difficulty, ok,
        eventPointGain, expResult, fullComboFlg, fullPerfectFlg, error}]}。
        crystalsGained / expGained は工程前後の get_user 差分。
        missionsReceived は工程後に達成済みになったミッションの受け取り
        ({missionType: 件数}、主に live_mission)。"""
        bought = [m for m in (bought_music_ids or []) if m is not None]
        if not bought:
            # 買った曲が無ければ何もしない (get_user も呼ばない)。
            return {"songs": 0, "lives": 0, "cleared": 0, "failed": 0,
                    "skipped": 0, "crystalsGained": 0, "expGained": 0,
                    "eventPointGained": 0, "rankBefore": None,
                    "rankAfter": None, "missionsReceived": {},
                    "missionCrystals": 0, "perSong": []}
        # 曲ごとの存在する難易度をマスターから先に数えて進捗の分母にする。
        have_diff = {}
        for d in master.get("musicDifficulties") or []:
            if d.get("musicId") in bought:
                have_diff.setdefault(d.get("musicId"), set()).add(
                    d.get("musicDifficulty"))
        total_lives = sum(
            len([x for x in DIFFICULTY_NAMES if x in have_diff.get(m, set())])
            for m in bought)
        user0 = self.get_user()
        crystals0 = self.crystals_of(user0)
        gd0 = (user0.get("userGamedata") or {})
        rank_before = gd0.get("rank")
        exp_before = gd0.get("totalExp")
        # デッキ総パワー (v2.3.11)。工程中はデッキが変わらないため
        # 開始時の値を使い回す (カードのレベルアップ分は無視 = 安全側)。
        deck_power = self.deck_total_power(master, user0)
        cleared = 0
        failed = 0
        skipped = 0
        lives_done = 0
        event_point_total = 0
        per_song = []
        stopped = False
        for music_id in bought:
            title = next((m.get("title") for m in master.get("musics") or []
                          if m.get("id") == music_id), f"music {music_id}")
            song_lives = []
            for diff in DIFFICULTY_NAMES:
                if stop_event is not None and stop_event.is_set():
                    # 作成停止。ここまでの部分結果で返す。
                    stopped = True
                    break
                if diff not in have_diff.get(music_id, set()):
                    skipped += 1
                    song_lives.append({"difficulty": diff, "ok": None,
                                       "skipped": True})
                    continue
                try:
                    params = self.resolve_live_params(master, music_id, diff)
                except SekaiApiError as e:
                    skipped += 1
                    song_lives.append({"difficulty": diff, "ok": None,
                                       "skipped": True,
                                       "error": str(e)})
                    if log_callback is not None:
                        message, status, error_code = _cause_parts(e)
                        log_callback({"userId": self.user_id,
                                      "stage": "楽曲クリア",
                                      "result": "スキップ",
                                      "cause": f"{title} {diff}: {message}",
                                      "status": status,
                                      "error_code": error_code,
                                      "note": "この難易度だけスキップ"})
                    continue
                # スコアは難易度ごとに決める (v2.3.10)。明示指定があればそれを使う。
                # デッキが強いほど上限が上がる (v2.3.11、deck_power は開始時の値)。
                live_score = (score if score is not None
                              else self.score_for_difficulty(
                                  diff, params["totalNoteCount"],
                                  deck_power=deck_power))
                try:
                    out = self.run_live_once(
                        wait_seconds=wait_seconds, score=live_score,
                        sleep_fn=sleep_fn, music_id=music_id,
                        music_difficulty_id=params["musicDifficultyId"],
                        music_vocal_id=params["musicVocalId"],
                        total_note_count=params["totalNoteCount"],
                        boost_count=0, difficulty=diff,
                        deck_power=deck_power)
                except SekaiApiError as e:
                    if is_detection_error(e):
                        # bot 検知・認証要求では次の難易度へ進まない (v2.3.12)。
                        raise
                    failed += 1
                    lives_done += 1
                    song_lives.append({"difficulty": diff, "ok": False,
                                       "error": str(e),
                                       "status": getattr(e, "status", None)})
                    if log_callback is not None:
                        message, status, error_code = _cause_parts(e)
                        log_callback({"userId": self.user_id,
                                      "stage": "楽曲クリア",
                                      "result": "失敗", "cause": message,
                                      "status": status,
                                      "error_code": error_code,
                                      "note": f"{title} {diff} だけ失敗。"
                                              "次の難易度へ進む"})
                    if progress_callback is not None:
                        progress_callback({"stage": "song_clear",
                                           "done": lives_done,
                                           "total": total_lives,
                                           "song": title, "difficulty": diff})
                    continue
                cleared += 1
                lives_done += 1
                gain = out.get("eventPointGain") or 0
                event_point_total += gain
                resp = out.get("response") or {}
                song_lives.append({"difficulty": diff, "ok": True,
                                   "score": out.get("score"),
                                   "eventPointGain": gain,
                                   "expResult": out.get("expResult"),
                                   "fullComboFlg": resp.get("fullComboFlg"),
                                   "fullPerfectFlg": resp.get("fullPerfectFlg"),
                                   "scoreRank": resp.get("scoreRank")})
                if progress_callback is not None:
                    progress_callback({"stage": "song_clear",
                                       "done": lives_done,
                                       "total": total_lives,
                                       "song": title, "difficulty": diff})
            per_song.append({"musicId": music_id, "title": title,
                             "lives": song_lives})
            if stopped:
                break
        user1 = self.get_user()
        crystals1 = self.crystals_of(user1)
        gd1 = (user1.get("userGamedata") or {})
        # 工程後に達成済みになったミッション (主に live_mission) を受け取る。
        missions_received = {}
        mission_crystals = 0
        try:
            missions_received = self._receive_achieved_missions(log_callback)
            user2 = self.get_user()
            mission_crystals = self.crystals_of(user2) - crystals1
            crystals1 = self.crystals_of(user2)
            gd1 = (user2.get("userGamedata") or {})
        except SekaiApiError as e:
            if is_detection_error(e):
                raise
            if log_callback is not None:
                message, status, error_code = _cause_parts(e)
                log_callback({"userId": self.user_id, "stage": "楽曲クリア",
                              "result": "失敗", "cause": message,
                              "status": status, "error_code": error_code,
                              "note": "ミッション受け取りをスキップ"})
        exp_before_v = exp_before if isinstance(exp_before, (int, float)) else 0
        exp_after_v = gd1.get("totalExp")
        exp_after_v = exp_after_v if isinstance(exp_after_v, (int, float)) else 0
        return {"songs": len(bought), "lives": lives_done,
                "cleared": cleared, "failed": failed, "skipped": skipped,
                "crystalsGained": crystals1 - crystals0,
                "expGained": exp_after_v - exp_before_v,
                "eventPointGained": event_point_total,
                "rankBefore": rank_before, "rankAfter": gd1.get("rank"),
                "missionsReceived": missions_received,
                "missionCrystals": mission_crystals,
                "perSong": per_song, "stopped": stopped}

    def run_live_loop(self, live_params, boost=10, score=None,
                      wait_seconds=None, sleep_fn=None, progress_callback=None,
                      max_lives=50, master=None, event_id=None,
                      arrange_deck=True, stop_event=None, log_callback=None):
        """ブーストが 0 になるまでライブを繰り返す (回復なし)。
        - boost == 0: 1 回だけ回す (ブースト無し)。
        - boost > 0: 在庫がある限り回す。在庫が選んだブースト未満なら残り全部で
          回す (例: 在庫 5・boost 10 なら boost 5 で 1 回)。
          在庫が 0 になったら止まる。回復はしない (ドリンク回復は未検証のため
          v1.2 では外してある。有償石での回復はしない)。
        - stop_event (threading.Event) を渡すと、1 回終わるたびに確認し、
          セットされていたらその場で止まる (stoppedReason="stopped_by_user")。
          実行中のライブは最後まで回す (途中で切らない)。
        - 在庫は get_user とクリア応答の updatedResources.userBoost から取る。
        - master を渡すとライブ前に最良ボーナスデッキへ自動編成する
          (失敗したら元のデッキで続行し、戻り値の deck に原因を入れる)。
        - ライブ 1 回ごとに達成済みミッションを受け取る (v2.3.9)。
          代行は同じ曲・難易度を繰り返すため楽曲アチーブメントは 1 回きりで、
          継続的な石の出どころは live_mission だけ。以前は受け取りを
          一度も呼ばず、達成済みが未受取のまま溜まっていた (実機で確認)。
          受け取りに失敗してもライブは続ける (ログに残すだけ)。
        live_params は resolve_live_params() の戻り値。
        スコア: 明示指定があればそれを使う。無ければ難易度から決める
        (score_for_difficulty、v2.3.10)。1 ライブごとに新しいランダム値を取る。
        live_params に difficulty が無ければ LIVE_SCORE (80000)。
        master を渡すと、ライブ前にデッキ総パワーを取ってスコアの上限に
        反映する (v2.3.11。デッキが強いほど上限が上がる)。編成は
        arrange_deck=True のときだけ行う (パネルは arrange_deck=False で
        デッキを変えずにパワーだけ見る)。
        戻り値は {lives, totalEventPointGain, finalBoost, stoppedReason, deck,
        missionsReceived, missionCrystals, deckPower}。
        deckPower はライブ開始時のデッキ総パワー (master が無い場合 None)。
        lives は 1 回ずつ {boostUsed, eventPointGain, userLiveId, score}。
        stoppedReason は "boost_empty" (ブーストが 0 になった) / "done_once"
        (boost 0 で 1 回) / "max_lives" / "stopped_by_user" (ユーザーによる終了)。
        deck は arrange_best_bonus_deck()
        の戻り値 (master を渡さなければ None)。
        missionsReceived は受け取ったミッションの系統ごとの件数
        ({missionType: 件数})、missionCrystals はミッションで獲得した石の合計
        (受け取り前後の get_user 差分)。"""
        if boost < 0 or boost > BOOST_MAX_USE:
            raise SekaiApiError(
                f"ブーストは 0〜{BOOST_MAX_USE} で指定すること (指定: {boost})")
        # ライブ開始前の所持確認 (v2.3.9)。未所持の曲は live_start が 404 で
        # 落ちるため、開始を呼ばず分かりやすいエラーにする。確認自体が
        # 失敗したときは進む (live_start 側の 404 メッセージが原因を伝える)。
        self.check_music_owned(live_params["musicId"])
        lives = []
        total_gain = 0
        deck_info = None
        missions_received_total = {}
        mission_crystals_total = 0

        def _collect_missions():
            """ライブ 1 回分の達成済みミッションを受け取る。
            戻り値は ({missionType: 件数}, 獲得石)。
            失敗してもライブは続ける (ログに残すだけ)。"""
            nonlocal mission_crystals_total
            try:
                crystals_before = self.crystals_of(self.get_user())
                received = self._receive_achieved_missions(log_callback)
                crystals_after = self.crystals_of(self.get_user())
                gained = crystals_after - crystals_before
                for mission_type, count in received.items():
                    missions_received_total[mission_type] = \
                        missions_received_total.get(mission_type, 0) + count
                mission_crystals_total += gained
                return received, gained
            except Exception as e:  # noqa: BLE001 - 受け取り失敗でもライブは続ける
                if is_detection_error(e):
                    # bot 検知・認証要求ではライブを続けない (v2.3.12)。
                    raise
                if log_callback is not None:
                    message, status, error_code = _cause_parts(e)
                    log_callback({"userId": self.user_id, "stage": "ミッション",
                                  "result": "失敗", "cause": message,
                                  "status": status, "error_code": error_code,
                                  "note": "ミッション受け取りをスキップしてライブを続ける"})
                return {}, 0

        if arrange_deck and master is not None:
            # ライブ前に最良ボーナスデッキへ自動編成 (失敗しても続行)。
            deck_info = self.arrange_best_bonus_deck(master, event_id=event_id)
        stock, _items = self.get_boost_state()
        # デッキ総パワー (v2.3.11)。編成後 (編成した場合) のデッキで取る。
        # master が無ければ None (従来通りの範囲)。取れなくても続行。
        deck_power = None
        if master is not None:
            try:
                deck_power = self.deck_total_power(master, self.get_user())
            except Exception:  # noqa: BLE001 - パワー取得の失敗は無視
                deck_power = None

        def _once(use):
            # スコアは 1 ライブごとに難易度から決め直す (v2.3.10、毎回違う値)。
            # デッキが強いほど上限が上がる (v2.3.11)。
            live_score = (score if score is not None
                          else self.score_for_difficulty(
                              live_params.get("difficulty"),
                              live_params["totalNoteCount"],
                              deck_power=deck_power))
            out = self.run_live_once(
                wait_seconds=wait_seconds, score=live_score, sleep_fn=sleep_fn,
                music_id=live_params["musicId"],
                music_difficulty_id=live_params["musicDifficultyId"],
                music_vocal_id=live_params["musicVocalId"],
                total_note_count=live_params["totalNoteCount"],
                boost_count=use, difficulty=live_params.get("difficulty"),
                deck_power=deck_power)
            gain = out.get("eventPointGain") or 0
            lives.append({"boostUsed": use, "eventPointGain": gain,
                          "userLiveId": out.get("userLiveId"),
                          "score": out.get("score")})
            return gain, out

        def _progress(done, use, gain, stock_now, received, gained):
            if progress_callback is not None:
                progress_callback({"stage": "live_loop", "done": done,
                                   "boostUsed": use, "eventPointGain": gain,
                                   "totalEventPointGain": total_gain,
                                   "stock": stock_now,
                                   "missionsReceived": received,
                                   "missionCrystals": gained,
                                   "missionsReceivedTotal": dict(missions_received_total),
                                   "missionCrystalsTotal": mission_crystals_total})

        if boost == 0:
            gain, out = _once(0)
            total_gain += gain
            stock = self._boost_stock_from_response(out.get("response"), stock)
            received, gained = _collect_missions()
            _progress(1, 0, gain, stock, received, gained)
            return {"lives": lives, "totalEventPointGain": total_gain,
                    "finalBoost": stock, "stoppedReason": "done_once",
                    "deck": deck_info,
                    "missionsReceived": missions_received_total,
                    "missionCrystals": mission_crystals_total,
                    "deckPower": deck_power}
        reason = "boost_empty"
        while len(lives) < max_lives:
            if stop_event is not None and stop_event.is_set():
                reason = "stopped_by_user"
                break
            if stock <= 0:
                break
            use = min(boost, stock)
            gain, out = _once(use)
            total_gain += gain
            stock = self._boost_stock_from_response(out.get("response"),
                                                    stock - use)
            received, gained = _collect_missions()
            _progress(len(lives), use, gain, stock, received, gained)
        else:
            reason = "max_lives"
        return {"lives": lives, "totalEventPointGain": total_gain,
                "finalBoost": stock, "stoppedReason": reason,
                "deck": deck_info,
                "missionsReceived": missions_received_total,
                "missionCrystals": mission_crystals_total,
                "deckPower": deck_power}

    def read_story(self, story_type, episode_id, user_id=None):
        """ストーリー 1 話読了。POST user/{userId}/story/{storyType}/episode/{episodeId}
        (空ボディ {}。プローブは {} で 200 を確認)。
        戻り値は {"result": ..., "response": ...}。result は:
          "read"          200 新規読了 (報酬あり。obtainedResources に jewel 等)
          "already_read"  204 既読
          "before_unread" 409 前の話未読
          "not_ready"     403 条件未達 (イベントポイント不足・期間外等)
          "unavailable"   404 その話自体が無い (終了済みイベントの第3話以降等。
                          想定内のためエラー扱いにしない。実サーバーで確認:
                          event 140 ep4〜ep14 が 404 で 10 回連続し、
                          従来は連続エラー guard で中断していた)
        session_error は _request が再 auth リトライするのでここには来ない。
        409/403/404 以外のエラーは SekaiApiError のまま投げる。"""
        uid = user_id if user_id is not None else self.user_id
        if not uid:
            raise SekaiApiError("read_story には user_id が必要")
        try:
            resp = self._request(
                "POST", f"/user/{uid}/story/{story_type}/episode/{episode_id}", {},
                need_auth=True, need_cookie=True)
        except SekaiApiError as e:
            if is_detection_error(e):
                # bot 検知・認証要求を「条件未達 (403)」として読み飛ばさない
                # (v2.3.12)。423 話を送り続ける前に止める。
                raise
            if e.status == 204:
                return {"result": "already_read", "response": None}
            if e.status == 409:
                return {"result": "before_unread", "response": e.body}
            if e.status == 403 and not self._is_session_error(e):
                return {"result": "not_ready", "response": e.body}
            if e.status == 404:
                return {"result": "unavailable", "response": e.body}
            raise
        return {"result": "read", "response": resp}

    def receive_presents(self, present_ids, user_id=None):
        """プレゼント受け取り。POST user/{userId}/present {presentIds: [...]}。
        100 件ずつのバッチで呼ぶこと (212 件を 100+100+11 で受け取り済み)。
        戻り値は {updatedResources, receivedUserPresents}。"""
        uid = user_id if user_id is not None else self.user_id
        if not uid:
            raise SekaiApiError("receive_presents には user_id が必要")
        return self._request("POST", f"/user/{uid}/present",
                             {"presentIds": list(present_ids)},
                             need_auth=True, need_cookie=True)

    def receive_missions(self, mission_type, mission_ids, user_id=None):
        """ミッション受け取り。PUT user/{userId}/mission/{missionType}
        {missionIds: [...], eventMissionSelectableRewardId: 0,
         isClosedEventMissionSelectableReward: false}。
        missionId をパスに入れるのではない (missionType がパス)。
        戻り値は {updatedResources, obtainedRewards}。"""
        uid = user_id if user_id is not None else self.user_id
        if not uid:
            raise SekaiApiError("receive_missions には user_id が必要")
        return self._request(
            "PUT", f"/user/{uid}/mission/{mission_type}",
            {"missionIds": list(mission_ids),
             "eventMissionSelectableRewardId": 0,
             "isClosedEventMissionSelectableReward": False},
            need_auth=True, need_cookie=True)

    # ------------------------------------------------------------------
    # 石垢作成フロー
    # ------------------------------------------------------------------
    def run_stone_flow(self, master=None, progress_callback=None, log_callback=None,
                       master_cache_path=None, stop_event=None):
        """石垢作成フロー: チュートリアル全段階 -> マスター取得 (無ければ) ->
        ボーナスデッキ自動編成 -> ライブ 1 回 ->
        ストーリー一括読了 (unit -> special -> event) ->
        プレゼント受け取り -> ミッション受け取り -> 楽曲全購入 ->
        購入曲 AP フルコンボ周回。
        戻り値は {crystals, crystalsBefore, crystalsGained, tutorial, live,
        presentsReceived, presentsError, missionsReceived, progress, deck,
        music, songClear, stopped}。
        stop_event (threading.Event) がセットされたら、その場でフローを中断し、
        ここまでの部分結果を返す (v2.3.10 の作成停止)。中断しても
        呼び出し側は setup_inherit() で引き継ぎを発行できる。
        停止の確認は工程の切れ目で行い、長い工程 (ストーリー・楽曲クリア) は
        内部でも確認する (stop_event を渡す)。
        progress は {read, skipped, not_ready, error, unavailable, by_type}。
        deck は arrange_best_bonus_deck() の戻り値。
        music は buy_all_music() の戻り値。
        songClear は clear_purchased_songs_ap() の戻り値
        (購入曲を easy→master で AP クリア。失敗しても完了扱い)。
        master を渡さなければ、master_cache_path (data/master_summary.json) が
        読める dict ならそれを使い ({"stage": "master_cached"} を出す)、
        読めなければ get_master() で取る (その間も {"stage": "master"} で
        進捗を出す)。ダウンロードしたマスターは要約 (14 キー) に絞って
        master_cache_path に保存し、次の垢が再利用する
        (保存に失敗してもフローは続ける)。
        log_callback があれば工程ごとに
        {userId, stage, result, cause, status, error_code, note} を渡す
        (Bot が data/bot.log に記録する。失敗時は原因を必ず含める)。"""
        user0 = self.get_user()
        crystals_before = self.crystals_of(user0)
        tutorial_status = (user0.get("userTutorial") or {}).get("tutorialStatus")
        tutorial_done = self._run_tutorial(tutorial_status, progress_callback,
                                           log_callback)
        # 停止時の部分結果を返すためのデフォルト値。_finish() が読む。
        story = {"progress": {"read": 0, "skipped": 0, "not_ready": 0,
                              "error": 0, "unavailable": 0, "by_type": {}},
                 "stopped": False}
        live = None
        presents_received = 0
        presents_error = None
        missions_received = {}
        deck_info = None
        music = {"bought": 0, "boughtMusicIds": [], "skippedOwned": 0,
                 "skippedPoor": 0, "spentCards": 0, "cardsLeft": 0,
                 "failed": 0, "aborted": False}
        song_clear = {"songs": 0, "lives": 0, "cleared": 0, "failed": 0,
                      "skipped": 0, "crystalsGained": 0, "expGained": 0,
                      "eventPointGained": 0, "rankBefore": None,
                      "rankAfter": None, "missionsReceived": {},
                      "missionCrystals": 0, "perSong": [], "stopped": False}
        stopped = False

        def _stop_requested():
            return stop_event is not None and stop_event.is_set()

        def _finish():
            user1 = self.get_user()
            crystals_after = self.crystals_of(user1)
            return {
                "crystals": crystals_after,
                "crystalsBefore": crystals_before,
                "crystalsGained": crystals_after - crystals_before,
                "tutorial": tutorial_done,
                "live": live,
                "presentsReceived": presents_received,
                "presentsError": presents_error,
                "missionsReceived": missions_received,
                "progress": story["progress"],
                "deck": deck_info,
                "music": music,
                "songClear": song_clear,
                "stopped": stopped,
            }

        if _stop_requested():
            stopped = True
            return _finish()

        # マスターが無ければまずキャッシュ (data/master_summary.json) を読む。
        # /マスター取得で取ってあればダウンロードは不要 (270MB を途中で取ると
        # DM が長く止まって見えるため)。キャッシュが無い・壊れている場合だけ
        # ダウンロードし、取れたら要約にしてキャッシュに保存して次の垢が再利用する。
        # ただし /マスター取得が実行中なら (MASTER_FETCH_EVENT が立っている)、
        # 二重ダウンロードせずに完了を待って要約を使い回す (v2.3、実機で発生:
        # /マスター取得の裏で垢作成したらまたマスターデータを取りに行った)。
        # 待っても要約が無ければ自分でダウンロードする。
        if master is None:
            cached = (load_cached_master(master_cache_path)
                      if master_cache_path else None)
            if cached is None and master_cache_path and MASTER_FETCH_EVENT.is_set():
                cached = wait_for_master_summary(
                    master_cache_path, progress_callback=progress_callback,
                    log_callback=log_callback, user_id=self.user_id)
            if cached is not None:
                master = cached
                if progress_callback is not None:
                    progress_callback({"stage": "master_cached",
                                       "keys": len(master)})
                if log_callback is not None:
                    log_callback({"userId": self.user_id, "stage": "マスター",
                                  "result": "成功",
                                  "note": f"キャッシュから読込 ({len(master)} キー)"})
            else:
                if progress_callback is not None:
                    progress_callback({"stage": "master"})
                master = self.get_master(progress_callback=progress_callback)
                # プロスピ方式: 全マスター (417 キー) はその場で要約 (14 キー) に
                # 絞り、以後は要約だけを使う・保存する。279MB を丸ごと保持・
                # 保存しない (メモリ・保存・次回読込の全てが重いため)。
                master = extract_master_summary(master)
                if master_cache_path:
                    try:
                        _save_cached_master(master, master_cache_path)
                    except Exception as e:  # noqa: BLE001 - 保存失敗はフロー続行
                        if log_callback is not None:
                            log_callback({"userId": self.user_id, "stage": "マスター",
                                          "result": "失敗",
                                          "cause": f"キャッシュ保存に失敗: {e}",
                                          "note": "フローは続ける"})

        # ライブ前に最良ボーナスデッキへ自動編成する (失敗しても続行)。
        deck_info = None
        if master is not None:
            deck_info = self.arrange_best_bonus_deck(master, user_data=user0)
            if log_callback is not None:
                if deck_info.get("arranged"):
                    log_callback({"userId": self.user_id, "stage": "デッキ",
                                  "result": "成功",
                                  "note": "ボーナスデッキに編成 "
                                          f"(ボーナス {deck_info.get('bonusRate')}%)"})
                elif deck_info.get("error"):
                    log_callback({"userId": self.user_id, "stage": "デッキ",
                                  "result": "失敗",
                                  "cause": deck_info.get("error"),
                                  "note": "元のデッキでライブを続ける"})

        if _stop_requested():
            stopped = True
            return _finish()

        try:
            if progress_callback is not None:
                progress_callback({"stage": "live"})
            # デッキ総パワー (v2.3.11)。編成済みなら編成後の 5 枚で、
            # 編成していなければ (失敗時など) 現在のデッキ 1 で計算する。
            deck_power = None
            if master is not None:
                if deck_info and deck_info.get("cardIds"):
                    deck_power = self.deck_power_for_card_ids(
                        master, deck_info["cardIds"],
                        user0.get("userCards") or [])
                else:
                    deck_power = self.deck_total_power(master, user0)
            live = self.run_live_once(difficulty="easy",
                                      deck_power=deck_power)
        except SekaiApiError as e:
            if log_callback is not None:
                message, status, error_code = _cause_parts(e)
                log_callback({"userId": self.user_id, "stage": "ライブ",
                              "result": "失敗", "cause": message,
                              "status": status, "error_code": error_code,
                              "note": "ライブで止まったためフロー中断"})
            raise
        if log_callback is not None:
            log_callback({"userId": self.user_id, "stage": "ライブ",
                          "result": "成功",
                          "note": f"イベントP +{live.get('eventPointGain')}"})

        def _record_and_log(rec):
            if rec.get("result") == "error" and log_callback is not None:
                log_callback({"userId": self.user_id, "stage": "ストーリー",
                              "result": "失敗",
                              "cause": f"{rec.get('storyType')}/{rec.get('episodeId')}"
                                       " の読了でエラー",
                              "note": "この話だけ失敗。他の話は続ける"})

        story = self.read_all_stories(
            master, progress_callback=progress_callback,
            record_callback=_record_and_log if log_callback is not None else None,
            stop_event=stop_event)
        if story.get("stopped"):
            stopped = True
            if log_callback is not None:
                log_callback({"userId": self.user_id, "stage": "ストーリー",
                              "result": "停止",
                              "note": "作成停止のため途中で止めた"})
            return _finish()
        if log_callback is not None:
            p = story["progress"]
            log_callback({"userId": self.user_id, "stage": "ストーリー",
                          "result": "完了",
                          "note": f"読了 {p['read']} / 既読 {p['skipped']} / "
                                  f"未達 {p['not_ready']} / エラー {p['error']}"})

        if _stop_requested():
            stopped = True
            return _finish()

        presents_received = 0
        presents_error = None
        try:
            presents_received = self._receive_all_presents()
        except SekaiApiError as e:
            if is_detection_error(e):
                # bot 検知・認証要求ではミッションへ進まない (v2.3.12)。
                raise
            message, status, error_code = _cause_parts(e)
            presents_error = message
            if log_callback is not None:
                log_callback({"userId": self.user_id, "stage": "プレゼント",
                              "result": "失敗", "cause": message,
                              "status": status, "error_code": error_code,
                              "note": "プレゼント受け取りをスキップしてミッションへ進む"})
        missions_received = self._receive_achieved_missions(log_callback)

        if _stop_requested():
            stopped = True
            return _finish()

        # 楽曲全購入 (ミュージックカードのみ。失敗しても止めない)。
        music = {"bought": 0, "boughtMusicIds": [], "skippedOwned": 0,
                 "skippedPoor": 0, "spentCards": 0, "cardsLeft": 0,
                 "failed": 0, "aborted": False}
        try:
            if progress_callback is not None:
                progress_callback({"stage": "music_shop"})
            # ストーリー・ミッションでミュージックカードが増えるため
            # 残高は buy_all_music 内で取り直す。
            music = self.buy_all_music(master, progress_callback=progress_callback,
                                       log_callback=log_callback)
        except SekaiApiError as e:
            if is_detection_error(e):
                raise
            message, status, error_code = _cause_parts(e)
            music["error"] = message
            if log_callback is not None:
                log_callback({"userId": self.user_id, "stage": "楽曲購入",
                              "result": "失敗", "cause": message,
                              "status": status, "error_code": error_code,
                              "note": "楽曲購入をスキップ。垢作成は完了扱い"})
        if log_callback is not None and music.get("bought"):
            log_callback({"userId": self.user_id, "stage": "楽曲購入",
                          "result": "成功",
                          "note": f"購入 {music['bought']} 曲 / "
                                  f"ミュージックカード {music['spentCards']} 枚消費 / "
                                  f"スキップ {music['skippedOwned'] + music['skippedPoor']} 曲"})

        if _stop_requested():
            stopped = True
            return _finish()

        # 購入曲 AP フルコンボ周回 (失敗しても止めない。垢作成は完了扱い)。
        song_clear = {"songs": 0, "lives": 0, "cleared": 0, "failed": 0,
                      "skipped": 0, "crystalsGained": 0, "expGained": 0,
                      "eventPointGained": 0, "rankBefore": None,
                      "rankAfter": None, "missionsReceived": {},
                      "missionCrystals": 0, "perSong": [], "stopped": False}
        try:
            if progress_callback is not None:
                progress_callback({"stage": "song_clear"})
            song_clear = self.clear_purchased_songs_ap(
                master, music.get("boughtMusicIds") or [],
                progress_callback=progress_callback,
                log_callback=log_callback, stop_event=stop_event)
        except SekaiApiError as e:
            if is_detection_error(e):
                raise
            message, status, error_code = _cause_parts(e)
            song_clear["error"] = message
            if log_callback is not None:
                log_callback({"userId": self.user_id, "stage": "楽曲クリア",
                              "result": "失敗", "cause": message,
                              "status": status, "error_code": error_code,
                              "note": "楽曲クリアをスキップ。垢作成は完了扱い"})
        except Exception as e:  # noqa: BLE001 - 想定外の例外でも完了扱い
            if is_detection_error(e):
                raise
            song_clear["error"] = repr(e)
            if log_callback is not None:
                log_callback({"userId": self.user_id, "stage": "楽曲クリア",
                              "result": "失敗", "cause": repr(e),
                              "note": "楽曲クリアをスキップ。垢作成は完了扱い"})
        if log_callback is not None and song_clear.get("cleared"):
            log_callback({"userId": self.user_id, "stage": "楽曲クリア",
                          "result": "成功",
                          "note": f"クリア {song_clear['cleared']} ライブ / "
                                  f"{song_clear['songs']} 曲 / "
                                  f"獲得石 {song_clear['crystalsGained']} / "
                                  f"ランク {song_clear['rankBefore']}->"
                                  f"{song_clear['rankAfter']} / "
                                  f"失敗 {song_clear['failed']} ライブ"})
        if song_clear.get("stopped"):
            stopped = True
            if log_callback is not None:
                log_callback({"userId": self.user_id, "stage": "楽曲クリア",
                              "result": "停止",
                              "note": "作成停止のため途中で止めた"})

        return _finish()

    def _run_tutorial(self, current_status, progress_callback=None, log_callback=None):
        """チュートリアルを順に進める。current_status が "end" なら何もしない。
        409 (同じステータス) はスキップして次へ進む。
        409 以外のエラーはそこで止めて後続 (ライブ) へ進む。
        各段階の結果は log_callback に渡す。"""
        done = []
        if current_status == "end":
            return done
        if current_status in TUTORIAL_ORDER:
            start = TUTORIAL_ORDER.index(current_status) + 1
        elif current_status in ("start", None):
            start = 0
        else:
            # 想定外の分岐ステータス (idol_opening 等): 先頭から試す。
            start = 0
        for status in TUTORIAL_ORDER[start:]:
            try:
                self.tutorial_patch(status)
                done.append(status)
            except SekaiApiError as e:
                if is_detection_error(e):
                    # bot 検知・認証要求ではチュートリアルだけ飛ばして
                    # ライブへ進まない (v2.3.12)。
                    raise
                if e.status == 409:
                    if log_callback is not None:
                        log_callback({"userId": self.user_id, "stage": "チュートリアル",
                                      "result": "スキップ",
                                      "cause": f"{status} は既にそのステータス (409)",
                                      "status": 409, "note": "次の段階へ進む"})
                    continue
                # 409 以外はチュートリアルを中断 (ライブ以降は続ける)。
                message, err_status, error_code = _cause_parts(e)
                if log_callback is not None:
                    log_callback({"userId": self.user_id, "stage": "チュートリアル",
                                  "result": "失敗", "cause": message,
                                  "status": err_status, "error_code": error_code,
                                  "note": f"{status} で中断。ライブ以降へ進む"})
                done.append(f"error:{status}:{e.status}")
                break
            if progress_callback is not None:
                progress_callback({"stage": "tutorial", "done": done})
        if log_callback is not None and done and not any(
                d.startswith("error:") for d in done):
            log_callback({"userId": self.user_id, "stage": "チュートリアル",
                          "result": "成功", "note": f"進行: {','.join(done)}"})
        return done

    def _receive_all_presents(self):
        """プレゼントを全件受け取る (100 件ずつ)。受け取った件数を返す。"""
        user = self.get_user()
        presents = user.get("userPresents") or []
        total = 0
        for i in range(0, len(presents), 100):
            batch = presents[i:i + 100]
            ids = [p.get("presentId") for p in batch if p.get("presentId") is not None]
            if not ids:
                continue
            resp = self.receive_presents(ids)
            received = resp.get("receivedUserPresents") or []
            total += len(received)
        return total

    def _receive_achieved_missions(self, log_callback=None):
        """達成済み (missionStatus == "achieved") のミッションを
        missionType ごとに受け取る。{missionType: 受け取った件数} を返す。
        受け取りに失敗した系統は 0 件として記録し、原因を log_callback に渡す。"""
        user = self.get_user()
        statuses = user.get("userMissionStatuses") or []
        by_type = {}
        for s in statuses:
            if s.get("missionStatus") == "achieved":
                by_type.setdefault(s.get("missionType"), []).append(s.get("missionId"))
        received = {}
        for mission_type, mission_ids in by_type.items():
            mission_ids = [m for m in mission_ids if m is not None]
            if not mission_ids:
                continue
            try:
                self.receive_missions(mission_type, mission_ids)
                received[mission_type] = len(mission_ids)
            except SekaiApiError as e:
                if is_detection_error(e):
                    # bot 検知・認証要求では受け取りを続けない (v2.3.12)。
                    raise
                # 受け取りに失敗した系統は 0 件として記録し、他は続ける。
                received[mission_type] = 0
                if log_callback is not None:
                    message, status, error_code = _cause_parts(e)
                    log_callback({"userId": self.user_id, "stage": "ミッション",
                                  "result": "失敗", "cause": message,
                                  "status": status, "error_code": error_code,
                                  "note": f"{mission_type} {mission_ids} の受け取りをスキップ"})
        return received

    @staticmethod
    def crystals_of(user_data):
        """suite/user からクリスタル数 (free + paid) を取る。"""
        cc = (user_data or {}).get("userChargedCurrency") or {}
        return (cc.get("free") or 0) + (cc.get("paid") or 0)

    @staticmethod
    def iter_story_episodes(master, event_episodes="first_only"):
        """マスターから (storyType, episodeId) を unit -> special -> event の順に列挙する。
        unit: unitStories の chapters -> episodes の順。
        special: specialStories の episodes の順。
        event: eventStories の eventStoryEpisodes。event_episodes="first_only"
          (既定) なら episodeNo==1 のみ (第2話以降は終了済みイベントの
          イベントポイントが必要で読めないため)。検証用に "all" を指定すると
          全話を列挙する。"""
        for unit_story in master.get("unitStories") or []:
            for chapter in unit_story.get("chapters") or []:
                for ep in chapter.get("episodes") or []:
                    if ep.get("id") is not None:
                        yield ("unit_story", ep["id"])
        for story in master.get("specialStories") or []:
            for ep in story.get("episodes") or []:
                if ep.get("id") is not None:
                    yield ("special_story", ep["id"])
        for story in master.get("eventStories") or []:
            for ep in story.get("eventStoryEpisodes") or []:
                if ep.get("id") is None:
                    continue
                if event_episodes == "first_only" and ep.get("episodeNo") != 1:
                    continue
                yield ("event_story", ep["id"])

    @staticmethod
    def story_condition_map(master):
        """マスターから {(storyType, episodeId): 解放条件 dict} を作る。
        releaseConditions を releaseConditionId で引く。
        条件が無い話は値が None になる。"""
        conditions = {c.get("id"): c for c in master.get("releaseConditions") or []}

        def _cond(cid):
            return conditions.get(cid)

        out = {}
        for unit_story in master.get("unitStories") or []:
            for chapter in unit_story.get("chapters") or []:
                for ep in chapter.get("episodes") or []:
                    if ep.get("id") is not None:
                        out[("unit_story", ep["id"])] = _cond(ep.get("releaseConditionId"))
        for story in master.get("specialStories") or []:
            for ep in story.get("episodes") or []:
                if ep.get("id") is not None:
                    out[("special_story", ep["id"])] = _cond(ep.get("releaseConditionId"))
        for story in master.get("eventStories") or []:
            for ep in story.get("eventStoryEpisodes") or []:
                if ep.get("id") is not None:
                    out[("event_story", ep["id"])] = _cond(ep.get("releaseConditionId"))
        return out

    def read_all_stories(self, master, event_episodes="first_only",
                         progress_callback=None, record_callback=None,
                         skip=None, deferred=None, stop_event=None):
        """ストーリー一括読了。iter_story_episodes の順に 1 話ずつ読む。
        204 は既読スキップ、409 は前の話未読でスキップ、403 は条件未達でスキップ。
        404 は read_story が {"result": "unavailable"} で返し、想定内の
        スキップとして扱う (error に数えず、連続エラーにも数えない)。
        1 回目で 409 になった話は最後にもう 1 回だけ試す
        (他の系統を読んだことで連鎖が解放される場合があるため)。
        record_callback があれば 1 話ごとに
        {storyType, episodeId, pass, result, crystals,
         conditionType, conditionSentence} を渡す。
        skip は {(storyType, episodeId)} で、1 回目で飛ばす話 (再開用)。
        deferred は 2 回目で試す話のリスト (再開用。省略時は 1 回目の 409 の話)。
        stop_event (threading.Event) がセットされたら、その場で止めて
        ここまでの部分結果を返す (v2.3.10 の作成停止)。
        戻り値は {progress: {read, skipped, not_ready, error, unavailable,
        by_type}, crystals: 読了で得たクリスタルの合計, stopped}。
        by_type は系統別の {read, skipped, not_ready, error, unavailable}。
        "unavailable" (404) は skipped と unavailable の両方に数える。"""
        progress = {"read": 0, "skipped": 0, "not_ready": 0, "error": 0,
                    "unavailable": 0, "by_type": {}}
        crystals_total = 0
        deferred_list = list(deferred) if deferred is not None else []
        skip_set = set(skip) if skip else set()
        cond_map = self.story_condition_map(master)

        def _record(story_type, episode_id, pass_no, result, gained):
            if record_callback is None:
                return
            cond = cond_map.get((story_type, episode_id)) or {}
            record_callback({"storyType": story_type, "episodeId": episode_id,
                             "pass": pass_no, "result": result, "crystals": gained,
                             "conditionType": cond.get("releaseConditionType"),
                             "conditionSentence": cond.get("sentence")})

        def _count(story_type, result):
            by_type = progress["by_type"].setdefault(
                story_type, {"read": 0, "skipped": 0, "not_ready": 0, "error": 0,
                             "unavailable": 0})
            if result == "read":
                progress["read"] += 1
                by_type["read"] += 1
            elif result == "already_read":
                progress["skipped"] += 1
                by_type["skipped"] += 1
            elif result == "before_unread":
                progress["not_ready"] += 1
                by_type["not_ready"] += 1
            elif result == "not_ready":
                progress["not_ready"] += 1
                by_type["not_ready"] += 1
            elif result == "unavailable":
                # 404 で読めない話は想定内のため error に数えない。
                # DM パネル用に skipped として数え、分析用に unavailable
                # カウンタも同期させる。
                progress["skipped"] += 1
                by_type["skipped"] += 1
                progress["unavailable"] += 1
                by_type["unavailable"] += 1
            else:
                progress["error"] += 1
                by_type["error"] += 1

        def _crystals_of_response(resp):
            total = 0
            if isinstance(resp, dict):
                for r in resp.get("obtainedResources") or []:
                    if r.get("resourceType") == "jewel":
                        total += r.get("quantity") or 0
            return total

        consecutive_errors = 0
        counted_not_ready = set()  # pass 1 で not_ready に数えた話
        episodes = list(self.iter_story_episodes(master, event_episodes))
        total = len(episodes)
        stopped = False
        for idx, (story_type, episode_id) in enumerate(episodes):
            if stop_event is not None and stop_event.is_set():
                # 作成停止。ここまでの部分結果で返す。
                stopped = True
                break
            if (story_type, episode_id) in skip_set:
                continue
            try:
                out = self.read_story(story_type, episode_id)
                result = out["result"]
                gained = _crystals_of_response(out.get("response")) if result == "read" else 0
                consecutive_errors = 0
                if result == "before_unread":
                    key = (story_type, episode_id)
                    counted_not_ready.add(key)
                    if key not in deferred_list:
                        deferred_list.append(key)
            except SekaiApiError as e:
                if is_detection_error(e):
                    # bot 検知・認証要求はエラー数に数えず即中断 (v2.3.12)。
                    raise
                # read_story は 404 を {"result": "unavailable"} で返すため、
                # ここに 404 が来ることは無い (来たら想定外のエラーとして扱う)。
                result = "error"
                gained = 0
                consecutive_errors += 1
                if consecutive_errors >= 10:
                    raise SekaiApiError(
                        f"ストーリー読了で 10 回連続エラー "
                        f"({story_type}/{episode_id}、status={e.status})。"
                        f"認証まわりの異常の見込みのため中断する。",
                        status=e.status, body=e.body) from e
            crystals_total += gained
            _count(story_type, result)
            _record(story_type, episode_id, 1, result, gained)
            if progress_callback is not None:
                progress_callback({"stage": "story", "done": idx + 1, "total": total,
                                   "progress": progress,
                                   "crystals": crystals_total})
        # 409 だった話をもう 1 回だけ試す。1 回目で not_ready に数えた話は
        # 2 回目の結果に応じて振り替える (読めたら read、既読なら skipped、
        # エラーなら error に。変わらず 409/403 なら not_ready のまま)。
        # 再開で pass 1 を飛ばした話は pass 1 で数えていないため、そのまま
        # 数える。by_type にその系統が無くても KeyError にならない
        # (再開時に unit_story 全話が skip 済みで deferred だけ残ると
        # by_type に unit_story が無く、直書きだと KeyError になった)。
        def _transfer(story_type, result, was_counted):
            by_type = progress["by_type"].setdefault(
                story_type, {"read": 0, "skipped": 0, "not_ready": 0, "error": 0,
                             "unavailable": 0})
            if result in ("before_unread", "not_ready"):
                if not was_counted:
                    progress["not_ready"] += 1
                    by_type["not_ready"] += 1
                return
            if was_counted:
                progress["not_ready"] -= 1
                by_type["not_ready"] -= 1
            if result == "read":
                progress["read"] += 1
                by_type["read"] += 1
            elif result == "already_read":
                progress["skipped"] += 1
                by_type["skipped"] += 1
            elif result == "error":
                progress["error"] += 1
                by_type["error"] += 1
            elif result == "unavailable":
                progress["skipped"] += 1
                by_type["skipped"] += 1
                progress["unavailable"] += 1
                by_type["unavailable"] += 1

        for story_type, episode_id in deferred_list:
            if stopped:
                break
            try:
                out = self.read_story(story_type, episode_id)
                result = out["result"]
                gained = _crystals_of_response(out.get("response")) if result == "read" else 0
            except SekaiApiError as e:
                if is_detection_error(e):
                    raise
                result = "error"
                gained = 0
            if result == "read":
                crystals_total += gained
            _transfer(story_type, result,
                      (story_type, episode_id) in counted_not_ready)
            _record(story_type, episode_id, 2, result, gained)
            if progress_callback is not None:
                progress_callback({"stage": "story-retry", "done": 1, "total": 1,
                                   "progress": progress})
        return {"progress": progress, "crystals": crystals_total,
                "stopped": stopped}

    # ------------------------------------------------------------------
    # アカウント情報の出し入れ (store 用)
    # ------------------------------------------------------------------
    def account_dict(self):
        """store に保存するアカウント情報。認証情報の実値を含むので扱いに注意。"""
        return {
            "userId": self.user_id,
            "signature": self.signature,
            "credential": self.credential,
            "install_id": self.install_id,
            "platform": PLATFORM,
            "deviceModel": self.device_model,
            "operatingSystem": self.operating_system,
        }

    @classmethod
    def from_account(cls, account):
        """store のアカウント情報からクライアントを作る。"""
        c = cls(install_id=account.get("install_id"),
                device_model=account.get("deviceModel", DEVICE_MODEL),
                operating_system=account.get("operatingSystem", OPERATING_SYSTEM))
        c.user_id = account.get("userId")
        c.signature = account.get("signature")
        c.credential = account.get("credential")
        return c
