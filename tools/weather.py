#!/usr/bin/env python3
"""Weather for the companion: termux-location / IP location -> Open-Meteo (free, no API key).

CLI:
  python tools/weather.py            # prints JSON: current + today/tomorrow + spoken sentence + card text
"""
from __future__ import annotations

import json
import os
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path

COMP = Path(__file__).resolve().parent.parent
if str(COMP) not in sys.path:
    sys.path.insert(0, str(COMP))

from tools import location, search  # noqa: E402

UA = "EchoCompanion/1.0 (Termux; Android)"

# WMO weather interpretation codes -> short description
WMO = {
    0: "clear sky", 1: "mainly clear", 2: "partly cloudy", 3: "overcast",
    45: "fog", 48: "depositing rime fog",
    51: "light drizzle", 53: "moderate drizzle", 55: "dense drizzle",
    56: "light freezing drizzle", 57: "dense freezing drizzle",
    61: "slight rain", 63: "moderate rain", 65: "heavy rain",
    66: "light freezing rain", 67: "heavy freezing rain",
    71: "slight snow", 73: "moderate snow", 75: "heavy snow", 77: "snow grains",
    80: "slight rain showers", 81: "moderate rain showers", 82: "violent rain showers",
    85: "slight snow showers", 86: "heavy snow showers",
    95: "thunderstorm", 96: "thunderstorm with slight hail", 99: "thunderstorm with heavy hail",
}

_place_cache: dict = {}
_weather_cache = {"t": 0.0, "v": None}


def _place_name(loc: dict) -> str:
    """Best-effort human-readable place name (IP city or Nominatim reverse geocode)."""
    if loc.get("city"):
        return str(loc["city"])
    key = (round(loc["lat"], 2), round(loc["lon"], 2))
    if key in _place_cache:
        return _place_cache[key]
    name = ""
    try:
        url = "https://nominatim.openstreetmap.org/reverse?" + urllib.parse.urlencode(
            {"lat": f"{loc['lat']:.4f}", "lon": f"{loc['lon']:.4f}", "format": "json", "zoom": 10}
        )
        req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json"})
        with urllib.request.urlopen(req, timeout=6.0) as r:
            d = json.loads(r.read().decode("utf-8", "replace"))
        addr = d.get("address") or {}
        name = addr.get("city") or addr.get("town") or addr.get("village") or addr.get("municipality") or addr.get("county") or ""
        if name and addr.get("country"):
            name = f"{name}, {addr['country']}"
    except Exception:
        name = ""
    _place_cache[key] = name
    return name


def get_weather(fresh: bool = False) -> dict:
    """Fetch current weather + today/tomorrow from Open-Meteo. Returns a dict with spoken/card fields."""
    if not fresh and _weather_cache["v"] and time.time() - _weather_cache["t"] < 300:
        return _weather_cache["v"]
    if not search.is_online():
        return {"ok": False, "offline": True, "error": "offline"}
    loc = location.get_location()
    if not loc:
        return {"ok": False, "offline": False, "error": "no location available"}
    try:
        params = {
            "latitude": f"{loc['lat']:.4f}",
            "longitude": f"{loc['lon']:.4f}",
            "current": "temperature_2m,apparent_temperature,relative_humidity_2m,precipitation,weather_code,wind_speed_10m,is_day",
            "daily": "weather_code,temperature_2m_max,temperature_2m_min,precipitation_probability_max",
            "timezone": "auto",
            "forecast_days": "2",
        }
        url = "https://api.open-meteo.com/v1/forecast?" + urllib.parse.urlencode(params)
        req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json"})
        with urllib.request.urlopen(req, timeout=8.0) as r:
            d = json.loads(r.read().decode("utf-8", "replace"))
    except Exception as e:
        return {"ok": False, "offline": False, "error": f"open-meteo: {type(e).__name__}: {e}"}

    cur = d.get("current") or {}
    daily = d.get("daily") or {}
    code = int(cur.get("weather_code") or 0)
    desc = WMO.get(code, "unknown conditions")
    temp = cur.get("temperature_2m")
    feels = cur.get("apparent_temperature")
    hum = cur.get("relative_humidity_2m")
    wind = cur.get("wind_speed_10m")

    def day(i: int):
        try:
            return {
                "code": int((daily.get("weather_code") or [])[i]),
                "desc": WMO.get(int((daily.get("weather_code") or [])[i]), ""),
                "min": (daily.get("temperature_2m_min") or [None, None])[i],
                "max": (daily.get("temperature_2m_max") or [None, None])[i],
                "rain_prob": (daily.get("precipitation_probability_max") or [None, None])[i],
            }
        except Exception:
            return None

    today, tomorrow = day(0), day(1)
    place = _place_name(loc)
    try:
        t_i = int(round(float(temp)))
    except Exception:
        t_i = temp
    hi = today["max"] if today else None
    lo = today["min"] if today else None
    rain = today["rain_prob"] if today else None

    # one spoken sentence
    spoken = f"It's {t_i} degrees and {desc} in {place}" if place else f"It's {t_i} degrees and {desc}"
    if hi is not None and lo is not None:
        spoken += f", with a high of {int(round(hi))} and a low of {int(round(lo))}"
    if rain is not None and rain >= 20:
        spoken += f", and a {int(rain)} percent chance of rain"
    spoken += "."

    lines = [f"Now: {t_i}°C (feels like {int(round(float(feels))) if feels is not None else '?'}°C) · {desc}"]
    lines.append(f"Humidity {hum}% · Wind {wind} km/h")
    if today:
        lines.append(f"Today: {int(round(today['max']))}° / {int(round(today['min']))}° · {today['desc']} · rain {today['rain_prob']}%")
    if tomorrow:
        lines.append(f"Tomorrow: {int(round(tomorrow['max']))}° / {int(round(tomorrow['min']))}° · {tomorrow['desc']} · rain {tomorrow['rain_prob']}%")

    out = {
        "ok": True,
        "offline": False,
        "place": place,
        "lat": loc["lat"], "lon": loc["lon"], "location_source": loc.get("source"),
        "temp_c": temp, "feels_c": feels, "desc": desc, "code": code,
        "humidity": hum, "wind_kmh": wind,
        "today": today, "tomorrow": tomorrow,
        "spoken": spoken,
        "card_title": f"Weather · {place}" if place else "Weather",
        "card_text": "\n".join(lines),
        "source": "open-meteo",
    }
    _weather_cache["t"] = time.time()
    _weather_cache["v"] = out
    return out


if __name__ == "__main__":
    print(json.dumps(get_weather(fresh=True), indent=2, ensure_ascii=False))
