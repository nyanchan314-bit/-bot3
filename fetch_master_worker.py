"""マスター取得のワーカープロセス (v2.3.3)。

/マスター取得を Bot 本体と同じプロセスでやると、分割ファイルの
AES 復号 + msgpack パース (~116MB) が GIL を握ってイベントループを
止め、Bot が応答しなくなる (実機で発生: /マスター取得も /新規垢作成も
「マスター取得中」で固まる)。そのため取得だけを別プロセスでやる。
ワーカーはマスター取得用垢で get_master して要約だけ
data/master_summary.json に保存し、進捗と結果を stdout に JSON 行で出す。
Bot 本体 (_master_sync) がこのスクリプトを subprocess で呼ぶ。

使い方 (Bot から呼ぶもの。直接呼ぶときは Bot のディレクトリで):
    python3 fetch_master_worker.py
stdout の各行は JSON。進捗は get_master の progress_callback と同じ形
({"stage": "master", ...} / {"stage": "master_done", ...})、
最後の行は {"ok": true, "keys": N, "key_counts": {...}} か
{"ok": false, "error": "...", "status": ...}。stderr はログ用。
"""
import json
import os
import sys
import traceback

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import config  # noqa: E402
from sekai_client import (  # noqa: E402
    SekaiClient, SekaiApiError, extract_master_summary,
    invalidate_cached_master,
)
from store import AccountStore  # noqa: E402


def _emit(obj):
    """進捗・結果を stdout に JSON 1 行で出す (flush 付き)。"""
    sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def main():
    account = AccountStore().find_master()
    if account is None:
        _emit({"ok": False,
               "error": "マスター取得用垢が無い。先に /垢登録 で垢を登録すること。"})
        return 1
    try:
        client = SekaiClient.from_account(account)
        merged = client.get_master(progress_callback=_emit)
        summary = extract_master_summary(merged)
        os.makedirs(os.path.dirname(config.SUMMARY_PATH), exist_ok=True)
        with open(config.SUMMARY_PATH, "w", encoding="utf-8") as f:
            json.dump(summary, f, ensure_ascii=False)
        invalidate_cached_master()
        key_counts = {k: (len(v) if isinstance(v, (list, dict)) else v)
                      for k, v in merged.items()}
        _emit({"ok": True, "keys": len(summary), "key_counts": key_counts})
        return 0
    except SekaiApiError as e:
        _emit({"ok": False, "error": str(e), "status": e.status})
        return 1
    except Exception as e:  # noqa: BLE001 - ワーカーの失敗は必ず親に返す
        traceback.print_exc()
        _emit({"ok": False, "error": f"{type(e).__name__}: {e}"})
        return 1


if __name__ == "__main__":
    sys.exit(main())
