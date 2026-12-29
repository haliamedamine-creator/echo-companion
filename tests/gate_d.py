#!/usr/bin/env python3
"""Gate D: WebSocket test cycles all 4 eye states and displays/dismisses show_card.

Stdlib only. Usage:
  python tests/gate_d.py [http://127.0.0.1:8080]
"""
from __future__ import annotations

import base64
import json
import os
import socket
import struct
import sys
import time
import urllib.request


class WSClient:
    def __init__(self, host: str, port: int, path: str = "/ws"):
        self.sock = socket.create_connection((host, port), timeout=6)
        key = base64.b64encode(os.urandom(16)).decode("ascii")
        req = (
            f"GET {path} HTTP/1.1\r\n"
            f"Host: {host}:{port}\r\n"
            "Upgrade: websocket\r\n"
            "Connection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {key}\r\n"
            "Sec-WebSocket-Version: 13\r\n\r\n"
        )
        self.sock.sendall(req.encode("ascii"))
        buf = b""
        while b"\r\n\r\n" not in buf:
            chunk = self.sock.recv(4096)
            if not chunk:
                raise ConnectionError("closed during handshake")
            buf += chunk
        head, _, rest = buf.partition(b"\r\n\r\n")
        status_line = head.split(b"\r\n")[0].decode("latin-1")
        if " 101 " not in status_line:
            raise ConnectionError(f"handshake failed: {status_line}")
        self.buf = rest

    def send_json(self, obj: dict) -> None:
        self._send_frame(0x1, json.dumps(obj).encode("utf-8"))

    def _send_frame(self, opcode: int, payload: bytes) -> None:
        mask = os.urandom(4)
        n = len(payload)
        hdr = bytes([0x80 | opcode])
        if n < 126:
            hdr += bytes([0x80 | n])
        elif n < 65536:
            hdr += bytes([0x80 | 126]) + struct.pack("!H", n)
        else:
            hdr += bytes([0x80 | 127]) + struct.pack("!Q", n)
        masked = bytes(b ^ mask[i & 3] for i, b in enumerate(payload))
        self.sock.sendall(hdr + mask + masked)

    def _read_exact(self, n: int) -> bytes:
        while len(self.buf) < n:
            chunk = self.sock.recv(4096)
            if not chunk:
                raise ConnectionError("eof")
            self.buf += chunk
        out, self.buf = self.buf[:n], self.buf[n:]
        return out

    def recv_json(self, timeout: float = 5.0) -> dict:
        self.sock.settimeout(timeout)
        while True:
            h = self._read_exact(2)
            opcode = h[0] & 0x0F
            ln = h[1] & 0x7F
            if ln == 126:
                ln = struct.unpack("!H", self._read_exact(2))[0]
            elif ln == 127:
                ln = struct.unpack("!Q", self._read_exact(8))[0]
            payload = self._read_exact(ln) if ln else b""
            if opcode == 0x1:
                return json.loads(payload.decode("utf-8", "replace"))
            if opcode == 0x8:
                raise ConnectionError("server sent close frame")
            if opcode == 0x9:
                self._send_frame(0xA, payload)

    def close(self) -> None:
        try:
            self._send_frame(0x8, b"")
        except Exception:
            pass
        try:
            self.sock.close()
        except Exception:
            pass


def http_json(base: str, method: str, path: str, body: dict | None = None):
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(base + path, data=data, method=method, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=10) as r:
        return r.status, json.loads(r.read().decode("utf-8", "replace"))


def wait_for(ws: WSClient, pred, timeout: float = 5.0):
    deadline = time.time() + timeout
    seen = []
    while time.time() < deadline:
        try:
            msg = ws.recv_json(timeout=max(0.2, deadline - time.time()))
        except socket.timeout:
            break
        seen.append(msg)
        if pred(msg):
            return msg, seen
    raise AssertionError(f"expected WS message not received within {timeout}s; saw: {seen}")


