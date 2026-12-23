# -*- coding: utf-8 -*-
"""プロセカ (プロジェクトセカイ) 7.1.0 ゲーム API のリクエスト暗号化/復号。

結論: 「署名」は存在しない。リクエスト保護は
  MessagePack (string キーの map) -> AES-128-CBC + PKCS7
で、鍵/IV は APIManager.dummydata / APIManager.stab (静的 readonly byte[16])。

鍵/IV の出どころ (7.1.0 APK):
  - APIManager..cctor (libil2cpp.so RVA 0x61809C8) が
    <PrivateImplementationDetails> の 2 フィールドから
    RuntimeHelpers.InitializeArray で byte[16] を 2 つ作り dummydata / stab に入れる。
  - CreateCrypt() (RVA 0x617FF34) が
    FastAESCrypt..ctor(key=dummydata, iv=stab, keySize=128, mode=CBC, padding=PKCS7)
    を呼ぶ。
  - APICore.SendRequest の MoveNext (RVA 0x9F9D3BC) 内の 2 か所 (0x9F9DE94 / 0x9F9FE20) で
    APIManager.Instance.crypt (APIManager+0x30) の Encrypt() が呼ばれ、
    msgpack 化したリクエストボディが暗号化される。
  - フィールドの特定: .cctor の metadata usage エントリ
    (GOT 0xB78D8F8 -> 0xBB157A0 = 0x8000004B, GOT 0xB78D900 -> 0xBB157E0 = 0x8000005B)
    を script.json で解決すると
      0xBB157A0 -> Field$<PrivateImplementationDetails>.5B30CBC1... (dummydata=鍵)
      0xBB157E0 -> Field$<PrivateImplementationDetails>.7C1CF10C... (stab=IV)
    dump.cs の "Metadata offset" はそれぞれ 0xDBAA58 / 0xDBAC20。
    16 バイトを読むと鍵/IV が得られ、SHA-256(16バイト) がフィールド名と完全一致する
    (フィールド名はデータの SHA-256 hex)。

鍵/IV (7.1.0):
  KEY = 6732666343305a637a4e394d544a3631  (ASCII "g2fcC0ZczN9MTJ61")
  IV  = 6d737833495630693958453575595a31  (ASCII "msx3IV0i9XE5uYZ1")
  -> AES-128-CBC (鍵 16 バイトなので 128。256 ではない)。

注意: Moe-Sekai-API の設定例には「6.0.0 のペア (g2fc.../msx3...) は
ゲーム API ではもう無効で 6.4.0 で AssetBundle 専用に降格」と書いてあるが、
7.1.0 の APICore.SendRequest の逆アセンブルではこのペアがゲーム API
リクエストの暗号化に使われている。ライブプローブ (POST /api/user) で確認すること。

依存: pycryptodome (Crypto.Cipher.AES) のみ。msgpack は本ファイル内の
純 Python 実装を使う (msgpack パッケージ不要)。
"""

import struct

try:
    from Crypto.Cipher import AES
    from Crypto.Util.Padding import pad, unpad
except ImportError as e:  # pragma: no cover
    raise ImportError(
        "pycryptodome が必要です: pip install pycryptodome"
    ) from e

# ---------------------------------------------------------------------------
# 7.1.0 の鍵/IV (APIManager.dummydata / stab)
# ---------------------------------------------------------------------------
KEY_HEX = "6732666343305a637a4e394d544a3631"  # ASCII: g2fcC0ZczN9MTJ61
IV_HEX = "6d737833495630693958453575595a31"   # ASCII: msx3IV0i9XE5uYZ1
KEY = bytes.fromhex(KEY_HEX)
IV = bytes.fromhex(IV_HEX)

# 5.0.5 (libresekai) の鍵/IV — 7.1.0 とは別物。比較用に残す。
LIBRESEKAI_505_KEY_HEX = "df384214b29a3adfbf1bd9ee5b16f884"
LIBRESEKAI_505_IV_HEX = "7e856c907987f8aec6afc0c54738fc7e"


# ---------------------------------------------------------------------------
# 最小限の MessagePack エンコーダ/デコーダ (純 Python)
# 対象: nil / bool / int / float / str / bytes / array / map
# ---------------------------------------------------------------------------
def _pack(obj):
    if obj is None:
        return b"\xc0"
    if obj is True:
        return b"\xc3"
    if obj is False:
        return b"\xc2"
    if isinstance(obj, int):
        if 0 <= obj <= 127:
            return bytes([obj])
        if -32 <= obj < 0:
            return bytes([obj & 0xFF])
        if 0 <= obj <= 0xFF:
            return b"\xcc" + struct.pack(">B", obj)
        if 0 <= obj <= 0xFFFF:
            return b"\xcd" + struct.pack(">H", obj)
        if 0 <= obj <= 0xFFFFFFFF:
            return b"\xce" + struct.pack(">I", obj)
        if 0 <= obj <= 0xFFFFFFFFFFFFFFFF:
            return b"\xcf" + struct.pack(">Q", obj)
        if -128 <= obj < 0:
            return b"\xd0" + struct.pack(">b", obj)
        if -32768 <= obj < 0:
            return b"\xd1" + struct.pack(">h", obj)
        if -2147483648 <= obj < 0:
            return b"\xd2" + struct.pack(">i", obj)
        return b"\xd3" + struct.pack(">q", obj)
    if isinstance(obj, float):
        return b"\xcb" + struct.pack(">d", obj)
    if isinstance(obj, (bytes, bytearray)):
        b = bytes(obj)
        n = len(b)
        if n <= 0xFF:
            return b"\xc4" + struct.pack(">B", n) + b
        if n <= 0xFFFF:
            return b"\xc5" + struct.pack(">H", n) + b
        return b"\xc6" + struct.pack(">I", n) + b
    if isinstance(obj, str):
        b = obj.encode("utf-8")
        n = len(b)
        if n < 32:
            return bytes([0xA0 | n]) + b
        if n <= 0xFF:
            return b"\xd9" + struct.pack(">B", n) + b
        if n <= 0xFFFF:
            return b"\xda" + struct.pack(">H", n) + b
        return b"\xdb" + struct.pack(">I", n) + b
    if isinstance(obj, (list, tuple)):
        n = len(obj)
        if n < 16:
            head = bytes([0x90 | n])
        elif n <= 0xFFFF:
            head = b"\xdc" + struct.pack(">H", n)
        else:
            head = b"\xdd" + struct.pack(">I", n)
        return head + b"".join(_pack(x) for x in obj)
    if isinstance(obj, dict):
        n = len(obj)
        if n < 16:
            head = bytes([0x80 | n])
        elif n <= 0xFFFF:
            head = b"\xde" + struct.pack(">H", n)
        else:
            head = b"\xdf" + struct.pack(">I", n)
        out = [head]
        for k, v in obj.items():
            out.append(_pack(k))
            out.append(_pack(v))
        return b"".join(out)
    raise TypeError("msgpack: unsupported type %r" % type(obj))


