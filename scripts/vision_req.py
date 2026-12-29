#!/usr/bin/env python3
"""Send a photo + question to the local llama-server (OpenAI-compatible vision API)."""
import base64
import json
import mimetypes
import sys
import time
import urllib.error
import urllib.request

img_path = sys.argv[1]
question = sys.argv[2] if len(sys.argv) > 2 else "What do you see in this image? Answer in one or two short sentences."

mime = mimetypes.guess_type(img_path)[0] or "image/jpeg"
with open(img_path, "rb") as f:
    b64 = base64.b64encode(f.read()).decode()

payload = {
    "messages": [
        {"role": "system", "content": "You are a concise AI companion with vision. Answer briefly."},
        {"role": "user", "content": [
            {"type": "text", "text": question},
            {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{b64}"}},
        ]},
    ],
    "max_tokens": 90,
    "temperature": 0.3,
    "stream": False,
}

req = urllib.request.Request(
    "http://127.0.0.1:8081/v1/chat/completions",
    data=json.dumps(payload).encode(),
    headers={"Content-Type": "application/json"},
    method="POST",
)
t0 = time.time()
try:
    with urllib.request.urlopen(req, timeout=300) as r:
        resp = json.loads(r.read())
except urllib.error.HTTPError as e:
    print("HTTP ERROR", e.code)
    print(e.read().decode(errors="replace"))
    sys.exit(1)
dt = time.time() - t0
msg = resp["choices"][0]["message"]
print("===ANSWER===")
print(msg.get("content", ""))
print("===TIMINGS===")
print(f"wall={dt:.1f}s", json.dumps(resp.get("timings", {})))
print("usage:", json.dumps(resp.get("usage", {})))
