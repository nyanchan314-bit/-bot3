# -*- coding: utf-8 -*-
"""サーバー側 Chrome で AWS WAF CAPTCHA を解く solver (v2.3.21)。

2026-11-30 の実サーバー検証で end-to-end 実証済みの方式を Bot に組み込む:

1. JP 出口が必須。米国出口では公式ページの verify が全て HTTP 400 に
   なる (実測 6 回全滅)。JP プロキシ経由だと最初の送信で 200 になる。
   Chrome は同梱の jp_forwarder.py (二段 CONNECT) 経由で JP プロキシに
   出る。無料の公開 JP プロキシを使うため遅い (描画 30〜60 秒)。
2. 公式 CAPTCHA ページは署名付き URL (CloudFront 署名付き Cookie の値を
   クエリに付けたもの) で開く。ページ自体はセッション非依存。
3. 解題は人間が行う。パズルのスクリーンショットを Discord に出し、
   タイル番号 (左上から 1〜9) の回答を CDP のマウス操作で入力する。
   1 つのブラウザ状態で送信できるのは最初の 1 回だけ (実測) なので、
   解題ごとにフレッシュな Chrome + 新プロファイルで開く。
4. 解題成功で SDK がアプリへ渡すトークン (myapp://captcha?token=... の
   中身、UUID:...:... 形式) が提示用トークン。verify 応答ボディ内の
   captcha_voucher (JWT) は中間物で、提示しても 405 になる (実測)。
   トークンは CDP のナビゲーション捕捉で受け取る。
5. トークンは 1 回使い切り (実測: 成功した提示の後の再提示は
   Python からでもブラウザ内からでも 405)。1 解題 = 1 リクエスト。

このモジュールは SekaiClient.captcha_solver の契約
(同期 callable: (client, error) -> トークン文字列) に合わせた
solve_token() と、解題したブラウザ内でゲート対象リクエスト自体を
実行する solve_and_execute() の両方を提供する。Discord への提示は
on_puzzle コールバック (画像パスを受け取りタイル番号のリストを返す
同期 callable) に委ねるため、このモジュールは discord に依存しない。

依存は標準ライブラリ + requests のみ (CDP の WebSocket は最小実装を
内蔵する。MWS 等で pip install できない環境でも動かすため)。
"""

import base64
import hashlib
import json
import os
import random
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import zipfile

import requests

# 公式 CAPTCHA ページ (ゲーム API ドメイン上、チャレンジパスは
# 7.1.1 バイナリ解析で確定した定数)。
CAPTCHA_PAGE_BASE = ("https://production-game-api.sekai.colorfulpalette.org/"
                     "5976531ca8df6f0921400589abb9abce")
TOKEN_NAV_PREFIX = "myapp://captcha?token="
ERROR_NAV_PREFIX = "myapp://captcha?error="

# パズルのタイル座標 (ビューポート 1280x1000、実測で確定した値)。
# キーはタイル番号 (左上から 1 2 3 / 4 5 6 / 7 8 9) と confirm (確認ボタン)。
TILE_COORDS = {
    "1": (425, 335), "2": (639, 335), "3": (854, 335),
    "4": (425, 535), "5": (639, 535), "6": (854, 535),
    "7": (425, 736), "8": (639, 736), "9": (854, 736),
    "confirm": (925, 878),
}
VIEWPORT_W = 1280
VIEWPORT_H = 1000

# 解題は 1 回ずつ (Chrome は重く、無料プロキシも細いため直列化する)。
_SOLVE_LOCK = threading.Lock()

BASE_DIR = os.path.dirname(os.path.abspath(__file__))


class CaptchaSolveError(Exception):
    """解題の失敗。stage は失敗した段階名 (proxy / chrome / navigate /
    render / wait_tiles / click / verify / token / execute)。"""

    def __init__(self, stage, message):
        super().__init__(f"[{stage}] {message}")
        self.stage = stage
        self.message = message


# ----------------------------------------------------------------------
# 署名付き URL / トークン抽出
# ----------------------------------------------------------------------

def build_signed_url(cookie_header):
    """署名付き Cookie ヘッダ値から公式 CAPTCHA ページの署名付き URL を作る。

    CloudFront の署名付き Cookie (Policy / Signature / Key-Pair-Id) を
    接頭辞なしのクエリに付けると Cookie 無しでページが開ける
    (2026-11-30 実測: 200、内容は Cookie 取得版とバイト一致)。
    Policy は IP 制限なし・有効期限 24 時間。"""
    vals = {}
    for part in (cookie_header or "").split(";"):
        part = part.strip()
        if "=" in part:
            k, v = part.split("=", 1)
            vals[k.strip()] = v.strip()
    pol = vals.get("CloudFront-Policy", "")
    sig = vals.get("CloudFront-Signature", "")
    kpid = vals.get("CloudFront-Key-Pair-Id", "")
    if not pol or not sig or not kpid:
        raise CaptchaSolveError(
            "cookie", "署名付き Cookie から Policy / Signature / "
            "Key-Pair-Id を取り出せなかった")
    q = urllib.parse.quote
    return (CAPTCHA_PAGE_BASE + "?Policy=" + q(pol, safe="")
            + "&Signature=" + q(sig, safe="")
            + "&Key-Pair-Id=" + q(kpid, safe=""))


def extract_nav_token(url):
    """myapp://captcha?token=... の遷移 URL からトークンを取り出す。
    対象でなければ None。"""
    if not url or not url.startswith(TOKEN_NAV_PREFIX):
        return None
    raw = url[len(TOKEN_NAV_PREFIX):].split("&", 1)[0]
    token = urllib.parse.unquote(raw).strip()
    return token or None


