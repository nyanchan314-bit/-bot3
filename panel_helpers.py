"""ライブパネルのセレクト用ヘルパー (discord 非依存)。
曲のページ送り・曲オプション・難易度オプションの生成をここに切り出し、
モックテストで discord 無しに検証できるようにする。"""
from __future__ import annotations

SONGS_PER_PAGE = 25

DIFFICULTY_ORDER = ["easy", "normal", "hard", "expert", "master"]

# ブースト選択肢。倍率はマスター boosts テーブルの eventPointRate、
# 増加量はスコア 80000 での実測値 (基礎値 +503P)。
# boost 10 が最大 (11 は開始時 500 で拒否)。
BOOST_OPTIONS = [
    {"label": "ブースト 0", "value": "0", "description": "1倍 (+503P/回)"},
    {"label": "ブースト 1", "value": "1", "description": "5倍 (+2,515P/回)"},
    {"label": "ブースト 5", "value": "5", "description": "25倍 (+12,575P/回)"},
    {"label": "ブースト 10", "value": "10", "description": "35倍 (+17,605P/回)"},
]
BOOST_DEFAULT = "10"


def boost_options():
    """ブースト選択のオプション一覧 (0/1/5/10)。"""
    return [dict(o) for o in BOOST_OPTIONS]


def boost_stock_text(stock, items=None):
    """ブースト在庫の表示文。items は {boostItemId: quantity} (表示しない)。"""
    if stock is None:
        return ""
    return f"現在のブースト: {stock}"


def paginate_songs(musics, page, per_page=SONGS_PER_PAGE):
    """曲一覧 (id 順) を 1 ページあたり per_page 件で区切る。
    戻り値は (page_items, page_count, page)。
    page が範囲外なら最も近い有効ページに丸める。"""
    total = len(musics)
    page_count = max(1, (total + per_page - 1) // per_page)
    page = max(0, min(page, page_count - 1))
    start = page * per_page
    return musics[start:start + per_page], page_count, page


def song_options(page_items):
    """セレクトメニュー用の曲オプションを作る。
    1 件ずつ {label, value, description}。label は曲名 (25 文字以内に切る)。
    value は musicId の文字列。description は曲の秒数。"""
    out = []
    for m in page_items:
        title = m.get("title") or f"music {m.get('id')}"
        seconds = None
        try:
            seconds = float(m.get("secForMusicScoreMaker") or 0) + float(
                m.get("fillerSec") or 0)
        except (TypeError, ValueError):
            seconds = None
        desc = f"約{int(seconds)}秒" if seconds else ""
        out.append({"label": title[:25], "value": str(m.get("id")),
                    "description": desc})
    return out


def difficulty_options(master, music_id):
    """その曲で選べる難易度の一覧を easy -> master の順で返す。
    1 件ずつ {label, value}。value は難易度名。
    append はパネルでは選べない (easy〜master のみ)。"""
    have = set()
    for d in master.get("musicDifficulties") or []:
        if d.get("musicId") == music_id:
            have.add(d.get("musicDifficulty"))
    return [{"label": name, "value": name}
            for name in DIFFICULTY_ORDER if name in have]


def song_page_text(page, page_count):
    """曲セレクトの見出し文。"""
    return f"曲を選んでください ({page + 1}/{page_count} ページ)"
