#!/usr/bin/env python3
"""Gate E voice E2E: trigger /api/listen, speak the question aloud through the
phone speaker (piper TTS + termux-media-player), then wait for the turn to finish.

Usage:
  python tests/voice_e2e.py ["question text"] [--play-delay 0.7]
"""
from __future__ import annotations

import json
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

COMP = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(COMP))
from tools import audio  # noqa: E402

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


def main() -> int:
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    question = args[0] if args else "What is the latest news about OpenAI?"
    delay = 0.7
    for i, a in enumerate(sys.argv):
        if a == "--play-delay" and i + 1 < len(sys.argv):
            delay = float(sys.argv[i + 1])

    print(f"[voice_e2e] synthesizing question: {question!r}", flush=True)
    wav = audio.synthesize(question)
    print(f"[voice_e2e] question wav: {wav} ({wav.stat().st_size} bytes, {audio._wav_duration(wav):.2f}s)", flush=True)

    code, res = post("/api/listen", {})
    print("[voice_e2e] POST /api/listen ->", code, res, flush=True)
    if code != 200:
        return 1

    def speaker():
        time.sleep(delay)
        print("[voice_e2e] playing question through speaker...", flush=True)
        subprocess.run(["termux-media-player", "play", str(wav)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=30)

    th = threading.Thread(target=speaker, daemon=True)
    th.start()

    deadline = time.time() + 300
    time.sleep(1.0)
    lt = {}
    while time.time() < deadline:
        try:
            st = get("/api/status")
            lt = get("/api/last_turn")
        except Exception:
            time.sleep(0.7)
            continue
        if not st.get("busy") and lt.get("status") not in ("running", None):
            break
        time.sleep(0.8)
    th.join(timeout=2)
    print(json.dumps(lt, indent=2, ensure_ascii=False))
    ok = lt.get("status") == "done" and bool((lt.get("input") or "").strip())
    print("VOICE E2E", "OK" if ok else "FAILED")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