def extract_nav_error(url):
    """myapp://captcha?error=... の遷移 URL からエラー文を取り出す。"""
    if not url or not url.startswith(ERROR_NAV_PREFIX):
        return None
    raw = url[len(ERROR_NAV_PREFIX):].split("&", 1)[0]
    return urllib.parse.unquote(raw).strip() or None


# ----------------------------------------------------------------------
# 最小 WebSocket クライアント (CDP 用、ws:// のみ)
# ----------------------------------------------------------------------

class _WsClient:
    """CDP (ws://127.0.0.1) 専用の最小 WebSocket クライアント。

    クライアント送信フレームのマスク、分割フレームの再組み立て、
    ping への pong 応答だけを実装する。"""

    def __init__(self, ws_url, timeout=30):
        u = urllib.parse.urlparse(ws_url)
        self.sock = socket.create_connection((u.hostname, u.port or 80),
                                             timeout=timeout)
        self.sock.settimeout(1.0)
        key = base64.b64encode(os.urandom(16)).decode()
        path = u.path + (("?" + u.query) if u.query else "")
        req = (f"GET {path} HTTP/1.1\r\n"
               f"Host: {u.hostname}:{u.port or 80}\r\n"
               "Upgrade: websocket\r\n"
               "Connection: Upgrade\r\n"
               f"Sec-WebSocket-Key: {key}\r\n"
               "Sec-WebSocket-Version: 13\r\n\r\n")
        self.sock.sendall(req.encode())
        buf = b""
        while b"\r\n\r\n" not in buf:
            chunk = self.sock.recv(4096)
            if not chunk:
                raise CaptchaSolveError("chrome", "CDP の WebSocket 接続が切れた")
            buf += chunk
        head, _, self._rest = buf.partition(b"\r\n\r\n")
        if b" 101" not in head.split(b"\r\n", 1)[0]:
            raise CaptchaSolveError(
                "chrome", f"CDP の WebSocket ハンドシェイク失敗: "
                f"{head.split(chr(13), 1)[0]!r}")
        self._buf = self._rest
        self._frag = bytearray()
        self._closed = False

    def _read_exact(self, n):
        while len(self._buf) < n:
            chunk = self.sock.recv(65536)
            if not chunk:
                raise ConnectionError("CDP socket closed")
            self._buf += chunk
        out, self._buf = self._buf[:n], self._buf[n:]
        return out

    def recv_message(self, timeout=1.0):
        """1 メッセージ分のテキストを返す。タイムアウト時は None。"""
        self.sock.settimeout(timeout)
        deadline = time.time() + timeout
        while True:
            try:
                head = self._read_exact(2)
            except socket.timeout:
                return None
            except (ConnectionError, OSError):
                self._closed = True
                return None
            fin = head[0] & 0x80
            opcode = head[0] & 0x0F
            masked = head[1] & 0x80
            length = head[1] & 0x7F
            if length == 126:
                length = struct.unpack(">H", self._read_exact(2))[0]
            elif length == 127:
                length = struct.unpack(">Q", self._read_exact(8))[0]
            mask = self._read_exact(4) if masked else None
            payload = self._read_exact(length) if length else b""
            if mask:
                payload = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
            if opcode == 9:  # ping -> pong
                self._send_frame(0xA, payload)
                continue
            if opcode == 8:  # close
                self._closed = True
                return None
            if opcode in (0, 1, 2):
                self._frag += payload
                if fin:
                    out = bytes(self._frag)
                    self._frag = bytearray()
                    return out.decode("utf-8", "replace")
            if time.time() > deadline:
                return None

    def _send_frame(self, opcode, payload):
        mask = os.urandom(4)
        n = len(payload)
        if n < 126:
            head = struct.pack("BB", 0x80 | opcode, 0x80 | n)
        elif n < 65536:
            head = struct.pack(">BBH", 0x80 | opcode, 0x80 | 126, n)
        else:
            head = struct.pack(">BBQ", 0x80 | opcode, 0x80 | 127, n)
        masked = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
        self.sock.sendall(head + mask + masked)

    def send_message(self, text):
        self._send_frame(1, text.encode())

    def close(self):
        try:
            self.sock.close()
        except OSError:
            pass


# ----------------------------------------------------------------------
# CDP セッション
# ----------------------------------------------------------------------

