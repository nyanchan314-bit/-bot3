# -*- coding: utf-8 -*-
"""AWS WAF CAPTCHA の中継サーバー (v2.3.13)。

公式 CAPTCHA ページはゲーム API ドメイン上の静的 HTML で、署名付き
Cookie が無いと開けない。Bot は自分のセッションの Cookie でページを
取得し、成功時の遷移先 (myapp://captcha?token=...) をこのサーバーの
コールバック (/captcha-done/<session_id>) に差し替えて配信する。
ユーザーがスマホ等のブラウザでそのページを開いて画像認証を解くと、
ブラウザが /captcha-done/<session_id>?token=<token> へ遷移し、
ここでトークンを受け取って待機中の処理 (登録・引き継ぎ等) に渡す。

依存は標準ライブラリのみ (http.server)。セッション ID はランダムで、
ページ自体に認証情報は含まれない (apiKey は公式ページ内で公開されて
いる値)。トークンはメモリ上だけに保持し、ログには出さない。
"""

import re
import threading
import urllib.parse
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


# WAF トークン (aws-waf-token) に現れる文字。UUID + ":" 区切りの
# base64 (標準 / URL-safe 両対応) で構成され、正当な空白は存在しない。
_WAF_TOKEN_CHARS = frozenset(
    "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"
    "+/=:_-.")

# aws-waf-token の形 (v2.3.19): <UUID>:<base64系>:<base64系>
# (UUID は 8-4-4-4-12 hex、セグメントは 2 つ以上)。
_WAF_TOKEN_RE = re.compile(
    r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}"
    r"-[0-9a-fA-F]{12}(?::[A-Za-z0-9+/=_.\-]+){2,}")


def sanitize_waf_token(text):
    """WAF トークン候補から全ての空白文字を取り除く (v2.3.18)。

    ページのテキストエリアで折り返された見た目をそのままコピーすると
    改行が混入し、そのままヘッダに載せると requests が InvalidHeader
    でローカルで落ちる (実機で確認)。トークンに正当な空白は無いため
    改行・スペース・タブ等の空白は全て除去して安全。空になれば ""。"""
    if not text:
        return ""
    return "".join(str(text).split())


def is_valid_waf_token(token):
    """整形済みトークンがヘッダに載せられる文字だけで構成されるか。

    v2.3.18 までの厳密なホワイトリスト検証。v2.3.19 から _raw の
    token_validate は validate_waf_token に移行した (形式の異なる
    正規トークンを弾くリスクを避けるため)。本関数は互換用に残す。"""
    if not token:
        return False
    return all(c in _WAF_TOKEN_CHARS for c in token)


def find_waf_token(text):
    """文字列の中から aws-waf-token らしい部分文字列を探して返す。

    日本語の説明文や見出しが前後に混ざっていても、UUID:..:.. の形に
    合う部分だけを抜く (v2.3.19)。見つからなければ None。"""
    if not text:
        return None
    m = _WAF_TOKEN_RE.search(text)
    return m.group(0) if m else None


def validate_waf_token(token):
    """整形済みトークンの検証 (v2.3.19)。(ok, detail) を返す。

    方針: 整形後に「印字可能な ASCII のみ (制御文字・非 ASCII なし)」
    かつ「UUID:..:.. の形」であれば通し、トークンとして実際に使える
    かはサーバーの応答で判定する。detail は失敗理由で、成功時は ""。
    トークン本体は detail に含めない (不正な文字種だけを出す)。"""
    if not token:
        return False, "トークンが空"
    # トークンの文字種として現れない文字 (distinct、出現順)。
    # 失敗時に理由と併せて出すための一覧で、トークン本体は出さない。
    alien = []
    for c in token:
        if c not in _WAF_TOKEN_CHARS and c not in alien:
            alien.append(c)
    alien_note = ""
    if alien:
        listed = ", ".join(repr(c) for c in alien)
        alien_note = f" (不正文字: {listed})"
    # 制御文字・非 ASCII が残っていると requests がヘッダを拒否する。
    if any(not (0x21 <= ord(c) <= 0x7E) for c in token):
        return False, "ヘッダに使えない文字が含まれている" + alien_note
    if not _WAF_TOKEN_RE.fullmatch(token):
        return False, "UUID:..:.. の形に合わない" + alien_note
    return True, ""


def extract_waf_token(text):
    """貼り付けられた文字列から WAF トークンを取り出す。

    フォールバック用: 認証後にブラウザが表示しようとしたアドレス
    (myapp://captcha?token=<...>) をそのまま貼っても、トークン単体を
    貼ってもよい。取り出した候補は空白を全除去して返す (v2.3.18)。

    v2.3.19 で抽出を堅牢化:
    - token= を含むアドレスが貼られた場合は URL デコード
      (%2B→+、%3A→: 等) してから抽出する。
    - それ以外は、全体の空白を除去して改行で分割されたトークンを
      連結し、正規表現で UUID:..:.. の形の部分文字列を探す。
      日本語の説明文が混ざっていてもトークン部分だけを抜ける。
    - 形に合う部分が見つからない場合は従来通り整形した全体を候補
      として返し、可否の判定は使用側の validate_waf_token に任せる。
    取り出せなければ None。"""
    text = (text or "").strip()
    if not text:
        return None
    if "token=" in text:
        part = text.split("token=", 1)[1]
        part = part.split("&")[0].split("#")[0].strip()
        part = urllib.parse.unquote(part)
        joined = sanitize_waf_token(part)
        return find_waf_token(joined) or joined or None
    joined = sanitize_waf_token(text)
    return find_waf_token(joined) or joined or None

