#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""JP プロキシへの二段 CONNECT フォワーダ (v2.3.21、captcha_solver 用)。

ローカル (Chrome) -> [環境の egress プロキシ (HTTPS_PROXY があれば)] ->
JP プロキシ -> 対象、の順に CONNECT をつなぎ、以降はバイト列を中継する。
TLS は Chrome と対象の間で end-to-end (このフォワーダは復号しない)。

使い方:
  JP_PROXY_HOST=158.101.152.7 JP_PROXY_PORT=7890 \
      python3 jp_forwarder.py [listen_port]

元は呪術ファンパレ検証用に作った二段 CONNECT フォワーダ
(~/workspace/jujutsu_apk/team/jp_proxy_forwarder.py) の流用。
違いは HTTPS_PROXY が無い環境では JP プロキシへ直接 CONNECT する点
(MWS 等、egress プロキシを経由しない環境向け)。
"""
import os
import select
import socket
import sys
import threading
from urllib.parse import urlparse

JP_HOST = os.environ.get("JP_PROXY_HOST", "158.101.152.7")
JP_PORT = int(os.environ.get("JP_PROXY_PORT", "7890"))
JP_USER = os.environ.get("JP_PROXY_USER", "")
JP_PASS = os.environ.get("JP_PROXY_PASS", "")
LISTEN_PORT = int(sys.argv[1]) if len(sys.argv) > 1 else 18123


def egress_addr():
    raw = os.environ.get("HTTPS_PROXY") or os.environ.get("https_proxy")
    if not raw:
        return None
    u = urlparse(raw)
    if not u.hostname:
        return None
    return u.hostname, u.port or 3128, u.username, u.password


def recv_until(sock, marker=b"\r\n\r\n", limit=65536):
    buf = b""
    while marker not in buf and len(buf) < limit:
        chunk = sock.recv(4096)
        if not chunk:
            break
        buf += chunk
    head, _, rest = buf.partition(marker)
    return head, rest


def connect_via(proxy_host, proxy_port, target, auth=None):
    s = socket.create_connection((proxy_host, proxy_port), timeout=20)
    lines = [f"CONNECT {target} HTTP/1.1", f"Host: {target}"]
    if auth and auth[0]:
        import base64
        cred = base64.b64encode(f"{auth[0]}:{auth[1] or ''}".encode()).decode()
        lines.append(f"Proxy-Authorization: Basic {cred}")
    s.sendall(("\r\n".join(lines) + "\r\n\r\n").encode())
    head, rest = recv_until(s)
    status = head.split(b"\r\n", 1)[0].decode(errors="replace")
    if " 200" not in status:
        s.close()
        raise RuntimeError(f"CONNECT to {target} failed: {status}")
    if rest:
        s = BufferedSocket(s, rest)
    return s


class BufferedSocket:
    def __init__(self, sock, buf):
        self._s = sock
        self._buf = buf

    def recv(self, n):
        if self._buf:
            out, self._buf = self._buf[:n], self._buf[n:]
            return out
        return self._s.recv(n)

    def sendall(self, data):
        return self._s.sendall(data)

    def close(self):
        return self._s.close()

    def settimeout(self, t):
        return self._s.settimeout(t)


def relay(a, b):
    try:
        while True:
            r, _, _ = select.select([a, b], [], [], 60)
            if not r:
                break
            for src in r:
                data = src.recv(65536)
                if not data:
                    return
                dst = b if src is a else a
                dst.sendall(data)
    except OSError:
        pass
    finally:
        for s in (a, b):
            try:
                s.close()
            except OSError:
                pass


def handle(client):
    try:
        head, rest = recv_until(client)
        first = head.split(b"\r\n", 1)[0].decode(errors="replace")
        parts = first.split(" ")
        if len(parts) < 2 or parts[0].upper() != "CONNECT":
            client.sendall(b"HTTP/1.1 405 Only CONNECT supported\r\n\r\n")
            client.close()
            return
        target = parts[1]
        eg = egress_addr()
        if eg is not None:
            eh, ep, eu, epw = eg
            # 1 段目: egress -> JP プロキシ、2 段目: JP プロキシ -> 対象
            tunnel = connect_via(eh, ep, f"{JP_HOST}:{JP_PORT}",
                                 auth=(eu, epw))
        else:
            # egress プロキシが無い環境では JP プロキシへ直接つなぐ
            tunnel = socket.create_connection((JP_HOST, JP_PORT), timeout=20)
        req = f"CONNECT {target} HTTP/1.1\r\nHost: {target}\r\n"
        if JP_USER:
            import base64
            cred = base64.b64encode(
                f"{JP_USER}:{JP_PASS}".encode()).decode()
            req += f"Proxy-Authorization: Basic {cred}\r\n"
        tunnel.sendall((req + "\r\n").encode())
        head2, rest2 = recv_until(tunnel)
        status2 = head2.split(b"\r\n", 1)[0].decode(errors="replace")
        if " 200" not in status2:
            client.sendall(b"HTTP/1.1 502 JP proxy CONNECT failed\r\n\r\n")
            tunnel.close()
            client.close()
            return
        if rest2:
            tunnel = BufferedSocket(tunnel, rest2)
        client.sendall(b"HTTP/1.1 200 Connection Established\r\n\r\n")
        if rest:
            tunnel.sendall(rest)
        relay(client, tunnel)
    except Exception as e:  # noqa: BLE001 - 接続単位で握って次を受け付ける
        print(f"handle error: {type(e).__name__}: {e}", flush=True)
        try:
            client.close()
        except OSError:
            pass


def main():
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind(("127.0.0.1", LISTEN_PORT))
    srv.listen(50)
    print(f"forwarder listening on 127.0.0.1:{LISTEN_PORT} "
          f"via JP {JP_HOST}:{JP_PORT}", flush=True)
    while True:
        c, _ = srv.accept()
        threading.Thread(target=handle, args=(c,), daemon=True).start()


if __name__ == "__main__":
    main()
