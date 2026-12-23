# -*- coding: utf-8 -*-
"""プロセカ 7.1.0 Discord Bot (v2.2)。

v2.2 の変更点 (プロスピ方式のマスター handling):
- マスターは要約スナップショット (data/master_summary.json) だけを使う。
  全マスター (417 キー・約 279MB) のうち Bot が読む 14 キー (約 52MB) だけを
  /マスター取得・石垢作成フローで抜いて保存する。全マスターの JSON は
  Bot では保存・読込しない。zip への同梱もやめた (v2.1 まで同梱していた
  279MB は含めない)。
- 起動時にマスターは取らない・読まない (on_ready の取得を廃止)。
  起動時の 279MB パースが GIL を ~5 秒握ってコマンドを止めていた
  (実機で /ライブパネル・/マスター取得・/垢登録が反応せず、/新規垢作成が
  「考え中」のまま固まった)。要約は 1 プロセスで 1 回だけパースして
  メモリにキャッシュし、垢ごとにパースし直さない (sekai_client 側)。
- /マスター取得は終わったら master_summary.json.gz をファイルとして送る。

v2 の変更点:
- ストーリー全話検証 (2071 話) の実測値を反映。フローが読む 423 話分の実測は
  pass 1 で読了 329 話・16,210 クリスタル (unit 106 話・5,200、special 1 話・0、
  event 第1話 222 話・11,010)。全話では読了 356 話・17,560 クリスタル。
- DM パネルのストーリー分母を 2071 から 423 に直した (フローが読むのは 423 話)。
- KeyError: 'unit_story' の修正 (sekai_client 側。deferred pass を
  _transfer ヘルパーに置き換え、setdefault で初期化)。
- ドリンク回復・ランクマッチは v2 にも入れない。

v1.2.1 の変更点:
- 起動時にマスターを取得してキャッシュする (on_ready でバックグラウンド取得)。
  実機で /新規垢作成の DM パネルが「マスター取得中… 0/7 件・0.0 MB /
  約270 MB・219秒経過」のまま止まり、最後に「時間内に応答しませんでした」が
  出たため。石垢作成フローが途中で 270MB をダウンロードするのをやめ、
  起動時に取っておいた data/master_data.json を再利用する。
- マスター取得を Cookie 付き・並列にする (sekai_client 側)。認証なし並列は
  実サーバーで常に 403 MissingKey になることが確定したため廃止。署名付き
  Cookie は sessionToken と違って使い回せるため 7 件を並列で取れる見込み。
  ダメなら従来の認証付き・逐次にフォールバック (mode "sequential-auth")。
- /マスター取得は終わったら master_data.json.gz (約 18MB) をファイルとして
  送る。生 JSON は約 270MB で Discord の 25MB 制限を超えるため。
- マスター表示は件数 (x/7 件) を主表示にし、MB は bytes が返る経路のときだけ
  出す。mode も表示する (Cookie 付き並列 / 認証付き逐次)。
- ドリンク回復は v1.2.1 にも入れない (どのテスト垢にもドリンクが無く未検証のため)。

v1.2 の変更点:
- DM 進捗パネルに「更新」ボタン (DM の持ち主のみ) + 30 秒ごとの定期更新。
  長い工程では経過時間を表示する (例: 「ライブ実行中… (45秒経過)」)。
- マスター取得の高速化 (分割 7 件の並列・認証なし取得、ダメなら認証付き逐次
  にフォールバック) + 進捗表示 (「マスター取得中… x/7 件・y MB / 270 MB・
  z 秒経過」)。石垢作成フローでもマスター取得はライブの前に行い、その間も
  進捗を出す。
- ライブ前の最良ボーナスデッキ自動編成 (sekai_client 側)。ライブパネルに
  ボーナス率を表示する。
- 404 は "unavailable" に統一 (sekai_client 側)。DM パネルでは skipped と
  して数える。
- 楽曲全購入 (ミュージックカードで購入。クリスタルは使わない)。購入 API は
  実サーバーで検証済み (v1.2.1 の検証ノート参照)。失敗しても垢作成は止めない。

コマンド:
  /ライブパネル      誰でも使える公開パネル。「ライブに行く」→「ログイン」
                   (引き継ぎID・パスワードをモーダル入力、ExecuteInherit で
                   ログイン) → 曲セレクト (25 件ずつページ送り) → 難易度
                   セレクト → ブーストセレクト (0/1/5/10、既定 10) → ライブ実行。
                   ブーストが 0 になるまで繰り返す (boost 0 の場合は 1 回のみ)。
                   ログインした垢は保存庫に暗号化保存し、Discord ユーザーと紐付ける。
                   実行結果は押した人に ephemeral で返す。
  /新規垢作成 count  1 垢ずつ register -> 石垢作成フロー (チュートリアル・ライブ・
                   ストーリー一括読了・プレゼント・ミッション) -> 引き継ぎ設定。
                   実行者の DM に垢ごとの進捗パネルを出し、工程が進むたびに
                   編集して更新する。終わったら DM でまとめ txt
                   (石{クリスタル}垢{N}個.txt) を送る。
                   クリスタルは実測値 (全垢の最小値)。獲得石も表示する。
  /マスター取得      /垢登録で登録したマスター取得用垢で最新のマスターデータを取得し、
                   要約 (14 キー) だけ data/master_summary.json に保存する。
  /垢登録           新規登録して role="master" として保存庫に保存する
                   (マスター取得用垢。既存があれば置き換える)。

ライブの 60 秒ルール: 開始直後のクリアは 409 invalid_live、5 秒後の再送は 500。
実サーバーで 60 秒待機のクリアが 200 になることを確認済み (2026-11-29、
Tell Your World とロキの両方で検証済み)。
既定の待機はライブごとに 60〜63 秒のランダム (v2.3.12、sekai_client 側)。

ExecuteInherit のログインは実サーバーで end-to-end 証明済み (2026-11-29、
新規垢で発行した引き継ぎID・パスワードで別クライアントからログインし
get_user が通ることを確認)。

起動: DISCORD_TOKEN を .env か環境変数に設定して python bot.py。
依存: discord.py、requests、pycryptodome。
"""

import asyncio
import datetime
import gzip
import io
import json
import os
import queue
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.parse

import discord
from discord import app_commands
from discord.ext import commands

import config
import botlog
from botlog import (log_event, log_error, build_stone_summary_text,
                    build_dm_progress_text, apply_dm_progress_state,
                    STORY_FLOW_TOTAL)
from panel_helpers import (paginate_songs, song_options, difficulty_options,
                           song_page_text, SONGS_PER_PAGE,
                           boost_options, boost_stock_text, BOOST_DEFAULT)
import sekai_client
from sekai_client import (SekaiClient, SekaiApiError, SekaiCaptchaRequired,
                          SekaiCaptchaBlocked,
                          gen_inherit_password,
                          load_cached_master, invalidate_cached_master,
                          is_detection_error, is_captcha_error,
                          fetch_captcha_page_html, rewrite_captcha_page,
                          rewrite_captcha_page_for_file,
                          CAPTCHA_FILE_DONE_URL, MASTER_FETCH_EVENT)
from captcha_relay import CaptchaRelayServer, extract_waf_token
from captcha_solver import (BrowserCaptchaSolver, CaptchaSolveError,
                            build_signed_url, ensure_chrome, pick_jp_proxy)
from store import AccountStore

# v2.3.20: CAPTCHA 提示の有効/無効を sekai_client 側へ反映する。
# 既定は無効 (config.CAPTCHA_PRESENTATION_ENABLED)。無効な間、
# register / execute_inherit は提示を行わず SekaiCaptchaBlocked で
# 即停止する。CAPTCHA_PRESENTATION=1 で従来の提示フローに戻る。
sekai_client.CAPTCHA_PRESENTATION_ENABLED = (
    config.CAPTCHA_PRESENTATION_ENABLED)

# マスターの要約スナップショット (プロスピ方式。Bot が使う 14 キーだけ)。
SUMMARY_PATH = config.SUMMARY_PATH
store = AccountStore()

intents = discord.Intents.default()
bot = commands.Bot(command_prefix="!", intents=intents)


@bot.event
async def on_ready():
    # 公開ライブパネルは persistent view なので再起動後も有効にする。
    bot.add_view(LivePanelView())
    await bot.tree.sync()
    print(f"logged in as {bot.user} (guilds: {len(bot.guilds)}) "
          f"bot_version={config.BOT_VERSION}")
    log_event(None, "起動", f"Bot を起動した ({config.BOT_VERSION})",
              note="版数は CAPTCHA 提示文面・失敗文面の末尾にも出す")
    # CAPTCHA 中継サーバーを起動しておく (v2.3.13)。
    _captcha_relay()
    # v2.2 (プロスピ方式): 起動時にマスターは取らない・読まない。
    # マスターは /マスター取得で取った要約 (data/master_summary.json) を
    # 必要なコマンドがその場で読む。起動時の 279MB パースが GIL を握って
    # コマンドを止めていた (実機で発生) ため、起動時の取得は廃止した。


def _load_master():
    """要約スナップショット data/master_summary.json があれば読む。
    無ければ None (呼んだ側が get_master する)。
    1 プロセスで 1 回だけパースし、以後はメモリの dict を返す
    (sekai_client.load_cached_master)。"""
    return load_cached_master(SUMMARY_PATH)


# ---------------------------------------------------------------------------
# AWS WAF CAPTCHA 対応 (v2.3.13、v2.3.14 で段階ログと提示経路を修正、
# v2.3.16 でリンク到達性の代替経路を追加)
# 登録・引き継ぎ等で SekaiCaptchaRequired が出たら、公式 CAPTCHA ページを
# 署名付き Cookie で取得し、成功遷移先を内蔵 HTTP サーバー (captcha_relay)
# のコールバックに差し替えて配信する。署名付き Cookie は「自分の
# セッション → ログインなし (api/signature はトークン無しでも返す、
# v2.3.14 で実サーバー確認) → マスター垢」の順に用意するため、新規登録中
# (垢がまだ無い) でもページを取得できる。
# Discord に DM (主経路) + コマンド側への ephemeral 提示 (併用) でリンクを
# 出し、ユーザーがブラウザで解くとトークンがコールバックに届き、止まって
# いた処理が自動で続行される (制限時間は config.CAPTCHA_TIMEOUT_SECONDS、
# 既定 5 分)。コールバックに届かない環境向けのフォールバックとして、
# 認証後にブラウザが表示しようとしたアドレス (myapp://captcha?token=...)
# をモーダルに貼る方法も併記する。
# solver の全段階 (cookie / page_fetch / relay / present / wait) は
# data/bot.log に段階名つきで記録し、失敗時は段階名と原因を含む
# SekaiCaptchaRequired を送出する (握り潰して None を返さない)。
# v2.3.20: 提示は既定で無効 (config.CAPTCHA_PRESENTATION_ENABLED)。
# 解題トークンを Bot に渡す経路が全て不成立と確定したため、
# _make_captcha_solver は無効時に None を返し、対象操作 (新規登録 /
# 引き継ぎログイン) は SekaiCaptchaBlocked で即停止する。以下の
# 提示コードは CAPTCHA_PRESENTATION=1 で再有効化したときのために
# 残してある (削除しない)。
# ---------------------------------------------------------------------------
_CAPTCHA_RELAY = None


def _captcha_relay():
    """CAPTCHA 中継サーバーのシングルトン。初回に起動する。"""
    global _CAPTCHA_RELAY
    if _CAPTCHA_RELAY is None:
        _CAPTCHA_RELAY = CaptchaRelayServer(port=config.CAPTCHA_PORT)
    if not _CAPTCHA_RELAY.running:
        try:
            _CAPTCHA_RELAY.start()
            log_event(None, "CAPTCHA", "中継サーバーを起動した",
                      note=f"port={_CAPTCHA_RELAY.port}")
        except OSError as e:
            log_event(None, "CAPTCHA", "中継サーバーを起動できなかった",
                      cause=repr(e))
    return _CAPTCHA_RELAY


def _captcha_base_url():
    """リンクに使う基底 URL。config.CAPTCHA_BASE_URL があればそれ、
    無ければ http://localhost:<port>。"""
    if config.CAPTCHA_BASE_URL:
        return config.CAPTCHA_BASE_URL
    return f"http://localhost:{config.CAPTCHA_PORT}"


def _captcha_base_is_local():
    """提示リンクが Bot 実行マシン上でしか開けないものかどうか (v2.3.16)。

    CAPTCHA_BASE_URL 未設定 (localhost 案内) か、ホスト名が localhost /
    ループバックのとき True。この場合スマホからはリンクが届かないため、
    添付ファイル方式と LAN 候補リンクを併用する。"""
    base = config.CAPTCHA_BASE_URL
    if not base:
        return True
    host = urllib.parse.urlparse(base).hostname or ""
    return host in ("localhost", "127.0.0.1", "::1")


