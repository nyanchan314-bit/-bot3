# -*- coding: utf-8 -*-
"""プロセカ Bot の設定。トークンは .env か環境変数 DISCORD_TOKEN から読む。
.env は git/zip に含めないこと (トークン入り)。"""

import os

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(BASE_DIR, "data")
# マスターの要約スナップショット (プロスピ方式。Bot が使う 14 キーだけ。
# 全マスター約 279MB は Bot では読まない)。v2.2 で master_data.json から変更。
SUMMARY_PATH = os.path.join(DATA_DIR, "master_summary.json")
ENV_PATH = os.path.join(BASE_DIR, ".env")


def _load_env_file(path=ENV_PATH):
    if not os.path.exists(path):
        return
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, value = line.partition("=")
            os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


_load_env_file()

DISCORD_TOKEN = os.environ.get("DISCORD_TOKEN", "")

# Bot の版数 (v2.3.15 で追加)。起動ログ・CAPTCHA 提示文面・失敗文面の
# 末尾に出し、ユーザーがどの版を実行しているかを文面から切り分けられる
# ようにする (v2.3.14 の実機テストで、旧版プロセスが応答していた場合と
# 区別できなかったため)。
BOT_VERSION = "v2.3.29"

# 新規発行の上限 (Discord コマンドの count)。
ISSUE_MAX_COUNT = 100

# ライブの待機秒数・スコア (実サーバーで確定。sekai_client.py と同じ値)。
# 開始直後のクリアは 409 invalid_live、5 秒後の再送は 500、
# 60 秒後の再送で 200 (2026-11-29 14:31 に実サーバーで確認)。
# v2.3.12: 実際の待機はライブごとに 60〜63 秒のランダム
# (sekai_client.live_wait_seconds。ユーザーが 2026-11-29 14:30 に
# 指定した許容範囲)。LIVE_WAIT_SECONDS はその下限。
LIVE_WAIT_SECONDS = 60
LIVE_WAIT_MAX_SECONDS = 63
LIVE_SCORE = 80000

# 新規垢作成の同時並列数。1 垢あたり約 17 分かかるため、逐次だと
# 2 個で約 34 分、100 個で約 28 時間になる。並列なら 10 個ずつ進む。
# 各垢は自分専用の SekaiClient を使う (セッションは垢ごと)。
PARALLEL_CREATE_WORKERS = 10

# AWS WAF CAPTCHA 中継 (v2.3.13)。登録・引き継ぎで画像認証が必要に
# なったら、Bot 内蔵の HTTP サーバー (captcha_relay.py) で認証ページを
# 配信し、Discord にリンクを出してユーザーに解いてもらう。
# CAPTCHA_PORT: 中継サーバーの待ち受けポート。
# CAPTCHA_BASE_URL: リンクに使う公開側の基底 URL (例: "http://192.168.1.10:8765"
# や公開トンネルの URL)。未設定なら "http://localhost:<port>" を案内する。
# スマホで開く場合は、スマホからこの URL に届く必要がある (Bot を動かして
# いるマシンと同じ Wi-Fi 内の LAN アドレスか、公開 URL を設定すること)。
# v2.3.16: 未設定 / localhost の場合は、提示に LAN 候補リンクと添付
# ファイル (captcha.html) を併用するので、設定しなくてもスマホから
# 認証できる経路がある (添付方式は解題後にアドレスバーを貼る手順)。
CAPTCHA_PORT = int(os.environ.get("CAPTCHA_PORT", "8765"))
CAPTCHA_BASE_URL = os.environ.get("CAPTCHA_BASE_URL", "").rstrip("/")
# 認証を待つ制限時間 (秒)。参考実装に倣って 5 分。
CAPTCHA_TIMEOUT_SECONDS = 300
# 静的ホスティング方式 (v2.3.17)。公式 CAPTCHA ページはセッション非依存の
# 静的 HTML であることを実測で確認したため、遷移先を相対 (?token=) に
# 書き換え + トークン表示スクリプトを足した配布用ページ (zip 同梱の
# web/index.html、生成は sekai_client.build_captcha_static_page) を
# MWS 等の公開 Web スペースに index.html として置ける。その公開 URL を
# ここに設定すると、CAPTCHA 提示の主リンクがその URL になり、スマホの
# ブラウザ (https の通常 origin) で開いて解ける。静的ページからは Bot へ
# コールバックできないため、解題後にページに表示されるトークンを
# コピーして Discord の「トークンを貼る」に貼る手順になる。
# 未設定なら従来通り (中継リンク / LAN 候補 / 添付ファイル)。
CAPTCHA_STATIC_URL = os.environ.get("CAPTCHA_STATIC_URL", "").rstrip("/")

