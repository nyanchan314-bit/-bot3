# -*- coding: utf-8 -*-
"""アカウント情報の保存庫 (AES-256-GCM 暗号化)。

プロスピ Bot と同じ形: 鍵は data/key.bin (32 バイト、初回に生成)、
アカウント一覧は data/accounts.json.enc (nonce + tag + 暗号文)。
認証情報の実値は暗号化されたファイルの中にだけ置く。
"""

import json
import os

from Crypto.Cipher import AES
from Crypto.Random import get_random_bytes

KEY_PATH = os.path.join(os.path.dirname(__file__), "data", "key.bin")
STORE_PATH = os.path.join(os.path.dirname(__file__), "data", "accounts.json.enc")


def _load_or_create_key(path=KEY_PATH):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    if os.path.exists(path):
        with open(path, "rb") as f:
            key = f.read()
        if len(key) == 32:
            return key
    key = get_random_bytes(32)
    with open(path, "wb") as f:
        f.write(key)
    os.chmod(path, 0o600)
    return key


class AccountStore:
    """アカウント一覧 (list[dict]) の暗号化保存。"""

    def __init__(self, key_path=KEY_PATH, store_path=STORE_PATH):
        self.key_path = key_path
        self.store_path = store_path
        self._key = None

    @property
    def key(self):
        if self._key is None:
            self._key = _load_or_create_key(self.key_path)
        return self._key

    def load(self):
        """アカウント一覧を返す。ファイルが無ければ []。"""
        if not os.path.exists(self.store_path):
            return []
        with open(self.store_path, "rb") as f:
            blob = f.read()
        nonce, tag, ct = blob[:16], blob[16:32], blob[32:]
        cipher = AES.new(self.key, AES.MODE_GCM, nonce=nonce)
        plain = cipher.decrypt_and_verify(ct, tag)
        return json.loads(plain.decode("utf-8"))

    def save(self, accounts):
        """アカウント一覧を暗号化して保存する。"""
        plain = json.dumps(accounts, ensure_ascii=False).encode("utf-8")
        cipher = AES.new(self.key, AES.MODE_GCM)
        ct, tag = cipher.encrypt_and_digest(plain)
        os.makedirs(os.path.dirname(self.store_path), exist_ok=True)
        with open(self.store_path, "wb") as f:
            f.write(cipher.nonce + tag + ct)
        os.chmod(self.store_path, 0o600)

    def add(self, account):
        """アカウントを 1 件追加して保存する。"""
        accounts = self.load()
        accounts.append(account)
        self.save(accounts)
        return accounts

    def find(self, user_id):
        """userId で探す。無ければ None。"""
        for a in self.load():
            if str(a.get("userId")) == str(user_id):
                return a
        return None

    def find_by_discord_user(self, discord_user_id):
        """Discord ユーザーに紐付いた垢を探す。無ければ None。"""
        for a in self.load():
            if a.get("discord_user_id") is not None and \
                    str(a.get("discord_user_id")) == str(discord_user_id):
                return a
        return None

    def upsert_user_account(self, account):
        """Discord ユーザー紐付け垢を保存する。同じ userId の垢があれば置き換え、
        無ければ追加する。戻り値は保存後の一覧。"""
        accounts = self.load()
        replaced = False
        out = []
        for a in accounts:
            if str(a.get("userId")) == str(account.get("userId")):
                out.append(account)
                replaced = True
            else:
                out.append(a)
        if not replaced:
            out.append(account)
        self.save(out)
        return out

    def find_master(self):
        """マスター取得用垢 (role == "master") を探す。無ければ None。
        旧形式の垢 (role フィールド無し) は対象外。"""
        for a in self.load():
            if a.get("role") == "master":
                return a
        return None

    def set_master(self, account):
        """マスター取得用垢を置き換える。既存の role == "master" の垢を除き、
        新しい垢を role="master" として追加して保存する。
        戻り値は (保存後の一覧、置き換えた旧マスター垢 or None)。"""
        accounts = self.load()
        old = None
        kept = []
        for a in accounts:
            if a.get("role") == "master":
                old = a
            else:
                kept.append(a)
        account = dict(account)
        account["role"] = "master"
        kept.append(account)
        self.save(kept)
        return kept, old
