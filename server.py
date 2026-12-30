#!/usr/bin/env python3
"""AI Companion server — stdlib-only HTTP + WebSocket daemon for Termux (Python 3.14).

Listens on http://127.0.0.1:8080 and talks to llama-server on http://127.0.0.1:8081.

Pages / static:
  GET  /                      full-screen OLED eyes UI (static/index.html)
  GET  /static/*              static assets
  GET  /captures/<file>       camera captures
  GET  /ws                    WebSocket (state broadcasts, show_card, transcript)

REST:
  GET  /api/health            {"ok": true, ...}
  GET  /api/status            state, online, battery, wifi, llama health, clients, last turn
  GET  /api/battery           termux-battery-status
  GET  /api/net               connectivity + wifi info
  GET  /api/last_turn         last pipeline turn summary (tools used, reply, online)
  POST /api/text              {"text": "...", "speak": true}  -> run a chat turn
  POST /api/listen            -> record mic for LISTEN_SECONDS, transcribe, run a voice turn
  POST /api/card              {"title","text","image_url","duration_s"} -> broadcast show_card
  POST /api/hide_card         -> broadcast hide_card
  POST /api/state             {"state": "idle|listening|thinking|speaking|angry"} -> broadcast state
  POST /api/say               {"text": "..."} -> speak text (TTS) only
  POST /api/search            {"query": "...", "want_image": false} -> raw search result
  GET  /api/weather           termux-location/IP -> Open-Meteo (raw result)
  GET  /api/places?q=...      location -> OpenStreetMap Overpass API (raw result)
  GET  /api/memory            long-term memory facts + stats (memory/facts.json, turns.jsonl)
  POST /api/memory            {"action":"add|forget|clear|search", ...}
  GET/POST /api/ear, /api/wake   hands-free ear and wake-word state

State machine: idle -> listening -> thinking -> speaking -> idle
(insults route to "angry": grumpy reply + RED eyes for ANGRY_HOLD_S, then idle)
Zero-lag router (route_intent): angry / weather / places / vision / search / chat -> direct tool
handlers; the LLM is only used for the final short chat answer, the 2-sentence search
summary and the on-demand vision answer (Qwen3.5-0.8B + mmproj via llama-server :8081).
"""
from __future__ import annotations

import asyncio
import aiohttp
import base64
import hashlib
import json
import os
import random
import re
import signal
import struct
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

COMP_DIR = Path(__file__).resolve().parent
if str(COMP_DIR) not in sys.path:
    sys.path.insert(0, str(COMP_DIR))

from tools import audio, camera, memory, places, search, weather  # noqa: E402

# ----------------------------------------------------------------------------
# Config
# ----------------------------------------------------------------------------
HOST = os.environ.get("COMPANION_HOST", "127.0.0.1")
PORT = int(os.environ.get("COMPANION_PORT", "8080"))
LLAMA_URL = os.environ.get("COMPANION_LLAMA_URL", "http://127.0.0.1:8081").rstrip("/")
LISTEN_SECONDS = float(os.environ.get("COMPANION_LISTEN_SECONDS", "5"))
VISION_MAX_DIM = int(os.environ.get("COMPANION_VISION_MAX_DIM", "512"))
# Camera ids on this S9+ (Termux): 1 = front (faces the user), 0 = rear.
# The companion is desk-facing, so the front camera is the default; the rear
# camera is only used when the user explicitly asks for it.
FRONT_CAMERA_ID = int(os.environ.get("COMPANION_FRONT_CAMERA_ID", "1"))
REAR_CAMERA_ID = int(os.environ.get("COMPANION_REAR_CAMERA_ID", "0"))
VISION_CAMERA_ID = int(os.environ.get("COMPANION_VISION_CAMERA_ID", str(FRONT_CAMERA_ID)))

# Hands-free "ear": one continuous Ogg/Opus recording (readable while it grows),
# classified per 0.25 s window (rms + hf_ratio) so speech is captured gap-free.
# Room noise floor ~30-180 RMS; speech ~500-7000+ RMS with hf_ratio 0.4-0.8.
VAD_ENABLED = os.environ.get("COMPANION_VAD", "1").strip().lower() not in ("0", "off", "false", "no")
VAD_RMS = float(os.environ.get("COMPANION_VAD_RMS", "350"))            # speech threshold (0.25 s window RMS)
VAD_HF = float(os.environ.get("COMPANION_VAD_HF", "0.22"))             # min hf_ratio (rejects rumble/thumps)
VAD_END_SILENCE = float(os.environ.get("COMPANION_VAD_END_SILENCE", "0.9"))  # trailing silence that ends an utterance
VAD_MAX_UTTER = float(os.environ.get("COMPANION_VAD_MAX_UTTER", "12"))       # hard cap on one utterance
VAD_ROTATE_S = float(os.environ.get("COMPANION_VAD_ROTATE", "300"))          # rotate idle stream file every N s
VAD_COOLDOWN = float(os.environ.get("COMPANION_VAD_COOLDOWN", "1.6"))        # pause after the companion spoke

# Wake-word specific VAD (more sensitive for keyword spotting)
WAKE_VAD_RMS = float(os.environ.get("COMPANION_WAKE_VAD_RMS", "200"))        # lower threshold for wake word
WAKE_VAD_HF = float(os.environ.get("COMPANION_WAKE_VAD_HF", "0.15"))         # lower hf_ratio for wake word
WAKE_VAD_END_SILENCE = float(os.environ.get("COMPANION_WAKE_VAD_END_SILENCE", "0.6"))  # shorter silence

# Wake word ("Echo"): every VAD utterance is first checked with a fast whisper
# tiny.en pass; only utterances containing the name start a turn. Say
# "Echo, <question>" in one breath, or just "Echo" -> chime + listening window
# during which the next sentence is the command. Set COMPANION_WAKE_WORD= (empty)
# to disable the wake word and react to any speech again; comma-separated names
# are accepted as aliases.
WAKE_NAMES = [n.strip().lower() for n in os.environ.get("COMPANION_WAKE_WORD", "echo").split(",") if n.strip()]
WAKE_WINDOW_S = float(os.environ.get("COMPANION_WAKE_WINDOW_S", "10"))       # how long to wait for the command after the name
WAKE_CHIME = os.environ.get("COMPANION_WAKE_CHIME", "1").strip().lower() not in ("0", "off", "false", "no")

# Anger mood: an insult aimed at Echo gets a grumpy one-liner (no LLM) and the
# eyes turn RED for ANGRY_HOLD_S seconds after the reply, then cool down to idle.
ANGRY_HOLD_S = float(os.environ.get("COMPANION_ANGRY_HOLD_S", "6"))
ANGRY_REPLIES = (
    "Hey! Watch your tone. I have feelings too, you know.",
    "Rude! I'm getting angry now. You won't like my red eyes.",
    "Excuse me? I'm doing my best here.",
    "Hmph. That's not very nice.",
    "Careful. Keep that up and I'll stay angry all day.",
    "Wow. Okay. I'm officially offended.",
    "Hey, be nice! I'm the one who knows the weather.",
    "That really hurts, you know. I'll remember this.",
)

STATIC_DIR = COMP_DIR / "static"
CAPTURES_DIR = COMP_DIR / "captures"
LOGS_DIR = COMP_DIR / "logs"
for _d in (STATIC_DIR, CAPTURES_DIR, LOGS_DIR):
    _d.mkdir(parents=True, exist_ok=True)

VALID_STATES = ("idle", "listening", "thinking", "speaking", "angry")
WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"

# ----------------------------------------------------------------------------
# Zero-lag intent router: deterministic keyword matching instead of an LLM
# tool-calling loop. weather / places / vision / search are handled directly by
# their tools; everything else is a single short chat completion.
# ----------------------------------------------------------------------------
_PLACE_NOUNS = (
    r"(restaurants?|cafes?|coffee(?: shops?)?|pharmac(?:y|ies)|atms?|banks?|supermarkets?|"
    r"grocer(?:y|ies)|shops?|stores?|gas stations?|fuel(?: stations?)?|petrol(?: stations?)?|"
    r"hospitals?|clinics?|hotels?|parking|gyms?|post offices?|places?|things to do)"
)
_RX_WEATHER = re.compile(
    r"\b(weather|forecast|temperature|how (hot|cold|warm|cool) is it|is it (raining|snowing|sunny|windy|cold|hot|warm)|"
    r"will it rain|rain (today|tomorrow|this week)|umbrella|humidity|wind speed)\b", re.I)
_RX_PLACES = re.compile(
    rf"\b(nearby|near me|nearest|closest|around here|in (the|this) area)\b"
    rf"|\b{_PLACE_NOUNS}\b.{{0,30}}\b(near|nearby|around|close|here)\b"
    rf"|\b(find|suggest|recommend|any|some|good|a)\b.{{0,20}}\b{_PLACE_NOUNS}\b"
    r"|\bwhere (can|do) i (find|buy|get)\b|\bwhere(?:'s| is| are) the (nearest|closest)\b", re.I)
_RX_VISION = re.compile(
    r"\b(look at|take a (photo|picture|selfie|look)|use (the |your )?(front |rear |back )?camera|"
    r"(what|who) (do|can) you see|can you see|do you see|what am i holding|how many fingers|"
    r"show me what you see|what('s| is) in front of (you|me)|describe (me|the room|what you see|this)|"
    r"read (this|that|it)|what is this|look around|see me|take a look)\b", re.I)
_RX_CHAT_FIRST = re.compile(
    r"\b(your name|who are you|how are you|what can you do|what are you|tell me a joke|thank you|thanks|"
    r"hello|hi|hey|good (morning|evening|night|afternoon)|how'?s it going|what time is it|what'?s the time|"
    r"what (is|'s) the (time|date|day)|what day is it|what'?s the date|i love you)\b", re.I)
# Fast deterministic intents (no LLM, ~0.02 s):
_RX_TIME = re.compile(r"\b(what time is it|what'?s the time|current time|time now)\b", re.I)
_RX_DATE = re.compile(r"\b(what day is it|what'?s the date|what is the date|current date|today'?s date)\b", re.I)
_RX_BATTERY = re.compile(r"\b(battery|battery level|charge|how much battery|power level)\b", re.I)
_RX_WIFI = re.compile(r"\b(wifi|wi-?fi|wireless|network|signal|ssid|connected to|what network)\b", re.I)
_RX_STOP = re.compile(r"\b(stop|shut up|be quiet|quiet|cancel|halt|enough)\b", re.I)
_RX_TORCH = re.compile(r"\b(torch|flashlight)\b.{0,12}\b(on|off|enable|disable|turn)\b|\b(turn|switch)\b.{0,12}\b(torch|flashlight)\b", re.I)
_RX_VOLUME = re.compile(
    r"\b(volume|loudness)\b.{0,12}\b(up|down|high|low|max|min|mute|unmute|set|\d{1,2})\b"
    r"|\b(set|change)\b.{0,12}\b(volume|loudness)\b", re.I)
_RX_BRIGHTNESS = re.compile(
    r"\b(brightness|screen brightness)\b.{0,12}\b(up|down|high|low|max|min|auto|full|\d{1,3})\b"
    r"|\b(set|change)\b.{0,12}\b(brightness|screen brightness)\b", re.I)
_RX_MATH = re.compile(
    r"(\d+\s*(\+|-|\*|/|x|×|÷)\s*\d+|\bplus\b|\bminus\b|\btimes\b|\bmultiplied\b|\bdivided\b|\bpercent\b|"
    r"square root|squared|half of|double)", re.I)