# CAPTCHA 提示の有効/無効 (v2.3.20)。既定は無効 (提示しない)。
# 2026-11-30 の実機検証で、登録・引き継ぎログインの CAPTCHA について
# 「ブラウザで解いたトークンを Bot に渡す経路」が全て不成立と確定した
# (公式ドメインでは解題自体は通るがトークンをブラウザ外に出せず、
# 自動取得トークンは即貼りでも 405 で拒否された)。成功見込みの無い
# 提示でユーザーを待たせないため、提示は止め、対象操作 (新規登録 /
# 引き継ぎログイン) は理由文つきで即停止する (sekai_client の
# SekaiCaptchaBlocked)。captcha_relay / solver のコード自体は残して
# あり、経路が復活したら CAPTCHA_PRESENTATION=1 で従来の提示に戻せる
# (bot.py が起動時に sekai_client.CAPTCHA_PRESENTATION_ENABLED へ反映)。
CAPTCHA_PRESENTATION_ENABLED = os.environ.get("CAPTCHA_PRESENTATION", "") == "1"

# ブラウザ解題 solver (v2.3.21)。2026-11-30 の実サーバー検証で
# end-to-end 実証済みの方式: Bot の動くマシンで Chrome を起動し、
# JP プロキシ経由で公式 CAPTCHA ページ (署名付き URL) を開き、
# パズルの画像を Discord に出して番号ボタンで回答をもらい、
# CDP のマウス操作で入力、成功時にアプリへ渡るトークンを捕捉して
# 元のリクエストを再送する。米国出口では verify が全て 400 になる
# ため JP 出口が必須 (無料の公開 JP プロキシを使うので遅い)。
# CAPTCHA_BROWSER_SOLVER=0 で無効化 (その場合は従来の提示 or
# SekaiCaptchaBlocked の即停止に戻る)。Chrome が無い環境では
# 段階名つきで失敗する (setup_captcha.sh で Chrome を入れること)。
CAPTCHA_BROWSER_ENABLED = os.environ.get("CAPTCHA_BROWSER_SOLVER", "1") != "0"
# JP プロキシ候補 ("host:port" のカンマ区切り)。無料プロキシは
# 不安定なので複数書けば順に試す。前回使えた候補は自動で優先される。
CAPTCHA_JP_PROXIES = [
    p.strip() for p in os.environ.get(
        "CAPTCHA_JP_PROXIES",
        "35.78.212.217:32053,158.101.152.7:7890,"
        "140.227.61.201:3128,43.207.113.167:44580").split(",") if p.strip()]
# パズルの番号回答を待つ制限時間 (秒)。パズル自体の制限時間が短い
# (発行から数分) ため、画像が出たらすぐ押してもらう前提の値。
CAPTCHA_PUZZLE_TIMEOUT = int(os.environ.get("CAPTCHA_PUZZLE_TIMEOUT", "180"))
# 解題全体 (Chrome 起動 + 描画 + 回答 + verify) を待つ上限 (秒)。
# 無料プロキシ経由は描画だけで 30〜60 秒、verify 応答に 20 秒超が
# かかることがある (実測)。並列垢作成では解題が直列に並ぶため、
# 後ろの垢ほど長く待つことになる。
CAPTCHA_BROWSER_TIMEOUT = int(os.environ.get("CAPTCHA_BROWSER_TIMEOUT", "900"))
