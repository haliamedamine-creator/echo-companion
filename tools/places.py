#!/usr/bin/env python3
"""Nearby places for the companion: location -> OpenStreetMap Overpass API (free, no key).

The query text is mapped to an OSM category (restaurants, cafes, pharmacy, ATM/bank,
supermarket, fuel, hospital, hotel, parking, gym, post office, or a generic mix of shops).
Results are sorted by distance and the closest 3 are used for the spoken answer.

CLI:
  python tools/places.py "nearby pharmacy"     # prints JSON
"""
from __future__ import annotations

import json
import math
import re
import sys
import urllib.parse
import urllib.request
from pathlib import Path

COMP = Path(__file__).resolve().parent.parent
if str(COMP) not in sys.path:
    sys.path.insert(0, str(COMP))

from tools import location, search  # noqa: E402

UA = "EchoCompanion/1.0 (Termux; Android)"

# (regex on the query, Overpass filter, human label)
CATEGORIES = [
    (r"\b(restaurants?|fast food|dinner|lunch|hungry|eat|food)\b", 'nwr[amenity~"^(restaurant|fast_food|food_court)$"]', "restaurants"),
    (r"\b(cafes?|coffee|espresso|cappuccino)\b", 'nwr[amenity="cafe"]', "cafés"),
    (r"\b(pharmac(y|ies)|drugstore|medicine|chemist)\b", 'nwr[amenity="pharmacy"]', "pharmacies"),
    (r"\b(atms?|banks?|cash machine|withdraw)\b", 'nwr[amenity~"^(atm|bank)$"]', "banks and ATMs"),
    (r"\b(supermarkets?|grocer(y|ies)|grocery store)\b", 'nwr[shop~"^(supermarket|convenience|grocery)$"]', "supermarkets"),
    (r"\b(gas|fuel|petrol)\b", 'nwr[amenity="fuel"]', "fuel stations"),
    (r"\b(hospitals?|clinics?|doctors?|emergency|medical)\b", 'nwr[amenity~"^(hospital|clinic|doctors)$"]', "hospitals and clinics"),
    (r"\b(hotels?|hostels?|guest ?house|accommodation)\b", 'nwr[tourism~"^(hotel|hostel|guest_house|apartment)$"]', "hotels"),
    (r"\b(parking|car park)\b", 'nwr[amenity="parking"]', "parking"),
    (r"\b(gyms?|fitness|workout)\b", 'nwr[leisure="fitness_centre"]', "gyms"),
    (r"\b(post office|post offices|mail)\b", 'nwr[amenity="post_office"]', "post offices"),
]

GENERIC_FILTER = (
    '(nwr[shop](around:R,{lat},{lon});'
    'nwr[amenity~"^(restaurant|cafe|fast_food|pharmacy|bank|atm|fuel|hospital|post_office|marketplace)$"](around:R,{lat},{lon});)'
)

ENDPOINTS = [
    "https://overpass-api.de/api/interpreter",
    "https://overpass.kumi.systems/api/interpreter",
]


def _category(text: str):
    low = (text or "").lower()
    for rx, flt, label in CATEGORIES:
        if re.search(rx, low):
            return flt, label
    return None, "shops"


def _haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 6371000.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


def _fmt_dist(m: float) -> str:
    if m < 1000:
        return f"{int(round(m / 10.0) * 10)} m"
    return f"{m / 1000.0:.1f} km"


def _overpass(query: str, timeout: float = 20.0):
    data = urllib.parse.urlencode({"data": query}).encode("utf-8")
    last_err = None
    for url in ENDPOINTS:
        try:
            req = urllib.request.Request(
                url, data=data,
                headers={"User-Agent": UA, "Accept": "application/json",
                         "Content-Type": "application/x-www-form-urlencoded"},
            )
            with urllib.request.urlopen(req, timeout=timeout) as r:
                d = json.loads(r.read().decode("utf-8", "replace"))
            if isinstance(d, dict) and "elements" in d:
                return d
        except Exception as e:
            last_err = f"{type(e).__name__}: {e}"
    raise RuntimeError(last_err or "overpass failed")


