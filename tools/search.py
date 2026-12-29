#!/usr/bin/env python3
"""Web search + connectivity check for the AI companion (stdlib only).

Online sources (no API keys needed):
  1. DuckDuckGo HTML endpoint via POST (primary text results + snippets)
  2. Google News RSS (fallback / newsy queries)
  3. Wikipedia API (fallback + entity extract + thumbnail image)
  4. Bing Images HTML (optional image snippet for cards)

Offline: returns a clean structured fallback telling the caller/LLM there is
no internet so it answers from local knowledge.

CLI:
  python tools/search.py --check
  python tools/search.py "query" [--image]
"""
from __future__ import annotations

import html
import json
import re
import socket
import sys
import time
import urllib.parse
import urllib.request

UA = (
    "Mozilla/5.0 (Linux; Android 13; SM-G965F) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120.0 Mobile Safari/537.36"
)

_online_cache = {"t": 0.0, "v": False}
_CACHE_TTL = 8.0

_OPENER = urllib.request.build_opener()

_NEWS_RE = re.compile(
    r"\b(news|latest|headlines?|breaking|today'?s?|recent(ly)?|this (week|month|year)|update[sd]?|current events?)\b",
    re.I,
)


# ----------------------------------------------------------------------------
# Connectivity
# ----------------------------------------------------------------------------
def _tcp_ok(host: str, port: int, timeout: float) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def is_online(fresh: bool = False, timeout: float = 1.4) -> bool:
    """Fast connectivity check: TCP reachability + HTTPS HEAD, cached ~8 s."""
    now = time.time()
    if not fresh and _online_cache["t"] > 0 and now - _online_cache["t"] < _CACHE_TTL:
        return _online_cache["v"]
    ok = False
    if _tcp_ok("1.1.1.1", 443, timeout) or _tcp_ok("8.8.8.8", 443, timeout):
        for url in ("https://www.wikipedia.org/", "https://example.com/"):
            try:
                req = urllib.request.Request(url, method="HEAD", headers={"User-Agent": UA})
                with _OPENER.open(req, timeout=3.2) as r:
                    if 200 <= r.status < 400:
                        ok = True
                        break
            except Exception:
                continue
    _online_cache["t"] = now
    _online_cache["v"] = ok
    return ok


# ----------------------------------------------------------------------------
# HTTP / HTML helpers
# ----------------------------------------------------------------------------
def _http(url: str, data=None, headers=None, timeout: float = 10.0, max_bytes: int = 1_500_000):
    h = {
        "User-Agent": UA,
        "Accept-Language": "en-US,en;q=0.9",
        "Accept": "text/html,application/xhtml+xml,application/json,application/xml;q=0.9,*/*;q=0.8",
    }
    if headers:
        h.update(headers)
    if isinstance(data, dict):
        data = urllib.parse.urlencode(data).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers=h)
    with _OPENER.open(req, timeout=timeout) as r:
        raw = r.read(max_bytes)
        return r.status, r.geturl(), raw.decode("utf-8", errors="replace")


def _clean(s: str) -> str:
    s = html.unescape(s or "")  # feeds often double-escape tags (&lt;a href=...&gt;)
    s = re.sub(r"<script.*?</script>|<style.*?</style>", " ", s, flags=re.S | re.I)
    s = re.sub(r"<[^>]+>", " ", s)
    s = html.unescape(s)
    return re.sub(r"\s+", " ", s).strip()


def _cdata(s: str) -> str:
    s = s or ""
    m = re.search(r"<!\[CDATA\[(.*?)\]\]>", s, flags=re.S)
    if m:
        s = m.group(1)
    return s