class _Reader:
    def __init__(self, buf):
        self.buf = buf
        self.pos = 0

    def read(self, n):
        b = self.buf[self.pos:self.pos + n]
        self.pos += n
        return b

    def byte(self):
        b = self.buf[self.pos]
        self.pos += 1
        return b


def _unpack(r):
    b = r.byte()
    if b < 0x80:
        return b
    if b >= 0xE0:
        return b - 0x100
    if 0xA0 <= b < 0xC0:
        return r.read(b & 0x1F).decode("utf-8")
    if 0x90 <= b < 0xA0:
        return [_unpack(r) for _ in range(b & 0x0F)]
    if 0x80 <= b < 0x90:
        return {_unpack(r): _unpack(r) for _ in range(b & 0x0F)}
    if b == 0xC0:
        return None
    if b == 0xC2:
        return False
    if b == 0xC3:
        return True
    if b == 0xC4:
        return r.read(r.byte())
    if b == 0xC5:
        return r.read(struct.unpack(">H", r.read(2))[0])
    if b == 0xC6:
        return r.read(struct.unpack(">I", r.read(4))[0])
    if b == 0xCA:
        return struct.unpack(">f", r.read(4))[0]
    if b == 0xCB:
        return struct.unpack(">d", r.read(8))[0]
    if b == 0xCC:
        return r.byte()
    if b == 0xCD:
        return struct.unpack(">H", r.read(2))[0]
    if b == 0xCE:
        return struct.unpack(">I", r.read(4))[0]
    if b == 0xCF:
        return struct.unpack(">Q", r.read(8))[0]
    if b == 0xD0:
        return struct.unpack(">b", r.read(1))[0]
    if b == 0xD1:
        return struct.unpack(">h", r.read(2))[0]
    if b == 0xD2:
        return struct.unpack(">i", r.read(4))[0]
    if b == 0xD3:
        return struct.unpack(">q", r.read(8))[0]
    if b == 0xD9:
        return r.read(r.byte()).decode("utf-8")
    if b == 0xDA:
        return r.read(struct.unpack(">H", r.read(2))[0]).decode("utf-8")
    if b == 0xDB:
        return r.read(struct.unpack(">I", r.read(4))[0]).decode("utf-8")
    if b == 0xDC:
        return [_unpack(r) for _ in range(struct.unpack(">H", r.read(2))[0])]
    if b == 0xDD:
        return [_unpack(r) for _ in range(struct.unpack(">I", r.read(4))[0])]
    if b == 0xDE:
        return {_unpack(r): _unpack(r) for _ in range(struct.unpack(">H", r.read(2))[0])}
    if b == 0xDF:
        return {_unpack(r): _unpack(r) for _ in range(struct.unpack(">I", r.read(4))[0])}
    raise ValueError("msgpack: unsupported marker 0x%02x" % b)


def msgpack_pack(obj):
    """dict 等を MessagePack バイト列にする (C# MessagePack-CSharp 相当。string キー)。"""
    return _pack(obj)


def msgpack_unpack(buf):
    """MessagePack バイト列を Python オブジェクトにする。"""
    return _unpack(_Reader(buf))


# ---------------------------------------------------------------------------
# AES-128-CBC + PKCS7 (FastAESCrypt 相当)
# ---------------------------------------------------------------------------
def encrypt(payload, key=KEY, iv=IV):
    """dict 等 -> msgpack -> AES-128-CBC 暗号化 (リクエストボディ用)。"""
    raw = msgpack_pack(payload)
    cipher = AES.new(key, AES.MODE_CBC, iv)
    return cipher.encrypt(pad(raw, AES.block_size))


def decrypt(ciphertext, key=KEY, iv=IV):
    """AES-128-CBC 復号 -> msgpack デコード (レスポンスボディ用)。"""
    cipher = AES.new(key, AES.MODE_CBC, iv)
    raw = unpad(cipher.decrypt(ciphertext), AES.block_size)
    return msgpack_unpack(raw)


if __name__ == "__main__":
    # 計算例: 新規登録リクエスト UserAPIRequest
    sample = {
        "platform": "Android",
        "deviceModel": "Pixel 8",
        "operatingSystem": "Android 14",
    }
    packed = msgpack_pack(sample)
    print("msgpack :", packed.hex())
    ct = encrypt(sample)
    print("cipher  :", ct.hex(), f"({len(ct)} bytes)")
    print("roundtrip:", decrypt(ct) == sample)
    print("KEY ascii:", KEY.decode(), "| IV ascii:", IV.decode())
