# -*- coding: utf-8 -*-
"""sekai_client.py の実サーバーテスト (テスト垢 + 新規垢 1 個だけ)。

実行: PYTHONPATH=~/workspace/.deps python3 tests/test_client_live.py
注意: 新規垢を 1 個作る (register + setup_inherit の確認用)。
      作った垢は bot の保存庫 (data/accounts.json.enc) に保存する。
      認証情報の実値 (credential / sessionToken / Cookie / パスワード /
      inheritId) は標準出力に出さないこと。userId と件数だけ出すこと。
"""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sekai_client import SekaiClient, SekaiApiError  # noqa: E402
from store import AccountStore  # noqa: E402

VERIFY_PATH = os.path.expanduser("~/workspace/pjsekai_apk/verify_account.json")


def main():
    acct = json.load(open(VERIFY_PATH))
    user_id = acct["userId"]
    print(f"テスト垢 userId: {user_id}")

    # --- 1. 既存垢で login / cookie / get_user ---
    client = SekaiClient.from_account(acct)
    login_resp = client.login()
    assert client.session_token, "sessionToken が無い"
    print(f"[1] login OK: sessionToken あり、"
          f"suiteMasterSplitPath={len(client.suite_master_split_path)} 件、"
          f"appVersion={login_resp.get('appVersion')}")
    assert len(client.suite_master_split_path) == 7

    cookie = client.get_signed_cookie()
    assert cookie and "CloudFront-Policy=" in cookie
    print("[2] get_signed_cookie OK: CloudFront 署名付き Cookie あり")

    user_data = client.get_user()
    assert isinstance(user_data, dict)
    print(f"[3] get_user OK: トップキー {len(user_data)} 件、"
          f"userCards={len(user_data.get('userCards') or [])}、"
          f"userPresents={len(user_data.get('userPresents') or [])}、"
          f"tutorialStatus={(user_data.get('userTutorial') or {}).get('tutorialStatus')}")
    assert len(user_data) == 161, f"想定 161 キー、実際 {len(user_data)}"

    # --- 2. マスター取得 (分割 7 件・マージ) ---
    merged = client.get_master()
    print(f"[4] get_master OK: マージ後トップキー {len(merged)} 件、"
          f"musics={len(merged.get('musics') or [])}、"
          f"cards={len(merged.get('cards') or [])}、"
          f"events={len(merged.get('events') or [])}")
    assert len(merged) == 417, f"想定 417 キー、実際 {len(merged)}"

    # --- 3. 新規垢 1 個: register -> setup_inherit -> login -> get_user ---
    new_client = SekaiClient()
    reg = new_client.register()
    new_uid = new_client.user_id
    assert new_uid and new_client.credential
    print(f"[5] register OK: 新規 userId={new_uid}、"
          f"tutorialStatus={(reg.get('updatedResources', {}).get('userTutorial') or {}).get('tutorialStatus')}")
    assert new_uid != user_id, "新規垢がテスト垢と同じ userId になってはいけない"

    inherit = new_client.setup_inherit()
    assert len(inherit["inheritId"]) == 16 and inherit["inheritId"].isalnum()
    print(f"[6] setup_inherit OK: inheritId は 16 文字の英数字 (値は出さない)")

    new_client.login()
    new_user = new_client.get_user()
    print(f"[7] 新規垢 login + get_user OK: トップキー {len(new_user)} 件、"
          f"tutorialStatus={(new_user.get('userTutorial') or {}).get('tutorialStatus')}")

    # 保存庫に保存 (暗号化)。テスト垢も一緒に入れておく。
    store = AccountStore()
    accounts = store.load()
    if not any(str(a.get("userId")) == str(user_id) for a in accounts):
        accounts.append(acct)
    new_account = new_client.account_dict()
    new_account["inheritId"] = inherit["inheritId"]
    new_account["inherit_password"] = inherit["password"]
    accounts.append(new_account)
    store.save(accounts)
    print(f"[8] 保存庫に保存 OK: 合計 {len(accounts)} 垢 "
          f"(テスト垢 + 新規垢 userId={new_uid})")

    print("ALL LIVE TESTS PASSED")


if __name__ == "__main__":
    try:
        main()
    except SekaiApiError as e:
        print(f"LIVE TEST FAILED: SekaiApiError: {e} (status={e.status})")
        sys.exit(1)
    except AssertionError as e:
        print(f"LIVE TEST FAILED: {e}")
        sys.exit(1)