def _lan_ipv4_addresses():
    """Bot 実行ホストの非ループバック IPv4 アドレス一覧 (v2.3.16)。

    スマホが同じ Wi-Fi 内にいるときの候補リンク用。ホスト名解決で得た
    アドレスと、外向き UDP ソケットの送信元アドレスを集め、ループ
    バックとリンクローカル (169.254.x.x) を除いて重複なく返す。"""
    addrs = []

    def _add(ip):
        if (ip and ip not in addrs and not ip.startswith("127.")
                and not ip.startswith("169.254.") and ip != "0.0.0.0"):
            addrs.append(ip)

    try:
        for info in socket.getaddrinfo(socket.gethostname(), None,
                                       socket.AF_INET):
            _add(info[4][0])
    except OSError:
        pass
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            sock.connect(("8.8.8.8", 80))
            _add(sock.getsockname()[0])
        finally:
            sock.close()
    except OSError:
        pass
    return addrs


def _captcha_file_factory(file_bytes):
    """添付ファイル (captcha.html) の生成関数を返す (v2.3.16)。

    discord.File は 1 回の送信で消費されるため、送信ごとに新しい
    File を作る factory にする。file_bytes が None なら None。"""
    if file_bytes is None:
        return None

    def _make():
        return discord.File(io.BytesIO(file_bytes), filename="captcha.html")

    return _make


def _master_signed_cookie_sync():
    """マスター取得用垢でログインして署名付き Cookie を取る (同期処理)。
    CAPTCHA ページ取得用 (ページは Cookie が無いと 403 になる)。
    取れなければ None。"""
    try:
        master_account = store.find_master()
        if master_account is None:
            return None
        client = SekaiClient.from_account(master_account)
        return client.get_signed_cookie()
    except Exception as e:  # noqa: BLE001 - 取れなければ呼んだ側が諦める
        log_event(None, "CAPTCHA", "マスター垢の Cookie 取得に失敗",
                  cause=repr(e))
        return None


class CaptchaTokenModal(discord.ui.Modal, title="認証トークンを貼る"):
    """フォールバック用: 認証後にブラウザが表示しようとしたアドレス
    (myapp://captcha?token=...) かトークン自体を貼るモーダル。"""

    token_text = discord.ui.TextInput(
        label="アドレスまたはトークン",
        placeholder="myapp://captcha?token=... をそのまま貼る",
        min_length=1, max_length=2000, style=discord.TextStyle.paragraph)

    def __init__(self, on_token):
        super().__init__()
        self._on_token = on_token

    async def on_submit(self, interaction: discord.Interaction):
        token = extract_waf_token(self.token_text.value)
        if token:
            self._on_token(token)
            await interaction.response.send_message(
                "トークンを受け付けた。処理を続行する。", ephemeral=True)
        else:
            await interaction.response.send_message(
                "トークンを取り出せなかった。アドレス全体を貼り直すこと。",
                ephemeral=True)


class CaptchaTokenView(discord.ui.View):
    """CAPTCHA 提示 DM の「トークンを貼る」ボタン (フォールバック用)。"""

    def __init__(self, on_token):
        super().__init__(timeout=config.CAPTCHA_TIMEOUT_SECONDS)
        self._on_token = on_token

    @discord.ui.button(label="トークンを貼る", style=discord.ButtonStyle.secondary)
    async def paste_token(self, interaction: discord.Interaction,
                          button: discord.ui.Button):
        await interaction.response.send_modal(
            CaptchaTokenModal(self._on_token))


