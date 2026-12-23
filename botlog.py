# -*- coding: utf-8 -*-
"""Bot の停止原因ログ (data/bot.log) と石垢まとめ txt の生成。

プロスピ Bot と同じルール: 失敗メッセージは空にしない。
Bot がどこかで止まったとき (登録/チュートリアル/ライブ/ストーリー/
プレゼント/ミッション/引き継ぎの失敗)、日時・userId・工程・結果・
止まった原因 (例外メッセージ + HTTP ステータス + errorCode)・続きの状態を
data/bot.log に 1 行ずつ記録する。Discord への失敗通知にも原因を必ず含める。

このモジュールは discord.py に依存しない (モックテストで直接テストするため)。
"""

import datetime
import os
import threading
import time

LOG_PATH = os.path.join(os.path.dirname(__file__), "data", "bot.log")

_lock = threading.Lock()

# 石垢作成フローが読むストーリー話数 (unit 125 + special 74 + event 第1話 224)。
# 全話 2071 ではない。DM パネルの分母はこれを使う
# (全話検証の実測: 423 話中 pass 1 で 329 話読了・16,210 クリスタル)。
STORY_FLOW_TOTAL = 423


def _now_jst():
    return datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=9)))


def cause_of_error(e):
    """例外から (メッセージ, HTTP ステータス, errorCode) を取り出す。
    SekaiApiError は status / body (復号済み dict) を持つ。
    body が dict で errorCode が入っていればそれを使う。"""
    message = str(e) if str(e) else repr(e)
    status = getattr(e, "status", None)
    body = getattr(e, "body", None)
    error_code = None
    if isinstance(body, dict):
        error_code = body.get("errorCode") or None
    return message, status, error_code


def format_event(user_id, stage, result, cause=None, status=None,
                 error_code=None, note=None):
    """bot.log の 1 行を作る。"""
    now = _now_jst().strftime("%Y-%m-%dT%H:%M:%S+09:00")
    parts = [now, f"userId={user_id}", f"stage={stage}", f"result={result}"]
    if cause:
        parts.append(f"cause={cause}")
    if status is not None:
        parts.append(f"status={status}")
    if error_code:
        parts.append(f"errorCode={error_code}")
    if note:
        parts.append(f"note={note}")
    return " ".join(parts)