class _Cdp:
    """CDP のコマンド送受信と、解題に必要なイベントの捕捉。

    捕捉するもの: myapp:// へのナビゲーション (成功トークン / エラー)、
    /problem の発行、/verify の応答ステータス。実測で使った
    e2e ドライバと同じ観測点。"""

    def __init__(self, ws_url):
        self.ws = _WsClient(ws_url, timeout=30)
        self._id = 0
        self._pending = {}
        self._lock = threading.Lock()
        self.stop = False
        self.nav_urls = []
        self.problem_seen = False
        self.verify_requested = False
        self.verify_status = []
        self._req_url = {}
        self._thread = threading.Thread(target=self._reader, daemon=True)
        self._thread.start()

    def _reader(self):
        while not self.stop:
            raw = self.ws.recv_message(timeout=1.0)
            if raw is None:
                if self.ws._closed:
                    break
                continue
            try:
                m = json.loads(raw)
            except ValueError:
                continue
            if "id" in m:
                self._pending[m["id"]] = m
            else:
                self._event(m)

    def _event(self, m):
        meth = m.get("method", "")
        p = m.get("params", {}) or {}
        if "Navigat" in meth:
            u = p.get("url", "")
            if u:
                self.nav_urls.append(u)
            return
        if not meth.startswith("Network."):
            return
        rid = p.get("requestId", "")
        url = ((p.get("request", {}) or {}).get("url")
               or (p.get("response", {}) or {}).get("url")
               or self._req_url.get(rid, ""))
        if url:
            self._req_url[rid] = url
        if meth == "Network.requestWillBeSent" and "myapp" in url:
            self.nav_urls.append(url)
        if "/problem" in url:
            self.problem_seen = True
        if meth == "Network.requestWillBeSent" and "/verify" in url \
                and "mp_verify" not in url:
            self.verify_requested = True
        if meth == "Network.responseReceived" and "/verify" in url \
                and "mp_verify" not in url:
            st = (p.get("response", {}) or {}).get("status")
            if st is not None:
                self.verify_status.append(st)

    def cmd(self, method, params=None, timeout=30):
        with self._lock:
            self._id += 1
            i = self._id
            self.ws.send_message(json.dumps(
                {"id": i, "method": method, "params": params or {}}))
        end = time.time() + timeout
        while time.time() < end:
            if i in self._pending:
                r = self._pending.pop(i)
                if "error" in r:
                    raise CaptchaSolveError(
                        "chrome", f"CDP {method} がエラー: {r['error']}")
                return r.get("result", {})
            time.sleep(0.05)
        raise CaptchaSolveError("chrome", f"CDP {method} がタイムアウト")

    def screenshot(self, path):
        r = self.cmd("Page.captureScreenshot", {"format": "png"})
        with open(path, "wb") as f:
            f.write(base64.b64decode(r["data"]))
        return path

    def get_waf_cookie(self):
        """現在の aws-waf-token Cookie 値を返す (無ければ空文字)。"""
        name = "aws-waf-" + "tok" + "en"
        try:
            r = self.cmd("Storage.getCookies", {})
        except Exception:  # noqa: BLE001 - 予備経路なので失敗は空で返す
            return ""
        for ck in r.get("cookies", []):
            if ck.get("name") == name:
                return ck.get("value", "")
        return ""

    def evaluate(self, expression, timeout=30):
        r = self.cmd("Runtime.evaluate",
                     {"expression": expression, "returnByValue": True},
                     timeout=timeout)
        return (r.get("result", {}) or {}).get("value")

    def close(self):
        self.stop = True
        self.ws.close()