def main() -> int:
    base = (sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8080").rstrip("/")
    hostport = base.split("://", 1)[1]
    host, port_s = hostport.split("/")[0].split(":")
    port = int(port_s)
    checks = []

    # 0) UI is served
    with urllib.request.urlopen(base + "/", timeout=10) as r:
        html = r.read().decode("utf-8", "replace")
    assert r.status == 200 and "<canvas" in html and "show_card" in html and "/ws" in html, "index.html missing key pieces"
    checks.append("GET / serves eyes UI with canvas + WS client")

    ws = WSClient(host, port, "/ws")
    try:
        # initial state snapshot
        m, _ = wait_for(ws, lambda x: x.get("type") == "state", timeout=4)
        assert m.get("state") in ("idle", "listening", "thinking", "speaking")
        checks.append(f"WS connected, initial state = {m['state']}")

        # 1) cycle all four states
        _, st = http_json(base, "GET", "/api/status")
        cur = st.get("state", "idle")
        seq = ["idle", "listening", "thinking", "speaking"]
        while seq[0] == cur:  # cyclic rotation keeps consecutive states distinct
            seq = seq[1:] + seq[:1]
        seen_states = set()
        for s in seq:
            code, res = http_json(base, "POST", "/api/state", {"state": s})
            assert code == 200 and res.get("ok"), res
            m, _ = wait_for(ws, lambda x, s=s: x.get("type") == "state" and x.get("state") == s, timeout=4)
            seen_states.add(m["state"])
            print(f"  state -> {m['state']}")
        assert seen_states == {"idle", "listening", "thinking", "speaking"}, seen_states
        checks.append("all 4 states cycled over WS: " + " -> ".join(seq))

        # 2) show_card auto-dismiss
        t0 = time.time()
        code, res = http_json(base, "POST", "/api/card", {
            "title": "Gate D Card",
            "text": "Auto-dismiss test card.",
            "duration_s": 2.5,
        })
        print("  POST /api/card ->", code, res)
        assert code == 200 and res.get("ok"), res
        card, _ = wait_for(ws, lambda x: x.get("type") == "show_card", timeout=5)
        assert card.get("title") == "Gate D Card" and "Auto-dismiss" in card.get("text", ""), card
        assert abs(float(card.get("duration_s")) - 2.5) < 0.01, card
        hide, _ = wait_for(ws, lambda x: x.get("type") == "hide_card", timeout=6)
        dt = time.time() - t0
        assert 1.8 <= dt <= 5.5, f"auto-hide timing off: {dt:.2f}s"
        print(f"  show_card received (title={card['title']!r}), auto hide_card after {dt:.2f}s")
        checks.append(f"show_card + auto hide_card after {dt:.2f}s")

        # 3) show_card manual dismiss
        code, res = http_json(base, "POST", "/api/card", {
            "title": "Manual Dismiss", "text": "Tap dismiss test.", "duration_s": 30, "image_url": None,
        })
        assert code == 200 and res.get("ok"), res
        card, _ = wait_for(ws, lambda x: x.get("type") == "show_card" and x.get("title") == "Manual Dismiss", timeout=4)
        code, res = http_json(base, "POST", "/api/hide_card", {})
        assert code == 200 and res.get("ok"), res
        hide, _ = wait_for(ws, lambda x: x.get("type") == "hide_card", timeout=3)
        print("  show_card -> POST /api/hide_card -> hide_card received")
        checks.append("show_card + manual hide_card")

        # 4) ping/pong
        ws.send_json({"type": "ping"})
        wait_for(ws, lambda x: x.get("type") == "pong", timeout=3)
        checks.append("ws ping -> pong")
    finally:
        ws.close()

    print("\n".join("PASS: " + c for c in checks))
    print("GATE D PASS")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except AssertionError as e:
        print("GATE D FAIL:", e)
        sys.exit(1)
    except Exception as e:
        import traceback
        traceback.print_exc()
        print("GATE D FAIL:", type(e).__name__, e)
        sys.exit(1)
