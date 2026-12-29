#!/usr/bin/env python3
"""On-demand camera capture for the AI companion (never streams).

- Snap one photo with `termux-camera-photo -c <id>` (1 = front camera, default;
  0 = rear camera on the S9+)
- Resize with ffmpeg so the long side is <= max_dim (default 512 px for vision)
- Save to ~/ai/companion/captures/ and return path + base64 data URI

CLI:
  python tools/camera.py [max_dim] [camera_id]     # Gate C check (prints JSON)
"""
from __future__ import annotations

import base64
import json
import os
import subprocess
import sys
import time
from pathlib import Path

HOME = Path(os.environ.get("HOME") or "/data/data/com.termux/files/home")
AI = HOME / "ai"
SHARED_TMP = Path("/sdcard/Download/companion-tmp")
CAPTURES = AI / "companion" / "captures"

MAX_SOFT_BYTES = 300 * 1024  # Gate C target: < 300 KB


def _run(cmd, timeout=60):
    return subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=timeout)


def _probe_dims(path: Path):
    try:
        r = _run([
            "ffprobe", "-v", "error", "-select_streams", "v:0",
            "-show_entries", "stream=width,height", "-of", "csv=s=x:p=0", str(path),
        ], timeout=20)
        w, h = r.stdout.strip().split("x")[:2]
        return int(w), int(h)
    except Exception:
        return None, None


def _encode(raw: Path, out: Path, max_dim: int, quality: int) -> bool:
    vf = f"scale='min({int(max_dim)},iw)':-2"
    r = _run([
        "ffmpeg", "-y", "-loglevel", "error", "-i", str(raw),
        "-vf", vf, "-q:v", str(quality), str(out),
    ], timeout=60)
    return r.returncode == 0 and out.exists() and out.stat().st_size > 0


def capture(
    max_dim: int = 512,
    camera_id: int = 1,  # 1 = front (faces the user), 0 = rear
    quality: int = 5,
    want_base64: bool = True,
) -> dict:
    """Snap one photo, resize to <= max_dim, return dict with path/url/bytes/base64/data_uri."""
    SHARED_TMP.mkdir(parents=True, exist_ok=True)
    CAPTURES.mkdir(parents=True, exist_ok=True)
    max_dim = int(max(160, min(1280, int(max_dim or 640))))
    camera_id = int(camera_id or 0)

    raw = SHARED_TMP / f"cam_raw_{int(time.time() * 1000)}.jpg"
    try:
        raw.unlink()
    except FileNotFoundError:
        pass

    r = _run(["termux-camera-photo", "-c", str(camera_id), str(raw)], timeout=30)
    if r.returncode != 0 or not raw.exists() or raw.stat().st_size == 0:
        msg = (r.stderr or r.stdout or "").strip()[:200]
        return {"ok": False, "error": f"termux-camera-photo failed rc={r.returncode}: {msg}"}

    name = f"cam_{time.strftime('%Y%m%d_%H%M%S')}_{int(time.time() * 1000) % 1000:03d}.jpg"
    out = CAPTURES / name

    q = int(quality)
    ok = _encode(raw, out, max_dim, q)
    # shrink further if needed to stay well under 300 KB
    while ok and out.stat().st_size > MAX_SOFT_BYTES and q < 12:
        q += 3
        ok = _encode(raw, out, max_dim, q)
    if not ok:
        ok = _encode(raw, out, max(320, max_dim // 2), 8)
    try:
        raw.unlink()
    except OSError:
        pass
    if not ok:
        return {"ok": False, "error": "ffmpeg resize failed"}

    size = out.stat().st_size
    w, h = _probe_dims(out)
    result = {
        "ok": True,
        "path": str(out),
        "url": f"/captures/{name}",
        "bytes": size,
        "width": w,
        "height": h,
        "quality": q,
        "camera_id": camera_id,
        "mime": "image/jpeg",
        "under_300kb": size < MAX_SOFT_BYTES,
    }
    if want_base64:
        b64 = base64.b64encode(out.read_bytes()).decode("ascii")
        result["base64"] = b64
        result["data_uri"] = f"data:image/jpeg;base64,{b64}"
    return result


def _cli(argv) -> int:
    max_dim = int(argv[1]) if len(argv) > 1 else 512
    camera_id = int(argv[2]) if len(argv) > 2 else 1
    try:
        res = capture(max_dim=max_dim, camera_id=camera_id, want_base64=False)
    except Exception as e:
        print(json.dumps({"ok": False, "error": str(e)}))
        return 1
    print(json.dumps(res, indent=2))
    return 0 if res.get("ok") and res.get("under_300kb") else 1


if __name__ == "__main__":
    sys.exit(_cli(sys.argv))