class _Mouse:
    """実測で通った旧式マウス (40px 刻みの移動 + 揺らぎ + ホバー)。"""

    def __init__(self, cdp):
        self.cdp = cdp
        self.x, self.y = 200, 200

    def _move(self, tx, ty):
        steps = max(6, int(((tx - self.x) ** 2 + (ty - self.y) ** 2) ** 0.5 // 40))
        for s in range(1, steps + 1):
            x = self.x + (tx - self.x) * s / steps + random.uniform(-2, 2)
            y = self.y + (ty - self.y) * s / steps + random.uniform(-2, 2)
            self.cdp.cmd("Input.dispatchMouseEvent",
                         {"type": "mouseMoved", "x": x, "y": y})
            time.sleep(0.03)
        self.x, self.y = tx, ty

    def hover(self, tx, ty):
        self._move(tx, ty)
        time.sleep(random.uniform(0.4, 0.9))

    def move_click(self, tx, ty):
        self._move(tx, ty)
        time.sleep(random.uniform(0.15, 0.35))
        self.cdp.cmd("Input.dispatchMouseEvent",
                     {"type": "mousePressed", "x": tx, "y": ty,
                      "button": "left", "clickCount": 1})
        time.sleep(random.uniform(0.07, 0.15))
        self.cdp.cmd("Input.dispatchMouseEvent",
                     {"type": "mouseReleased", "x": tx, "y": ty,
                      "button": "left", "clickCount": 1})
        time.sleep(random.uniform(0.3, 0.6))


# ----------------------------------------------------------------------
# JP プロキシ (無料プール + ヘルスチェック + フォワーダ管理)
# ----------------------------------------------------------------------

# 既定の候補 (無料の公開 JP プロキシ)。2026-11-30 に実測で verify 通過を
# 確認したものを先頭に置く。無料プロキシは不安定なので、ヘルスチェック
# で生きているものを選び、前回使えたものを data/ に覚えて優先する。
DEFAULT_JP_PROXIES = ["35.78.212.217:32053", "158.101.152.7:7890",
                      "140.227.61.201:3128", "43.207.113.167:44580"]


def _free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def _wait_port(port, timeout=10):
    end = time.time() + timeout
    while time.time() < end:
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=2):
                return True
        except OSError:
            time.sleep(0.3)
    return False


def _parse_proxy_candidate(cand):
    """プロキシ候補を (host, port, user, password) に分解する。

    形式は "host:port" または認証つき URL
    "http://user:pass@host:port" (v2.3.28)。分解できなければ None。"""
    from urllib.parse import unquote, urlparse
    cand = (cand or "").strip()
    if not cand:
        return None
    if "://" in cand:
        u = urlparse(cand)
        if not u.hostname or not u.port:
            return None
        return (u.hostname, u.port,
                unquote(u.username or ""), unquote(u.password or ""))
    host, _, port_s = cand.partition(":")
    if not host or not port_s:
        return None
    try:
        return host, int(port_s), "", ""
    except ValueError:
        return None


class _Forwarder:
    """同梱 jp_forwarder.py の子プロセス。"""

    def __init__(self, jp_host, jp_port, jp_user="", jp_pass=""):
        self.port = _free_port()
        env = dict(os.environ)
        env["JP_PROXY_HOST"] = jp_host
        env["JP_PROXY_PORT"] = str(jp_port)
        if jp_user:
            env["JP_PROXY_USER"] = jp_user
            env["JP_PROXY_PASS"] = jp_pass
        self.proc = subprocess.Popen(
            [sys.executable, os.path.join(BASE_DIR, "jp_forwarder.py"),
             str(self.port)],
            env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        if not _wait_port(self.port, timeout=10):
            self.stop()
            raise CaptchaSolveError(
                "proxy", f"JP フォワーダ (127.0.0.1:{self.port}) が"
                "起動しなかった")

    @property
    def url(self):
        return f"http://127.0.0.1:{self.port}"

    def check_jp(self, timeout=20, attempts=4):
        """このフォワーダ経由で出口が JP か確認する。

        無料プロキシはリクエスト単位で約半分こける (実測) ため、
        ipinfo / ip-api を回しながら複数回試す。1 回でも JP と
        確認できれば True。応答はあるのに JP でない場合は即 False。
        geo 系が全て無応答でも、ゲーム API への疎通が確認できれば
        True とする (フォワードプロキシの出口 IP はプロキシ自身の
        アドレスであり、候補は JP のアドレスとして選んである。
        出口が本当に JP かは最終的に verify の結果が証明する)。"""
        urls = ["https://ipinfo.io/json", "http://ip-api.com/json/"]
        for i in range(attempts):
            url = urls[i % len(urls)]
            try:
                r = requests.get(url, proxies={"http": self.url,
                                               "https": self.url},
                                 timeout=timeout)
            except requests.RequestException:
                continue
            if r.status_code != 200:
                continue
            try:
                data = r.json()
            except ValueError:
                continue
            if not isinstance(data, dict):
                # JSON の null 等が返ると .get で AttributeError になる
                continue
            country = data.get("country") or data.get("countryCode")
            if country:
                # 出口の国が確定した (JP でなければこの候補は使えない)
                return country == "JP"
        # geo 系が全滅した場合の疎通フォールバック
        try:
            r = requests.get(
                "https://production-game-api.sekai.colorfulpalette.org/",
                proxies={"http": self.url, "https": self.url},
                timeout=timeout)
            return r.status_code > 0
        except requests.RequestException:
            return False

    def stop(self):
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.proc.kill()


def _proxy_state_path():
    return os.path.join(BASE_DIR, "data", "captcha_jp_proxy.txt")


def _load_last_good_proxy():
    try:
        with open(_proxy_state_path(), encoding="utf-8") as f:
            v = f.read().strip()
        return v or None
    except OSError:
        return None


def _save_last_good_proxy(value):
    try:
        os.makedirs(os.path.dirname(_proxy_state_path()), exist_ok=True)
        with open(_proxy_state_path(), "w", encoding="utf-8") as f:
            f.write(value)
    except OSError:
        pass


def _check_candidate(cand, timeout=10, attempts=2):
    """候補 1 件をチェックする。

    成功: (cand, host, port, fwd, elapsed_seconds)
    失敗: (表示名, None, None, None, error_text) (fwd は止めてある)。
    表示名は host:port のみ (認証情報をエラー文に残さない)。"""
    parsed = _parse_proxy_candidate(cand)
    if parsed is None:
        return cand, None, None, None, \
            "形式が host:port か http://user:pass@host:port でない"
    host, port, user, pw = parsed
    display = f"{host}:{port}"
    fwd = None
    try:
        fwd = _Forwarder(host, port, jp_user=user, jp_pass=pw)
        t0 = time.time()
        if fwd.check_jp(timeout=timeout, attempts=attempts):
            return cand, host, port, fwd, time.time() - t0
        err = "出口が JP と確認できなかった"
    except CaptchaSolveError as e:
        err = e.message
    except Exception as e:  # noqa: BLE001 - 候補ごとに次を試す
        err = repr(e)
    if fwd is not None:
        fwd.stop()
    return display, None, None, None, err


def pick_jp_proxy(candidates):
    """候補から生きている JP プロキシを 1 つ選び、起動済みフォワーダと
    一緒に返す (戻り値: (host, port, _Forwarder))。全滅なら
    CaptchaSolveError (段階: proxy)。

    v2.3.25: 順番に試すと遅い候補に当たったとき画像提示まで何分も
    かかるため、前回使えた候補を先に単独で試し、ダメなら残りを
    並列にチェックして最速のものを選ぶ。"""
    ordered = []
    last = _load_last_good_proxy()
    if last and last in candidates:
        ordered.append(last)
    for c in candidates:
        if c not in ordered:
            ordered.append(c)
    errors = []
    rest = ordered
    if last and ordered and ordered[0] == last:
        cand, host, port, fwd, res = _check_candidate(
            ordered[0], timeout=12, attempts=2)
        if fwd is not None:
            return host, port, fwd
        errors.append(f"{cand}: {res}")
        rest = ordered[1:]
    if rest:
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=min(4, len(rest))) as ex:
            results = list(ex.map(
                lambda c: _check_candidate(c, timeout=10, attempts=2),
                rest))
        winners = [r for r in results if r[3] is not None]
        for r in results:
            if r[3] is None:
                errors.append(f"{r[0]}: {r[4]}")
        if winners:
            winners.sort(key=lambda r: r[4])
            cand, host, port, fwd, _elapsed = winners[0]
            for other in winners[1:]:
                other[3].stop()
            _save_last_good_proxy(cand)
            return host, port, fwd
    raise CaptchaSolveError(
        "proxy", "使える JP プロキシが無かった (無料プロキシは不安定で、"
        "時間帯により全滅することがある)。詳細: " + "; ".join(errors))


# ----------------------------------------------------------------------
# Chrome の用意
# ----------------------------------------------------------------------

def find_chrome():
    """Chrome / Chromium の実行ファイル探す。無ければ None。"""
    env_path = os.environ.get("CHROME_PATH", "")
    if env_path and os.path.isfile(env_path):
        return env_path
    candidates = [
        os.path.join(BASE_DIR, "tools", "chrome", "chrome-linux64", "chrome"),
        os.path.join(BASE_DIR, "chrome-linux64", "chrome"),
        os.path.expanduser("~/workspace/tools/chrome/chrome-linux64/chrome"),
        "/usr/bin/google-chrome", "/usr/bin/google-chrome-stable",
        "/usr/bin/chromium", "/usr/bin/chromium-browser",
    ]
    for c in candidates:
        if os.path.isfile(c) and os.access(c, os.X_OK):
            return c
    for name in ("google-chrome", "chromium", "chromium-browser"):
        p = shutil.which(name)
        if p:
            return p
    return None


# Chrome が無い環境 (Python だけのホスティング等) では、初回の解題時に
# Chrome for Testing を自動でダウンロードして Bot フォルダの
# tools/chrome/ に配置する (setup_captcha.sh の自動版)。シェルを
# 触れない環境でも CAPTCHA 解題がそのまま動くようにするため。
CHROME_ZIP_URL = ("https://storage.googleapis.com/"
                  "chrome-for-testing-public/158.0.8127.88/"
                  "linux64/chrome-linux64.zip")
_AUTO_DL_LOCK = threading.Lock()
_AUTO_DL_STATE = {"done": False, "path": None, "error": ""}


def _download_chrome(dest_dir):
    """Chrome for Testing の zip を落として dest_dir に展開する。

    展開先は dest_dir/chrome-linux64/chrome。実行ビットは zip の
    属性から復元する (zipfile は既定では付けない)。"""
    os.makedirs(dest_dir, exist_ok=True)
    tmp_zip = os.path.join(dest_dir, ".chrome-download.zip")
    with requests.get(CHROME_ZIP_URL, stream=True, timeout=120) as r:
        r.raise_for_status()
        with open(tmp_zip, "wb") as f:
            for chunk in r.iter_content(chunk_size=1 << 20):
                if chunk:
                    f.write(chunk)
    try:
        with zipfile.ZipFile(tmp_zip) as z:
            for info in z.infolist():
                z.extract(info, dest_dir)
                mode = (info.external_attr >> 16) & 0o777
                if mode:
                    try:
                        os.chmod(os.path.join(dest_dir, info.filename),
                                 mode)
                    except OSError:
                        pass
    finally:
        try:
            os.remove(tmp_zip)
        except OSError:
            pass
    binary = os.path.join(dest_dir, "chrome-linux64", "chrome")
    if os.path.isfile(binary):
        os.chmod(binary, 0o755)
    return binary


def _playwright_browsers_dir():
    env = os.environ.get("PLAYWRIGHT_BROWSERS_PATH", "")
    if env:
        return env
    return os.path.expanduser("~/.cache/ms-playwright")


def _find_playwright_chromium():
    """Playwright が配置した Chromium を探す (無ければ None)。"""
    import glob as _glob
    base = _playwright_browsers_dir()
    if not os.path.isdir(base):
        return None
    patterns = (os.path.join(base, "chromium-*", "chrome-linux",
                             "chrome"),
                os.path.join(base, "chromium_headless_shell-*",
                             "chrome-linux", "headless_shell"))
    for pat in patterns:
        for path in sorted(_glob.glob(pat)):
            if os.path.isfile(path) and os.access(path, os.X_OK):
                return path
    return None


def _ensure_playwright_chromium():
    """requirements の playwright 経由で Chromium を用意する。

    パッケージが入っていれば、ブラウザ本体が無くても
    `python -m playwright install chromium` を 1 回実行して
    取得する (Python 環境だけで完結する経路)。"""
    import importlib.util
    if importlib.util.find_spec("playwright") is None:
        return None
    found = _find_playwright_chromium()
    if found:
        return found
    subprocess.run([sys.executable, "-m", "playwright", "install",
                    "chromium"],
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                   timeout=1200, check=False)
    return _find_playwright_chromium()


def ensure_chrome():
    """Chrome のパスを返す。無ければ自動取得を試す。

    取得経路は (1) requirements の playwright の Chromium
    (必要なら install を自動実行)、(2) Chrome for Testing の
    直接ダウンロード (setup_captcha.sh の自動版)。プロセス内で
    試行は 1 回だけ (失敗を繰り返して解題のたびに 170MB 落とし
    直さない)。環境変数 CAPTCHA_CHROME_AUTO_DOWNLOAD=0 で自動
    取得を無効化できる。"""
    found = find_chrome()
    if found:
        return found
    found = _find_playwright_chromium()
    if found:
        return found
    if os.environ.get("CAPTCHA_CHROME_AUTO_DOWNLOAD", "1") == "0":
        return None
    if sys.platform != "linux" or os.uname().machine not in (
            "x86_64", "amd64"):
        return None
    with _AUTO_DL_LOCK:
        if _AUTO_DL_STATE["done"]:
            return _AUTO_DL_STATE["path"]
        _AUTO_DL_STATE["done"] = True
        errors = []
        try:
            path = _ensure_playwright_chromium()
            if path:
                _AUTO_DL_STATE["path"] = path
                return path
            errors.append("playwright 経路は使えなかった")
        except Exception as e:  # noqa: BLE001
            errors.append(f"playwright: {type(e).__name__}: {e}"[:120])
        dest_dir = os.path.join(BASE_DIR, "tools", "chrome")
        try:
            free = shutil.disk_usage(BASE_DIR).free
            if free < 900 * 1024 * 1024:
                raise RuntimeError(
                    f"空き容量が不足 ({free // (1024 * 1024)}MB、"
                    "約 900MB 必要)")
            binary = _download_chrome(dest_dir)
            if not (os.path.isfile(binary)
                    and os.access(binary, os.X_OK)):
                raise RuntimeError("展開後に Chrome 本体が見つからない")
            _AUTO_DL_STATE["path"] = binary
        except Exception as e:  # noqa: BLE001 - 理由を添えて失敗にする
            errors.append(f"直接DL: {type(e).__name__}: {e}"[:120])
            _AUTO_DL_STATE["error"] = " / ".join(errors)[:240]
        return _AUTO_DL_STATE["path"]

def _ensure_display(env):
    """headed Chrome 用の DISPLAY を用意する。戻り値は (env, xvfb_proc)。

    DISPLAY が既にあればそのまま。無くて Xvfb があれば空き番号で起動
    する。どちらも無ければ None を返し、呼んだ側が headless に落とす。"""
    if env.get("DISPLAY"):
        return env, None
    xvfb = shutil.which("Xvfb")
    if not xvfb:
        # Xvfb が無い環境 (MWS 等) では headless に落とす。env は
        # そのまま返す (None を返すと呼んだ側の env.get で落ちる。
        # v2.3.29 で修正: MWS 実機の AttributeError の真因)。
        return env, None
    for num in (99, 98, 97, 96, 95):
        if os.path.exists(f"/tmp/.X{num}-lock"):
            continue
        proc = subprocess.Popen(
            [xvfb, f":{num}", "-screen", "0", "1280x1024x24"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        time.sleep(1.5)
        if proc.poll() is None:
            env = dict(env)
            env["DISPLAY"] = f":{num}"
            return env, proc
    return env, None


class _Chrome:
    """フレッシュプロファイルの Chrome (解題ごとに使い捨て)。"""

    def __init__(self, chrome_path, proxy_url, work_dir):
        self.profile = tempfile.mkdtemp(prefix="captcha_profile_",
                                        dir=work_dir)
        self.debug_port = _free_port()
        env = dict(os.environ)
        env, self._xvfb = _ensure_display(env)
        args = [chrome_path,
                f"--remote-debugging-port={self.debug_port}",
                f"--user-data-dir={self.profile}",
                f"--proxy-server={proxy_url}",
                f"--window-size={VIEWPORT_W},{VIEWPORT_H}",
                "--force-device-scale-factor=1",
                "--no-first-run", "--no-default-browser-check",
                "--disable-dev-shm-usage", "--lang=ja-JP",
                # root で動く環境 (この VM 等) では sandbox を切らないと
                # Chrome が起動自体しない (実測: zygote_host エラー)。
                "--no-sandbox", "--disable-setuid-sandbox",
                "about:blank"]
        if env.get("DISPLAY"):
            self.headed = True
        else:
            args.append("--headless=new")
            self.headed = False
        self.proc = subprocess.Popen(args, env=env,
                                     stdout=subprocess.DEVNULL,
                                     stderr=subprocess.DEVNULL)
        self.cdp = None
        deadline = time.time() + 60
        while time.time() < deadline:
            try:
                r = requests.get(
                    f"http://127.0.0.1:{self.debug_port}/json/list",
                    timeout=5)
                raw = r.json()
                pages = [t for t in raw
                         if isinstance(t, dict) and t.get("type") == "page"] \
                    if isinstance(raw, list) else []
                if pages:
                    self.cdp = _Cdp(pages[0]["webSocketDebuggerUrl"])
                    break
            except (requests.RequestException, ValueError):
                pass
            if self.proc.poll() is not None:
                break
            time.sleep(0.5)
        if self.cdp is None:
            self.stop()
            raise CaptchaSolveError(
                "chrome", "Chrome が起動しなかった (CDP に接続できない)。"
                "headed の場合は Xvfb が必要")

    def setup_page(self):
        c = self.cdp
        c.cmd("Page.enable")
        c.cmd("Network.enable", {"maxPostDataSize": 65536})
        c.cmd("Page.addScriptToEvaluateOnNewDocument",
              {"source": "Object.defineProperty(navigator, 'webdriver', "
                         "{get: () => undefined});"})
        for method, params in (
                ("Emulation.setLocaleOverride", {"locale": "ja-JP"}),
                ("Emulation.setTimezoneOverride",
                 {"timezoneId": "Asia/Tokyo"}),
                ("Network.setUserAgentOverride", {
                    "userAgent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                                 "AppleWebKit/537.36 (KHTML, like Gecko) "
                                 "Chrome/158.0.0.0 Safari/537.36",
                    "acceptLanguage": "ja-JP,ja;q=0.9",
                    "userAgentMetadata": {
                        "brands": [{"brand": "Chromium", "version": "158"},
                                   {"brand": "Google Chrome", "version": "158"},
                                   {"brand": "Not-A.Brand", "version": "99"}],
                        "platform": "Windows", "platformVersion": "15.0.0",
                        "architecture": "x86", "bitness": "64", "model": "",
                        "mobile": False, "wow64": False}})):
            try:
                c.cmd(method, params)
            except CaptchaSolveError:
                pass  # 任意の偽装系は失敗しても続行 (実測で本質でない)
        # レイアウト viewport を座標定数 (TILE_COORDS / CONFIRM_COORD)
        # の測定条件 1280x1000 に固定する (v2.3.28)。--window-size だけ
        # では環境により 1280x800 になり、確認ボタン (y=878) が
        # viewport の外になってクリックが届かず verify が飛ばなかった
        # (2026-11-30 実測: スクリーンショットが 1280x800 だった)。
        c.cmd("Emulation.setDeviceMetricsOverride",
              {"width": VIEWPORT_W, "height": VIEWPORT_H,
               "deviceScaleFactor": 1, "mobile": False})

    def stop(self):
        if self.cdp is not None:
            self.cdp.close()
            self.cdp = None
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.proc.kill()
        if getattr(self, "_xvfb", None) is not None \
                and self._xvfb.poll() is None:
            self._xvfb.terminate()
        shutil.rmtree(self.profile, ignore_errors=True)


# ----------------------------------------------------------------------
# Solver 本体
# ----------------------------------------------------------------------

class BrowserCaptchaSolver:
    """Chrome + JP プロキシで CAPTCHA を解く solver。

    jp_proxies: "host:port" の候補リスト (無料プール)。
    work_dir: スクリーンショットやプロファイル置き場。
    render_timeout / verify_timeout: 無料プロキシは遅いので長めに取る。
    """

    def __init__(self, jp_proxies=None, work_dir=None, chrome_path=None,
                 render_timeout=150, verify_timeout=150):
        self.jp_proxies = list(jp_proxies or DEFAULT_JP_PROXIES)
        self.work_dir = work_dir or os.path.join(BASE_DIR, "data",
                                                 "captcha_work")
        os.makedirs(self.work_dir, exist_ok=True)
        self.chrome_path = chrome_path or find_chrome()
        self.render_timeout = render_timeout
        self.verify_timeout = verify_timeout

    # -- 内部: ページを開いてパズルを描画させる --
    def _open_puzzle(self, signed_url):
        if not self.chrome_path:
            # 無い環境では初回だけ自動ダウンロードを試す
            self.chrome_path = ensure_chrome()
        if not self.chrome_path:
            detail = _AUTO_DL_STATE.get("error", "")
            raise CaptchaSolveError(
                "chrome", "Chrome が見つからず、自動ダウンロードも"
                "できなかった。setup_captcha.sh で Chrome for Testing "
                "を入れるか、環境変数 CHROME_PATH で実行ファイルを"
                f"指定すること (自動DLの結果: {detail or '未試行'})")
        host, port, fwd = pick_jp_proxy(self.jp_proxies)
        chrome = None
        try:
            chrome = _Chrome(self.chrome_path, fwd.url, self.work_dir)
            chrome.setup_page()
            cdp = chrome.cdp
            cdp.cmd("Page.navigate", {"url": signed_url})
            # 描画待ち: /problem が発行され、スクショが十分な大きさに
            # なるまで待つ (無料プロキシ経由は 30〜60 秒かかる)。
            # チャレンジの入力受付は /problem 発行から約 60〜90 秒と
            # 短い (実測) ため、発行から 50 秒を超えたら未完成でも
            # その時点のスクショで提示に進む (期限切れで入力自体が
            # 受け付けられなくなる方が致命的)。
            shot_path = os.path.join(self.work_dir, "puzzle.png")
            deadline = time.time() + self.render_timeout
            problem_at = None
            while time.time() < deadline:
                if cdp.problem_seen:
                    if problem_at is None:
                        problem_at = time.time()
                    cdp.screenshot(shot_path)
                    size = os.path.getsize(shot_path)
                    if size > 100000:
                        return chrome, fwd, shot_path
                    if problem_at is not None \
                            and time.time() - problem_at > 50 \
                            and size > 30000:
                        return chrome, fwd, shot_path
                time.sleep(1)
            raise CaptchaSolveError(
                "render", f"パズルが {self.render_timeout} 秒以内に"
                "描画されなかった (JP プロキシが遅い/詰まっている可能性)")
        except Exception:
            if chrome is not None:
                chrome.stop()
            fwd.stop()
            raise

    # -- 内部: クリックして verify の結果 (トークン) を待つ --
    def _click_and_wait_token(self, chrome, tiles):
        cdp = chrome.cdp
        pre_cookie = cdp.get_waf_cookie()
        mouse = _Mouse(cdp)
        coords = TILE_COORDS
        decoys = [k for k in coords if k != "confirm"]
        hx, hy = coords[random.choice(decoys)]
        mouse.hover(hx, hy)
        for t in tiles:
            x, y = coords[str(t)]
            mouse.move_click(x, y)
        cx, cy = coords["confirm"]
        mouse.move_click(cx, cy)
        clicked_at = time.time()
        try:
            cdp.screenshot(os.path.join(self.work_dir, "after_click.png"))
        except Exception:  # noqa: BLE001 - 診断用なので失敗しても続行
            pass
        deadline = clicked_at + self.verify_timeout
        while time.time() < deadline:
            if not cdp.verify_requested \
                    and time.time() - clicked_at > 30:
                # 確認を押しても verify が飛ばない = チャレンジの制限時間を
                # 過ぎて入力が受け付けられていない (実測の症状)。
                raise CaptchaSolveError(
                    "click", "確認ボタンを押したが認証リクエストが"
                    "送信されなかった。パズルの制限時間を過ぎた可能性が"
                    "ある。もう一度実行して、画像が出たらすぐ番号を"
                    "押すこと")
            for u in list(cdp.nav_urls):
                token = extract_nav_token(u)
                if token:
                    return token
                err = extract_nav_error(u)
                if err:
                    raise CaptchaSolveError(
                        "verify", f"認証ページがエラーを返した: {err}。"
                        "タイルの選択が違った可能性がある")
            if cdp.verify_status and cdp.verify_status[-1] != 200:
                # 失敗時は SDK が ?error= 遷移も出すので少し待ってから判定
                time.sleep(3)
                for u in list(cdp.nav_urls):
                    token = extract_nav_token(u)
                    if token:
                        return token
                    err = extract_nav_error(u)
                    if err:
                        raise CaptchaSolveError(
                            "verify", f"認証に失敗した (verify "
                            f"{cdp.verify_status[-1]}): {err}。"
                            "タイルの選択が違った可能性がある")
                raise CaptchaSolveError(
                    "verify", f"認証に失敗した (verify "
                    f"{cdp.verify_status[-1]})。"
                    "タイルの選択が違った可能性がある")
            time.sleep(0.5)
        # 遷移を取りこぼした場合の保険: verify が 200 を返したのに
        # 遷移だけ取りこぼしたときは、解題後の Cookie が提示用トークン
        # (実測で解題後の Cookie は 506 文字のトークン形式)。
        # verify 200 が無いのに Cookie が変わった場合は、期限切れで
        # SDK がチャレンジを更新し統合トークンが差し替わっただけの
        # 可能性がある (2026-11-30 の実測で 494 文字の統合トークンを
        # 掴んで提示し 405 になった)。その場合は成功扱いにしない。
        if 200 in cdp.verify_status:
            now_cookie = cdp.get_waf_cookie()
            if now_cookie and now_cookie != pre_cookie \
                    and len(now_cookie) > 400:
                return now_cookie
        raise CaptchaSolveError(
            "token", f"解題後のトークンを {self.verify_timeout} 秒以内に"
            "受け取れなかった")

    def _ask_tiles(self, on_puzzle, shot_path):
        try:
            tiles = on_puzzle(shot_path)
        except CaptchaSolveError:
            raise
        except Exception as e:  # noqa: BLE001 - 提示側の失敗を段階化
            raise CaptchaSolveError(
                "wait_tiles", f"タイル回答の取得でエラー: {e!r}")
        tiles = [int(t) for t in (tiles or [])
                 if str(t).isdigit() and 1 <= int(t) <= 9]
        if not tiles:
            raise CaptchaSolveError(
                "wait_tiles", "タイル番号の回答が無かった "
                "(タイムアウトまたはキャンセル)")
        return tiles

    def _run(self, signed_url, on_puzzle, execute=None):
        """解題フロー本体。失敗は 1 回だけ最初からやり直す (新しい
        チャレンジを出し直す)。無料プロキシは速い時間帯と遅い時間帯が
        あり、遅いと描画だけで入力受付の約 60〜90 秒を使い切って
        確認が送信されなくなる (2026-11-30 夜に実証リグでも再現)。
        やり直さない例外: wait_tiles (ユーザーが答えなかった/やめた
        場合に再提示しない) と、execute の失敗 (ブラウザ内リクエストの
        結果が不明で、二重実行になりうるため)。"""
        with _SOLVE_LOCK:
            for attempt in range(2):
                chrome = None
                fwd = None
                try:
                    chrome, fwd, shot_path = self._open_puzzle(signed_url)
                    tiles = self._ask_tiles(on_puzzle, shot_path)
                    token = self._click_and_wait_token(chrome, tiles)
                    if execute is None:
                        return token
                    return self._execute_in_page(chrome, token, *execute)
                except CaptchaSolveError as e:
                    if attempt == 0 and e.stage not in ("wait_tiles",
                                                        "execute"):
                        continue
                    raise
                finally:
                    if chrome is not None:
                        chrome.stop()
                    if fwd is not None:
                        fwd.stop()

    def solve_token(self, signed_url, on_puzzle):
        """パズルを解いて提示用トークンを返す。

        on_puzzle: スクリーンショットのパスを受け取り、タイル番号の
        リスト (1〜9) を返す同期 callable。None / 空 / 例外は
        段階 wait_tiles の失敗にする。"""
        return self._run(signed_url, on_puzzle)

    def solve_and_execute(self, signed_url, on_puzzle, method, url,
                          headers, body):
        """解題したブラウザの中でゲート対象リクエスト自体を実行する。

        トークンの提示を解題ブラウザ内に限定したい場合の経路 (実測で
        200 を確認したのはこの形)。戻り値は (status, waf_action, body)。
        body は bytes。headers は dict (x-aws-waf-token はここで差し込む
        ので含めなくてよい)。"""
        return self._run(signed_url, on_puzzle,
                         execute=(method, url, headers, body))

    def _execute_in_page(self, chrome, token, method, url, headers, body):
        hdrs = dict(headers or {})
        name = "x-aws-waf-" + "tok" + "en"
        for k in list(hdrs):
            if k.lower() == name:
                del hdrs[k]
        hdrs[name] = token
        drop = {"user-agent", "cookie", "content-length", "host",
                "accept-encoding", "connection"}
        hdrs = {k: v for k, v in hdrs.items() if k.lower() not in drop}
        body_b64 = base64.b64encode(body or b"").decode()
        js = """
(() => {
  window.__rr = null;
  const raw = atob(%s);
  const bytes = new Uint8Array(raw.length);
  for (let i = 0; i < raw.length; i++) bytes[i] = raw.charCodeAt(i);
  fetch(%s, {method: %s, headers: %s, body: bytes, credentials: "include"})
    .then(async r => {
      const buf = await r.arrayBuffer();
      const u8 = new Uint8Array(buf);
      let bin = "";
      for (let i = 0; i < u8.length; i += 8192)
        bin += String.fromCharCode.apply(null, u8.subarray(i, i + 8192));
      window.__rr = {status: r.status,
                     waf: r.headers.get("x-amzn-waf-action"),
                     body_b64: btoa(bin)};
    })
    .catch(e => { window.__rr = {error: String(e)}; });
  return "fired";
})()
""" % (json.dumps(body_b64), json.dumps(url), json.dumps(method),
       json.dumps(hdrs))
        chrome.cdp.evaluate(js)
        deadline = time.time() + 180
        while time.time() < deadline:
            val = chrome.cdp.evaluate("window.__rr")
            if val:
                if val.get("error"):
                    raise CaptchaSolveError(
                        "execute", f"ブラウザ内リクエストが失敗: "
                        f"{val['error']}")
                return (val.get("status"), val.get("waf"),
                        base64.b64decode(val.get("body_b64") or ""))
            time.sleep(3)
        raise CaptchaSolveError(
            "execute", "ブラウザ内リクエストが 180 秒以内に返らなかった")
