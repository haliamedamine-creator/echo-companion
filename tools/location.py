#!/usr/bin/env python3
"""Device location helper for the companion (stdlib only).

Order of preference (first hit wins, cached for 10 minutes):
  1. IP geolocation: ipwho.is (HTTPS) -> ip-api.com (HTTP)   (fast ~0.3-0.6 s, works indoors)
  2. termux-location -p passive   (last known fix; may hang when no location history -> 1.5 s timeout)
  3. termux-location -p gps       (short timeout; only useful outdoors)

Why not `-p network`? LineageOS without Google services has no network location
provider ("provider \"network\" does not exist"), and `-p passive`/`-p gps` often
time out indoors (measured 6 s+), so IP geolocation goes first for zero-lag.
"""
from __future__ import annotations

import json
import subprocess
import time
import urllib.request

UA = "EchoCompanion/1.0 (Termux; Android)"

_cache = {"t": 0.0, "v": None}
CACHE_TTL = 600.0


def _http_json(url: str, timeout: float = 6.0):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8", "replace"))


def _from_termux(provider: str, timeout: float):
    try:
        r = subprocess.run(
            ["termux-location", "-p", provider],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, timeout=timeout,
        )
        d = json.loads(r.stdout or "{}")
        if isinstance(d, dict) and "latitude" in d and "longitude" in d:
            return {
                "lat": float(d["latitude"]),
                "lon": float(d["longitude"]),
                "source": provider,
                "accuracy": d.get("accuracy"),
            }
    except Exception:
        pass
    return None


def _from_ip():
    try:
        d = _http_json("https://ipwho.is/", timeout=6.0)
        if d.get("success") and d.get("latitude") is not None:
            return {
                "lat": float(d["latitude"]), "lon": float(d["longitude"]), "source": "ip",
                "city": d.get("city"), "region": d.get("region"), "country": d.get("country"),
            }
    except Exception:
        pass
    try:
        d = _http_json("http://ip-api.com/json/", timeout=6.0)
        if d.get("status") == "success":
            return {
                "lat": float(d["lat"]), "lon": float(d["lon"]), "source": "ip",
                "city": d.get("city"), "region": d.get("regionName"), "country": d.get("country"),
            }
    except Exception:
        pass
    return None


def get_location(fresh: bool = False, try_gps: bool = True, gps_timeout: float = 4.0):
    """Return {'lat','lon','source',...} or None when no location is available (e.g. offline)."""
    now = time.time()
    if not fresh and _cache["v"] and now - _cache["t"] < CACHE_TTL:
        return _cache["v"]
    loc = _from_ip()
    if loc is None:
        loc = _from_termux("passive", 1.5)
    if loc is None and try_gps:
        loc = _from_termux("gps", gps_timeout)
    if loc:
        _cache["t"] = now
        _cache["v"] = loc
    return loc


if __name__ == "__main__":
    print(json.dumps(get_location(fresh=True), indent=2))