def log_event(user_id, stage, result, cause=None, status=None,
              error_code=None, note=None, log_path=LOG_PATH):
    """bot.log に 1 行追記する (スレッドセーフ)。行を返す。"""
    line = format_event(user_id, stage, result, cause=cause, status=status,
                        error_code=error_code, note=note)
    os.makedirs(os.path.dirname(log_path), exist_ok=True)
    with _lock:
        with open(log_path, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    return line


def log_error(user_id, stage, e, note=None, log_path=LOG_PATH):
    """例外を bot.log に記録する。行を返す。"""
    message, status, error_code = cause_of_error(e)
    return log_event(user_id, stage, "失敗", cause=message, status=status,
                     error_code=error_code, note=note, log_path=log_path)


def exception_location(e):
    """例外の最深フレームを "file.py:LINE 関数名" で返す (v2.3.27)。

    失敗文面に例外の repr だけでは発生箇所が分からないため、
    Discord の失敗通知と bot.log の両方に発生箇所を残す。"""
    import os
    import traceback as _tb
    try:
        frames = _tb.extract_tb(e.__traceback__)
        if not frames:
            return "発生箇所不明"
        f = frames[-1]
        return f"{os.path.basename(f.filename)}:{f.lineno} {f.name}"
    except Exception:  # noqa: BLE001 - 診断用なので失敗しても空で返す
        return "発生箇所不明"


def format_traceback(e, limit=8):
    """例外のフレーム列を "a.py:1 f <- b.py:2 g" の形で返す (v2.3.27)。"""
    import os
    import traceback as _tb
    try:
        frames = _tb.extract_tb(e.__traceback__)[-limit:]
        return " <- ".join(
            f"{os.path.basename(f.filename)}:{f.lineno} {f.name}"
            for f in frames) or "フレーム無し"
    except Exception:  # noqa: BLE001
        return "フレーム無し"


def build_dm_progress_text(states, total, stopped=False):
    """DM 進捗パネルの文面を作る (discord 非依存)。
    states は 1 垢ずつ {index, userId, stage, story_done, story_total,
    crystals_gained, crystals, inherit_id, status, cause}。
    stage は 登録/チュートリアル/ライブ/ストーリー/プレゼント/ミッション/
    引き継ぎ。status は 進行中/完了/停止。
    ストーリー進行中は「ストーリー閲覧中 (x/423)」と出す。
    獲得石は進行中の累計 (ストーリー読了分を含む) と完了時の合計を出す。
    stopped=True (作成停止ボタンが押された) なら見出しに「作成停止済み」を出す。
    途中で止めて引き継ぎを発行した垢 (stopped_midway) は
    「完了 (途中で停止・石は少なめ)」と出す。
    戻り値は文面。"""
    done = sum(1 for s in states if s.get("status") == "完了")
    if stopped:
        lines = [f"プロセカ 石垢作成停止済み (完了 {done}/{total})",
                 "作成停止ボタンが押されました。実行中の垢は引き継ぎを発行して終了します。"]
    else:
        lines = [f"プロセカ 石垢作成中 (完了 {done}/{total})"]
    total_gained = 0
    for s in states:
        total_gained += s.get("crystals_gained") or 0
        idx = s.get("index")
        user_id = s.get("userId") or "?"
        status = s.get("status") or "進行中"
        gained = s.get("crystals_gained") or 0
        if status == "完了":
            music_s = (f" 楽曲 {s.get('music_bought')}曲購入"
                       if s.get("music_bought") is not None else "")
            clear_s = ""
            if s.get("song_clear_cleared") is not None:
                clear_s = (f" 楽曲クリア {s.get('song_clear_cleared')}ライブ"
                           f" (獲得石 {s.get('song_clear_crystals') or 0})")
            midway_s = (" (途中で停止・石は少なめ)"
                        if s.get("stopped_midway") else "")
            lines.append(
                f"[{idx}] userId {user_id}: 完了{midway_s} "
                f"クリスタル {s.get('crystals')} (獲得石 {gained}){music_s}{clear_s} "
                f"引き継ぎID: {s.get('inherit_id')}")
        elif status == "停止":
            lines.append(
                f"[{idx}] userId {user_id}: 停止 ({s.get('stage')}) "
                f"原因: {s.get('cause')} / 獲得石 {gained}")
        else:
            stage = s.get("stage") or "登録"
            if stage == "ストーリー":
                stage_text = (f"ストーリー閲覧中 "
                              f"({s.get('story_done') or 0}/{s.get('story_total') or STORY_FLOW_TOTAL})")
            elif stage == "チュートリアル":
                stage_text = "チュートリアル進行中…"
            elif stage == "ライブ":
                stage_text = "ライブ実行中…"
            elif stage == "マスター":
                # 件数 (x/7 件) が主表示。MB は bytes が返る経路
                # (Cookie 付き並列) のときだけ出す。認証付き逐次は bytes を
                # 返さないため、0.0 MB のままにならないように省略する。
                done = s.get("master_done") or 0
                total = s.get("master_total") or 7
                nbytes = s.get("master_bytes") or 0
                total_bytes = s.get("master_total_bytes")
                mode = s.get("master_mode")
                if mode == "parallel-cookie":
                    mode_s = " (Cookie 付き並列)"
                elif mode == "sequential-auth":
                    mode_s = " (認証付き逐次)"
                elif mode == "parallel-noauth":
                    mode_s = " (認証なし並列)"
                else:
                    mode_s = ""
                if nbytes > 0 and total_bytes:
                    mb_s = (f"・{nbytes / 1048576:.1f} MB / "
                            f"{total_bytes / 1048576:.0f} MB")
                elif nbytes > 0:
                    mb_s = f"・{nbytes / 1048576:.1f} MB"
                else:
                    mb_s = ""
                elapsed = s.get("master_elapsed")
                if elapsed is None and s.get("stage_started_at") is not None:
                    elapsed = time.monotonic() - s["stage_started_at"]
                elapsed_s = (f"・{elapsed:.0f}秒経過"
                             if elapsed is not None else "")
                stage_text = (f"マスター取得中{mode_s}… {done}/{total} 件"
                              f"{mb_s}{elapsed_s}")
            elif stage == "マスター取得待ち":
                stage_text = "マスター取得待ち… (/マスター取得の完了を待っています)"
            elif stage == "マスター読込済み":
                keys = s.get("master_keys")
                keys_s = f" ({keys} キー)" if keys else ""
                stage_text = f"マスター読込済み{keys_s}・キャッシュ"
            elif stage == "楽曲購入":
                done = s.get("music_done") or 0
                total = s.get("music_total")
                total_s = f"/{total}" if total else ""
                spent = s.get("music_spent") or 0
                left = s.get("music_left")
                left_s = f"・残り {left} 枚" if left is not None else ""
                stage_text = (f"楽曲購入中… {done}{total_s} 曲・"
                              f"ミュージックカード {spent} 枚消費{left_s}")
            elif stage == "楽曲クリア":
                done = s.get("song_clear_done") or 0
                total = s.get("song_clear_total")
                total_s = f"/{total}" if total else ""
                song = s.get("song_clear_song")
                diff = s.get("song_clear_difficulty")
                song_s = f"・「{song}」{diff}" if song else ""
                stage_text = (f"楽曲クリア中… {done}{total_s} ライブ{song_s}")
            elif stage == "プレゼント":
                stage_text = "プレゼント受け取り中…"
            elif stage == "ミッション":
                stage_text = "ミッション受け取り中…"
            elif stage == "引き継ぎ":
                stage_text = "引き継ぎ設定中…"
            else:
                stage_text = "登録中…"
            # 長い工程では経過時間を表示する (30 秒以上経った工程のみ)。
            if stage != "マスター" and s.get("stage_started_at") is not None:
                elapsed = time.monotonic() - s["stage_started_at"]
                if elapsed >= 30:
                    stage_text += f" ({int(elapsed)}秒経過)"
            lines.append(f"[{idx}] userId {user_id}: {stage_text} / 獲得石 {gained}")
    lines.append(f"合計獲得石: {total_gained}")
    return "\n".join(lines)


def apply_dm_progress_state(state, info, now=None):
    """DM 進捗パネルの 1 垢分の state を progress 情報で更新する (discord 非依存)。
    info は run_stone_flow / _create_stone_accounts_sync が progress_queue に
    送る dict ({"stage": ...})。stage が変わったら stage_started_at を now にする。
    now 省略時は time.monotonic()。戻り値は state (in place で更新)。"""
    if now is None:
        now = time.monotonic()

    def _set_stage(stage):
        if state.get("stage") != stage:
            state["stage"] = stage
            state["stage_started_at"] = now

    stage = info.get("stage")
    if stage == "registered":
        state["userId"] = info.get("userId")
        _set_stage("チュートリアル")
    elif stage == "tutorial":
        _set_stage("チュートリアル")
    elif stage == "live":
        _set_stage("ライブ")
    elif stage == "master":
        _set_stage("マスター")
        state["master_done"] = info.get("done", 0)
        state["master_total"] = info.get("total", 7)
        state["master_bytes"] = info.get("bytes", 0)
        state["master_total_bytes"] = info.get("total_bytes")
        if info.get("mode"):
            state["master_mode"] = info["mode"]
        if info.get("elapsed") is not None:
            state["master_elapsed"] = info["elapsed"]
    elif stage == "master_wait":
        # /マスター取得が実行中なので、二重ダウンロードせずに完了を待つ (v2.3)。
        _set_stage("マスター取得待ち")
    elif stage == "master_cached":
        _set_stage("マスター読込済み")
        state["master_keys"] = info.get("keys")
    elif stage == "master_done":
        state["master_keys"] = info.get("keys")
        state["master_seconds"] = info.get("seconds")
        state["master_mode"] = info.get("mode")
    elif stage == "story":
        _set_stage("ストーリー")
        state["story_done"] = info.get("done") or 0
        state["story_total"] = info.get("total") or STORY_FLOW_TOTAL
        if info.get("crystals") is not None:
            state["crystals_gained"] = info["crystals"]
    elif stage == "story-retry":
        _set_stage("ストーリー")
    elif stage == "music_shop":
        _set_stage("楽曲購入")
        state["music_done"] = info.get("done", 0)
        state["music_total"] = info.get("total")
        state["music_spent"] = info.get("spentCards", 0)
        state["music_left"] = info.get("cardsLeft")
    elif stage == "song_clear":
        _set_stage("楽曲クリア")
        if info.get("done") is not None:
            state["song_clear_done"] = info.get("done", 0)
            state["song_clear_total"] = info.get("total")
            state["song_clear_song"] = info.get("song")
            state["song_clear_difficulty"] = info.get("difficulty")
    elif stage == "account_done":
        state["userId"] = info.get("userId")
        state["status"] = "完了"
        state["crystals"] = info.get("crystals")
        state["crystals_gained"] = (info.get("crystalsGained")
                                    or info.get("crystals") or 0)
        state["inherit_id"] = info.get("inheritId")
        if info.get("stoppedMidway"):
            state["stopped_midway"] = True
        if info.get("musicBought") is not None:
            state["music_bought"] = info["musicBought"]
        if info.get("musicSpent") is not None:
            state["music_spent_total"] = info["musicSpent"]
        if info.get("songClearCleared") is not None:
            state["song_clear_cleared"] = info["songClearCleared"]
        if info.get("songClearCrystals") is not None:
            state["song_clear_crystals"] = info["songClearCrystals"]
    elif stage == "account_stopped":
        state["userId"] = info.get("userId")
        state["status"] = "停止"
        state["stage"] = info.get("stage_name") or state.get("stage")
        state["cause"] = info.get("cause")
    return state


def build_stone_summary_text(made, stopped, now=None):
    """石垢まとめ txt の本文を作る。
    made は {userId, inheritId, password, crystals, crystalsGained} の一覧。
    crystalsGained が無ければ crystals を使う (旧形式との互換)。
    stopped は {userId, stage, cause} の一覧 (途中で止まった垢)。
    クリスタルは成功した垢の最小値。成功が 0 件なら 0。
    戻り値は (本文, ファイル名)。"""
    if now is None:
        now = _now_jst()
    total = len(made) + len(stopped)
    min_crystals = min((a["crystals"] for a in made), default=0)
    total_gained = sum(a.get("crystalsGained", a["crystals"]) for a in made)
    total_music = sum(a.get("musicBought") or 0 for a in made)
    total_clear = sum(a.get("songClearCleared") or 0 for a in made)
    total_clear_crystals = sum(a.get("songClearCrystals") or 0 for a in made)
    lines = [
        f"プロセカ 7.1.0 石垢 {total} 個 (作成日: {now:%Y-%m-%d %H:%M} JST)",
        f"石{min_crystals} (実測・成功した垢の最小値)",
        f"合計獲得石: {total_gained}",
    ]
    if total_music:
        lines.append(f"楽曲購入: 合計 {total_music} 曲")
    if total_clear:
        lines.append(f"楽曲クリア (AP): 合計 {total_clear} ライブ "
                     f"(獲得石 {total_clear_crystals})")
    lines.append("")
    for idx, a in enumerate(made, 1):
        midway = " (途中で停止・石は少なめ)" if a.get("stoppedMidway") else ""
        lines += [
            f"[{idx}]{midway}",
            f"userId: {a['userId']}",
            f"引き継ぎID: {a['inheritId']}",
            f"パスワード: {a['password']}",
            f"クリスタル: {a['crystals']}",
            f"獲得石: {a.get('crystalsGained', a['crystals'])}",
        ]
        if a.get("musicBought") is not None:
            lines.append(
                f"楽曲購入: {a['musicBought']} 曲 "
                f"(ミュージックカード {a.get('musicSpent', 0)} 枚消費)")
        if a.get("songClearCleared") is not None:
            lines.append(
                f"楽曲クリア (AP): {a['songClearCleared']} ライブ "
                f"({a.get('songClearSongs', 0)} 曲・"
                f"獲得石 {a.get('songClearCrystals', 0)})")
        lines.append("")
    for idx, s in enumerate(stopped, len(made) + 1):
        lines += [
            f"[{idx}] (停止)",
            f"userId: {s.get('userId') or '不明 (登録前に失敗)'}",
            f"止まった工程: {s.get('stage')}",
            f"原因: {s.get('cause')}",
            "",
        ]
    return "\n".join(lines), f"石{min_crystals}垢{total}個.txt"