# ----------------------------------------------------------------------------
# Engines
# ----------------------------------------------------------------------------
def _ddg_html(query: str, max_results: int):
    try:
        st, _, page = _http(
            "https://html.duckduckgo.com/html/",
            data={"q": query, "kl": "us-en"},
            headers={"Referer": "https://duckduckgo.com/"},
            timeout=12,
        )
    except Exception as e:
        return [], f"ddg error: {e}"
    if st != 200 or "result__a" not in page:
        return [], "ddg blocked or empty"
    links = re.findall(r'<a[^>]*class="result__a"[^>]*href="([^"]+)"[^>]*>(.*?)</a>', page, flags=re.S)
    snips = re.findall(r'<a[^>]*class="result__snippet"[^>]*>(.*?)</a>', page, flags=re.S)
    out = []
    for i, (href, title) in enumerate(links):
        m = re.search(r"uddg=([^&]+)", href)
        if m:
            href = urllib.parse.unquote(m.group(1))
        if href.startswith("//"):
            href = "https:" + href
        t = _clean(title)
        s = _clean(snips[i]) if i < len(snips) else ""
        if t:
            out.append({"title": t, "snippet": s[:260], "url": href})
        if len(out) >= max_results:
            break
    return out, ""


def _google_news(query: str, max_results: int):
    try:
        url = "https://news.google.com/rss/search?" + urllib.parse.urlencode(
            {"q": query, "hl": "en-US", "gl": "US", "ceid": "US:en"}
        )
        st, _, xml = _http(url, timeout=10)
    except Exception:
        return []
    items = re.findall(r"<item>(.*?)</item>", xml, flags=re.S)
    out = []
    for it in items:
        tm = re.search(r"<title>(.*?)</title>", it, flags=re.S)
        lm = re.search(r"<link>(.*?)</link>", it, flags=re.S)
        pm = re.search(r"<pubDate>(.*?)</pubDate>", it, flags=re.S)
        title = _clean(_cdata(tm.group(1))) if tm else ""
        link = _cdata(lm.group(1)).strip() if lm else ""
        pub = _clean(_cdata(pm.group(1))) if pm else ""
        # pubDate looks like "Mon, 28 Dec 2026 07:15:00 GMT" -> keep "2026-12-28 07:15 GMT"
        dm = re.search(r"(\d{1,2} \w{3} \d{4}) (\d{2}:\d{2})", pub)
        when = ""
        if dm:
            try:
                when = time.strftime("%Y-%m-%d %H:%M", time.strptime(dm.group(1), "%d %b %Y")) + " GMT"
            except Exception:
                when = dm.group(1)
        snippet = f"Published {when}" if when else ""
        if title:
            out.append({"title": title, "snippet": snippet, "url": link})
        if len(out) >= max_results:
            break
    return out


def _wikipedia(query: str, max_results: int):
    """Returns (results, image_url)."""
    try:
        url = "https://en.wikipedia.org/w/api.php?" + urllib.parse.urlencode(
            {
                "action": "query",
                "generator": "search",
                "gsrsearch": query,
                "gsrlimit": max_results,
                "prop": "extracts|pageimages",
                "exintro": 1,
                "explaintext": 1,
                "exchars": 650,
                "exlimit": max_results,
                "pithumbsize": 480,
                "format": "json",
            }
        )
        st, _, raw = _http(url, timeout=10)
        data = json.loads(raw)
    except Exception:
        return [], None
    pages = ((data or {}).get("query") or {}).get("pages") or {}
    ordered = sorted(pages.values(), key=lambda p: p.get("index", 999))
    out, image = [], None
    for p in ordered:
        title = p.get("title") or ""
        extract = _clean(p.get("extract") or "")[:260]
        thumb = ((p.get("thumbnail") or {}).get("source")) or None
        if thumb and not image:
            image = thumb
        if title:
            out.append(
                {
                    "title": title,
                    "snippet": extract,
                    "url": "https://en.wikipedia.org/wiki/" + urllib.parse.quote(title.replace(" ", "_")),
                }
            )
    return out, image


def _bing_image(query: str):
    try:
        url = "https://www.bing.com/images/search?" + urllib.parse.urlencode(
            {"q": query, "form": "HDRSC2", "first": 1}
        )
        st, _, page = _http(url, timeout=10)
    except Exception:
        return None
    urls = re.findall(r"murl&quot;:&quot;(https?://[^&\"]+?)&quot;", page)
    skip = ("dreamstime", "alamy", "shutterstock", "istockphoto", "123rf", "vecteezy", "depositphotos", "gettyimages")
    cands = []
    for u in urls:
        u = html.unescape(u)
        if re.search(r"\.(jpe?g|png|webp)(\?|$)", u, flags=re.I) and not any(d in u.lower() for d in skip):
            cands.append(u)
    if cands:
        return cands[min(1, len(cands) - 1)]  # 2nd often less tiny than the first thumbnail
    return html.unescape(urls[0]) if urls else None