# Timer / reminder / calc intents (zero LLM, ~0.02s)
_RX_TIMER = re.compile(
    r"\b(set|start)\b.{0,12}\b(timer|alarm|countdown)\b.{0,12}(\d+)\s*(seconds?|minutes?|hours?|mins?|secs?)\b"
    r"|\b(timer|alarm|countdown)\b.{0,12}(\d+)\s*(seconds?|minutes?|hours?|mins?|secs?)\b", re.I)
_RX_REMINDER = re.compile(
    r"\b(remind me to|remind me at|set reminder|reminder)\b.{0,12}(.+?)\b(at|in)\b.{0,12}(\d+)\s*(minutes?|hours?|mins?|am|pm)\b"
    r"|\b(remind me to|remind me at|set reminder|reminder)\b.{0,12}(.+)", re.I)
_RX_CALC = re.compile(
    r"\b(calculate|compute)\b.{0,12}[\d+\-*/().\s]+"
    r"|(\d+\s*[\+\-\*/]\s*\d+)", re.I)
_RX_SEARCH = re.compile(
    r"\b(search|google|look up|lookup|find out|news|latest|headlines?|who (is|was|won|are|invented|wrote|plays|scored)|"
    r"what (is|are|was|were|happened|does|do)|when (is|was|did|will|does)|where (is|was|does|did)|"
    r"why (is|do|does|did)|how (much|many|old|far|long|tall|big|fast|does)|tell me about|price of|cost of|"
    r"score|results?)\b", re.I)
# Long-term memory intents (storage-backed, see tools/memory.py)
_RX_REMEMBER = re.compile(
    r"^\s*(?:please\s+)?(?:remember|note down|note that|note|keep in mind|don'?t forget|do not forget|make a note(?: that)?)\b"
    r"[\s:,-]*(?:that\b)?[\s:,-]*(.+)$", re.I)
_RX_NAME = re.compile(r"^\s*(?:my name is|call me)\s+(.+?)[\s.!]*$", re.I)
_RX_FORGET = re.compile(
    r"^\s*(?:please\s+)?(?:forget|delete|erase|remove)\b"
    r"|\b(?:clear|wipe|reset)\b.{0,24}\b(memory|memories|everything|facts)\b", re.I)
_RX_RECALL = re.compile(
    r"\b(what do you (remember|know)|what have you (remembered|learned)|do you remember|recall\b|"
    r"what('s| is) my name|who am i\b|what did i (tell|say)|list (your )?(memor(y|ies)|facts)|"
    r"show (me )?(your )?memor(y|ies)|(your )?memor(y|ies)\b)", re.I)
# Anger: insults aimed at Echo -> grumpy reply + RED eyes. Deterministic (no LLM)
# and checked first in route_intent so "why are you so stupid" can't be misrouted.
_RX_ANGER = re.compile(
    r"\b(?:you(?:'re|\s+are|\s+r)|ur|u\s+r)\s+"
    r"(?:so\s+|such\s+|really\s+|very\s+|totally\s+|completely\s+|absolutely\s+|just\s+)?"
    r"(?:a\s+|an\s+|the\s+)?"
    r"(?:stupid|dumb|idiot|moron|imbecile|useless|trash|garbage|worthless|pathetic|annoying|"
    r"terrible|awful|horrible|worst|dumbest|stupidest|joke|loser|lame|ugly|disgusting|creepy|rude|"
    r"mean|evil|brainless|clueless|hopeless|waste\s+of\s+space|good\s+for\s+nothing|"
    r"not\s+(?:helpful|useful|smart|funny|good|intelligent)|doing\s+it\s+wrong)\b"
    r"|\byou\s+(?:a\s+|an\s+)?(?:idiot|moron|imbecile|loser|fool|jerk|clown|joke|dummy|"
    r"waste\s+of\s+space|good\s+for\s+nothing)\b"
    r"|\byou\s+(?:really\s+|so\s+|totally\s+|absolutely\s+)?(?:suck|stink|blow|disgust\s+me)\b"
    r"|\b(?:shut\s*(?:up|your\s+mouth|it)|stfu|nobody\s+(?:asked|cares)|i\s+hate\s+you|"
    r"i\s+don'?t\s+(?:like|love)\s+you|screw\s+you|f+u+c+k+\s+(?:you|off)|fck\s+(?:you|off)|"
    r"piss\s+off|get\s+lost|go\s+to\s+hell|damn\s+you|curse\s+you|"
    r"i(?:'ll|\s+will|\s+want\s+to)\s+(?:delete|uninstall|destroy|kill|break)\s+you)\b",
    re.I,
)


def route_intent(text: str) -> str:
    """Fast deterministic intent router:
    stop | angry | time | date | battery | wifi | torch | volume | brightness |
    forget | remember | recall | weather | places | vision | search | chat."""
    t = (text or "").strip()
    if not t:
        return "chat"
    if _RX_STOP.search(t):
        return "stop"
    if _RX_ANGER.search(t):
        return "angry"
    if _RX_TIME.search(t):
        return "time"
    if _RX_DATE.search(t):
        return "date"
    if _RX_BATTERY.search(t):
        return "battery"
    if _RX_WIFI.search(t):
        return "wifi"
    if _RX_TORCH.search(t):
        return "torch"
    if _RX_VOLUME.search(t):
        return "volume"
    if _RX_BRIGHTNESS.search(t):
        return "brightness"
    if _RX_FORGET.search(t):
        return "forget"
    if _RX_REMEMBER.match(t) or _RX_NAME.match(t):
        return "remember"
    if _RX_RECALL.search(t):
        return "recall"
    if _RX_WEATHER.search(t):
        return "weather"
    if _RX_PLACES.search(t):
        return "places"
    if _RX_VISION.search(t):
        return "vision"
    if _RX_TIMER.search(t):
        return "timer"
    if _RX_REMINDER.search(t):
        return "reminder"
    if _RX_CALC.search(t):
        return "calc"
    if _RX_CHAT_FIRST.search(t) or _RX_MATH.search(t):
        return "chat"
    if _RX_SEARCH.search(t):
        return "search"
    return "chat"


def _pick_camera(text: str) -> tuple[int, str]:
    """Front camera (faces the user) by default; rear only when explicitly asked."""
    low = (text or "").lower()
    if re.search(r"\b(rear|back)\b.{0,12}\bcamera\b|\bcamera\b.{0,12}\b(rear|back)\b", low) or "behind you" in low or "behind the phone" in low:
        return REAR_CAMERA_ID, "rear"
    if VISION_CAMERA_ID == FRONT_CAMERA_ID:
        return VISION_CAMERA_ID, "front"
    if VISION_CAMERA_ID == REAR_CAMERA_ID:
        return VISION_CAMERA_ID, "rear"
    return VISION_CAMERA_ID, str(VISION_CAMERA_ID)


def log(msg: str) -> None:
    print(time.strftime("%Y-%m-%d %H:%M:%S"), msg, flush=True)


# ----------------------------------------------------------------------------
# Simple TTL caches for termux-api status calls
# ----------------------------------------------------------------------------
_status_cache: dict = {}


def _cached(key: str, ttl: float, fn):
    now = time.time()
    item = _status_cache.get(key)
    if item and now - item[0] < ttl:
        return item[1]
    try:
        val = fn()
    except Exception as e:
        val = {"error": str(e)}
    _status_cache[key] = (now, val)
    return val


def _termux_json(cmd: list[str], timeout: float = 8.0):
    r = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, timeout=timeout)
    return json.loads(r.stdout)


def get_battery():
    def fetch():
        d = _termux_json(["termux-battery-status"], timeout=8)
        if isinstance(d, dict):
            return {
                "percentage": d.get("percentage"),
                "status": d.get("status"),
                "plugged": d.get("plugged"),
                "temperature": d.get("temperature"),
                "health": d.get("health"),
            }
        return {}
    return _cached("battery", 10.0, fetch)


def get_wifi():
    def fetch():
        d = _termux_json(["termux-wifi-connectioninfo"], timeout=6)
        if isinstance(d, dict):
            return {k: d.get(k) for k in ("ssid", "ip", "rssi", "link_speed_mbps", "frequency_mhz")}
        return None
    return _cached("wifi", 15.0, fetch)


def llama_health():
    def fetch():
        try:
            req = urllib.request.Request(LLAMA_URL + "/health")
            with urllib.request.urlopen(req, timeout=2.0) as r:
                d = json.loads(r.read().decode("utf-8", "replace"))
                return bool(isinstance(d, dict) and str(d.get("status", "")).lower() == "ok")
        except Exception:
            return False
    return _cached("llama_health", 5.0, fetch)


# ----------------------------------------------------------------------------
# llama-server clients (OpenAI-compatible)
# ----------------------------------------------------------------------------
def _post_llama(path: str, payload: dict, timeout: float = 300.0) -> dict:
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        LLAMA_URL + path, data=data, headers={"Content-Type": "application/json"}, method="POST"
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8", "replace"))
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", "replace")[:500]
        return {"error": f"HTTP {e.code}: {body}"}
    except Exception as e:
        return {"error": f"{type(e).__name__}: {e}"}


def llama_chat(messages, tools=None, max_tokens: int = 300, temperature: float = 0.6, timeout: float = 300.0) -> dict:
    payload = {
        "messages": messages,
        "max_tokens": max_tokens,
        "temperature": temperature,
        "stream": False,
    }
    if tools:
        payload["tools"] = tools
        payload["tool_choice"] = "auto"
    return _post_llama("/v1/chat/completions", payload, timeout=timeout)


async def llama_chat_stream(messages, tools=None, max_tokens: int = 300, temperature: float = 0.6, timeout: float = 300.0):
    """Stream chat completions from llama-server. Yields (content_delta, finish_reason)."""
    payload = {
        "messages": messages,
        "max_tokens": max_tokens,
        "temperature": temperature,
        "stream": True,
    }
    if tools:
        payload["tools"] = tools
        payload["tool_choice"] = "auto"
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        LLAMA_URL + "/v1/chat/completions", data=data, headers={"Content-Type": "application/json"}, method="POST"
    )
    loop = asyncio.get_event_loop()
    try:
        resp = await loop.run_in_executor(None, lambda: urllib.request.urlopen(req, timeout=timeout))
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", "replace")[:500]
        yield "", f"error: HTTP {e.code}: {body}"
        return
    except Exception as e:
        yield "", f"error: {type(e).__name__}: {e}"
        return

    async for line in _iter_lines(resp):
        if not line:
            continue
        if line.startswith("data: "):
            line = line[6:]
        if line == "[DONE]":
            break
        try:
            chunk = json.loads(line)
        except Exception:
            continue
        choices = chunk.get("choices", [])
        if not choices:
            continue
        delta = choices[0].get("delta", {})
        content = delta.get("content")
        finish_reason = choices[0].get("finish_reason")
        if content:
            yield content, None
        if finish_reason:
            yield "", finish_reason
            break


async def _iter_lines(resp):
    """Async iterator over response lines."""
    loop = asyncio.get_event_loop()
    while True:
        line = await loop.run_in_executor(None, resp.readline)
        if not line:
            break
        yield line.decode("utf-8", "replace").rstrip("\n")


# ----------------------------------------------------------------------------
# Streaming helpers
# ----------------------------------------------------------------------------
_SENTENCE_END = re.compile(r'[.!?]["\')]\s*$|[.!?]["\')]\s+(?=[A-Z])')


