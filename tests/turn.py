#!/usr/bin/env python3
"""Drive a companion turn and wait for completion.

Usage:
  python tests/turn.py text "What is the latest news about OpenAI?" [--speak]
  python tests/turn.py listen
"""
import json
import sys
import time
import urllib.error
import urllib.request

BASE = "http://127.0.0.1:8080"


def post(path, body):
    req = urllib.request.Request(
        BASE + path, data=json.dumps(body).encode(), headers={"Content-Type": "application/json"}, method="POST"
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read() or b"{}")
        except Exception:
            return e.code, {}


def get(path):
    with urllib.request.urlopen(BASE + path, timeout=15) as r:
        return json.loads(r.read())


def main():
    if len(sys.argv) < 2:
        print(__doc__)
        return 1
    mode = sys.argv[1]
    if mode == "text":
        if len(sys.argv) < 3:
            print("text required")
            return 1
        speak = "--speak" in sys.argv[3:]
        code, res = post("/api/text", {"text": sys.argv[2], "speak": speak})
    elif mode == "listen":
        code, res = post("/api/listen", {})
    else:
        print("unknown mode")
        return 1
    print("trigger:", code, res, flush=True)
    if code != 200:
        return 1
    time.sleep(0.5)
    deadline = time.time() + 300
    while time.time() < deadline:
        try:
            st = get("/api/status")
            lt = get("/api/last_turn")
        except Exception:
            time.sleep(0.5)
            continue
        if not st.get("busy") and lt.get("status") not in ("running", None):
            print(json.dumps(lt, indent=2, ensure_ascii=False))
            return 0 if lt.get("status") == "done" else 1
        time.sleep(0.8)
    print("TIMEOUT waiting for turn")
    return 1


if __name__ == "__main__":
    sys.exit(main())