# ----------------------------------------------------------------------------
# Public API
# ----------------------------------------------------------------------------
def web_search(query: str, max_results: int = 5, want_image: bool = False) -> dict:
    query = (query or "").strip()
    if not query:
        return {
            "online": is_online(), "offline": False, "query": query,
            "results": [], "image_url": None, "note": "Empty query.",
        }
    if not is_online():
        return {
            "online": False,
            "offline": True,
            "query": query,
            "results": [],
            "image_url": None,
            "source": "none",
            "note": "Device is offline. No web data available - answer from local knowledge and say you are offline.",
        }

    news_first = bool(_NEWS_RE.search(query))
    results: list[dict] = []
    source = ""
    if news_first:
        # For news-style questions Google News RSS has fresh headlines with dates;
        # DuckDuckGo's top hits tend to be generic hub pages.
        results = _google_news(query, max_results)
        if results:
            source = "google-news"
        ddg, _err = _ddg_html(query, max_results)
        seen = {r["title"] for r in results}
        for r in ddg:
            if len(results) >= max_results:
                break
            if r["title"] not in seen:
                results.append(r)
                seen.add(r["title"])
        if ddg:
            source = (source + "+duckduckgo") if source else "duckduckgo"
    else:
        results, _err = _ddg_html(query, max_results)
        if results:
            source = "duckduckgo"
        if len(results) < max_results:
            news = _google_news(query, max_results - len(results))
            seen = {r["title"] for r in results}
            for r in news:
                if r["title"] not in seen:
                    results.append(r)
            if news:
                source = (source + "+google-news") if source else "google-news"

    wiki_image = None

    if len(results) < max_results:
        wres, wimg = _wikipedia(query, max_results - len(results))
        if wimg:
            wiki_image = wimg
        seen = {r["url"] for r in results}
        for r in wres:
            if r["url"] not in seen:
                results.append(r)
        if wres:
            source = (source + "+wikipedia") if source else "wikipedia"

    if not results:
        # last resort: news RSS even for non-newsy queries
        results = _google_news(query, max_results)
        if results:
            source = "google-news"

    image_url = None
    if want_image and results:
        image_url = _bing_image(query) or wiki_image

    out = {
        "online": True,
        "offline": False,
        "query": query,
        "results": results[:max_results],
        "image_url": image_url,
        "source": source or "none",
        "note": "" if results else "No results found.",
    }
    return out


def format_for_llm(res: dict, max_results: int = 4) -> str:
    """Compact text form of a web_search() result to feed back to the LLM as a tool message."""
    if not res:
        return "Search failed."
    if res.get("offline"):
        return "OFFLINE: the device has no internet connection. Answer from your own knowledge and tell the user you are offline."
    lines = [f"Search results for: {res.get('query')!r} (source: {res.get('source', 'web')})"]
    for i, r in enumerate((res.get("results") or [])[:max_results], 1):
        snip = (r.get("snippet") or "").strip()
        # URLs are omitted on purpose: redirect links are long and would only add prompt tokens.
        lines.append(f"{i}. {r.get('title', '')} - {snip}" if snip else f"{i}. {r.get('title', '')}")
    if res.get("image_url"):
        lines.append(f"image_url: {res['image_url']}")
    if not res.get("results"):
        lines.append("No results found.")
    return "\n".join(lines)


def _cli(argv) -> int:
    if len(argv) < 2 or argv[1] in ("-h", "--help"):
        print(__doc__)
        return 1
    if argv[1] == "--check":
        online = is_online(fresh=True)
        print(json.dumps({"online": online}))
        return 0
    query = argv[1]
    want_image = "--image" in argv[2:]
    res = web_search(query, max_results=5, want_image=want_image)
    print(json.dumps(res, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(_cli(sys.argv))