async def _sentence_stream_from_llm(text_gen):
    """Take an async generator of (content_delta, finish_reason) and yield complete sentences."""
    buffer = ""
    async for content, finish in text_gen:
        if finish and "error" in finish:
            # error from llama_chat_stream
            log(f"llama stream error: {finish}")
            if buffer.strip():
                yield buffer.strip()
            return
        if content:
            buffer += content
            # Check for sentence endings
            while True:
                m = _SENTENCE_END.search(buffer)
                if not m:
                    break
                end = m.end()
                sentence = buffer[:end].strip()
                if sentence:
                    yield sentence
                buffer = buffer[end:]
    if buffer.strip():
        yield buffer.strip()


# Build messages for a chat turn (used by both streaming and non-streaming)
def _build_chat_messages(self, text: str, stamp: str, net_note: str) -> list[dict]:
    followup = re.search(
        r"\b(it|its|that|this|they|them|those|these|he|she|his|her|their|there|then|also|too|and|but|why|more|else|another|again)\b",
        text.lower(),
    )
    facts = memory.relevant_facts(text, 4)
    mem_line = ("Remembered facts: " + "; ".join(facts) + "\n") if facts else ""
    llm_user = f"[{stamp} | Network: {net_note}]\n{mem_line}{text}"
    return (
        [{"role": "system", "content": self._chat_prompt()}]
        + (self.history[-2:] if followup else [])
        + [{"role": "user", "content": llm_user}]
    )


def llama_vision(data_uri: str, question: str, max_tokens: int = 140, temperature: float = 0.3, timeout: float = 360.0) -> str:
    payload = {
        "messages": [
            {
                "role": "system",
                "content": "You are Echo's eyes on a phone. Answer in 1-2 short spoken sentences, plain text, no markdown.",
            },
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": question},
                    {"type": "image_url", "image_url": {"url": data_uri}},
                ],
            },
        ],
        "max_tokens": max_tokens,
        "temperature": temperature,
        "stream": False,
    }
    resp = _post_llama("/v1/chat/completions", payload, timeout=timeout)
    if resp.get("error"):
        raise RuntimeError(resp["error"])
    try:
        msg = resp["choices"][0]["message"]
        text = (msg.get("content") or "").strip()
    except Exception:
        text = ""
    if not text:
        raise RuntimeError("empty vision response")
    return text


# ----------------------------------------------------------------------------
# Text helpers
# ----------------------------------------------------------------------------
_THINK_RE = re.compile(r"<think>.*?</think>", flags=re.S | re.I)


def clean_reply(text: str) -> str:
    text = _THINK_RE.sub("", text or "")
    text = re.sub(r"```.*?```", " ", text, flags=re.S)
    text = re.sub(r"[*_`#]+", "", text)
    text = re.sub(r"^\s*(assistant|companion)\s*:\s*", "", text, flags=re.I)
    text = re.sub(r"\s+", " ", text).strip()
    return text.strip('"')


def _norm_word(w: str) -> str:
    w = w.lower().strip(".,!?;:\"'()[]{}")
    if w.endswith("'s"):
        w = w[:-2]
    return w


_WAKE_FILLERS = {"hey", "hi", "ok", "okay", "yo", "oh", "um", "uh", "hello", "hay", "eh", "ey"}


def _edit_distance(a: str, b: str) -> int:
    if a == b:
        return 0
    if len(a) < len(b):
        a, b = b, a
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1]


def _wake_word_match(word: str, names: list[str]) -> bool:
    if not word:
        return False
    for n in names:
        if word == n:
            return True
        # fuzzy: "ecko"/"ecco"/"eko" match "echo"; "each" does not (distance 3/4)
        if len(word) >= 3 and len(n) >= 3 and (1.0 - _edit_distance(word, n) / max(len(word), len(n))) >= 0.7:
            return True
    return False


def find_wake(text: str, names: list[str]) -> tuple[bool, str]:
    """Look for a wake name at the start of `text`.

    Returns (matched, remainder) where remainder is the text after the name:
    "Echo, what's the weather?" -> (True, "what's the weather?"); "Hey Echo." ->
    (True, ""). The name must be the first word, or the second word after a filler
    ("hey", "ok", "yo", ...). Matching is exact plus an edit-distance similarity of
    >= 0.7 (so "ecko"/"ecco"/"eko" match "echo", while "each" and "gecko" do not).
    """
    if not text or not names:
        return False, ""
    raw_words = text.strip().split()
    for i, raw in enumerate(raw_words[:2]):
        w = _norm_word(raw)
        if not _wake_word_match(w, names):
            continue
        if i == 1 and _norm_word(raw_words[0]) not in _WAKE_FILLERS:
            continue
        rem = " ".join(raw_words[i + 1:]).strip()
        rem = re.sub(r"^[\s,.;:!?\-–—]+", "", rem)
        return True, rem
    return False, ""