_DONE_OK_HTML = """<!doctype html>
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>認証完了</title>
<body style="font-family: sans-serif; text-align: center; padding: 2em;">
<p style="font-size: 1.2em;">✅ 認証が完了しました。</p>
<p>このページを閉じてください。Bot 側で処理が自動的に続行されます。</p>
</body>
"""

_DONE_ERROR_HTML = """<!doctype html>
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>認証エラー</title>
<body style="font-family: sans-serif; text-align: center; padding: 2em;">
<p style="font-size: 1.2em;">⚠️ 認証でエラーが発生しました。</p>
<p>Discord に戻って、もう一度リンクを開き直してください。</p>
</body>
"""

_NOT_FOUND_HTML = """<!doctype html>
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>リンクが無効です</title>
<body style="font-family: sans-serif; text-align: center; padding: 2em;">
<p>このリンクは無効か、期限が切れています。</p>
<p>Discord の最新のリンクを開き直してください。</p>
</body>
"""


class _Session:
    __slots__ = ("html", "event", "token", "error")

    def __init__(self, html):
        self.html = html
        self.event = threading.Event()
        self.token = None
        self.error = None


class CaptchaRelayServer:
    """CAPTCHA ページの配信とトークン受け取りを行う小さな HTTP サーバー。

    start() で待ち受けスレッドを起動する。create_session(html) で
    セッションを作り、page_url(session_id) / done_url(session_id) を
    使う。wait_token(session_id, timeout) はブロッキングで待ち、
    (token, error) を返す (どちらか片方だけが入る。タイムアウト時は
    両方 None)。"""

    def __init__(self, host="0.0.0.0", port=8765):
        self.host = host
        self.port = port
        self._sessions = {}
        self._lock = threading.Lock()
        self._httpd = None
        self._thread = None

    # ------------------------------------------------------------------
    # 起動・停止
    # ------------------------------------------------------------------
    def start(self):
        """サーバーを起動する (多重起動は無視)。実際のポートを返す。"""
        if self._httpd is not None:
            return self._httpd.server_address[1]
        relay = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):  # noqa: N802 - http.server の規約
                relay._handle(self)

            def log_message(self, fmt, *args):
                # トークンを含む URL をログに出さない。
                pass

        self._httpd = ThreadingHTTPServer((self.host, self.port), Handler)
        self.port = self._httpd.server_address[1]
        self._thread = threading.Thread(
            target=self._httpd.serve_forever, name="captcha-relay",
            daemon=True)
        self._thread.start()
        return self.port

    def stop(self):
        if self._httpd is not None:
            self._httpd.shutdown()
            self._httpd.server_close()
            self._httpd = None

    @property
    def running(self):
        return self._httpd is not None

    # ------------------------------------------------------------------
    # セッション管理
    # ------------------------------------------------------------------
    def create_session(self, html=""):
        """セッションを作り、セッション ID を返す。html は後から
        set_session_html で入れてもよい (コールバック URL にセッション ID が
        必要なため、ページの書き換え前に ID だけ先に発行できる)。"""
        session_id = uuid.uuid4().hex
        with self._lock:
            self._sessions[session_id] = _Session(html)
        return session_id

    def set_session_html(self, session_id, html):
        session = self._get_session(session_id)
        if session is not None:
            session.html = html

    def drop_session(self, session_id):
        with self._lock:
            self._sessions.pop(session_id, None)

    def _get_session(self, session_id):
        with self._lock:
            return self._sessions.get(session_id)

    def wait_token(self, session_id, timeout):
        """トークンの到着を最大 timeout 秒待つ。(token, error) を返す。
        タイムアウト時は (None, None)。セッションが無ければ (None, "no_session")。"""
        session = self._get_session(session_id)
        if session is None:
            return None, "no_session"
        session.event.wait(timeout)
        return session.token, session.error

    # ------------------------------------------------------------------
    # URL 組み立て
    # ------------------------------------------------------------------
    def page_path(self, session_id):
        return f"/captcha/{session_id}"

    def done_path(self, session_id):
        return f"/captcha-done/{session_id}"

    # ------------------------------------------------------------------
    # リクエスト処理
    # ------------------------------------------------------------------
    def _handle(self, handler):
        parsed = urllib.parse.urlparse(handler.path)
        parts = [p for p in parsed.path.split("/") if p]
        query = urllib.parse.parse_qs(parsed.query)
        if len(parts) == 2 and parts[0] == "captcha":
            session = self._get_session(parts[1])
            if session is None:
                self._send_html(handler, 404, _NOT_FOUND_HTML)
                return
            self._send_html(handler, 200, session.html)
            return
        if len(parts) == 2 and parts[0] == "captcha-done":
            session = self._get_session(parts[1])
            if session is None:
                self._send_html(handler, 404, _NOT_FOUND_HTML)
                return
            token = (query.get("token") or [None])[0]
            error = (query.get("error") or [None])[0]
            if token:
                session.token = token
                session.event.set()
                self._send_html(handler, 200, _DONE_OK_HTML)
            else:
                session.error = error or "unknown_error"
                session.event.set()
                self._send_html(handler, 200, _DONE_ERROR_HTML)
            return
        self._send_html(handler, 404, _NOT_FOUND_HTML)

    @staticmethod
    def _send_html(handler, status, html):
        body = html.encode("utf-8")
        handler.send_response(status)
        handler.send_header("Content-Type", "text/html; charset=utf-8")
        handler.send_header("Content-Length", str(len(body)))
        handler.send_header("Cache-Control", "no-store")
        handler.end_headers()
        handler.wfile.write(body)