def nearby(text: str = "", radius_m: int = 1200, max_items: int = 8) -> dict:
    """Find nearby shops/places for the query text. Returns spoken + card fields."""
    if not search.is_online():
        return {"ok": False, "offline": True, "error": "offline"}
    loc = location.get_location()
    if not loc:
        return {"ok": False, "offline": False, "error": "no location available"}
    lat, lon = loc["lat"], loc["lon"]
    flt, label = _category(text)

    items: list[dict] = []
    used_radius = radius_m
    try:
        for attempt_radius in (radius_m, 3000):
            used_radius = attempt_radius
            if flt:
                body = f'{flt}(around:{attempt_radius},{lat:.5f},{lon:.5f});'
                q = f"[out:json][timeout:15];({body});out center 60;"
            else:
                q = "[out:json][timeout:15];" + GENERIC_FILTER.replace("R", str(attempt_radius)).format(lat=f"{lat:.5f}", lon=f"{lon:.5f}") + "out center 60;"
            d = _overpass(q)
            seen = set()
            items = []
            for el in d.get("elements") or []:
                tags = el.get("tags") or {}
                name = (tags.get("name") or "").strip()
                if not name:
                    continue
                elat = el.get("lat") or (el.get("center") or {}).get("lat")
                elon = el.get("lon") or (el.get("center") or {}).get("lon")
                if elat is None or elon is None:
                    continue
                key = name.lower()
                if key in seen:
                    continue
                seen.add(key)
                dist = _haversine_m(lat, lon, float(elat), float(elon))
                cat = tags.get("shop") or tags.get("amenity") or tags.get("tourism") or tags.get("leisure") or "place"
                street = " ".join(x for x in (tags.get("addr:street"), tags.get("addr:housenumber")) if x)
                items.append({
                    "name": name, "category": cat.replace("_", " "),
                    "distance_m": round(dist), "distance": _fmt_dist(dist),
                    "address": street or None,
                })
            items.sort(key=lambda x: x["distance_m"])
            items = items[:max_items]
            if len(items) >= 3:
                break
    except Exception as e:
        return {"ok": False, "offline": False, "error": f"overpass: {e}"}

    if not items:
        return {
            "ok": True, "offline": False, "label": label, "radius_m": used_radius,
            "items": [], "location_source": loc.get("source"),
            "spoken": f"I couldn't find any {label} within {used_radius // 1000 if used_radius >= 1000 else 1} kilometers.",
            "card_title": f"Nearby {label}",
            "card_text": "Nothing found nearby.",
            "source": "openstreetmap",
        }

    top = items[:3]
    if len(top) == 1:
        spoken = f"The closest {label} is {top[0]['name']}, {top[0]['distance']} away."
    else:
        parts = [f"{it['name']} ({it['distance']})" for it in top]
        if len(parts) == 2:
            spoken = f"Closest {label}: {parts[0]} and {parts[1]}."
        else:
            spoken = f"Closest {label}: {parts[0]}, {parts[1]}, and {parts[2]}."

    lines = []
    for i, it in enumerate(items, 1):
        extra = f" · {it['address']}" if it.get("address") else ""
        lines.append(f"{i}. {it['name']} — {it['distance']} · {it['category']}{extra}")
    lines.append("Data © OpenStreetMap contributors")
    out = {
        "ok": True, "offline": False,
        "label": label, "radius_m": used_radius,
        "lat": lat, "lon": lon, "location_source": loc.get("source"),
        "items": items,
        "spoken": spoken,
        "card_title": f"Nearby {label}",
        "card_text": "\n".join(lines),
        "source": "openstreetmap",
    }
    return out


if __name__ == "__main__":
    q = " ".join(sys.argv[1:]) if len(sys.argv) > 1 else "nearby shops"
    print(json.dumps(nearby(q), indent=2, ensure_ascii=False))