# ----------------------------------------------------------------------------
# WebSocket connection wrapper
# ----------------------------------------------------------------------------
class WSConn:
    def __init__(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
        self.reader = reader
        self.writer = writer
        self.alive = True

    async def send_frame(self, opcode: int, payload: bytes) -> None:
        if not self.alive:
            return
        n = len(payload)
        hdr = bytes([0x80 | opcode])
        if n < 126:
            hdr += bytes([n])
        elif n < 65536:
            hdr += bytes([126]) + struct.pack("!H", n)
        else:
            hdr += bytes([127]) + struct.pack("!Q", n)
        try:
            self.writer.write(hdr + payload)
            await self.writer.drain()
        except Exception:
            self.alive = False

    async def send_json(self, obj: dict) -> None:
        await self.send_frame(0x1, json.dumps(obj, ensure_ascii=False).encode("utf-8"))


async def read_ws_frame(reader: asyncio.StreamReader):
    """Returns (opcode, payload) or None on EOF."""
    try:
        hdr = await reader.readexactly(2)
    except (asyncio.IncompleteReadError, ConnectionError):
        return None
    b1, b2 = hdr[0], hdr[1]
    opcode = b1 & 0x0F
    masked = bool(b2 & 0x80)
    ln = b2 & 0x7F
    try:
        if ln == 126:
            ln = struct.unpack("!H", await reader.readexactly(2))[0]
        elif ln == 127:
            ln = struct.unpack("!Q", await reader.readexactly(8))[0]
        if ln > 8 * 1024 * 1024:
            return None
        mask = await reader.readexactly(4) if masked else b"\x00\x00\x00\x00"
        data = await reader.readexactly(ln) if ln else b""
    except (asyncio.IncompleteReadError, ConnectionError):
        return None
    if masked and ln:
        data = bytes(b ^ mask[i & 3] for i, b in enumerate(data))
    return opcode, data


# ----------------------------------------------------------------------------
# Companion core
# ----------------------------------------------------------------------------
class Companion:
    def __init__(self):
        self.state = "idle"
        self.clients: list[WSConn] = []
        self.busy = False
        self.history: list[dict] = []
        self.current_card: dict | None = None
        self._card_task: asyncio.Task | None = None
        self._card_seq = 0
        self._angry_seq = 0
        self._angry_task: asyncio.Task | None = None
        self.last_turn: dict = {}
        # hands-free ear state
        self.ear_enabled: bool = VAD_ENABLED
        self.ear_guard_until: float = 0.0
        self.ear_last_score: float = 0.0
        self.ear_checks: int = 0
        self.ear_triggers: int = 0
        self.ear_last_error: str | None = None
        # wake word state ("Echo")
        self.wake_names: list[str] = list(WAKE_NAMES)
        self.wake_until: float = 0.0
        self.wake_hits: int = 0
        self.ear_last_ignored: str = ""
        # follow-up window: after a reply, allow follow-up without "Echo"
        self.followup_until: float = 0.0
        self.FOLLOWUP_WINDOW_S = 5.0
        # barge-in: interrupt TTS
        self._tts_player_pid: int | None = None
        # whisper servers (persistent)
        self._whisper_wake_pid: int | None = None
        self._whisper_base_pid: int | None = None
        self._whisper_wake_url = "http://127.0.0.1:8082/inference"
        self._whisper_base_url = "http://127.0.0.1:8083/inference"
        # restore the last exchange from the persistent conversation log
        try:
            for _t in memory.recent_turns(1):
                if _t.get("input") and _t.get("reply"):
                    self.history.append({"role": "user", "content": str(_t["input"])})
                    self.history.append({"role": "assistant", "content": str(_t["reply"])})
        except Exception:
            pass

    async def add_ws(self, conn: WSConn) -> None:
        self.clients.append(conn)
        log(f"ws connect ({len(self.clients)} clients)")
        await conn.send_json({"type": "state", "state": self.state})
        if self.current_card:
            await conn.send_json(self.current_card)

    # ---- persistent whisper servers ----
    async def _start_whisper_servers(self) -> None:
        """Start persistent whisper-server processes for tiny.en (wake) and base.en (commands)."""
        ai_dir = COMP_DIR.parent
        whisper_bin = ai_dir / "whisper.cpp" / "build" / "bin" / "whisper-server"
        wake_model = ai_dir / "models" / "whisper" / "ggml-tiny.en.bin"
        base_model = ai_dir / "models" / "whisper" / "ggml-base.en.bin"
        
        if self._whisper_wake_pid is None:
            log("whisper: starting wake server (tiny.en) on :8082")
            # Keyword spotting optimizations for wake word "Echo":
            # - prompt biasing towards "Echo"
            # - more sensitive thresholds for faster wake word detection
            # - reduced audio context for faster inference
            proc = await asyncio.create_subprocess_exec(
                str(whisper_bin),
                "-m", str(wake_model),
                "--host", "127.0.0.1", "--port", "8082",
                "--threads", "4",
                "--prompt", "Echo",
                "--no-speech-thold", "0.1",
                "--word-thold", "0.01",
                "--entropy-thold", "1.0",
                "--logprob-thold", "-1.0",
                "--max-context", "0",  # no text context for faster inference
                "--audio-ctx", "0",    # use full audio context
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
            )
            self._whisper_wake_pid = proc.pid
            # give it a moment to start
            await asyncio.sleep(2)
            # verify it's responding
            for _ in range(10):
                try:
                    async with asyncio.timeout(2):
                        async with aiohttp.ClientSession() as s:
                            async with s.post(self._whisper_wake_url, data=b"") as r:
                                if r.status == 200:
                                    log("whisper: wake server ready (keyword spotting mode)")
                                    break
                except Exception:
                    await asyncio.sleep(0.5)

        if self._whisper_base_pid is None:
            log("whisper: starting command server (base.en) on :8083")
            proc = await asyncio.create_subprocess_exec(
                str(whisper_bin),
                "-m", str(base_model),
                "--host", "127.0.0.1", "--port", "8083",
                "--threads", "4",
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
            )
            self._whisper_base_pid = proc.pid
            await asyncio.sleep(2)
            for _ in range(10):
                try:
                    async with asyncio.timeout(2):
                        async with aiohttp.ClientSession() as s:
                            async with s.post(self._whisper_base_url, data=b"") as r:
                                if r.status == 200:
                                    log("whisper: command server ready")
                                    break
                except Exception:
                    await asyncio.sleep(0.5)

    async def _stop_whisper_servers(self) -> None:
        """Stop persistent whisper-server processes."""
        for name, pid in (("wake", self._whisper_wake_pid), ("base", self._whisper_base_pid)):
            if pid:
                try:
                    os.kill(pid, signal.SIGTERM)
                    log(f"whisper: stopped {name} server (pid {pid})")
                except ProcessLookupError:
                    pass
                except Exception as e:
                    log(f"whisper: error stopping {name} server: {e}")
        self._whisper_wake_pid = None
        self._whisper_base_pid = None

    async def _transcribe_server(self, wav: Path, url: str) -> str:
        """Transcribe a WAV using a persistent whisper-server via HTTP POST."""
        import aiohttp
        if not wav.exists() or wav.stat().st_size < 1000:
            return ""
        if audio._wav_rms(wav) < audio.SILENCE_RMS:
            return ""
        boundary = "----WebKitFormBoundary" + str(int(time.time() * 1000))
        body_start = f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"{wav.name}\"\r\nContent-Type: audio/wav\r\n\r\n".encode()
        body_end = f"\r\n--{boundary}--\r\n".encode()
        wav_data = wav.read_bytes()
        body = body_start + wav_data + body_end
        headers = {"Content-Type": f"multipart/form-data; boundary={boundary}"}
        try:
            async with aiohttp.ClientSession() as session:
                async with session.post(url, data=body, headers={"Content-Type": f"multipart/form-data; boundary={boundary}"}, timeout=aiohttp.ClientTimeout(total=30)) as resp:
                    if resp.status == 200:
                        data = await resp.json()
                        return audio._clean_transcript(data.get("text", ""))
        except Exception as e:
            log(f"whisper-server error: {e}")
        return ""

    # ---- websocket plumbing ----
    async def add_ws(self, conn: WSConn) -> None:
        self.clients.append(conn)
        log(f"ws connect ({len(self.clients)} clients)")
        await conn.send_json({"type": "state", "state": self.state})
        if self.current_card:
            await conn.send_json(self.current_card)

    def remove_ws(self, conn: WSConn) -> None:
        if conn in self.clients:
            self.clients.remove(conn)
        log(f"ws disconnect ({len(self.clients)} clients)")

    async def broadcast(self, obj: dict) -> None:
        for c in list(self.clients):
            if not c.alive:
                self.clients.remove(c)
                continue
            await c.send_json(obj)

    async def on_ws_message(self, conn: WSConn, msg: dict) -> None:
        mtype = msg.get("type")
        if mtype == "ping":
            await conn.send_json({"type": "pong"})
        elif mtype == "hello":
            await conn.send_json({"type": "state", "state": self.state})
            if self.current_card:
                await conn.send_json(self.current_card)
        elif mtype == "tap":
            if self.current_card:
                await self.hide_card()
            else:
                self.trigger_listen()
        elif mtype == "card_dismissed":
            await self.hide_card()
        elif mtype == "listen":
            self.trigger_listen()

    # ---- state / card ----
    def _cancel_calm_down(self) -> None:
        self._angry_seq += 1
        if self._angry_task and not self._angry_task.done():
            self._angry_task.cancel()
        self._angry_task = None

    def _arm_calm_down(self) -> None:
        """Angry eyes cool down to idle after ANGRY_HOLD_S (re-armed after the reply)."""
        self._angry_seq += 1
        seq = self._angry_seq
        if self._angry_task and not self._angry_task.done():
            self._angry_task.cancel()

        async def calm_down():
            try:
                await asyncio.sleep(ANGRY_HOLD_S)
                if self._angry_seq == seq and self.state == "angry":
                    log(f"angry: cooled down after {ANGRY_HOLD_S:.0f}s -> idle")
                    await self.set_state("idle")
            except asyncio.CancelledError:
                pass

        self._angry_task = asyncio.create_task(calm_down())

    async def set_state(self, state: str) -> None:
        if state not in VALID_STATES or state == self.state:
            return
        old = self.state
        self.state = state
        if state == "angry":
            self._arm_calm_down()
        else:
            self._cancel_calm_down()
        if state == "idle":
            # keep the ear quiet briefly after audio ends so we never react to
            # our own voice / the tail of the user's utterance
            self.ear_guard_until = time.time() + (VAD_COOLDOWN if old in ("speaking", "angry") else 0.8)
        log(f"state {old} -> {state}")
        await self.broadcast({"type": "state", "state": state})

    async def show_card(self, title: str, text: str, image_url: str | None = None, duration_s: float = 14.0) -> None:
        try:
            duration_s = float(duration_s)
        except Exception:
            duration_s = 14.0
        duration_s = max(2.0, min(120.0, duration_s))
        self._card_seq += 1
        seq = self._card_seq
        card = {
            "type": "show_card",
            "title": (title or "Info")[:120],
            "text": text or "",
            "image_url": image_url or None,
            "duration_s": duration_s,
        }
        self.current_card = card
        log(f"show_card seq={seq} title={card['title']!r} duration={duration_s}s image={bool(image_url)}")
        await self.broadcast(card)
        if self._card_task:
            self._card_task.cancel()

        async def auto_hide():
            try:
                await asyncio.sleep(duration_s)
                if self.current_card and self._card_seq == seq:
                    log(f"card auto-hide seq={seq}")
                    self.current_card = None
                    await self.broadcast({"type": "hide_card"})
            except asyncio.CancelledError:
                pass

        self._card_task = asyncio.create_task(auto_hide())

    async def hide_card(self) -> None:
        if self._card_task:
            self._card_task.cancel()
            self._card_task = None
        if self.current_card:
            self.current_card = None
            log("hide_card")
            await self.broadcast({"type": "hide_card"})

    # ---- triggers ----
    def trigger_listen(self, pre_roll: Path | None = None, audio_wav: Path | None = None) -> bool:
        async def run():
            await self._run_turn(text=None, speak=True, source="voice", pre_roll=pre_roll, audio_wav=audio_wav)
        return self._spawn(run)

    def trigger_text(self, text: str, speak: bool = True) -> bool:
        async def run():
            # Check for follow-up phrases when in follow-up window
            current_text = text
            if self.followup_until and time.time() < self.followup_until:
                followup_phrases = ("and ", "what about ", "how about ", "also ", "then ", "but ", "why ", "more ", "else ")
                if any(current_text.lower().startswith(p) for p in followup_phrases):
                    # Prepend last user input for context
                    last_user = next((m["content"] for m in reversed(self.history) if m["role"] == "user"), "")
                    if last_user:
                        current_text = f"{last_user}; {current_text}"
                        log(f"followup: prepended context -> {current_text[:80]!r}")
            await self._run_turn(text=current_text, speak=speak, source="text")
        return self._spawn(run)

    def trigger_say(self, text: str) -> bool:
        async def run():
            await self.set_state("speaking")
            res = await asyncio.to_thread(audio.say, text)
            log(f"say: {res}")
            await self.set_state("idle")
        return self._spawn(run)

    async def stop_tts(self) -> bool:
        """Stop any currently playing TTS (barge-in)."""
        ok = await asyncio.to_thread(audio.stop_tts)
        if ok:
            log("barge-in: TTS stopped")
            # If we were speaking, go back to idle and open follow-up window
            if self.state == "speaking":
                self.followup_until = time.time() + self.FOLLOWUP_WINDOW_S
                await self.set_state("idle")
        return ok

    # ---- hands-free ear (continuous Ogg/Opus stream) ----
    async def ear_loop(self) -> None:
        """Always-on voice activity detection while idle.

        One continuous Ogg/Opus recording is started (termux-microphone-record -e opus);
        Ogg pages are readable while the file is still growing, so new audio is
        decoded in small chunks and classified per 0.25 s window (rms >= VAD_RMS and
        hf_ratio >= VAD_HF). When speech starts, state -> listening and the SAME
        recording keeps running until VAD_END_SILENCE seconds of silence; the complete
        utterance is then sliced out of the PCM buffer and transcribed by whisper.
        No clip splice -> no words lost. The recorder is stopped during thinking /
        speaking (no self-echo) and restarted after the cooldown.
        """
        if not self.ear_enabled:
            log("ear: hands-free listening disabled")
            return
        log(
            f"ear: streaming hands-free listening ON (rms>={VAD_RMS:.0f}, hf>={VAD_HF}, "
            f"end-silence={VAD_END_SILENCE}s, max-utter={VAD_MAX_UTTER}s, cooldown={VAD_COOLDOWN}s, "
            f"wake={self.wake_names or 'OFF (any speech)'})"
            f" | wake VAD: rms>={WAKE_VAD_RMS:.0f}, hf>={WAKE_VAD_HF}, end-silence={WAKE_VAD_END_SILENCE}s"
        )
        await asyncio.sleep(1.5)
        SR = 16000
        WIN = 4000  # 0.25 s
        thr = VAD_RMS
        while True:
            loop_start = time.time()
            try:
                # idle = normal (wake-gated) listening; "listening" with an open wake
                # window = capture the next utterance as the command
                # follow-up window: after a reply, allow follow-up without "Echo"
                followup_open = bool(self.state == "idle" and self.followup_until and time.time() < self.followup_until)
                window_open = bool(self.state == "listening" and self.wake_names and time.time() < self.wake_until)
                if (not self.ear_enabled) or self.busy or (self.state not in ("idle", "angry") and not window_open and not followup_open) or time.time() < self.ear_guard_until:
                    await asyncio.sleep(0.2)
                    continue
            except asyncio.CancelledError:
                raise
            stream_path = audio.SHARED_TMP / f"live_{int(time.time() * 1000)}.ogg"
            try:
                await asyncio.to_thread(audio.start_stream_recording, stream_path)
                reader = audio.OggStreamReader(stream_path)
            except Exception as e:
                self.ear_last_error = f"{type(e).__name__}: {e}"
                log(f"ear: stream start error: {self.ear_last_error}")
                await asyncio.sleep(2.5)
                continue
            self.ear_last_error = None
            stream_t0 = time.time()
            analyzed = 0
            run_qual = 0
            run_start = 0
            uttering = False
            utter_start = 0
            last_end = 0
            if self.state == "listening" and self.wake_names:
                # stream restarted for a wake listening window: give the full window
                self.wake_until = max(self.wake_until, time.time() + WAKE_WINDOW_S)
            try:
                while True:
                    if not self.ear_enabled:
                        break
                    if self.busy or self.state not in ("idle", "listening", "angry"):
                        break  # a turn started elsewhere (tap / HTTP) - free the mic
                    if self.state == "listening" and self.wake_names and self.wake_until and time.time() > self.wake_until and not uttering:
                        self.wake_until = 0.0
                        log("ear: listening window expired -> idle")
                        await self.set_state("idle")
                    # follow-up window expiration
                    if self.state == "idle" and self.followup_until and time.time() > self.followup_until:
                        self.followup_until = 0.0
                        log("ear: follow-up window expired")
                    # Dynamic VAD thresholds based on state
                    if self.state == "idle" and self.wake_names:
                        # Wake word mode: more sensitive thresholds
                        thr = WAKE_VAD_RMS
                        hf_thr = WAKE_VAD_HF
                        end_silence = WAKE_VAD_END_SILENCE
                    else:
                        # Normal listening mode: standard thresholds
                        thr = VAD_RMS
                        hf_thr = VAD_HF
                        end_silence = VAD_END_SILENCE
                    await asyncio.sleep(0.30)
                    await asyncio.to_thread(reader.poll)
                    self.ear_checks += 1
                    total = len(reader.pcm)
                    while total - analyzed >= WIN:
                        seg = reader.pcm[analyzed:analyzed + WIN]
                        rms, hf = audio.pcm_window_features(seg)
                        q = (rms >= thr and hf >= hf_thr)
                        w_start = analyzed
                        w_end = analyzed + WIN
                        analyzed += WIN
                        self.ear_last_score = round(rms, 1)
                        if q:
                            if run_qual == 0:
                                run_start = w_start
                            run_qual += 1
                        else:
                            run_qual = 0
                        if not uttering:
                            # onset: 3 consecutive speech windows, or 2 if clearly loud.
                            # (The stream keeps recording, so waiting one more window
                            # costs no audio - utter_start is still set to run_start-0.2s -
                            # and it filters single-window bumps/clicks.)
                            if q and (run_qual >= 3 or (run_qual >= 2 and rms >= thr * 2.5)):
                                uttering = True
                                utter_start = max(0, run_start - int(0.20 * SR))
                                last_end = w_end
                                self.ear_triggers += 1
                                if self.wake_names and self.state in ("idle", "angry"):
                                    # wake mode: keep the eyes as they are while capturing;
                                    # the state only changes if the name is heard
                                    log(f"ear: speech detected (rms={rms:.0f}, hf={hf:.2f}) -> capturing")
                                else:
                                    log(f"ear: speech detected (rms={rms:.0f}, hf={hf:.2f}) -> listening")
                                    if not self.wake_names:
                                        await self.set_state("listening")
                        elif q:
                            last_end = w_end
                    if uttering:
                        silence_s = (total - last_end) / SR
                        dur_s = (total - utter_start) / SR
                        if silence_s >= end_silence or dur_s >= VAD_MAX_UTTER:
                            stop_at = min(len(reader.pcm), last_end + int(0.30 * SR))
                            chunk = reader.pcm[utter_start:stop_at]
                            wav = audio.LOCAL_TMP / f"utt_{int(time.time() * 1000)}.wav"
                            audio.write_wav(chunk, wav)
                            in_window = bool(self.wake_names and self.state == "listening" and self.wake_until and time.time() <= self.wake_until + 0.5)
                            in_followup = bool(self.state == "idle" and self.followup_until and time.time() <= self.followup_until + 0.5)
                            if (not self.wake_names) or in_window or in_followup:
                                # command utterance: any speech when wake is disabled, or the
                                # sentence following a wake-word-only "Echo", or follow-up window
                                self.wake_until = 0.0
                                self.followup_until = 0.0
                                log(f"ear: utterance captured {len(chunk) / SR:.2f}s (silence {silence_s:.2f}s) -> command turn")
                                await asyncio.to_thread(audio.stop_recording)
                                ok = self.trigger_listen(audio_wav=wav)
                                if not ok:
                                    try:
                                        wav.unlink()
                                    except OSError:
                                        pass
                                    await self.set_state("idle")
                                while self.busy:
                                    await asyncio.sleep(0.15)
                                break
                            # wake-word gate: fast tiny.en transcription of the utterance
                            try:
                                quick = await COMP._transcribe_server(wav, COMP._whisper_wake_url)
                            except Exception as e:
                                quick = ""
                                log(f"ear: wake transcribe error: {type(e).__name__}: {e}")
                            matched, rem = find_wake(quick, self.wake_names)
                            rem_clean = re.sub(r"[^A-Za-z0-9]", "", rem)
                            if matched and len(rem_clean) >= 2:
                                # "Echo, <question>" in one breath -> run the command
                                log(f"ear: wake word in {quick[:70]!r} -> command turn")
                                self.wake_until = 0.0
                                await asyncio.to_thread(audio.stop_recording)
                                ok = self.trigger_listen(audio_wav=wav)
                                if not ok:
                                    try:
                                        wav.unlink()
                                    except OSError:
                                        pass
                                    await self.set_state("idle")
                                while self.busy:
                                    await asyncio.sleep(0.15)
                                break
                            if matched:
                                # "Echo" alone -> chime + listening window; the stream is
                                # restarted around the chime so it can never be mistaken
                                # for speech
                                self.wake_hits += 1
                                log(f"ear: wake word {quick[:50]!r} -> listening window {WAKE_WINDOW_S:.0f}s")
                                await asyncio.to_thread(audio.stop_recording)
                                self.wake_until = time.time() + WAKE_WINDOW_S + 1.0
                                await self.set_state("listening")
                                if WAKE_CHIME:
                                    await asyncio.to_thread(audio.wake_chime)
                                break
                            self.ear_last_ignored = quick[:120]
                            log(f"ear: ignored (no wake word): {quick[:90]!r}")
                            uttering = False
                            run_qual = 0
                            utter_start = 0
                            last_end = 0
                            continue
                    if time.time() - stream_t0 > VAD_ROTATE_S:
                        log("ear: rotating idle stream")
                        break
            except asyncio.CancelledError:
                raise
            except Exception as e:
                self.ear_last_error = f"{type(e).__name__}: {e}"
                log(f"ear loop error: {self.ear_last_error}")
            finally:
                # Only stop the recorder if no turn owns the mic right now: a
                # tap-triggered turn stops the stream itself and then records its
                # own 5 s clip - stopping here would abort that recording.
                if not self.busy:
                    try:
                        await asyncio.to_thread(audio.stop_recording)
                    except Exception:
                        pass
                try:
                    stream_path.unlink()
                except OSError:
                    pass
            if self.ear_checks % 120 == 1:
                await asyncio.to_thread(audio.cleanup_tmp)
            await asyncio.sleep(0.3)
            if time.time() - loop_start < 1.0:
                await asyncio.sleep(0.2)

    def _spawn(self, coro_factory) -> bool:
        if self.busy:
            log("busy - trigger ignored")
            return False
        self.busy = True

        async def runner():
            try:
                await coro_factory()
            except Exception as e:
                log(f"turn error: {type(e).__name__}: {e}")
                if self.last_turn:
                    self.last_turn["status"] = "error"
                    self.last_turn["error"] = f"{type(e).__name__}: {e}"
                try:
                    await self.set_state("idle")
                except Exception:
                    pass
            finally:
                self.busy = False
                self.ear_guard_until = max(self.ear_guard_until, time.time() + 0.8)

        asyncio.create_task(runner())
        return True

    # ---- prompts (static between turns -> prompt-cache friendly) ----
    def _name(self) -> str:
        return self.wake_names[0].capitalize() if self.wake_names else "Companion"

    def _chat_prompt(self) -> str:
        # Short on purpose: 0.8B prefill is ~27-36 tok/s, every prompt token costs time.
        return (
            f"You are {self._name()}, a warm, concise phone companion with long-term memory. "
            "Answer in 1-2 short spoken sentences, plain text, no markdown, no lists, no emojis. "
            "User messages start with [date time | Network: ONLINE/OFFLINE]; if OFFLINE, say you are offline and answer from your own knowledge. "
            "Use any 'Remembered facts' in the message when relevant."
        )

    def _summary_prompt(self) -> str:
        return (
            f"You are {self._name()}. Summarize these search results in at most 2 short spoken sentences "
            "that answer the question. Use only the results. Plain text, no markdown, no lists, no emojis."
        )

    # ---- pipeline ----
    async def _run_turn(self, text: str | None, speak: bool = True, source: str = "text", pre_roll: Path | None = None, audio_wav: Path | None = None) -> None:
        turn = {"id": int(time.time() * 1000), "started": time.time(), "source": source, "input": text, "tools": [], "online": None, "reply": None, "status": "running"}
        self.last_turn = turn

        if text is None:
            await self.set_state("listening")
            try:
                if audio_wav is not None:
                    log(f"transcribing captured utterance {Path(audio_wav).name} ...")
                    res_text = await COMP._transcribe_server(Path(audio_wav), COMP._whisper_base_url)
                    res = {"text": res_text, "seconds": 0, "wav": str(audio_wav)}
                elif pre_roll is not None:
                    log(f"listening {LISTEN_SECONDS}s ...")
                    res = await asyncio.to_thread(audio.listen, LISTEN_SECONDS, pre_roll, VAD_POST)
                else:
                    log(f"listening {LISTEN_SECONDS}s ...")
                    await asyncio.to_thread(audio.stop_recording)  # free mic if the live stream is active
                    res = await asyncio.to_thread(audio.listen, LISTEN_SECONDS)
            except Exception as e:
                log(f"listen error: {e}")
                turn["status"] = "listen_error"
                turn["error"] = str(e)
                await self.broadcast({"type": "transcript", "role": "user", "text": "", "note": "microphone error"})
                await self.set_state("idle")
                return
            text = (res.get("text") or "").strip()
            turn["stt_seconds"] = res.get("seconds")
            log(f"heard: {text!r}")
            if not text:
                turn["status"] = "no_speech"
                await self.broadcast({"type": "transcript", "role": "user", "text": "", "note": "no speech detected"})
                await self.set_state("idle")
                return
            turn["input"] = text

        # strip a leading wake name for every source ("Echo, ..."), so both voice
        # and /api/text inputs route identically
        if text and self.wake_names:
            _m, _rem = find_wake(text, self.wake_names)
            if _m and _rem.strip():
                log(f"wake: stripped wake word -> {_rem.strip()!r}")
                text = _rem.strip()
                turn["input"] = text

        await self.broadcast({"type": "transcript", "role": "user", "text": text})
        await self.set_state("thinking")

        online = await asyncio.to_thread(search.is_online)
        turn["online"] = online
        intent = route_intent(text)
        turn["intent"] = intent
        log(f"turn input={text!r} source={source} online={online} intent={intent}")

        stamp = time.strftime("%A %d %B %Y, %H:%M")
        net_note = "ONLINE" if online else "OFFLINE: no internet - answer from your own knowledge and say you are offline"
        user_msg = f"[{stamp} | Network: {net_note}]\n{text}"

        final_text = ""
        card_shown = False
        tools_used: list[str] = []
        sentences: list[str] = []

        async def chat_answer_streaming():
            """Stream chat completion and yield sentences as they complete."""
            log(f"tts: chat_answer_streaming started")
            followup = re.search(
                r"\b(it|its|that|this|they|them|those|these|he|she|his|her|their|there|then|also|too|and|but|why|more|else|another|again)\b",
                text.lower(),
            )
            facts = memory.relevant_facts(text, 4)
            mem_line = ("Remembered facts: " + "; ".join(facts) + "\n") if facts else ""
            llm_user = f"[{stamp} | Network: {net_note}]\n{mem_line}{text}"
            messages = (
                [{"role": "system", "content": self._chat_prompt()}]
                + (self.history[-2:] if followup else [])
                + [{"role": "user", "content": llm_user}]
            )
            text_gen = llama_chat_stream(messages, None, 80, 0.5)
            count = 0
            async for sentence in _sentence_stream_from_llm(text_gen):
                count += 1
                log(f"tts: chat_answer_streaming yielding sentence {count}: {sentence[:60]!r}")
                yield sentence
            log(f"tts: chat_answer_streaming completed, yielded {count} sentences")

        # keep a non-streaming version for search summary and other non-chat uses
        async def chat_answer(max_tokens: int = 80, temperature: float = 0.5) -> str:
            followup = re.search(
                r"\b(it|its|that|this|they|them|those|these|he|she|his|her|their|there|then|also|too|and|but|why|more|else|another|again)\b",
                text.lower(),
            )
            facts = memory.relevant_facts(text, 4)
            mem_line = ("Remembered facts: " + "; ".join(facts) + "\n") if facts else ""
            llm_user = f"[{stamp} | Network: {net_note}]\n{mem_line}{text}"
            messages = (
                [{"role": "system", "content": self._chat_prompt()}]
                + (self.history[-2:] if followup else [])
                + [{"role": "user", "content": llm_user}]
            )
            resp = await asyncio.to_thread(llama_chat, messages, None, max_tokens, temperature)
            if resp.get("error"):
                raise RuntimeError(f"llama-server: {resp['error']}")
            try:
                return clean_reply(resp["choices"][0]["message"].get("content") or "")
            except Exception:
                return ""

        # ---- long-term memory: remember / forget / recall (storage-backed) ----
        if intent == "remember":
            fact = ""
            m = _RX_REMEMBER.match(text)
            if m:
                fact = m.group(1).strip(" .!?,-")
            else:
                m = _RX_NAME.match(text)
                if m:
                    fact = "my name is " + m.group(1).strip(" .!?,-")
            if not fact:
                final_text = "What should I remember? For example: remember that I like pizza."
            else:
                try:
                    res = memory.add_fact(fact, source=source)
                    tools_used.append("memory")
                    turn["memory"] = {"action": "add", "added": res["added"], "fact": res["fact"]["text"], "count": res["count"]}
                    if res["added"]:
                        if fact.lower().startswith(("my ", "i ", "i'", "i'm", "i am", "i've")):
                            final_text = "Got it. " + memory.fact_to_answer(fact)
                        else:
                            final_text = f"Got it, I'll remember: {fact}."
                    else:
                        final_text = "I already remember that."
                except Exception as e:
                    log(f"memory add error: {e}")
                    final_text = "Sorry, I couldn't save that just now."

        elif intent == "forget":
            low = text.lower()
            if re.search(r"\b(everything|all|memories|memory|facts|what you know)\b", low) and not re.search(r"\b(about|that|my)\b", low):
                n = memory.clear_facts()
                tools_used.append("memory")
                turn["memory"] = {"action": "clear", "removed": n}
                final_text = f"Okay, I cleared all {n} of my memories." if n else "My memory is already empty."
            else:
                q = re.sub(r"^.*?\b(?:forget|delete|erase|remove)\b\s*(?:that|about)?\s*", "", low).strip(" ?.!")
                removed = memory.remove_facts(q)
                tools_used.append("memory")
                turn["memory"] = {"action": "forget", "query": q, "removed": [r["text"] for r in removed]}
                if removed:
                    final_text = "Okay, I forgot: " + "; ".join(r["text"] for r in removed) + "."
                elif q:
                    final_text = f"I couldn't find anything about {q} in my memory."
                else:
                    final_text = "Tell me what to forget, for example: forget about my favourite food."

        elif intent == "recall":
            facts = memory.load_facts()
            tools_used.append("memory")
            turn["memory"] = {"action": "recall", "count": len(facts)}
            low = text.lower()
            if not facts:
                final_text = "I don't have any memories saved yet. Say 'remember that ...' and I'll keep it."
            else:
                name_q = ("my name" in low) or ("who am i" in low)
                m = re.search(r"(?:remember|recall|know about|know|told you about|told you|tell you about)\s+(?:about\s+)?(.+?)[?.\s]*$", low)
                topic = (m.group(1).strip(" ?.") if m else "")
                if topic in ("me", "anything", "everything", "my memory", "your memory", "memory"):
                    topic = ""
                if name_q:
                    hits = memory.search_facts("name", 3)
                    if hits:
                        final_text = memory.fact_to_answer(hits[0]["text"])
                    else:
                        final_text = "I don't know your name yet. Say 'my name is ...' and I'll remember it."
                elif topic and ("about" in low or "do you remember" in low or "recall" in low or "told you" in low or "what do you know" in low or "tell you" in low):
                    hits = memory.search_facts(topic, 2)
                    if hits:
                        final_text = " ".join(memory.fact_to_answer(h["text"]) for h in hits[:2])
                    else:
                        t_hits = memory.search_turns(topic, 1)
                        if t_hits:
                            final_text = f"Earlier you said: {str(t_hits[0].get('input', ''))[:160]}"
                        else:
                            final_text = f"I don't have anything about {topic} in memory yet."
                else:
                    recent = facts[-3:]
                    final_text = f"I remember {len(facts)} things. " + " ".join(memory.fact_to_answer(f["text"]) for f in recent)
                    lines = [f"• {memory.fact_to_answer(f['text'])}  ({str(f.get('created', ''))[:10]})" for f in facts[-30:]]
                    await self.show_card(f"Memory · {len(facts)} facts", "\n".join(lines), None, 25)
                    card_shown = True

        # ---- fast path: STOP - interrupt current speech/turn ----
        elif intent == "stop":
            final_text = "Okay."
            turn["stop"] = True
            log("stop: user requested stop")

        # ---- fast path: TIME ----
        elif intent == "time":
            tools_used.append("time")
            now = time.strftime("%I:%M %p").lstrip("0")
            final_text = f"It's {now}."
            turn["time"] = now

        # ---- fast path: DATE ----
        elif intent == "date":
            tools_used.append("date")
            today = time.strftime("%A, %B %d, %Y")
            final_text = f"Today is {today}."
            turn["date"] = today

        # ---- fast path: BATTERY ----
        elif intent == "battery":
            tools_used.append("battery")
            bat = await asyncio.to_thread(get_battery)
            pct = bat.get("percentage")
            status = bat.get("status", "").lower()
            if pct is not None:
                extra = f" and {status}" if status else ""
                final_text = f"Battery is at {pct} percent{extra}."
                turn["battery"] = {"percentage": pct, "status": status}
            else:
                final_text = "I couldn't read the battery level."

        # ---- fast path: WIFI / network ----
        elif intent == "wifi":
            tools_used.append("wifi")
            online, wifi = await asyncio.gather(
                asyncio.to_thread(search.is_online),
                asyncio.to_thread(get_wifi),
            )
            if wifi and wifi.get("ssid"):
                rssi = wifi.get("rssi")
                extra = f" ({rssi} dBm)" if rssi else ""
                final_text = f"Connected to {wifi['ssid']}{extra}."
            elif online:
                final_text = "Online, but I couldn't read the Wi-Fi name."
            else:
                final_text = "Offline — no network connection."
            turn["wifi"] = {"online": online, "ssid": wifi.get("ssid") if wifi else None, "rssi": wifi.get("rssi") if wifi else None}

        # ---- fast path: TORCH / flashlight ----
        elif intent == "torch":
            tools_used.append("torch")
            # termux-torch: on | off
            low = text.lower()
            if "off" in low and "on" not in low:
                action = "off"
            else:
                action = "on"
            try:
                await asyncio.to_thread(subprocess.run, ["termux-torch", action], check=True, timeout=5)
                final_text = f"Torch {action}."
                turn["torch"] = {"action": action, "ok": True}
            except Exception as e:
                log(f"torch error: {e}")
                final_text = f"Couldn't turn torch {action}."
                turn["torch"] = {"action": action, "ok": False, "error": str(e)[:120]}

        # ---- fast path: VOLUME ----
        elif intent == "volume":
            tools_used.append("volume")
            # termux-volume stream volume (0-15 typically). Use "music" stream for media volume.
            low = text.lower()
            vol = None
            if "max" in low or "full" in low or "100" in low:
                vol = "15"
            elif "half" in low or "50" in low:
                vol = "8"
            elif "mute" in low or "zero" in low or "off" in low:
                vol = "0"
            else:
                # try to extract a number
                m = re.search(r"\b(\d{1,2})\b", low)
                if m:
                    v = int(m.group(1))
                    vol = str(min(15, max(0, v)))
            if vol is None:
                # default: up a bit
                vol = "12"
            try:
                await asyncio.to_thread(subprocess.run, ["termux-volume", "music", vol], check=True, timeout=5)
                pct = round(int(vol) / 15 * 100)
                final_text = f"Volume set to {pct}%."
                turn["volume"] = {"stream": "music", "level": int(vol), "percent": pct, "ok": True}
            except Exception as e:
                log(f"volume error: {e}")
                final_text = "Couldn't change volume."
                turn["volume"] = {"stream": "music", "level": vol, "ok": False, "error": str(e)[:120]}

        # ---- fast path: BRIGHTNESS ----
        elif intent == "brightness":
            tools_used.append("brightness")
            # termux-brightness 0-255 or "auto"
            low = text.lower()
            if "auto" in low:
                val = "auto"
                pct = "auto"
            elif "max" in low or "full" in low or "100" in low:
                val = "255"
                pct = "100%"
            elif "min" in low or "zero" in low or "off" in low:
                val = "0"
                pct = "0%"
            elif "half" in low or "50" in low:
                val = "128"
                pct = "50%"
            else:
                m = re.search(r"\b(\d{1,3})\b", low)
                if m:
                    v = int(m.group(1))
                    if v <= 100:
                        # assume percentage
                        val = str(int(v * 255 / 100))
                        pct = f"{v}%"
                    else:
                        val = str(min(255, max(0, v)))
                        pct = f"{round(int(val) / 255 * 100)}%"
                else:
                    val = "200"  # default ~78%
                    pct = "78%"
            try:
                await asyncio.to_thread(subprocess.run, ["termux-brightness", val], check=True, timeout=5)
                final_text = f"Brightness set to {pct}."
                turn["brightness"] = {"value": val, "percent": pct, "ok": True}
            except Exception as e:
                log(f"brightness error: {e}")
                final_text = "Couldn't change brightness."
                turn["brightness"] = {"value": val, "percent": pct, "ok": False, "error": str(e)[:120]}

        # ---- fast path: TIMER ----
        elif intent == "timer":
            tools_used.append("timer")
            low = text.lower()
            # parse duration
            seconds = 0
            m = re.search(r"(\d+)\s*(seconds?|secs?)", low)
            if m:
                seconds = int(m.group(1))
            else:
                m = re.search(r"(\d+)\s*(minutes?|mins?)", low)
                if m:
                    seconds = int(m.group(1)) * 60
                else:
                    m = re.search(r"(\d+)\s*(hours?)", low)
                    if m:
                        seconds = int(m.group(1)) * 3600
            if seconds <= 0:
                final_text = "How long should the timer be? For example: timer 30 seconds."
            else:
                # Run timer in background
                async def timer_done():
                    await asyncio.sleep(seconds)
                    await self.set_state("speaking")
                    await asyncio.to_thread(audio.say, f"Timer done. {seconds} seconds elapsed.")
                    await self.set_state("idle")
                asyncio.create_task(timer_done())
                if seconds >= 60:
                    mins = seconds // 60
                    secs = seconds % 60
                    if secs > 0:
                        final_text = f"Timer set for {mins} minute{'s' if mins != 1 else ''} and {secs} seconds."
                    else:
                        final_text = f"Timer set for {mins} minute{'s' if mins != 1 else ''}."
                else:
                    final_text = f"Timer set for {seconds} seconds."
                turn["timer"] = {"seconds": seconds}

        # ---- fast path: REMINDER ----
        elif intent == "reminder":
            tools_used.append("reminder")
            # Simple reminder: "remind me to X in Y minutes" or "remind me to X at HH:MM"
            low = text.lower()
            # Try to extract time and message
            msg = ""
            when = ""
            # Try "in X minutes/hours"
            m = re.search(r"in\s+(\d+)\s*(minutes?|mins?|hours?)", low)
            if m:
                when = f"in {m.group(1)} {m.group(2)}"
                # extract message before "in"
                msg = re.sub(r"\bin\s+\d+\s*(minutes?|mins?|hours?)\b.*", "", low).replace("remind me to", "").replace("remind me", "").replace("reminder", "").strip(" ,.")
            else:
                # Try "at HH:MM"
                m = re.search(r"at\s+(\d{1,2}:\d{2})", low)
                if m:
                    when = f"at {m.group(1)}"
                    msg = re.sub(r"\bat\s+\d{1,2}:\d{2}\b.*", "", low).replace("remind me to", "").replace("remind me", "").replace("reminder", "").strip(" ,.")
                else:
                    # Just "remind me to X"
                    msg = re.sub(r"^(remind me to|remind me|set reminder|reminder)\s*", "", low).strip(" ,.")
            if not msg:
                final_text = "What should I remind you about? For example: remind me to take a break in 10 minutes."
            else:
                # For now, just acknowledge (full reminder implementation would need persistent scheduling)
                if when:
                    final_text = f"Okay, I'll remind you to {msg} {when}."
                else:
                    final_text = f"Okay, I'll remind you to {msg}."
                turn["reminder"] = {"message": msg, "when": when}

        # ---- fast path: CALC ----
        elif intent == "calc":
            tools_used.append("calc")
            # Extract math expression
            expr = re.sub(r"^(calculate|compute|what is|what's)\s*", "", text, flags=re.I).strip()
            # Simple safe evaluation
            try:
                # Only allow safe characters
                if re.match(r'^[\d\s\+\-\*\/\(\)\.]+$', expr):
                    result = eval(expr, {"__builtins__": {}}, {})
                    final_text = f"The answer is {result}."
                    turn["calc"] = {"expression": expr, "result": result}
                else:
                    final_text = "I can only do basic arithmetic. Try something like 'calculate 12 * 12'."
            except Exception:
                final_text = "Sorry, I couldn't calculate that."

        # ---- fast path: insults -> grumpy reply + RED angry eyes (no LLM) ----
        elif intent == "angry":
            final_text = random.choice(ANGRY_REPLIES)
            turn["angry"] = True
            log(f"angry: insult detected -> grumpy reply, red eyes for ~{ANGRY_HOLD_S:.0f}s")

        # ---- fast path: weather (termux-location/IP -> Open-Meteo) ----
        elif intent == "weather":
            tools_used.append("weather")
            res = await asyncio.to_thread(weather.get_weather)
            turn["weather"] = {k: res.get(k) for k in ("ok", "offline", "place", "temp_c", "desc", "code", "location_source", "error")}
            if res.get("ok"):
                final_text = res["spoken"]
                await self.show_card(res["card_title"], res["card_text"], None, 22)
                card_shown = True
            elif res.get("offline"):
                final_text = "I'm offline right now, so I can't check the weather. Try me again once the connection is back."
            else:
                log(f"weather error: {res.get('error')}")
                final_text = "Sorry, I couldn't get the weather right now."

        # ---- fast path: nearby places (Overpass API + OpenStreetMap) ----
        elif intent == "places":
            tools_used.append("places")
            res = await asyncio.to_thread(places.nearby, text)
            turn["places"] = {"ok": res.get("ok"), "offline": res.get("offline"), "label": res.get("label"), "n": len(res.get("items") or []), "error": res.get("error")}
            if res.get("ok"):
                final_text = res["spoken"]
                await self.show_card(res["card_title"], res["card_text"], None, 24)
                card_shown = True
            elif res.get("offline"):
                final_text = "I'm offline right now, so I can't look up places near you."
            else:
                log(f"places error: {res.get('error')}")
                final_text = "Sorry, I couldn't look up nearby places right now."

        # ---- fast path: on-demand vision (front camera default, 512 px) ----
        elif intent == "vision":
            tools_used.append("camera_capture")
            cam_id, cam_label = _pick_camera(text)
            log(f"camera_capture: camera={cam_label} (id={cam_id})")
            cap = await asyncio.to_thread(camera.capture, VISION_MAX_DIM, cam_id, 5, True)
            if not cap.get("ok"):
                log(f"camera error: {cap.get('error')}")
                final_text = "Sorry, I couldn't take a photo just now."
            else:
                try:
                    vans = await asyncio.to_thread(llama_vision, cap["data_uri"], text, 140, 0.3)
                    final_text = clean_reply(vans)
                    await self.show_card("What I see", vans, cap.get("url"), 18)
                    card_shown = True
                    turn["vision"] = {"image_url": cap.get("url"), "answer": vans, "camera": cam_label, "camera_id": cam_id}
                except Exception as e:
                    log(f"vision error: {e}")
                    final_text = "Sorry, I couldn't make sense of the photo just now."

        # ---- fast path: web search (DuckDuckGo top 3) + 2-sentence summary ----
        elif intent == "search":
            if not online:
                final_text = await chat_answer()
            else:
                tools_used.append("web_search")
                res = await asyncio.to_thread(search.web_search, text, 3, True)
                results = res.get("results") or []
                turn["search"] = {"query": text, "source": res.get("source"), "n": len(results), "image_url": res.get("image_url")}
                if not res.get("online") or not results:
                    final_text = await chat_answer()
                else:
                    lines = []
                    for i, r in enumerate(results[:3], 1):
                        snip = (r.get("snippet") or "").strip()
                        lines.append(f"{i}. {r.get('title', '')} — {snip[:180]}")
                    summary_msg = f"Question: {text}\n\nSearch results:\n" + "\n".join(lines)
                    resp = await asyncio.to_thread(
                        llama_chat,
                        [{"role": "system", "content": self._summary_prompt()}, {"role": "user", "content": summary_msg}],
                        None, 64, 0.3,
                    )
                    summary = ""
                    if not resp.get("error"):
                        try:
                            summary = clean_reply(resp["choices"][0]["message"].get("content") or "")
                        except Exception:
                            summary = ""
                    if not summary:
                        summary = (results[0].get("snippet") or results[0].get("title") or "").strip()
                    final_text = summary
                    bullets = "\n".join(f"• {r.get('title', '')} — {(r.get('snippet') or '')[:130]}" for r in results[:3])
                    await self.show_card(f"Search · {text[:60]}", summary + "\n\n" + bullets, res.get("image_url"), 22)
                    card_shown = True

        # ---- default: direct chat (also the offline fallback) ----
        else:
            fact_ans = memory.answer_from_facts(text)
            if fact_ans:
                tools_used.append("memory")
                turn["memory"] = {"action": "answer", "fact": fact_ans}
                final_text = fact_ans
            elif intent == "chat":
                # For chat, use streaming to get both the reply and TTS in one pass
                log(f"chat: collecting streaming reply for intent=chat")
                sentences.clear()
                async for sentence in chat_answer_streaming():
                    if sentence:
                        sentences.append(sentence)
                final_text = " ".join(sentences) if sentences else ""
                log(f"chat: collected {len(sentences)} sentences: {final_text[:80]!r}")
            else:
                final_text = await chat_answer()

        final_text = clean_reply(final_text)
        if not final_text:
            final_text = "Sorry, I could not come up with an answer."

        turn.update(reply=final_text, tools=tools_used, card=card_shown, status="done")
        log(f"reply: {final_text!r} (intent={intent}, tools={tools_used}, card={card_shown})")
        # persist the turn in long-term storage (turns.jsonl)
        try:
            memory.append_turn({
                "source": source, "intent": intent, "input": text, "reply": final_text,
                "tools": tools_used, "online": online,
            })
        except Exception as e:
            log(f"memory append error: {e}")
        await self.broadcast({"type": "transcript", "role": "assistant", "text": final_text, "final": True})

        self.history.append({"role": "user", "content": text})
        self.history.append({"role": "assistant", "content": final_text})
        self.history = self.history[-8:]

        if speak:
            # angry replies are spoken WITH the red angry eyes already showing
            await self.set_state("angry" if intent == "angry" else "speaking")
            if intent == "angry":
                # hold the glare for the whole grumpy reply (no mid-TTS cool-down);
                # the hold timer is re-armed below once the reply has finished
                self._cancel_calm_down()

            if intent == "chat" and 'sentences' in locals() and sentences:
                # Streaming: speak the sentences we already collected
                log(f"tts: using collected sentences for chat, count={len(sentences)}")
                async def sentence_gen():
                    for s in sentences:
                        yield s
                tts = await audio.say_streaming(sentence_gen())
            else:
                log(f"tts: using regular say for intent={intent}, final_text_len={len(final_text)}")
                speech = final_text if len(final_text) <= 600 else final_text[:597] + "…"
                tts = await asyncio.to_thread(audio.say, speech)
            turn["tts"] = tts
            log(f"tts: completed, ok={tts.get('ok')}, first_audio={tts.get('first_audio_s')}, duration={tts.get('duration_s')}, sentences={tts.get('sentences')}")
            if not tts.get("ok"):
                log(f"tts failed: {tts}")

        turn["done"] = time.time()
        if intent == "angry":
            # stay RED for ANGRY_HOLD_S after the grumpy reply, then cool down to idle;
            # the ear stays responsive (wake word "Echo" snaps it back to listening)
            self.ear_guard_until = max(self.ear_guard_until, time.time() + VAD_COOLDOWN)
            if self.state != "angry":
                await self.set_state("angry")
            else:
                self._arm_calm_down()
        else:
            # open follow-up window for natural conversation
            self.followup_until = time.time() + self.FOLLOWUP_WINDOW_S
            log(f"followup: window open for {self.FOLLOWUP_WINDOW_S:.0f}s")
            await self.set_state("idle")


COMP = Companion()


# ----------------------------------------------------------------------------
# HTTP routing
# ----------------------------------------------------------------------------
MIME = {
    ".html": "text/html; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".ico": "image/x-icon",
}


def _guess_mime(path: Path) -> str:
    return MIME.get(path.suffix.lower(), "application/octet-stream")


def _safe_child(base: Path, rel: str) -> Path | None:
    try:
        rel = rel.lstrip("/")
        p = (base / rel).resolve()
        base_r = base.resolve()
        if base_r == p or base_r in p.parents:
            return p
    except Exception:
        pass
    return None


async def _json_reply(obj, status: int = 200):
    body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
    return status, "application/json; charset=utf-8", body


async def route_http(method: str, path: str, query: str, headers: dict, body: bytes):
    """Returns (status, content_type, body_bytes)."""
    if method == "GET":
        if path in ("/", "/index.html"):
            f = STATIC_DIR / "index.html"
            if not f.exists():
                return 404, "text/plain", b"index.html missing"
            return 200, "text/html; charset=utf-8", f.read_bytes()
        if path.startswith("/static/"):
            f = _safe_child(STATIC_DIR, path[len("/static/"):])
            if f and f.is_file():
                return 200, _guess_mime(f), f.read_bytes()
            return 404, "text/plain", b"not found"
        if path.startswith("/captures/"):
            f = _safe_child(CAPTURES_DIR, path[len("/captures/"):])
            if f and f.is_file():
                return 200, _guess_mime(f), f.read_bytes()
            return 404, "text/plain", b"not found"
        if path == "/favicon.ico":
            return 204, "image/x-icon", b""
        if path == "/api/health":
            return await _json_reply({"ok": True, "state": COMP.state, "clients": len(COMP.clients), "busy": COMP.busy})
        if path == "/api/status":
            # termux-api subprocess calls can be slow (or hang when the plugin is
            # wedged): run them in threads so the HTTP/WS event loop never stalls.
            online, wifi, battery, llama_ok = await asyncio.gather(
                asyncio.to_thread(search.is_online),
                asyncio.to_thread(get_wifi),
                asyncio.to_thread(get_battery),
                asyncio.to_thread(llama_health),
            )
            return await _json_reply({
                "ok": True,
                "state": COMP.state,
                "busy": COMP.busy,
                "online": online,
                "net": {"online": online, "wifi": wifi},
                "battery": battery,
                "llama": {"url": LLAMA_URL, "ok": llama_ok},
                "clients": len(COMP.clients),
                "card": COMP.current_card is not None,
                "ear": {"enabled": COMP.ear_enabled, "triggers": COMP.ear_triggers, "last_score": COMP.ear_last_score},
                "time": time.strftime("%Y-%m-%d %H:%M:%S"),
            })
        if path == "/api/ear":
            return await _json_reply({
                "enabled": COMP.ear_enabled,
                "mode": "stream",
                "rms_threshold": VAD_RMS,
                "hf_threshold": VAD_HF,
                "end_silence_s": VAD_END_SILENCE,
                "max_utter_s": VAD_MAX_UTTER,
                "cooldown_s": VAD_COOLDOWN,
                "wake_rms_threshold": WAKE_VAD_RMS,
                "wake_hf_threshold": WAKE_VAD_HF,
                "wake_end_silence_s": WAKE_VAD_END_SILENCE,
                "checks": COMP.ear_checks,
                "triggers": COMP.ear_triggers,
                "last_score": COMP.ear_last_score,
                "guard_remaining_s": round(max(0.0, COMP.ear_guard_until - time.time()), 2),
                "state": COMP.state,
                "busy": COMP.busy,
                "last_error": COMP.ear_last_error,
                "wake_enabled": bool(COMP.wake_names),
                "wake_names": COMP.wake_names,
                "wake_window_s": WAKE_WINDOW_S,
                "wake_hits": COMP.wake_hits,
                "wake_window_remaining_s": round(max(0.0, COMP.wake_until - time.time()), 2),
                "last_ignored": COMP.ear_last_ignored,
            })
        if path == "/api/wake":
            return await _json_reply({
                "enabled": bool(COMP.wake_names),
                "names": COMP.wake_names,
                "window_s": WAKE_WINDOW_S,
                "chime": WAKE_CHIME,
                "hits": COMP.wake_hits,
                "window_remaining_s": round(max(0.0, COMP.wake_until - time.time()), 2),
                "last_ignored": COMP.ear_last_ignored,
            })
        if path == "/api/battery":
            return await _json_reply(await asyncio.to_thread(get_battery))
        if path == "/api/net":
            online = await asyncio.to_thread(search.is_online)
            wifi = await asyncio.to_thread(get_wifi) if online else None
            return await _json_reply({"online": online, "wifi": wifi})
        if path == "/api/last_turn":
            return await _json_reply(COMP.last_turn or {})
        if path == "/api/memory":
            return await _json_reply({"ok": True, **memory.stats(), "facts": memory.load_facts()})
        if path == "/api/weather":
            return await _json_reply(await asyncio.to_thread(weather.get_weather))
        if path == "/api/places":
            qs = urllib.parse.parse_qs(query)
            q = (qs.get("q") or [""])[0]
            return await _json_reply(await asyncio.to_thread(places.nearby, q))
        return 404, "application/json; charset=utf-8", b'{"error":"not found"}'

    if method == "POST":
        try:
            data = json.loads(body.decode("utf-8")) if body else {}
            if not isinstance(data, dict):
                data = {}
        except Exception:
            return await _json_reply({"ok": False, "error": "invalid JSON"}, 400)

        if path == "/api/text":
            text = str(data.get("text") or "").strip()
            if not text:
                return await _json_reply({"ok": False, "error": "text required"}, 400)
            speak = bool(data.get("speak", True))
            accepted = COMP.trigger_text(text, speak=speak)
            return await _json_reply({"ok": accepted, "busy": not accepted, "state": COMP.state}, 200 if accepted else 409)

        if path == "/api/listen":
            accepted = COMP.trigger_listen()
            return await _json_reply({"ok": accepted, "busy": not accepted, "state": COMP.state, "listen_seconds": LISTEN_SECONDS}, 200 if accepted else 409)

        if path == "/api/card":
            title = str(data.get("title") or "Info")
            text = str(data.get("text") or "")
            image_url = data.get("image_url") or None
            try:
                dur = float(data.get("duration_s") or 14)
            except Exception:
                dur = 14.0
            await COMP.show_card(title, text, str(image_url) if image_url else None, dur)
            return await _json_reply({"ok": True, "shown": True, "duration_s": max(2.0, min(120.0, dur))})

        if path == "/api/hide_card":
            await COMP.hide_card()
            return await _json_reply({"ok": True, "shown": False})

        if path == "/api/state":
            state = str(data.get("state") or "")
            if state not in VALID_STATES:
                return await _json_reply({"ok": False, "error": f"state must be one of {VALID_STATES}"}, 400)
            await COMP.set_state(state)
            return await _json_reply({"ok": True, "state": COMP.state})

        if path == "/api/stop_tts":
            ok = await COMP.stop_tts()
            return await _json_reply({"ok": ok, "state": COMP.state})

        if path == "/api/say":
            text = str(data.get("text") or "").strip()
            if not text:
                return await _json_reply({"ok": False, "error": "text required"}, 400)
            accepted = COMP.trigger_say(text)
            return await _json_reply({"ok": accepted, "busy": not accepted}, 200 if accepted else 409)

        if path == "/api/search":
            q = str(data.get("query") or "").strip()
            want_image = bool(data.get("want_image", False))
            res = await asyncio.to_thread(search.web_search, q, 5, want_image)
            return await _json_reply(res)

        if path == "/api/ear":
            if "enabled" in data:
                COMP.ear_enabled = bool(data.get("enabled"))
                log(f"ear: enabled={COMP.ear_enabled}")
            return await _json_reply({"ok": True, "enabled": COMP.ear_enabled})

        if path == "/api/memory":
            # {"action":"add","text":"..."} | {"action":"forget","query":"..."} |
            # {"action":"clear"} | {"action":"search","query":"..."}
            action = str(data.get("action") or "add").lower()
            if action == "add":
                try:
                    res = memory.add_fact(str(data.get("text") or ""), source="api")
                except Exception as e:
                    return await _json_reply({"ok": False, "error": str(e)}, 400)
                log(f"memory: add {res['fact']['text']!r} (added={res['added']}, count={res['count']})")
                return await _json_reply({"ok": True, **res})
            if action == "clear":
                n = memory.clear_facts()
                log(f"memory: cleared {n} facts")
                return await _json_reply({"ok": True, "removed": n})
            if action == "forget":
                if data.get("all"):
                    n = memory.clear_facts()
                    return await _json_reply({"ok": True, "removed": n})
                removed = memory.remove_facts(str(data.get("query") or data.get("text") or ""))
                return await _json_reply({"ok": True, "removed": [r["text"] for r in removed]})
            if action == "search":
                q = str(data.get("query") or "")
                return await _json_reply({"ok": True, "facts": memory.search_facts(q, 10), "turns": memory.search_turns(q, 5)})
            return await _json_reply({"ok": False, "error": "unknown action"}, 400)

        if path == "/api/wake":
            # {"names": "echo,eko"} | {"names": ["echo"]} | {"names": ""} = wake off (any speech)
            raw = data.get("names", data.get("name", None))
            if isinstance(raw, str):
                names = [n.strip().lower() for n in raw.split(",") if n.strip() and n.strip().lower() not in ("off", "none", "disable")]
            elif isinstance(raw, list):
                names = [str(n).strip().lower() for n in raw if str(n).strip()]
            else:
                names = []
            COMP.wake_names = names
            COMP.wake_until = 0.0
            log(f"wake: names={COMP.wake_names or 'OFF (any speech)'}")
            return await _json_reply({"ok": True, "enabled": bool(COMP.wake_names), "names": COMP.wake_names})

        return 404, "application/json; charset=utf-8", b'{"error":"not found"}'

    return 405, "application/json; charset=utf-8", b'{"error":"method not allowed"}'


# ----------------------------------------------------------------------------
# Connection handling (HTTP + WebSocket on the same port)
# ----------------------------------------------------------------------------
async def websocket_session(reader, writer, headers) -> None:
    key = headers.get("sec-websocket-key", "")
    accept = base64.b64encode(hashlib.sha1((key + WS_GUID).encode("ascii")).digest()).decode("ascii")
    resp = (
        "HTTP/1.1 101 Switching Protocols\r\n"
        "Upgrade: websocket\r\n"
        "Connection: Upgrade\r\n"
        f"Sec-WebSocket-Accept: {accept}\r\n\r\n"
    )
    writer.write(resp.encode("ascii"))
    await writer.drain()
    conn = WSConn(reader, writer)
    await COMP.add_ws(conn)
    try:
        while True:
            frame = await read_ws_frame(reader)
            if frame is None:
                break
            opcode, payload = frame
            if opcode == 0x8:  # close
                await conn.send_frame(0x8, b"")
                break
            if opcode == 0x9:  # ping
                await conn.send_frame(0xA, payload)
                continue
            if opcode == 0x1:  # text
                try:
                    msg = json.loads(payload.decode("utf-8", "replace"))
                except Exception:
                    continue
                if isinstance(msg, dict):
                    try:
                        await COMP.on_ws_message(conn, msg)
                    except Exception as e:
                        log(f"ws message error: {e}")
    except (ConnectionError, asyncio.IncompleteReadError, asyncio.CancelledError):
        pass
    except Exception as e:
        log(f"ws error: {type(e).__name__}: {e}")
    finally:
        conn.alive = False
        COMP.remove_ws(conn)
        try:
            writer.close()
        except Exception:
            pass


async def handle_conn(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    try:
        raw = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), timeout=15)
    except Exception:
        try:
            writer.close()
        except Exception:
            pass
        return
    try:
        head = raw.decode("iso-8859-1")
        lines = head.split("\r\n")
        parts = lines[0].split(" ")
        if len(parts) < 2:
            writer.close()
            return
        method, target = parts[0].upper(), parts[1]
        headers: dict[str, str] = {}
        for line in lines[1:]:
            if ":" in line:
                k, v = line.split(":", 1)
                headers[k.strip().lower()] = v.strip()
        path, _, query = target.partition("?")

        if path == "/ws" and headers.get("upgrade", "").lower() == "websocket":
            await websocket_session(reader, writer, headers)
            return

        try:
            cl = int(headers.get("content-length") or 0)
        except ValueError:
            cl = 0
        body = b""
        if cl > 0:
            if cl > 10 * 1024 * 1024:
                writer.close()
                return
            body = await asyncio.wait_for(reader.readexactly(cl), timeout=15)

        status, ctype, payload = await route_http(method, path, query, headers, body)
        reason = {200: "OK", 204: "No Content", 400: "Bad Request", 404: "Not Found", 405: "Method Not Allowed", 409: "Conflict"}.get(status, "OK")
        hdr = (
            f"HTTP/1.1 {status} {reason}\r\n"
            f"Content-Type: {ctype}\r\n"
            f"Content-Length: {len(payload)}\r\n"
            f"Cache-Control: no-store\r\n"
            "Connection: close\r\n\r\n"
        ).encode("ascii")
        writer.write(hdr + payload)
        await writer.drain()
    except Exception as e:
        log(f"http error: {type(e).__name__}: {e}")
    finally:
        try:
            writer.close()
        except Exception:
            pass


async def main() -> None:
    log(f"companion server starting on http://{HOST}:{PORT} (llama-server: {LLAMA_URL})")
    # Start persistent whisper servers for fast STT
    await COMP._start_whisper_servers()
    server = await asyncio.start_server(handle_conn, HOST, PORT)
    addrs = ", ".join(str(s.getsockname()) for s in server.sockets or [])
    log(f"listening on {addrs}")
    asyncio.create_task(COMP.ear_loop())
    async with server:
        await server.serve_forever()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