class CaptchaPuzzleView(discord.ui.View):
    """CAPTCHA パズルの番号ボタン (v2.3.21、ブラウザ解題用)。

    パズル画像のタイルは左上から 1 2 3 / 4 5 6 / 7 8 9。ボタンを
    押すと選択/解除が切り替わり、「決定」で確定する。押せるのは
    提示先のユーザー (owner_id) だけ。結果は self.result
    (タイル番号のリスト。キャンセル/時間切れは None) と
    self.done_event で返す。"""

    def __init__(self, owner_id=None, timeout=None):
        super().__init__(timeout=timeout or config.CAPTCHA_PUZZLE_TIMEOUT)
        self.owner_id = owner_id
        self.selected = set()
        self.result = None
        self.done_event = asyncio.Event()
        self._tile_buttons = {}
        for n in range(1, 10):
            btn = discord.ui.Button(
                label=str(n), style=discord.ButtonStyle.secondary,
                row=(n - 1) // 3, custom_id=f"captcha_puzzle_tile_{n}")
            btn.callback = self._make_toggle(n, btn)
            self._tile_buttons[n] = btn
            self.add_item(btn)
        confirm = discord.ui.Button(
            label="決定", style=discord.ButtonStyle.success, row=3,
            custom_id="captcha_puzzle_confirm")
        confirm.callback = self._confirm
        self.add_item(confirm)
        cancel = discord.ui.Button(
            label="やめる", style=discord.ButtonStyle.danger, row=3,
            custom_id="captcha_puzzle_cancel")
        cancel.callback = self._cancel
        self.add_item(cancel)

    def _is_owner(self, interaction):
        return self.owner_id is None \
            or interaction.user.id == self.owner_id

    def _make_toggle(self, n, btn):
        async def _toggle(interaction: discord.Interaction):
            if not self._is_owner(interaction):
                await interaction.response.send_message(
                    "この認証は実行した本人のみ操作できる。",
                    ephemeral=True)
                return
            if n in self.selected:
                self.selected.discard(n)
                btn.style = discord.ButtonStyle.secondary
                btn.label = str(n)
            else:
                self.selected.add(n)
                btn.style = discord.ButtonStyle.primary
                btn.label = f"{n} ✓"
            await interaction.response.edit_message(view=self)
        return _toggle

    async def _confirm(self, interaction: discord.Interaction):
        if not self._is_owner(interaction):
            await interaction.response.send_message(
                "この認証は実行した本人のみ操作できる。", ephemeral=True)
            return
        if not self.selected:
            await interaction.response.send_message(
                "対象が写っているタイルを 1 つ以上選んでから"
                "「決定」を押すこと。", ephemeral=True)
            return
        self.result = sorted(self.selected)
        for child in self.children:
            child.disabled = True
        await interaction.response.edit_message(view=self)
        self.done_event.set()
        self.stop()

    async def _cancel(self, interaction: discord.Interaction):
        if not self._is_owner(interaction):
            await interaction.response.send_message(
                "この認証は実行した本人のみ操作できる。", ephemeral=True)
            return
        self.result = None
        for child in self.children:
            child.disabled = True
        await interaction.response.edit_message(view=self)
        self.done_event.set()
        self.stop()

    async def on_timeout(self):
        self.result = None
        self.done_event.set()


async def _present_captcha_puzzle(user_id, image_path, purpose,
                                  extra_send=None):
    """パズル画像 + 番号ボタンを提示し、タイル番号を待つ (asyncio 側)。

    提示は DM を主経路とし、extra_send があればコマンド側にも併用する
    (_present_captcha と同じ形)。戻り値は (tiles, outcome)。
    tiles は番号リスト or None、outcome は "buttons" /
    "present_failed" / "timeout" / "cancelled"。"""
    minutes = max(1, config.CAPTCHA_PUZZLE_TIMEOUT // 60)
    lines = [
        f"🔐 **画像認証 (CAPTCHA)** ({purpose})",
        "画像の対象タイルを番号ボタンで選んで「決定」を押してください。",
        "タイルは左上から 1 2 3 / 4 5 6 / 7 8 9 です。",
        f"パズルには制限時間があるので、すぐ押してください"
        f" (ボタンの有効時間 {minutes} 分)。",
        f"(Bot {config.BOT_VERSION})",
    ]
    text = "\n".join(lines)
    view = CaptchaPuzzleView(owner_id=user_id)

    def _file_factory():
        return discord.File(image_path, filename="captcha_puzzle.png")

    presented = False
    try:
        user = await bot.fetch_user(user_id)
        await user.send(text, view=view, file=_file_factory())
        presented = True
        log_event(None, "CAPTCHA", "パズル画像を DM で提示した",
                  note=f"{purpose} / 段階: present_puzzle")
    except Exception as e:  # noqa: BLE001 - DM が送れなければ併用経路を試す
        log_error(None, "CAPTCHA", e,
                  note=f"{purpose} / 段階: present_puzzle_dm で失敗")
    if extra_send is not None:
        try:
            await extra_send(text, view, _file_factory)
            presented = True
            log_event(None, "CAPTCHA", "パズル画像をコマンド側にも提示した",
                      note=f"{purpose} / 段階: present_puzzle_channel")
        except Exception as e:  # noqa: BLE001 - 主経路があれば続行
            log_error(None, "CAPTCHA", e,
                      note=f"{purpose} / 段階: present_puzzle_channel で失敗")
    if not presented:
        return None, "present_failed"
    try:
        await asyncio.wait_for(view.done_event.wait(),
                               timeout=config.CAPTCHA_PUZZLE_TIMEOUT + 10)
    except asyncio.TimeoutError:
        return None, "timeout"
    if view.result:
        log_event(None, "CAPTCHA",
                  f"タイル回答を受け取った: {view.result}",
                  note=f"{purpose} / 段階: tiles")
        return view.result, "buttons"
    return None, "cancelled"


async def _present_captcha(user_id, url, purpose, relay, session_id,
                           extra_send=None, extra_urls=(), file_bytes=None,
                           static_url=None):
    """認証リンクを提示し、トークンを待つ (asyncio 側)。

    提示は DM を主経路とし、extra_send (コマンド側への ephemeral 送信等を
    行う async callable (text, view, file_factory)) があれば併用する
    (v2.3.14)。v2.3.16: リンクが localhost 等でスマホから届かない場合は
    extra_urls (同じ Wi-Fi 内の候補リンク) と file_bytes (添付ファイル
    captcha.html 用の書き換え済みページ) が併記・添付される。添付方式は
    中継コールバックが使えないため、解題後にアドレスバーに残る
    ?token=... 付きアドレスを「トークンを貼る」に貼る手順になる。
    v2.3.17: static_url (CAPTCHA_STATIC_URL、MWS 等の公開 Web スペースに
    置いた配布用 index.html の URL) があれば、それを主リンクとして出し、
    解題後にページへ表示されるトークンを「トークンを貼る」に貼る手順を
    案内する (静的ページからはコールバックできないため受領は貼り付け
    経由になる。中継セッションの待機も従来通り併走する)。
    戻り値は (トークン or None, 結果コード)。結果コードは
    "relay" (コールバックで受領) / "modal" (貼り付けで受領) /
    "timeout" / "present_failed" (提示が全て失敗) /
    "captcha_error" (認証ページ側でエラー)。
    各段階は data/bot.log に段階名つきで残す (v2.3.14)。
    トークン自体はログに出さない。"""
    token_holder = {}
    token_event = asyncio.Event()

    def _set_token(tok):
        if tok and not token_event.is_set():
            token_holder["token"] = tok
            token_event.set()

    minutes = max(1, config.CAPTCHA_TIMEOUT_SECONDS // 60)
    if static_url:
        # v2.3.17: 静的ホスティング方式。主リンクは公開 Web スペースの
        # 配布用ページ。解題後のトークンはページに表示されるので、
        # それをコピーして「トークンを貼る」に貼る手順を案内する。
        lines = [
            f"🔐 **画像認証 (CAPTCHA) のお願い** ({purpose})",
            "下のリンク (認証専用ページ) をブラウザで開いて、"
            "表示される画像認証を解いてください。",
            "解けるとページに文字列 (トークン) が表示されます。"
            "その文字列をコピーして、下の「トークンを貼る」ボタンに"
            f"貼ると処理が進みます。(制限時間 {minutes} 分)",
            static_url,
            "※ うまくいかない場合は、認証後にブラウザのアドレスバーに"
            "表示されたアドレス全体をそのまま貼っても進められます。",
            f"(Bot {config.BOT_VERSION})",
        ]
        text = "\n".join(lines)
        view = CaptchaTokenView(_set_token)
        file_factory = None
        presented = False
        try:
            user = await bot.fetch_user(user_id)
            await user.send(text, view=view)
            presented = True
            log_event(None, "CAPTCHA", "認証ページ (静的 URL) を DM で提示した",
                      note=f"{purpose} / 段階: present_static")
        except Exception as e:  # noqa: BLE001 - DM が送れなければ併用経路を試す
            log_error(None, "CAPTCHA", e,
                      note=f"{purpose} / 段階: present_static で失敗")
        if extra_send is not None:
            try:
                await extra_send(text, view, file_factory)
                presented = True
                log_event(None, "CAPTCHA",
                          "認証ページ (静的 URL) をコマンド側にも提示した",
                          note=f"{purpose} / 段階: present_channel")
            except Exception as e:  # noqa: BLE001 - 併用提示の失敗は主経路があれば続行
                log_error(None, "CAPTCHA", e,
                          note=f"{purpose} / 段階: present_channel で失敗")
        if not presented:
            return None, "present_failed"
        log_event(None, "CAPTCHA", "認証の完了を待っている",
                  note=(f"{purpose} / 段階: wait "
                        f"(制限時間 {config.CAPTCHA_TIMEOUT_SECONDS} 秒)"))
        relay_wait = asyncio.ensure_future(
            asyncio.to_thread(relay.wait_token, session_id,
                              config.CAPTCHA_TIMEOUT_SECONDS))
        modal_wait = asyncio.ensure_future(token_event.wait())
        try:
            done, pending = await asyncio.wait(
                {relay_wait, modal_wait},
                timeout=config.CAPTCHA_TIMEOUT_SECONDS + 5,
                return_when=asyncio.FIRST_COMPLETED)
        finally:
            for task in (relay_wait, modal_wait):
                if not task.done():
                    task.cancel()
        if modal_wait in done and token_holder.get("token"):
            log_event(None, "CAPTCHA", "トークンを受け取った (貼り付け)",
                      note=f"{purpose} / 段階: token_modal")
            return token_holder["token"], "modal"
        if relay_wait in done:
            token, error = relay_wait.result()
            if token:
                log_event(None, "CAPTCHA", "トークンを受け取った (コールバック)",
                          note=f"{purpose} / 段階: token_relay")
                return token, "relay"
            if error:
                log_event(None, "CAPTCHA", "認証ページでエラーが返った",
                          cause=error, note=f"{purpose} / 段階: solve")
                return None, "captcha_error"
        log_event(None, "CAPTCHA", "制限時間内に認証が完了しなかった",
                  note=f"{purpose} / 段階: wait_timeout")
        return None, "timeout"
    lines = [
        f"🔐 **画像認証 (CAPTCHA) のお願い** ({purpose})",
        "下のリンクをブラウザで開いて、表示される画像認証を解いてください。",
        f"認証が終わると自動で処理が進みます。(制限時間 {minutes} 分)",
        url,
    ]
    if extra_urls:
        lines.append(
            "※ スマホが Bot のマシンと同じ Wi-Fi にいる場合は、"
            "次のリンクでも開けます:")
        lines.extend(extra_urls)
    if file_bytes is not None:
        lines.append(
            "※ リンクが開けない場合は、添付ファイル captcha.html を"
            "ブラウザで開いて認証してください。認証が終わるとブラウザが"
            "エラーページになりますが、アドレスバーに表示されるアドレス"
            "全体をコピーして、下の「トークンを貼る」ボタンに貼れば"
            "進みます。")
    if _captcha_base_is_local():
        lines.append(
            "※ 上のリンク (localhost) は Bot を動かしているマシン上でしか"
            "開けません。スマホから開けるようにするには、同じ Wi-Fi 内なら"
            "上の候補リンクか添付ファイルを、外出先等からも使う場合は "
            ".env の CAPTCHA_BASE_URL に公開 URL (VPS の公開 IP 等) を"
            "設定してください。")
    lines.append(
        "※ 認証したのに進まない場合は、「トークンを貼る」ボタンから、"
        "認証後にブラウザのアドレスバーに表示されたアドレス全体を"
        "そのまま貼り付けても進められます。")
    lines.append(f"(Bot {config.BOT_VERSION})")
    text = "\n".join(lines)
    view = CaptchaTokenView(_set_token)
    file_factory = _captcha_file_factory(file_bytes)
    presented = False
    try:
        user = await bot.fetch_user(user_id)
        if file_factory is not None:
            try:
                await user.send(text, view=view, file=file_factory())
            except Exception as e:  # noqa: BLE001 - 添付失敗時は本文のみで再送
                log_error(None, "CAPTCHA", e,
                          note=f"{purpose} / 段階: present_dm_file で失敗 "
                               "(添付なしで再送する)")
                await user.send(text, view=view)
            log_event(None, "CAPTCHA", "認証ページを添付ファイルで提示した",
                      note=f"{purpose} / 段階: present_file")
        else:
            await user.send(text, view=view)
        presented = True
        log_event(None, "CAPTCHA", "認証リンクを DM で提示した",
                  note=f"{purpose} / 段階: present_dm")
    except Exception as e:  # noqa: BLE001 - DM が送れなければ併用経路を試す
        log_error(None, "CAPTCHA", e,
                  note=f"{purpose} / 段階: present_dm で失敗")
    if extra_send is not None:
        try:
            await extra_send(text, view, file_factory)
            presented = True
            log_event(None, "CAPTCHA", "認証リンクをコマンド側にも提示した",
                      note=f"{purpose} / 段階: present_channel")
        except Exception as e:  # noqa: BLE001 - 併用提示の失敗は主経路があれば続行
            log_error(None, "CAPTCHA", e,
                      note=f"{purpose} / 段階: present_channel で失敗")
    if not presented:
        # 提示できていないのに制限時間まで待つ意味はない。即座に失敗を返す
        # (呼んだ側が段階名つきで通知する)。
        return None, "present_failed"
    log_event(None, "CAPTCHA", "認証の完了を待っている",
              note=(f"{purpose} / 段階: wait "
                    f"(制限時間 {config.CAPTCHA_TIMEOUT_SECONDS} 秒)"))
    relay_wait = asyncio.ensure_future(
        asyncio.to_thread(relay.wait_token, session_id,
                          config.CAPTCHA_TIMEOUT_SECONDS))
    modal_wait = asyncio.ensure_future(token_event.wait())
    try:
        done, pending = await asyncio.wait(
            {relay_wait, modal_wait},
            timeout=config.CAPTCHA_TIMEOUT_SECONDS + 5,
            return_when=asyncio.FIRST_COMPLETED)
    finally:
        for task in (relay_wait, modal_wait):
            if not task.done():
                task.cancel()
    if modal_wait in done and token_holder.get("token"):
        log_event(None, "CAPTCHA", "トークンを受け取った (貼り付け)",
                  note=f"{purpose} / 段階: token_modal")
        return token_holder["token"], "modal"
    if relay_wait in done:
        token, error = relay_wait.result()
        if token:
            log_event(None, "CAPTCHA", "トークンを受け取った (コールバック)",
                      note=f"{purpose} / 段階: token_relay")
            return token, "relay"
        if error:
            log_event(None, "CAPTCHA", "認証ページでエラーが返った",
                      cause=error, note=f"{purpose} / 段階: solve")
            return None, "captcha_error"
    log_event(None, "CAPTCHA", "制限時間内に認証が完了しなかった",
              note=f"{purpose} / 段階: wait_timeout")
    return None, "timeout"


_BROWSER_SOLVER = None


def _browser_solver_singleton():
    """BrowserCaptchaSolver のシングルトン (解題は内部で直列化される)。"""
    global _BROWSER_SOLVER
    if _BROWSER_SOLVER is None:
        _BROWSER_SOLVER = BrowserCaptchaSolver(
            jp_proxies=config.CAPTCHA_JP_PROXIES)
    return _BROWSER_SOLVER


def _make_browser_captcha_solver(loop, user_id, purpose, extra_send=None):
    """ブラウザ解題 solver (v2.3.21)。SekaiClient.captcha_solver 用の
    同期コールバックを作る。

    2026-11-30 に実サーバーで end-to-end 実証済みの方式: 署名付き
    Cookie から公式 CAPTCHA ページの署名付き URL を作り、Bot の
    マシンの Chrome (JP プロキシ経由) で開いて、パズル画像を
    Discord に提示し、番号ボタンの回答を CDP のマウス操作で入力、
    成功時にアプリへ渡るトークンを捕捉して返す (呼んだ側の _raw が
    そのトークンで元のリクエストを再送する)。失敗は段階名つき
    SekaiCaptchaRequired で送出する (None で握り潰さない)。"""

    def _fail(error, stage, detail):
        msg = (f"画像認証 (CAPTCHA) を完了できなかった (段階: {stage})。"
               f"{detail} "
               "data/bot.log の CAPTCHA 記録に段階ごとの詳細がある。"
               f"(Bot {config.BOT_VERSION})")
        return SekaiCaptchaRequired(
            msg, waf_action=getattr(error, "waf_action", None),
            page_html=getattr(error, "page_html", None))

    def _solve(client, error):
        uid = client.user_id
        log_event(uid, "CAPTCHA", "画像認証が必要になった (ブラウザ解題)",
                  note=f"{purpose} / 段階: start")
        # --- 段階: cookie (署名付き Cookie の用意) ---
        # 公式ページはセッション非依存 (実測) なので、ログインなしを
        # 本命にし、ダメなら自分のセッション → マスター垢の順に試す。
        cookie = None
        cookie_errors = []
        try:
            cookie = client.get_signed_cookie_anonymous()
            log_event(uid, "CAPTCHA",
                      "署名付き Cookie を用意した (ログインなし)",
                      note=f"{purpose} / 段階: cookie_anonymous")
        except Exception as e:  # noqa: BLE001 - 次の手段を試す
            cookie_errors.append(f"ログインなし: {e}")
            log_error(uid, "CAPTCHA", e,
                      note=f"{purpose} / 段階: cookie_anonymous で失敗 "
                           "(次を試す)")
        if not cookie and client.user_id and client.credential:
            try:
                cookie = client.ensure_cookie()
                log_event(uid, "CAPTCHA",
                          "署名付き Cookie を用意した (自分のセッション)",
                          note=f"{purpose} / 段階: cookie_own")
            except Exception as e:  # noqa: BLE001 - 次の手段を試す
                cookie_errors.append(f"自分のセッション: {e}")
                log_error(uid, "CAPTCHA", e,
                          note=f"{purpose} / 段階: cookie_own で失敗 "
                               "(次を試す)")
        if not cookie:
            cookie = _master_signed_cookie_sync()
            if cookie:
                log_event(uid, "CAPTCHA",
                          "署名付き Cookie を用意した (マスター垢)",
                          note=f"{purpose} / 段階: cookie_master")
            else:
                cookie_errors.append("マスター垢: 用意できなかった")
        if not cookie:
            detail = ("署名付き Cookie を用意できなかった ("
                      + "; ".join(cookie_errors) + ")。")
            log_event(uid, "CAPTCHA", "署名付き Cookie が用意できなかった",
                      cause=detail, note=f"{purpose} / 段階: cookie で確定")
            raise _fail(error, "cookie", detail)
        # --- 段階: signed_url ---
        try:
            signed_url = build_signed_url(cookie)
        except CaptchaSolveError as e:
            log_error(uid, "CAPTCHA", e,
                      note=f"{purpose} / 段階: signed_url で止まった")
            raise _fail(error, e.stage, e.message)
        log_event(uid, "CAPTCHA", "署名付き URL を用意した",
                  note=f"{purpose} / 段階: signed_url")

        # --- 段階: solve (Chrome 解題。提示はイベントループ側) ---
        def _on_puzzle(image_path):
            future = asyncio.run_coroutine_threadsafe(
                _present_captcha_puzzle(user_id, image_path, purpose,
                                        extra_send=extra_send),
                loop)
            tiles, outcome = future.result(
                timeout=config.CAPTCHA_BROWSER_TIMEOUT + 60)
            if tiles:
                return tiles
            if outcome == "present_failed":
                raise CaptchaSolveError(
                    "present",
                    "パズル画像を提示できなかった (DM とコマンド側の"
                    "両方で送信に失敗)。Discord のプライバシー設定で、"
                    "このサーバーのメンバーからの DM を許可すること")
            if outcome == "cancelled":
                raise CaptchaSolveError(
                    "wait_tiles", "パズル回答がキャンセルされた")
            raise CaptchaSolveError(
                "wait_tiles", "制限時間内にパズル回答が無かった")

        try:
            token = _browser_solver_singleton().solve_token(
                signed_url, _on_puzzle)
        except CaptchaSolveError as e:
            log_error(uid, "CAPTCHA", e,
                      note=f"{purpose} / 段階: {e.stage} で止まった")
            raise _fail(error, e.stage, e.message)
        except Exception as e:  # noqa: BLE001 - 発生箇所つきで表に出す
            log_error(uid, "CAPTCHA", e,
                      note=f"{purpose} / 段階: solve で予期しない例外。"
                           f"経路: {botlog.format_traceback(e)}")
            raise _fail(error, "solve",
                        f"解題中に予期しないエラーが出た: {e!r} "
                        f"@ {botlog.exception_location(e)}")
        log_event(uid, "CAPTCHA", "画像認証が完了した (ブラウザ解題)",
                  note=f"{purpose} / 段階: done")
        return token

    return _solve


def _make_captcha_solver(loop, user_id, purpose, extra_send=None):
    """SekaiClient.captcha_solver 用の同期コールバックを作る。

    v2.3.21: ブラウザ解題 (config.CAPTCHA_BROWSER_ENABLED) が本線。
    無効な場合は従来の提示フロー (CAPTCHA_PRESENTATION=1) か、
    solver 無し (None → SekaiCaptchaBlocked で即停止) になる。

    登録・引き継ぎのスレッドから呼ばれる。署名付き Cookie を用意して
    公式 CAPTCHA ページを取得し、中継セッションを作り、Discord への
    提示と待機は bot のイベントループに任せて結果 (トークン) を待つ。

    v2.3.14: 全段階を段階名つきで data/bot.log に残し、失敗時は握り
    潰さず、段階名と原因を含む SekaiCaptchaRequired を送出する
    (None を返すと呼んだ側が汎用の文面しか出せず、どこで止まったか
    分からなかった)。Cookie は「自分のセッション → ログインなし →
    マスター垢」の順に試す。ログインなし取得は api/signature が
    X-Session-Token 無しでも署名付き Cookie を返すことを実サーバーで
    確認済み (probe_v2314_repro2) で、新規登録中 (垢がまだ無い) でも
    使えるのが本命。"""
    if config.CAPTCHA_BROWSER_ENABLED:
        # v2.3.21: ブラウザ解題が本線 (サーバー側 Chrome + JP プロキシ、
        # 2026-11-30 に実サーバーで end-to-end 実証済み)。
        return _make_browser_captcha_solver(
            loop, user_id, purpose, extra_send=extra_send)
    if not config.CAPTCHA_PRESENTATION_ENABLED:
        # v2.3.20: CAPTCHA 提示は既定で無効。解題トークンを Bot に渡す
        # 経路が全て不成立と確定したため、提示 solver を作らない。
        # 呼んだ側は solver 無し (None) で進み、register /
        # execute_inherit が SekaiCaptchaBlocked (理由文つき) で
        # 即停止する。CAPTCHA_PRESENTATION=1 で従来の提示に戻る。
        return None

    def _fail(error, stage, detail):
        msg = (f"画像認証 (CAPTCHA) を完了できなかった (段階: {stage})。"
               f"{detail} "
               "data/bot.log の CAPTCHA 記録に段階ごとの詳細がある。"
               f"(Bot {config.BOT_VERSION})")
        return SekaiCaptchaRequired(
            msg, waf_action=getattr(error, "waf_action", None),
            page_html=getattr(error, "page_html", None))

    def _solve(client, error):
        uid = client.user_id
        log_event(uid, "CAPTCHA", "画像認証が必要になった",
                  note=f"{purpose} / 段階: start")
        # --- 段階: cookie (署名付き Cookie の用意) ---
        cookie = None
        cookie_errors = []
        if client.user_id and client.credential:
            try:
                cookie = client.ensure_cookie()
                log_event(uid, "CAPTCHA",
                          "署名付き Cookie を用意した (自分のセッション)",
                          note=f"{purpose} / 段階: cookie_own")
            except Exception as e:  # noqa: BLE001 - 次の手段を試す
                cookie_errors.append(f"自分のセッション: {e}")
                log_error(uid, "CAPTCHA", e,
                          note=f"{purpose} / 段階: cookie_own で失敗 (次を試す)")
        if not cookie:
            try:
                cookie = client.get_signed_cookie_anonymous()
                log_event(uid, "CAPTCHA",
                          "署名付き Cookie を用意した (ログインなし)",
                          note=f"{purpose} / 段階: cookie_anonymous")
            except Exception as e:  # noqa: BLE001 - 次の手段を試す
                cookie_errors.append(f"ログインなし: {e}")
                log_error(uid, "CAPTCHA", e,
                          note=(f"{purpose} / 段階: cookie_anonymous で失敗 "
                                "(次を試す)"))
        if not cookie:
            cookie = _master_signed_cookie_sync()
            if cookie:
                log_event(uid, "CAPTCHA",
                          "署名付き Cookie を用意した (マスター垢)",
                          note=f"{purpose} / 段階: cookie_master")
            else:
                cookie_errors.append("マスター垢: 用意できなかった")
        if not cookie:
            detail = ("署名付き Cookie を用意できなかった ("
                      + "; ".join(cookie_errors) + ")。")
            log_event(uid, "CAPTCHA", "署名付き Cookie が用意できなかった",
                      cause=detail, note=f"{purpose} / 段階: cookie で確定")
            raise _fail(error, "cookie", detail)
        # --- 段階: page_fetch (公式 CAPTCHA ページの取得) ---
        try:
            html = fetch_captcha_page_html(cookie, session=client.session)
        except SekaiApiError as e:
            log_error(uid, "CAPTCHA", e,
                      note=f"{purpose} / 段階: page_fetch で止まった")
            raise _fail(error, "page_fetch",
                        f"公式 CAPTCHA ページを取得できなかった: {e}")
        log_event(uid, "CAPTCHA",
                  f"公式 CAPTCHA ページを取得した "
                  f"({len(html.encode('utf-8'))} バイト)",
                  note=f"{purpose} / 段階: page_fetch")
        # --- 段階: relay (中継サーバーの用意) ---
        relay = _captcha_relay()
        if not relay.running:
            log_event(uid, "CAPTCHA", "中継サーバーが起動していない",
                      note=f"{purpose} / 段階: relay で確定")
            raise _fail(error, "relay",
                        "CAPTCHA 中継サーバーが起動していないため"
                        "認証を提示できない。")
        session_id = relay.create_session()
        base = _captcha_base_url()
        relay.set_session_html(
            session_id,
            rewrite_captcha_page(html, base + relay.done_path(session_id)))
        url = base + relay.page_path(session_id)
        # --- v2.3.16: リンクがスマホから届かない場合の代替経路 ---
        # localhost 案内 (BASE_URL 未設定 / ループバック) のときは、
        # (1) 同じ Wi-Fi 内なら届く候補リンク (LAN IP) と
        # (2) 添付ファイル captcha.html (解題後にアドレスバーを貼る方式)
        # を併用する。BASE_URL が到達可能な形で設定されていれば中継方式
        # のみでよいので付けない。
        extra_urls = []
        file_bytes = None
        static_url = config.CAPTCHA_STATIC_URL or None
        if static_url:
            # v2.3.17: 静的ホスティング方式が設定されていればそれを主経路に
            # する (MWS 等の公開 Web スペースの https URL なのでスマホから
            # そのまま開ける)。LAN 候補・添付ファイルは付けない。
            log_event(uid, "CAPTCHA",
                      f"静的ホスティング方式の認証ページを使う: {static_url}",
                      note=f"{purpose} / 段階: present_static")
        elif _captcha_base_is_local():
            relay_port = getattr(relay, "port", config.CAPTCHA_PORT)
            for ip in _lan_ipv4_addresses():
                extra_urls.append(
                    f"http://{ip}:{relay_port}"
                    + relay.page_path(session_id))
            if extra_urls:
                log_event(uid, "CAPTCHA",
                          "LAN 候補リンクを用意した: "
                          + ", ".join(extra_urls),
                          note=f"{purpose} / 段階: present_lan")
            file_bytes = rewrite_captcha_page_for_file(html).encode("utf-8")
            log_event(uid, "CAPTCHA",
                      f"添付ファイル用ページを用意した "
                      f"({len(file_bytes)} バイト、遷移先 "
                      f"{CAPTCHA_FILE_DONE_URL})",
                      note=f"{purpose} / 段階: present_file")
        # --- 段階: present / wait (提示と待機) ---
        try:
            future = asyncio.run_coroutine_threadsafe(
                _present_captcha(user_id, url, purpose, relay, session_id,
                                 extra_send=extra_send,
                                 extra_urls=extra_urls,
                                 file_bytes=file_bytes,
                                 static_url=static_url),
                loop)
            token, outcome = future.result(
                timeout=config.CAPTCHA_TIMEOUT_SECONDS + 60)
        except Exception as e:  # noqa: BLE001 - 提示・待機の失敗は段階つきで通知
            log_error(uid, "CAPTCHA", e,
                      note=f"{purpose} / 段階: present で止まった")
            raise _fail(error, "present",
                        f"認証の提示・待機でエラーになった: {e!r}")
        finally:
            relay.drop_session(session_id)
        if token:
            log_event(uid, "CAPTCHA", "画像認証が完了した",
                      note=f"{purpose} / 段階: done (受領経路: {outcome})")
            return token
        if outcome == "present_failed":
            raise _fail(
                error, "present",
                "認証リンクを提示できなかった (DM とコマンド側の両方で"
                "送信に失敗)。Discord のプライバシー設定で、このサーバーの"
                "メンバーからの DM を許可すること。")
        if outcome == "captcha_error":
            raise _fail(
                error, "solve",
                "認証ページ側でエラーが返った。もう一度コマンドを実行して"
                "リンクを開き直すこと。")
        minutes = max(1, config.CAPTCHA_TIMEOUT_SECONDS // 60)
        raise _fail(
            error, "wait",
            f"制限時間 ({minutes} 分) 内に画像認証が完了しなかった。"
            "認証リンクは DM (とコマンド側) に出ているので、制限時間内に"
            "ブラウザで開いて解くこと。")

    return _solve


def _login_with_inherit_sync(inherit_id, password, discord_user_id,
                             captcha_solver=None):
    """ExecuteInherit でログインし、垢を保存庫に暗号化保存する (同期処理)。
    Discord ユーザーと紐付ける。戻り値は保存した垢 dict。
    失敗時は SekaiApiError 等を投げる。
    captcha_solver を渡すと、AWS WAF CAPTCHA が必要になったときに
    Discord で認証を提示して続行する (v2.3.13)。
    注意: ExecuteInherit は CloudFront 署名付き Cookie 必須 (Cookie 無しは
    403)。まず Cookie 無しで試し、403 なら Cookie 付きでリトライする。
    リトライ用 Cookie は v2.3.15 から、まずログインなし署名付き Cookie
    (get_signed_cookie_anonymous。api/signature は X-Session-Token 無しでも
    返すことを v2.3.14 で実サーバー確認) を使い、それでも 403 の場合だけ
    マスター取得用垢の Cookie にフォールバックする。以前はマスター垢の
    Cookie しか使えず、マスター垢が無い環境では /垢登録 (登録自体が
    CAPTCHA で止まる) と鶏と卵になっていた。マスター垢が無いこと自体は
    失敗理由にしない。"""
    def _new_client():
        c = SekaiClient()
        if captcha_solver is not None:
            c.captcha_solver = captcha_solver
            c.captcha_purpose = "引き継ぎログイン"
        return c

    client = _new_client()
    try:
        client.execute_inherit(inherit_id, password)
    except SekaiApiError as e:
        if e.status != 403:
            raise
        last_error = e
        client = None
        log_event(None, "引き継ぎログイン", "Cookie 無しで 403",
                  note="ログインなし署名付き Cookie でリトライする")
        # --- リトライ 1: ログインなし署名付き Cookie ---
        anon_cookie = None
        try:
            anon_cookie = SekaiClient().get_signed_cookie_anonymous()
        except Exception as anon_e:  # noqa: BLE001 - 次の手段を試す
            log_error(None, "引き継ぎログイン", anon_e,
                      note="ログインなし Cookie を取得できなかった "
                           "(マスター取得用垢の Cookie を試す)")
        if anon_cookie:
            candidate = _new_client()
            try:
                candidate.execute_inherit(inherit_id, password,
                                          cookie=anon_cookie)
                client = candidate
                log_event(None, "引き継ぎログイン",
                          "ログインなし Cookie でリトライ成功")
            except SekaiApiError as e2:
                if e2.status != 403:
                    raise
                last_error = e2
                log_event(None, "引き継ぎログイン",
                          "ログインなし Cookie でも 403",
                          note="マスター取得用垢の Cookie を試す")
        # --- リトライ 2: マスター取得用垢の Cookie (フォールバック) ---
        if client is None:
            master_account = store.find_master()
            if master_account is None:
                raise SekaiApiError(
                    "ExecuteInherit が 403 になった。ログインなし署名付き "
                    "Cookie 付きでも通らず、マスター取得用垢も無いため、"
                    "これ以上リトライできない。"
                    f"(Bot {config.BOT_VERSION})",
                    status=403) from last_error
            master_client = SekaiClient.from_account(master_account)
            cookie = master_client.get_signed_cookie()
            candidate = _new_client()
            candidate.execute_inherit(inherit_id, password, cookie=cookie)
            client = candidate
            log_event(None, "引き継ぎログイン",
                      "マスター取得用垢の Cookie でリトライ成功")
    account = client.account_dict()
    account["inheritId"] = inherit_id
    account["inherit_password"] = password
    account["discord_user_id"] = discord_user_id
    account["login_at"] = datetime.datetime.now(datetime.timezone.utc).isoformat()
    store.upsert_user_account(account)
    log_event(client.user_id, "引き継ぎログイン", "成功")
    return account


def _rotate_inherit_sync(account):
    """代行完了後に引き継ぎ ID・パスワードを回転させる (同期処理)。
    新しいパスワードで setup_inherit を呼ぶと inheritId が変わり、
    古いコードは使えなくなる (実サーバーで確認済み: 古いパスワードは
    404、新しいパスワードは 200)。
    保存庫の垢も新しい認証情報で更新する (userId で置き換え)。
    戻り値は {"inheritId": ..., "password": ...}。"""
    client = SekaiClient.from_account(account)
    new_pw = gen_inherit_password()
    inherit = client.setup_inherit(password=new_pw)
    new_id = inherit["inheritId"]
    updated = dict(account)
    updated["inheritId"] = new_id
    updated["inherit_password"] = new_pw
    store.upsert_user_account(updated)
    log_event(client.user_id, "引き継ぎ回転", "成功")
    return {"inheritId": new_id, "password": new_pw}


def _get_boost_state_sync(account):
    """パネル表示用のブースト在庫を取る (同期処理)。
    戻り値は (stock, items)。取れなければ (None, {})。"""
    try:
        client = SekaiClient.from_account(account)
        return client.get_boost_state()
    except Exception:  # noqa: BLE001 - 在庫が取れなくてもパネルは出す
        return None, {}


def _get_owned_music_ids_sync(account):
    """ライブパネル用の所持曲 musicId 一覧を取る (同期処理)。
    未所持の曲は live_start が 404 で落ちるため、曲セレクトは所持曲だけに
    絞る (v2.3.9)。取れなければ None (絞り込まず全曲出す)。"""
    try:
        client = SekaiClient.from_account(account)
        return client.get_owned_music_ids()
    except Exception:  # noqa: BLE001 - 取れなくてもパネルは出す
        return None


def _get_best_bonus_sync(account, master):
    """ライブパネル表示用の最良ボーナス率を取る (同期処理)。
    ライブ前に自動編成されるデッキのボーナス率 (%)。
    戻り値はボーナス率。取れなければ None。"""
    try:
        client = SekaiClient.from_account(account)
        user_data = client.get_user()
        best = SekaiClient.best_bonus_deck(
            master, user_data.get("userCards") or [])
        if best is None:
            return None
        return best.get("bonusRate")
    except Exception:  # noqa: BLE001 - ボーナス表示の失敗はパネルを妨げない
        return None


def _run_panel_live_loop_sync(account, live_params, boost, progress_queue,
                            stop_event=None, master=None):
    """パネルで選んだ曲・難易度・ブーストでライブを繰り返す (同期処理)。
    ブーストが 0 になるまで回す (boost 0 の場合は 1 回のみ)。
    stop_event (threading.Event) を渡すと、DM パネルの「代行終了」ボタンで
    止められる (実行中のライブは最後まで回す)。
    進捗は progress_queue に dict で送る。
    master を渡すと、デッキ総パワーを取ってスコアの上限に反映する
    (v2.3.11)。デッキの編成はしない (arrange_deck=False。パネルは
    ユーザーの垢のデッキを変えない)。
    戻り値は run_live_loop() の戻り値。"""
    client = SekaiClient.from_account(account)
    log_cb = _log_callback_for([account.get("userId")])
    # スコアは渡さない (run_live_loop が難易度 + デッキ総パワーから決める、
    # v2.3.10/v2.3.11)。
    # 待機も渡さない: ライブごとに 60〜63 秒のランダムになる (v2.3.12。
    # 以前は config.LIVE_WAIT_SECONDS=60 ちょうどを毎回渡していた)。
    return client.run_live_loop(
        live_params, boost=boost,
        progress_callback=lambda info: progress_queue.put(info),
        stop_event=stop_event, log_callback=log_cb,
        master=master, arrange_deck=False)


def _log_callback_for(user_id_holder):
    """run_stone_flow の log_callback を作る。工程イベントを data/bot.log に書く。
    user_id_holder は [userId] のリスト (登録後に中身が入る)。"""
    def _cb(event):
        user_id = event.get("userId") or (user_id_holder[0] if user_id_holder else None)
        log_event(user_id, event.get("stage"), event.get("result"),
                  cause=event.get("cause"), status=event.get("status"),
                  error_code=event.get("error_code"), note=event.get("note"))
    return _cb


def _create_stone_accounts_sync(count, master, progress_queue, stop_event=None,
                                captcha_loop=None, captcha_user_id=None,
                                captcha_extra_send=None):
    """石垢を count 個作る (同期処理・スレッドで実行する)。
    複数垢は並列に作る (ThreadPoolExecutor、最大 10 並列)。1 垢あたり
    約 17 分かかるため、逐次だと 2 個で約 34 分、100 個で約 28 時間に
    なる。並列なら 10 個ずつ進む。1 垢ずつ register -> 石垢作成フロー ->
    引き継ぎ設定 -> 保存庫に保存。各垢は自分専用の SekaiClient を使う
    (セッションは垢ごと)。保存庫への追加と結果一覧はロックで守る
    (store.add は読み込み→追加→保存のため並列だと上書きする)。
    進捗は progress_queue に dict で送る (index 付きで DM パネルが
    垢ごとに更新する)。
    stop_event (threading.Event) がセットされたら、新しい垢の開始を止める。
    実行中の垢はフローを中断し、そこで setup_inherit() を呼んで
    引き継ぎ ID・パスワードを発行して保存庫に保存する (v2.3.10 の作成停止)。
    中断した垢は made に stoppedMidway=True で入る (まとめ txt で区別する)。
    戻り値は (made, stopped, errors)。made は 1 件ずつ
    {userId, inheritId, password, crystals}。stopped は途中で止まった垢で
    {userId, stage, cause} (まとめ txt にも載せる)。どちらも index 順に
    並べ替えて返す。
    失敗は data/bot.log に原因つきで記録する。3 回失敗したら新しい垢の
    開始を止める (実行中の垢は最後まで作る)。"""
    import concurrent.futures
    made = []
    stopped = []
    errors = []
    lock = threading.Lock()
    failures = [0]
    stop_starting = threading.Event()

    def _record_failure(user_id, stage, cause, index, err_text):
        with lock:
            stopped.append({"userId": user_id, "stage": stage,
                            "cause": cause, "index": index})
            errors.append(f"{index} 個目: {err_text}")
            failures[0] += 1
            if failures[0] >= 3:
                stop_starting.set()
                errors.append("3 回失敗したため新しい垢の作成を止めた。")
        progress_queue.put({"stage": "account_stopped", "index": index,
                            "userId": user_id,
                            "stage_name": stage,
                            "cause": cause})

    def _make_one(i):
        index = i + 1
        if stop_starting.is_set():
            return
        if stop_event is not None and stop_event.is_set():
            # 作成停止。新しい垢は開始しない。
            return
        progress_queue.put({"stage": "account", "index": index,
                            "total": count})
        user_id_holder = [None]
        stage = "登録"
        try:
            client = SekaiClient()
            if captcha_loop is not None and captcha_user_id is not None:
                # 登録で AWS WAF CAPTCHA が必要になったら、実行者の DM に
                # 認証リンクを出して解いてもらい、自動で続行する (v2.3.13)。
                client.captcha_solver = _make_captcha_solver(
                    captcha_loop, captcha_user_id,
                    f"新規垢作成 ({index} 個目)",
                    extra_send=captcha_extra_send)
                client.captcha_purpose = "新規垢作成"
            client.register()
            user_id_holder[0] = client.user_id
            log_event(client.user_id, "登録", "成功")
            progress_queue.put({"stage": "registered", "index": index,
                                "userId": client.user_id})
            stage = "石垢作成フロー"
            result = client.run_stone_flow(
                master=master,
                progress_callback=lambda info: progress_queue.put(
                    {**info, "index": index}),
                log_callback=_log_callback_for(user_id_holder),
                master_cache_path=SUMMARY_PATH,
                stop_event=stop_event)
            stopped_midway = bool(result.get("stopped"))
            stage = "引き継ぎ"
            pw = gen_inherit_password()
            inherit = client.setup_inherit(password=pw)
            log_event(client.user_id, "引き継ぎ", "成功",
                      note=(f"クリスタル {result['crystals']}"
                            + (" (途中で停止)" if stopped_midway else "")))
            account = client.account_dict()
            account["inheritId"] = inherit["inheritId"]
            account["inherit_password"] = pw
            account["crystals"] = result["crystals"]
            account["created_at"] = datetime.datetime.now(datetime.timezone.utc).isoformat()
            with lock:
                store.add(account)
                made.append({"userId": account["userId"],
                             "inheritId": inherit["inheritId"],
                             "password": pw,
                             "crystals": result["crystals"],
                             "crystalsGained": result["crystalsGained"],
                             "musicBought": (result.get("music") or {}).get("bought"),
                             "musicSpent": (result.get("music") or {}).get("spentCards"),
                             "songClearCleared": (result.get("songClear") or {}).get("cleared"),
                             "songClearSongs": (result.get("songClear") or {}).get("songs"),
                             "songClearCrystals": (result.get("songClear") or {}).get("crystalsGained"),
                             "stoppedMidway": stopped_midway,
                             "index": index})
            progress_queue.put({"stage": "account_done", "index": index,
                                "userId": account["userId"],
                                "crystals": result["crystals"],
                                "crystalsGained": result["crystalsGained"],
                                "inheritId": inherit["inheritId"],
                                "musicBought": (result.get("music") or {}).get("bought"),
                                "musicSpent": (result.get("music") or {}).get("spentCards"),
                                "songClearCleared": (result.get("songClear") or {}).get("cleared"),
                                "songClearCrystals": (result.get("songClear") or {}).get("crystalsGained"),
                                "stoppedMidway": stopped_midway})
        except SekaiApiError as e:
            message, status, error_code = botlog.cause_of_error(e)
            log_error(user_id_holder[0], stage, e,
                      note="石垢作成で止まった。保存庫には保存していない")
            _record_failure(
                user_id_holder[0], stage,
                f"{message} (status={status}"
                f"{', errorCode=' + error_code if error_code else ''})",
                index, f"{e} (status={e.status})")
            if is_detection_error(e):
                # bot 検知・認証要求は 1 件で全体を止める (v2.3.12)。
                # 3 回失敗の通常ルールだと検知後も新規登録を続けてしまうため、
                # 新しい垢の開始だけ即座に止める (実行中の垢は従来通り)。
                stop_starting.set()
                errors.append(
                    "bot検知・認証要求を検出したため新しい垢の作成を止めた。")
            if is_captcha_error(e):
                # AWS WAF CAPTCHA で止まった。続けても同じ認証で止まる
                # ため、新しい垢の開始を止める (実行中の垢は従来通り)。
                # 原因は _record_failure 側でまとめとログに残っている。
                stop_starting.set()
                if isinstance(e, SekaiCaptchaBlocked):
                    # v2.3.20: 提示を行わず即停止した (ゲート仕様)。
                    errors.append(
                        "画像認証 (CAPTCHA) の仕様により新規登録を"
                        "完了できないため新しい垢の作成を止めた。")
                else:
                    # v2.3.13: 制限時間内に解けなかった。
                    errors.append(
                        "画像認証 (CAPTCHA) が完了しなかったため"
                        "新しい垢の作成を止めた。")
        except Exception as e:  # noqa: BLE001 - 原因を必ず残す
            log_error(user_id_holder[0], stage, e,
                      note="石垢作成で止まった。保存庫には保存していない。"
                           f"経路: {botlog.format_traceback(e)}")
            _record_failure(
                user_id_holder[0], stage,
                f"{e!r} @ {botlog.exception_location(e)}",
                index, f"{e!r} @ {botlog.exception_location(e)}")

    max_workers = min(config.PARALLEL_CREATE_WORKERS, count)
    with concurrent.futures.ThreadPoolExecutor(
            max_workers=max_workers) as ex:
        futures = [ex.submit(_make_one, i) for i in range(count)]
        for fut in concurrent.futures.as_completed(futures):
            fut.result()
    made.sort(key=lambda a: a.get("index", 0))
    stopped.sort(key=lambda a: a.get("index", 0))
    for a in made:
        a.pop("index", None)
    for a in stopped:
        a.pop("index", None)
    return made, stopped, errors


def _master_sync(progress_callback=None):
    """マスター取得用垢でマスターデータを取得して要約だけ保存する (同期処理)。
    プロスピ方式: 全マスター (417 キー・約 279MB) はその場で要約 (14 キー・
    約 52MB) に絞り、data/master_summary.json にだけ保存する。
    全マスターの JSON は Bot では保存・読込しない。
    progress_callback があればワーカーの進捗
    ({"stage": "master", "done", "total", "bytes", "total_bytes", "elapsed"} /
    {"stage": "master_done", ...}) をそのまま渡す。
    戻り値は (要約のキー数, 全マスターのキーごとの件数)。
    v2.3.3: 取得は別プロセス (fetch_master_worker.py) でやる。同じプロセスで
    やると分割ファイルの AES 復号 + msgpack パース (~116MB) が GIL を握って
    イベントループを止め、/マスター取得も /新規垢作成も「マスター取得中」で
    固まる (実機で発生)。別プロセスなら Bot は応答し続ける。"""
    account = store.find_master()
    if account is None:
        raise SekaiApiError("マスター取得用垢が無い。先に /垢登録 で垢を登録すること。")
    # 取得中フラグを立てる。石垢作成フローは要約が無くてこのフラグが立って
    # いるとき、二重ダウンロードせずに完了を待つ (v2.3、実機で発生)。
    MASTER_FETCH_EVENT.set()
    try:
        worker = os.path.join(
            os.path.dirname(os.path.abspath(__file__)),
            "fetch_master_worker.py")
        proc = subprocess.Popen(
            [sys.executable, worker],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, bufsize=1)
        result = None
        stderr = ""
        try:
            # ワーカーの stdout を 1 行ずつ読んで進捗を渡す。読むのはこの
            # ワーカースレッドのため、イベントループは止まらない。
            for line in proc.stdout:
                line = line.strip()
                if not line:
                    continue
                try:
                    obj = json.loads(line)
                except ValueError:
                    continue
                if obj.get("ok") is True:
                    result = obj
                elif obj.get("ok") is False:
                    raise SekaiApiError(
                        obj.get("error") or "マスター取得ワーカーが失敗した",
                        status=obj.get("status"))
                elif progress_callback is not None:
                    progress_callback(obj)
            proc.wait()
            stderr = proc.stderr.read() if proc.stderr else ""
        finally:
            if proc.poll() is None:
                proc.kill()
        if proc.returncode != 0:
            raise SekaiApiError(
                "マスター取得ワーカーが失敗した"
                + (f": {stderr.strip()[-500:]}" if stderr.strip() else ""),
                status=None)
        if result is None or not os.path.exists(SUMMARY_PATH):
            raise SekaiApiError(
                "マスター取得ワーカーが終わったが要約が保存されなかった",
                status=None)
        invalidate_cached_master()
        return result["keys"], result["key_counts"]
    finally:
        MASTER_FETCH_EVENT.clear()


def _register_master_sync(captcha_solver=None):
    """マスター取得用垢を新規登録する (同期処理)。
    captcha_solver を渡すと、登録で AWS WAF CAPTCHA が必要になったときに
    Discord で認証を提示して続行する (v2.3.13)。
    戻り値は (account, old_master_or_None)。"""
    client = SekaiClient()
    if captcha_solver is not None:
        client.captcha_solver = captcha_solver
        client.captcha_purpose = "マスター取得用垢の登録"
    client.register()
    account = client.account_dict()
    account["created_at"] = datetime.datetime.now(datetime.timezone.utc).isoformat()
    _, old = store.set_master(account)
    return account, old


# ---------------------------------------------------------------------------
# ライブパネル (誰でも使える公開パネル)
# ---------------------------------------------------------------------------
class LivePanelView(discord.ui.View):
    """公開パネル。誰でも「ライブに行く」を押せる (persistent、再起動後も有効)。"""

    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(label="ライブに行く", style=discord.ButtonStyle.primary,
                       custom_id="live_panel_go")
    async def go_live(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.send_message(
            "ライブを実行するには、まず引き継ぎコードでログインしてください。",
            view=LoginPromptView(), ephemeral=True)


class DMProgressView(discord.ui.View):
    """DM 進捗パネルの「更新」ボタン。DM の持ち主のみ押せる。
    render は最新の文面を返す callable、is_done は全垢が完了/停止したら True。
    完了したらボタンは外す (呼び出し側が view=None で編集する)。
    stop_event を渡すと「作成停止」ボタンも出す (v2.3.10)。押すと
    stop_event をセットし、ボタンを無効化する (二重押し防止)。
    実行中の垢はフローを中断して引き継ぎを発行し、新しい垢は開始しない。"""

    def __init__(self, owner_id, render, is_done, stop_event=None):
        super().__init__(timeout=None)
        self.owner_id = owner_id
        self._render = render
        self._is_done = is_done
        self.stop_event = stop_event
        self._stop_pressed = False
        if stop_event is None:
            # 作成停止ボタンは出さない (更新ボタンのみ)。
            for child in list(self.children):
                if getattr(child, "custom_id", None) == "dm_progress_stop":
                    self.remove_item(child)

    @discord.ui.button(label="更新", style=discord.ButtonStyle.secondary,
                       custom_id="dm_progress_refresh")
    async def refresh(self, interaction: discord.Interaction, button: discord.ui.Button):
        if interaction.user.id != self.owner_id:
            try:
                await interaction.response.send_message(
                    "このパネルは作成者のみ操作できる。", ephemeral=True)
            except discord.NotFound:
                pass
            return
        try:
            await interaction.response.defer()
        except discord.NotFound:
            # 3 秒を過ぎて interaction が失効した (10062 Unknown interaction)。
            # パネル自体は interaction のトークンを使わず直接編集する。
            pass
        try:
            await interaction.message.edit(
                content=self._render(),
                view=self if not self._is_done() else None)
        except Exception:  # noqa: BLE001 - 更新ボタンの失敗は作成を妨げない
            pass

    @discord.ui.button(label="作成停止", style=discord.ButtonStyle.danger,
                       custom_id="dm_progress_stop")
    async def stop_create(self, interaction: discord.Interaction,
                          button: discord.ui.Button):
        if interaction.user.id != self.owner_id:
            try:
                await interaction.response.send_message(
                    "このパネルは作成者のみ操作できる。", ephemeral=True)
            except discord.NotFound:
                pass
            return
        if self._stop_pressed:
            await interaction.response.defer(ephemeral=True)
            return
        self._stop_pressed = True
        if self.stop_event is not None:
            self.stop_event.set()
        button.disabled = True
        try:
            await interaction.response.edit_message(
                content=self._render(), view=self)
        except discord.NotFound:
            pass
        except Exception:  # noqa: BLE001 - 停止ボタンの表示失敗は作成を妨げない
            pass


class LoginPromptView(discord.ui.View):
    """「ログイン」ボタンを出す ephemeral 用ビュー。"""

    def __init__(self):
        super().__init__(timeout=600)

    @discord.ui.button(label="ログイン", style=discord.ButtonStyle.primary)
    async def do_login(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.send_modal(LoginModal())


class LoginModal(discord.ui.Modal, title="引き継ぎコードでログイン"):
    """引き継ぎID・パスワードの入力モーダル。送信したら ExecuteInherit でログインする。"""

    inherit_id = discord.ui.TextInput(label="引き継ぎID", placeholder="16 文字の英数字",
                                      min_length=1, max_length=32)
    password = discord.ui.TextInput(label="パスワード", placeholder="8 文字の英数字",
                                    min_length=1, max_length=32)

    async def on_submit(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True)
        inherit_id = self.inherit_id.value.strip()
        password = self.password.value.strip()
        try:
            async def _captcha_extra_send(text, view, file_factory=None):
                send_file = file_factory() if file_factory else None
                if send_file is not None:
                    await interaction.followup.send(
                        text, view=view, file=send_file, ephemeral=True)
                else:
                    await interaction.followup.send(text, view=view,
                                                    ephemeral=True)

            solver = _make_captcha_solver(
                asyncio.get_running_loop(), interaction.user.id,
                "引き継ぎログイン", extra_send=_captcha_extra_send)
            account = await asyncio.to_thread(
                _login_with_inherit_sync, inherit_id, password,
                interaction.user.id, solver)
        except SekaiApiError as e:
            log_error(None, "引き継ぎログイン", e, note="ライブパネルで止まった")
            await interaction.followup.send(
                f"ログインに失敗した。原因: {e} (status={e.status})"
                " 引き継ぎID・パスワードを確認すること。"
                f"(Bot {config.BOT_VERSION})", ephemeral=True)
            return
        except Exception as e:  # noqa: BLE001 - 原因を必ず残す
            log_error(None, "引き継ぎログイン", e, note="ライブパネルで止まった")
            await interaction.followup.send(
                f"ログインに失敗した。原因: {e!r} (Bot {config.BOT_VERSION})",
                ephemeral=True)
            return
        master = await asyncio.to_thread(_load_master)
        if master is None or not master.get("musics"):
            await interaction.followup.send(
                "ログインできたが、マスターデータが無いため曲を選べない。"
                " 先に /マスター取得 でマスターデータを取得すること。",
                ephemeral=True)
            return
        musics = sorted(master.get("musics") or [], key=lambda m: m.get("id") or 0)
        # 曲セレクトは所持曲だけに絞る (v2.3.9)。未所持の曲は live_start が
        # 404 で落ちるため。取れなければ全曲出す (絞り込み無しで続ける)。
        owned_note = ""
        owned = await asyncio.to_thread(_get_owned_music_ids_sync, account)
        if owned:
            owned_musics = [m for m in musics if m.get("id") in owned]
            if owned_musics:
                musics = owned_musics
                owned_note = f" 所持曲 {len(musics)} 曲だけ表示しています。"
        view = SongSelectView(account=account, master=master, musics=musics, page=0)
        await interaction.followup.send(
            f"ログインした (userId {account['userId']})。{owned_note}"
            f" {song_page_text(view.page, view.page_count)}",
            view=view, ephemeral=True)


class SongSelectView(discord.ui.View):
    """曲セレクト (25 件ずつページ送り)。"""

    def __init__(self, account, master, musics, page=0):
        super().__init__(timeout=900)
        self.account = account
        self.master = master
        self.musics = musics
        self.page_items, self.page_count, self.page = paginate_songs(musics, page)
        self._build()

    def _build(self):
        self.clear_items()
        select = discord.ui.Select(
            placeholder="曲を選んでください",
            options=[discord.SelectOption(label=o["label"], value=o["value"],
                                          description=o["description"] or None)
                     for o in song_options(self.page_items)])
        select.callback = self._on_song_selected
        self.add_item(select)
        prev_btn = discord.ui.Button(label="前へ", style=discord.ButtonStyle.secondary,
                                     disabled=self.page <= 0)
        prev_btn.callback = self._on_prev
        self.add_item(prev_btn)
        next_btn = discord.ui.Button(label="次へ", style=discord.ButtonStyle.secondary,
                                     disabled=self.page >= self.page_count - 1)
        next_btn.callback = self._on_next
        self.add_item(next_btn)

    async def _on_song_selected(self, interaction: discord.Interaction):
        music_id = int(interaction.data["values"][0])
        title = next((m.get("title") for m in self.musics
                      if m.get("id") == music_id), "")
        view = DifficultySelectView(account=self.account, master=self.master,
                                    music_id=music_id, title=title)
        await interaction.response.send_message(
            f"「{title}」の難易度を選んでください。",
            view=view, ephemeral=True)

    async def _on_prev(self, interaction: discord.Interaction):
        self.page_items, self.page_count, self.page = paginate_songs(
            self.musics, self.page - 1)
        self._build()
        await interaction.response.edit_message(
            content=song_page_text(self.page, self.page_count), view=self)

    async def _on_next(self, interaction: discord.Interaction):
        self.page_items, self.page_count, self.page = paginate_songs(
            self.musics, self.page + 1)
        self._build()
        await interaction.response.edit_message(
            content=song_page_text(self.page, self.page_count), view=self)


class DifficultySelectView(discord.ui.View):
    """難易度セレクト。選んだらブースト選択に進む。"""

    def __init__(self, account, master, music_id, title):
        super().__init__(timeout=900)
        self.account = account
        self.master = master
        self.music_id = music_id
        self.title = title
        select = discord.ui.Select(
            placeholder="難易度を選んでください",
            options=[discord.SelectOption(label=o["label"], value=o["value"])
                     for o in difficulty_options(master, music_id)])
        select.callback = self._on_difficulty_selected
        self.add_item(select)

    async def _on_difficulty_selected(self, interaction: discord.Interaction):
        difficulty = interaction.data["values"][0]
        await interaction.response.defer(ephemeral=True)
        try:
            live_params = await asyncio.to_thread(
                SekaiClient.resolve_live_params, self.master,
                self.music_id, difficulty)
        except SekaiApiError as e:
            log_error(self.account.get("userId"), "ライブ", e,
                      note="ライブパネルで止まった")
            await interaction.followup.send(
                f"ライブの準備に失敗した。原因: {e} (status={e.status})",
                ephemeral=True)
            return
        stock, _items = await asyncio.to_thread(
            _get_boost_state_sync, self.account)
        stock_text = boost_stock_text(stock)
        bonus_rate = await asyncio.to_thread(
            _get_best_bonus_sync, self.account, self.master)
        bonus_text = SekaiClient.bonus_rate_text(bonus_rate)
        view = BoostSelectView(account=self.account, live_params=live_params,
                               title=self.title, difficulty=difficulty,
                               master=self.master)
        parts = [f"「{self.title}」{difficulty} のブーストを選んでください。"]
        if bonus_text:
            parts.append(f"イベントボーナス: {bonus_text}")
        if stock_text:
            parts.append(stock_text)
        await interaction.followup.send(" ".join(parts), view=view, ephemeral=True)


class LiveServiceDMView(discord.ui.View):
    """ライブ代行の DM パネル用ビュー。「代行終了」ボタンだけ。
    押すと stop_event をセットし、実行中のライブが終わったところで
    ライブループが止まる (stoppedReason="stopped_by_user")。
    終了後は新しい引き継ぎ ID・パスワードが発行される (v2.3.4 の回転と
    同じ。途中で止めても回転する)。"""

    def __init__(self, stop_event):
        super().__init__(timeout=None)  # 代行が終わるまで有効
        self.stop_event = stop_event
        self.stopped = False

    @discord.ui.button(label="代行終了", style=discord.ButtonStyle.danger)
    async def _on_stop(self, interaction: discord.Interaction,
                       button: discord.ui.Button):
        if self.stopped:
            await interaction.response.defer(ephemeral=True)
            return
        self.stopped = True
        self.stop_event.set()
        button.disabled = True
        await interaction.response.edit_message(
            content=(interaction.message.content
                     + "\n終了します… (現在のライブが終わったら止まります)"),
            view=self)


def _live_dm_text(title, difficulty, boost, done, total_gain, stock,
                  stopping=False, mission_crystals=0):
    """ライブ代行 DM パネルの進行中文面を作る。
    mission_crystals > 0 ならミッションで獲得した石も載せる (v2.3.9)。"""
    text = (f"プロセカ ライブ代行中\n"
            f"「{title}」{difficulty} / ブースト {boost}\n"
            f"{done} 回目 (合計 +{total_gain}P、残りブースト {stock})")
    if mission_crystals:
        text += f"\nミッション報酬 +{mission_crystals} 石"
    if stopping:
        text += "\n終了します… (現在のライブが終わったら止まります)"
    return text


def _mission_reward_text(mission_crystals):
    """完了メッセージ用のミッション報酬の文面。0 石なら空文字。"""
    if not mission_crystals:
        return ""
    return f" / ミッション報酬 +{mission_crystals} 石"


class BoostSelectView(discord.ui.View):
    """ブーストセレクト (0/1/5/10、既定 10)。選んだらライブを繰り返す。
    ブーストが 0 になるまで回す (boost 0 の場合は 1 回のみ)。
    回復はしない (ドリンク回復は未検証のため v1.1 では外してある)。"""

    def __init__(self, account, live_params, title, difficulty, master=None):
        super().__init__(timeout=900)
        self.account = account
        self.live_params = live_params
        self.title = title
        self.difficulty = difficulty
        self.master = master
        select = discord.ui.Select(
            placeholder="ブーストを選んでください",
            options=[discord.SelectOption(label=o["label"], value=o["value"],
                                          description=o["description"],
                                          default=(o["value"] == BOOST_DEFAULT))
                     for o in boost_options()])
        select.callback = self._on_boost_selected
        self.add_item(select)

    async def _on_boost_selected(self, interaction: discord.Interaction):
        boost = int(interaction.data["values"][0])
        await interaction.response.defer(ephemeral=True)
        progress_queue = queue.Queue()
        stop_event = threading.Event()
        worker = asyncio.create_task(asyncio.to_thread(
            _run_panel_live_loop_sync, self.account, self.live_params,
            boost, progress_queue, stop_event, self.master))
        progress_msg = await interaction.followup.send(
            f"ライブ実行中… 「{self.title}」{self.difficulty} / ブースト {boost}。"
            f" ブーストが 0 になるまで回す。",
            ephemeral=True)
        # DM に「代行を開始しました」パネルを置く (v2.3.5)。
        # 現在の状態と「代行終了」ボタンを載せる。DM が送れなくても
        # ephemeral の進捗表示は続ける。
        dm_view = LiveServiceDMView(stop_event)
        dm_msg = None
        try:
            dm_msg = await interaction.user.send(
                f"プロセカ ライブ代行を開始しました\n"
                f"「{self.title}」{self.difficulty} / ブースト {boost}\n"
                f"ブーストが 0 になるまで回します。",
                view=dm_view)
        except Exception:  # noqa: BLE001 - DM が送れなくても代行は続ける
            dm_msg = None

        async def _update_progress(text):
            try:
                await progress_msg.edit(content=text)
            except Exception:  # noqa: BLE001 - 進捗表示の失敗は実行を妨げない
                pass

        async def _update_dm(text):
            if dm_msg is None:
                return
            try:
                await dm_msg.edit(content=text, view=dm_view)
            except Exception:  # noqa: BLE001 - DM 更新の失敗は実行を妨げない
                pass

        result = None
        error = None
        while not worker.done():
            try:
                info = await asyncio.to_thread(progress_queue.get, True, 5)
            except queue.Empty:
                continue
            text = (f"ライブ実行中… 「{self.title}」{self.difficulty} /"
                    f" ブースト {boost} / {info.get('done')} 回目"
                    f" (今回 +{info.get('eventPointGain')}P、"
                    f"合計 +{info.get('totalEventPointGain')}P、"
                    f"残りブースト {info.get('stock')})")
            await _update_progress(text)
            await _update_dm(_live_dm_text(
                self.title, self.difficulty, boost, info.get("done"),
                info.get("totalEventPointGain"), info.get("stock"),
                stopping=stop_event.is_set(),
                mission_crystals=info.get("missionCrystalsTotal") or 0))
        try:
            result = await worker
        except SekaiApiError as e:
            error = f"{e} (status={e.status})"
            log_error(self.account.get("userId"), "ライブ", e,
                      note="ライブパネルで止まった")
        except Exception as e:  # noqa: BLE001 - 原因を必ず残す
            error = f"{e!r}"
            log_error(self.account.get("userId"), "ライブ", e,
                      note="ライブパネルで止まった")
        if error is not None:
            await interaction.followup.send(
                f"ライブに失敗した。原因: {error}", ephemeral=True)
            await _update_dm(
                f"プロセカ ライブ代行に失敗しました\n"
                f"「{self.title}」{self.difficulty} / ブースト {boost}\n"
                f"原因: {error}")
            return
        lives = result.get("lives") or []
        reason = result.get("stoppedReason")
        mission_crystals = result.get("missionCrystals") or 0
        mission_text = _mission_reward_text(mission_crystals)
        if reason == "boost_empty":
            stop_text = "ブーストが 0 になったため終了した。"
        elif reason == "done_once":
            stop_text = "ブースト 0 で 1 回実行した。"
        elif reason == "stopped_by_user":
            stop_text = "「代行終了」で止めた。"
        else:
            stop_text = f"終了した (理由: {reason})。"
        # 代行完了後に引き継ぎ ID・パスワードを回転させる (v2.3.4)。
        # 古いコードは使えなくなり、新しいコードをユーザーに渡す。
        # 回転に失敗してもライブ自体は完了しているので、失敗した旨だけ伝える
        # (古いコードはそのまま使える)。
        rotate_text = ""
        new_creds = None
        try:
            new_creds = await asyncio.to_thread(
                _rotate_inherit_sync, self.account)
            rotate_text = (
                f"\n新しい引き継ぎID: {new_creds['inheritId']}"
                f"\n新しいパスワード: {new_creds['password']}"
                "\n(古い引き継ぎID・パスワードは使えなくなりました)")
        except Exception as e:  # noqa: BLE001 - 回転の失敗はライブ完了を妨げない
            log_error(self.account.get("userId"), "引き継ぎ回転", e,
                      note="ライブ完了後の回転に失敗。古いコードはそのまま使える")
            rotate_text = f"\n(引き継ぎIDの回転に失敗した: {e}。古いコードはそのまま使える)"
        await _update_progress(
            f"ライブ完了: 「{self.title}」{self.difficulty} / ブースト {boost} /"
            f" {len(lives)} 回 / イベントP 合計 +{result.get('totalEventPointGain')}"
            f"{mission_text} /"
            f" 残りブースト {result.get('finalBoost')}。{stop_text}{rotate_text}")
        # DM パネルも完了表示にして「代行終了」ボタンを無効化する。
        # 終了時 (ブースト切れ・1 回のみ・ユーザーによる終了のどれでも)
        # 新しい引き継ぎ ID・パスワードを発行する (v2.3.4 の回転)。
        if dm_msg is not None:
            for child in dm_view.children:
                child.disabled = True
            dm_view.stopped = True
            await _update_dm(
                f"プロセカ ライブ代行が完了しました\n"
                f"「{self.title}」{self.difficulty} / ブースト {boost} /"
                f" {len(lives)} 回 / イベントP 合計"
                f" +{result.get('totalEventPointGain')}{mission_text} /"
                f" 残りブースト {result.get('finalBoost')}。{stop_text}\n"
                f"新しい引き継ぎID・パスワードは別メッセージで送ります。")
        # 新しい認証情報は DM にも送る (ephemeral の完了メッセージが消えても残る)。
        if new_creds is not None:
            try:
                await interaction.user.send(
                    f"プロセカ ライブ代行が完了した。新しい引き継ぎ情報:\n"
                    f"引き継ぎID: {new_creds['inheritId']}\n"
                    f"パスワード: {new_creds['password']}\n"
                    "(古い引き継ぎID・パスワードは使えなくなりました)")
            except Exception:  # noqa: BLE001 - DM が送れなくても完了メッセージに載せてある
                pass


@bot.tree.command(name="ライブパネル", description="誰でも使えるライブ実行パネルを表示する")
async def live_panel(interaction: discord.Interaction):
    await interaction.response.send_message(
        "プロセカ ライブパネル\n"
        "「ライブに行く」を押して引き継ぎコードでログインし、"
        "曲と難易度を選ぶとライブを 1 回実行する。",
        view=LivePanelView())


# ---------------------------------------------------------------------------
# スラッシュコマンド
# ---------------------------------------------------------------------------
@bot.tree.command(name="新規垢作成", description="石垢を作って引き継ぎ情報を DM で送る")
@app_commands.describe(count="作る垢の数 (1-100)")
async def create_stone_accounts(interaction: discord.Interaction, count: int = 1):
    if not 1 <= count <= config.ISSUE_MAX_COUNT:
        await interaction.response.send_message(
            f"count は 1〜{config.ISSUE_MAX_COUNT} で指定すること。", ephemeral=True)
        return
    await interaction.response.defer(ephemeral=True)
    master = await asyncio.to_thread(_load_master)
    progress_queue = queue.Queue()
    # 作成停止ボタン用の Event。押されたら新しい垢の開始を止め、
    # 実行中の垢はフローを中断して引き継ぎを発行する (v2.3.10)。
    stop_event = threading.Event()

    async def _captcha_extra_send(text, view, file_factory=None):
        send_file = file_factory() if file_factory else None
        if send_file is not None:
            await interaction.followup.send(
                text, view=view, file=send_file, ephemeral=True)
        else:
            await interaction.followup.send(text, view=view, ephemeral=True)

    worker = asyncio.create_task(
        asyncio.to_thread(_create_stone_accounts_sync, count, master,
                          progress_queue, stop_event,
                          asyncio.get_running_loop(), interaction.user.id,
                          _captcha_extra_send))
    # DM で進捗パネルを出す。DM が送れなければ ephemeral の followup に出す。
    # 「更新」「作成停止」ボタン付き (DM の持ち主のみ)。30 秒ごとの定期更新もする
    # (長い工程で queue にイベントが来ない間も表示が止まらないため)。
    states = [{"index": i + 1, "userId": None, "stage": "登録",
               "status": "進行中", "story_done": 0, "story_total": STORY_FLOW_TOTAL,
               "crystals_gained": 0, "crystals": None, "inherit_id": None,
               "cause": None, "stage_started_at": None} for i in range(count)]
    dm_view = DMProgressView(
        owner_id=interaction.user.id,
        render=lambda: build_dm_progress_text(
            states, count, stopped=stop_event.is_set()),
        is_done=lambda: all(
            s.get("status") in ("完了", "停止") for s in states),
        stop_event=stop_event)
    dm_msg = None
    progress_msg = None
    try:
        dm_msg = await interaction.user.send(
            build_dm_progress_text(states, count,
                                   stopped=stop_event.is_set()), view=dm_view)
    except Exception:  # noqa: BLE001 - DM が送れなければフォールバックする
        try:
            progress_msg = await interaction.followup.send(
                build_dm_progress_text(states, count,
                                       stopped=stop_event.is_set()),
                view=dm_view, ephemeral=True)
        except Exception:  # noqa: BLE001 - 進捗表示の失敗は作成を妨げない
            pass

    async def _update_progress():
        text = build_dm_progress_text(states, count,
                                      stopped=stop_event.is_set())
        try:
            if dm_msg is not None:
                await dm_msg.edit(content=text)
            elif progress_msg is not None:
                await progress_msg.edit(content=text)
        except Exception:  # noqa: BLE001 - 進捗表示の失敗は作成を妨げない
            pass

    async def _periodic_updater():
        while not worker.done():
            await asyncio.sleep(30)
            await _update_progress()

    updater = asyncio.create_task(_periodic_updater())
    try:
        # 進捗をポーリングして DM 進捗パネルを更新する。
        while not worker.done():
            try:
                info = await asyncio.to_thread(progress_queue.get, True, 5)
            except queue.Empty:
                continue
            idx = (info.get("index") or 1) - 1
            if not 0 <= idx < len(states):
                continue
            apply_dm_progress_state(states[idx], info)
            await _update_progress()
    finally:
        updater.cancel()
        try:
            await updater
        except asyncio.CancelledError:
            pass
    made, stopped, errors = await worker
    await _update_progress()
    # 完了したら更新ボタンを外す。
    try:
        if dm_msg is not None:
            await dm_msg.edit(
                content=build_dm_progress_text(
                    states, count, stopped=stop_event.is_set()),
                view=None)
        elif progress_msg is not None:
            await progress_msg.edit(
                content=build_dm_progress_text(
                    states, count, stopped=stop_event.is_set()), view=None)
    except Exception:  # noqa: BLE001 - 進捗表示の失敗は作成を妨げない
        pass
    if not made and not stopped:
        if stop_event.is_set():
            # 作成停止ボタンで止めた (失敗ではない)。
            log_event(None, "新規垢作成", "停止",
                      note="作成停止ボタンで止めた。垢は作られていない")
            await interaction.followup.send(
                "石垢の作成を停止した。垢は作られていない。", ephemeral=True)
            return
        reason = "; ".join(errors) if errors else "不明なエラー"
        log_event(None, "新規垢作成", "失敗", cause=reason,
                  note="成功した垢も止まった垢も無い")
        await interaction.followup.send(f"石垢の作成に失敗した。原因: {reason}", ephemeral=True)
        return
    # まとめ txt: クリスタルは実測の最小値を使う。途中で止まった垢も行に載せる。
    now = datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=9)))
    text, filename = build_stone_summary_text(made, stopped, now=now)
    total_gained = sum(a.get("crystalsGained", a["crystals"]) for a in made)
    stopped_midway = sum(1 for a in made if a.get("stoppedMidway"))
    completed = len(made) - stopped_midway
    try:
        summary_head = f"プロセカの石垢 {len(made)} 個を作成した"
        if stopped_midway:
            summary_head += (f" (完了 {completed} 個・"
                             f"途中で停止 {stopped_midway} 個)")
        await interaction.user.send(
            f"{summary_head}"
            f" (石{min(a['crystals'] for a in made) if made else 0}、"
            f"合計獲得石 {total_gained})。"
            f" 途中で止まった垢 {len(stopped)} 個。",
            file=discord.File(io.BytesIO(text.encode("utf-8")), filename=filename))
        note = (f"DM に {filename} を送った (成功 {len(made)} 個"
                f" (うち途中で停止 {stopped_midway} 個)、"
                f"停止 {len(stopped)} 個、合計獲得石 {total_gained})。")
    except discord.Forbidden:
        note = "DM を送れなかった (DM が閉じている見込み)。ファイルは保存庫にある。"
    if errors:
        note += " 途中エラー: " + "; ".join(errors)
    if stopped:
        note += " 止まった垢の工程と原因はまとめ txt と data/bot.log に記録した。"
    await interaction.followup.send(note, ephemeral=True)


@bot.tree.command(name="マスター取得", description="マスター取得用垢で最新のマスターデータを取得して保存する")
async def fetch_master(interaction: discord.Interaction):
    # v2.3: defer も通常 (ephemeral=False) にする。defer を ephemeral=True
    # にしたままだと、followup.send(ephemeral=False) にしても進捗メッセージが
    # 自分だけに見える文字のままになり、ダウンロード中に消える (実機で発生)。
    # defer の ephemeral が interaction 全体に引き継がれるため。
    await interaction.response.defer(ephemeral=False)
    started = time.monotonic()
    progress = {"done": 0, "total": 7, "bytes": 0, "total_bytes": None,
                "elapsed": 0, "finished": None, "mode": None}

    def _mode_text(mode):
        return {"parallel-cookie": "Cookie 付き並列",
                "sequential-auth": "認証付き逐次",
                "parallel-noauth": "認証なし並列"}.get(mode, mode or "")

    def _master_text():
        if progress["finished"] is not None:
            f = progress["finished"]
            return (f"マスター取得完了 (要約 {f.get('keys')} キー・"
                    f"{f.get('seconds', 0):.0f} 秒・{_mode_text(f.get('mode'))})。"
                    "保存先: data/master_summary.json")
        # 経過時間はコマンド開始からのローカル時計で出す (進捗イベントが
        # 来ない間も表示が進むため)。
        elapsed = time.monotonic() - started
        mode_s = ""
        if progress.get("mode"):
            mode_s = f" ({_mode_text(progress['mode'])})"
        # MB は bytes が返る経路のときだけ出す。認証付き逐次は bytes を
        # 返さないため、0.0 MB のままにならないように省略する。
        if progress["bytes"] > 0 and progress["total_bytes"]:
            mb_s = (f"・{progress['bytes'] / 1048576:.1f} MB / "
                    f"{progress['total_bytes'] / 1048576:.0f} MB")
        elif progress["bytes"] > 0:
            mb_s = f"・{progress['bytes'] / 1048576:.1f} MB"
        else:
            mb_s = ""
        return (f"マスター取得中{mode_s}… {progress['done']}/{progress['total']} 件"
                f"{mb_s}・{elapsed:.0f}秒経過")

    def _progress_callback(info):
        if info.get("stage") == "master":
            progress.update({"done": info.get("done", 0),
                             "total": info.get("total", 7),
                             "bytes": info.get("bytes", 0),
                             "total_bytes": info.get("total_bytes"),
                             "elapsed": info.get("elapsed", 0)})
            if info.get("mode"):
                progress["mode"] = info["mode"]
        elif info.get("stage") == "master_done":
            progress["finished"] = info

    # v2.3: 進捗は通常メッセージ (ephemeral=False) で出す。ephemeral (自分だけ)
    # だとダウンロード中に文字が消えて、終わる前に見えなくなるため (実機で発生)。
    msg = await interaction.followup.send(_master_text(), ephemeral=False)
    worker = asyncio.create_task(
        asyncio.to_thread(_master_sync, _progress_callback))
    while not worker.done():
        await asyncio.sleep(3)
        try:
            await msg.edit(content=_master_text())
        except Exception:  # noqa: BLE001 - 進捗表示の失敗は取得を妨げない
            pass
    try:
        top_keys, key_counts = await worker
    except SekaiApiError as e:
        log_error(None, "マスター取得", e, note="/マスター取得で止まった")
        await msg.edit(
            content=f"マスター取得に失敗した。原因: {e} (status={e.status})")
        return
    except Exception as e:  # noqa: BLE001 - 原因を必ず残す
        log_error(None, "マスター取得", e, note="/マスター取得で止まった")
        await msg.edit(content=f"マスター取得に失敗した。原因: {e!r}")
        return
    main = {k: v for k, v in
            [("musics", key_counts.get("musics")), ("cards", key_counts.get("cards")),
             ("events", key_counts.get("events")), ("gachas", key_counts.get("gachas")),
             ("liveMissions", key_counts.get("liveMissions"))]
            if v is not None}
    summary = ", ".join(f"{k} {v}" for k, v in main.items())
    await msg.edit(content=_master_text() + f" ({summary})")
    # 取得完了したら master_summary.json を gzip してファイルとして送る。
    # 要約の生 JSON は約 54MB で Discord の 25MB 制限を超えるため (gzip で約 3.3MB)。
    try:
        gz_path = SUMMARY_PATH + ".gz"
        with open(SUMMARY_PATH, "rb") as f_in, gzip.open(gz_path, "wb") as f_out:
            shutil.copyfileobj(f_in, f_out)
        size_mb = os.path.getsize(gz_path) / 1048576
        await interaction.followup.send(
            f"マスターデータのファイル (master_summary.json.gz、{size_mb:.1f} MB。"
            "解凍すると master_summary.json になる)。",
            file=discord.File(gz_path, filename="master_summary.json.gz"),
            ephemeral=False)
    except Exception as e:  # noqa: BLE001 - 原因と保存先・サイズを必ず知らせる
        log_error(None, "マスター取得", e, note="ファイル送信で止まった")
        size = os.path.getsize(SUMMARY_PATH) if os.path.exists(SUMMARY_PATH) else 0
        await interaction.followup.send(
            f"マスターデータは取得できたが、ファイル送信に失敗した。原因: {e!r} "
            f"(保存先: data/master_summary.json、約 {size / 1048576:.0f} MB)。",
            ephemeral=True)


@bot.tree.command(name="垢登録", description="マスター取得用垢を新規登録する")
async def register_master_account(interaction: discord.Interaction):
    await interaction.response.defer(ephemeral=True)
    try:
        async def _captcha_extra_send(text, view, file_factory=None):
            send_file = file_factory() if file_factory else None
            if send_file is not None:
                await interaction.followup.send(
                    text, view=view, file=send_file, ephemeral=True)
            else:
                await interaction.followup.send(text, view=view,
                                                ephemeral=True)

        solver = _make_captcha_solver(
            asyncio.get_running_loop(), interaction.user.id,
            "マスター取得用垢の登録", extra_send=_captcha_extra_send)
        account, old = await asyncio.to_thread(_register_master_sync, solver)
    except SekaiApiError as e:
        log_error(None, "垢登録", e, note="/垢登録で止まった")
        await interaction.followup.send(
            f"垢登録に失敗した。原因: {e} (status={e.status}) "
            f"(Bot {config.BOT_VERSION})", ephemeral=True)
        return
    except Exception as e:  # noqa: BLE001 - 原因を必ず残す
        log_error(None, "垢登録", e, note="/垢登録で止まった")
        await interaction.followup.send(
            f"垢登録に失敗した。原因: {e!r} (Bot {config.BOT_VERSION})",
            ephemeral=True)
        return
    note = (f"マスター取得用垢を登録した (userId {account['userId']})。"
            f"この垢は /マスター取得 で使う。引き継ぎ設定はしていない。")
    if old is not None:
        note += f" 既存のマスター取得用垢 (userId {old.get('userId')}) を置き換えた。"
    await interaction.followup.send(note, ephemeral=True)


def _prewarm_captcha_chrome():
    """CAPTCHA 用 Chrome を起動時に裏で用意しておく (初回の解題で
    ダウンロード待ちにならないように)。失敗しても Bot は起動し、
    解題のときに段階名つきで失敗する。"""
    try:
        path = ensure_chrome()
        log_event(None, "CAPTCHA", f"Chrome prewarm: {path or '用意できなかった'}")
    except Exception as e:  # noqa: BLE001 - 起動は止めない
        log_event(None, "CAPTCHA", f"Chrome prewarm failed: {e}")
    try:
        # JP プロキシも先に 1 つ決めておく (初回の解題で候補チェックに
        # 時間を取られないように。使えた候補はファイルに残る)。
        host, port, fwd = pick_jp_proxy(config.CAPTCHA_JP_PROXIES)
        fwd.stop()
        log_event(None, "CAPTCHA", f"JP proxy prewarm: {host}:{port}")
    except Exception as e:  # noqa: BLE001 - 起動は止めない
        log_event(None, "CAPTCHA", f"JP proxy prewarm failed: {e}")


if __name__ == "__main__":
    if not config.DISCORD_TOKEN:
        raise SystemExit("DISCORD_TOKEN が無い。.env か環境変数に設定すること。")
    if config.CAPTCHA_BROWSER_ENABLED:
        threading.Thread(target=_prewarm_captcha_chrome,
                         daemon=True).start()
    bot.run(config.DISCORD_TOKEN)
