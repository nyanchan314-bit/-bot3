# -*- coding: utf-8 -*-
"""v1.1 の実サーバーテスト (新規垢のみ。テスト垢 820863710977445889 は使わない)。

[1] 新規登録
[2] チュートリアル全段階
[3] ロキ normal で 60 秒待機ライブ -> 200 を確認 (Tell Your World 以外の曲)
[4] 引き継ぎ設定
[5] 別クライアントで ExecuteInherit ログイン -> get_user が通ること
    (end-to-end 証明)
認証情報の実値 (credential / sessionToken / Cookie / パスワード /
inheritId) は標準出力に出さないこと。userId と件数だけ出すこと。
結果は ~/workspace/pjsekai_apk/verify_account_v11.json に保存する
(zip には含めない)。

実行: PYTHONPATH=~/workspace/.deps python3 tests/test_client_live_v11.py
"""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sekai_client import SekaiClient, SekaiApiError  # noqa: E402

MASTER_PATH = os.path.expanduser("~/workspace/pjsekai_apk/master_data.json")
OUT_PATH = os.path.expanduser("~/workspace/pjsekai_apk/verify_account_v11.json")


def main():
    master = json.load(open(MASTER_PATH, encoding="utf-8"))
    print(f"マスター読込 OK: musics={len(master.get('musics') or [])}")

    # [1] 新規登録 (直後に保存する。途中で失敗しても垢を失わないため)
    client = SekaiClient()
    client.register()
    uid = client.user_id
    print(f"[1] register OK: 新規 userId={uid}")
    account = client.account_dict()
    with open(OUT_PATH, "w", encoding="utf-8") as f:
        json.dump(account, f, ensure_ascii=False, indent=2)

    # [2] チュートリアル全段階
    user0 = client.get_user()
    status = (user0.get("userTutorial") or {}).get("tutorialStatus")
    print(f"[2] チュートリアル開始: status={status}")
    done = client._run_tutorial(status)
    print(f"[2] チュートリアル完了: {done}")

    # [3] ロキ normal で 60 秒待機ライブ
    params = SekaiClient.resolve_live_params(master, 2, "normal")
    print(f"[3] ロキ normal: difficultyId={params['musicDifficultyId']}, "
          f"vocalId={params['musicVocalId']}, "
          f"totalNoteCount={params['totalNoteCount']}, "
          f"songSeconds={params['songSeconds']:.1f}")
    out = client.run_live_once(
        music_id=params["musicId"],
        music_difficulty_id=params["musicDifficultyId"],
        music_vocal_id=params["musicVocalId"],
        total_note_count=params["totalNoteCount"])
    print(f"[3] ロキ normal ライブ OK: 200、イベントP "
          f"{out.get('beforeEventPoint')}->{out.get('afterEventPoint')} "
          f"(+{out.get('eventPointGain')})")
    print(f"[3] クリア応答のキー: {sorted(out.get('response') or {})}")

    # [4] 引き継ぎ設定
    inherit = client.setup_inherit()
    assert len(inherit["inheritId"]) == 16 and inherit["inheritId"].isalnum()
    print("[4] setup_inherit OK: inheritId は 16 文字の英数字 (値は出さない)")
    account["inheritId"] = inherit["inheritId"]
    account["inherit_password"] = inherit["password"]
    with open(OUT_PATH, "w", encoding="utf-8") as f:
        json.dump(account, f, ensure_ascii=False, indent=2)

    # [5] 別クライアントで ExecuteInherit ログイン -> get_user
    # まず Cookie 無しで試し、CloudFront 403 ならログイン済みセッションの
    # 署名付き Cookie を付けてリトライする。
    client2 = SekaiClient()
    try:
        out2 = client2.execute_inherit(inherit["inheritId"], inherit["password"])
        print("[5] ExecuteInherit OK (Cookie 無し)")
    except SekaiApiError as e:
        if e.status != 403:
            raise
        print(f"[5] ExecuteInherit が Cookie 無しで 403 ({e})。"
              " ログイン済みセッションの Cookie を付けてリトライする")
        cookie = client.get_signed_cookie()
        assert cookie and "CloudFront-Policy=" in cookie
        client2 = SekaiClient()
        out2 = client2.execute_inherit(inherit["inheritId"], inherit["password"],
                                       cookie=cookie)
        print("[5] ExecuteInherit OK (Cookie 付き)")
    assert out2["userId"] == uid, "ExecuteInherit 後の userId が一致しない"
    user2 = client2.get_user()
    print(f"[5] ExecuteInherit OK: 別クライアントでログインし get_user が通った "
          f"(トップキー {len(user2)} 件、userId 一致)")

    account = client2.account_dict()
    account["inheritId"] = inherit["inheritId"]
    account["inherit_password"] = inherit["password"]
    with open(OUT_PATH, "w", encoding="utf-8") as f:
        json.dump(account, f, ensure_ascii=False, indent=2)
    print(f"[6] 検証垢を保存: {OUT_PATH} (zip には含めない)")
    print("ALL V1.1 LIVE TESTS PASSED")


if __name__ == "__main__":
    try:
        main()
    except SekaiApiError as e:
        print(f"LIVE TEST FAILED: SekaiApiError: {e} (status={e.status})")
        sys.exit(1)
    except AssertionError as e:
        print(f"LIVE TEST FAILED: {e}")
        sys.exit(1)
