# Echo Companion

**A fast, fully local, hands-free AI companion that lives on a Samsung Galaxy S9+ (LineageOS 20 / Android 13).**
Full-screen OLED eyes, a wake word ("Echo"), a zero-lag keyword router, local speech recognition, local LLM + vision (Qwen3.5-0.8B), live weather, nearby places, web search with a 2-sentence summary, local text-to-speech and an on-demand camera — no cloud, no Google services, no PC in the loop.

<p align="center">
  <img src="docs/screenshots/idle.png" width="220" alt="Idle eyes"> &nbsp;
  <img src="docs/screenshots/states.png" width="560" alt="Idle / listening / thinking / speaking / happy / angry (red) states"> &nbsp;
  <img src="docs/screenshots/card.png" width="220" alt="Content card with corner eyes">
</p>

<p align="center"><em>idle · listening · thinking · speaking · happy · angry (red) · content card (eyes shrink into the corner)</em></p>

---

## Features

- **Zero-lag intent router** — `server.py` classifies every request with deterministic keyword matching (`route_intent`: `angry | remember | recall | forget | weather | places | vision | search | chat`) and calls the right tool directly. No LLM tool-calling loop, no waiting for the model to decide. The LLM is only used for the final short chat reply, the 2-sentence search summary and the on-demand vision answer.
- **Long-term memory (persistent storage)** — `tools/memory.py` stores facts in `memory/facts.json` (+ a human-readable `facts.md`) and an append-only log of every turn in `memory/turns.jsonl` on the phone's internal storage. *"Echo, remember that I like coffee"* / *"my name is Amine"* saves a fact; *"Echo, what do you remember?"*, *"what's my name?"*, *"do you remember my favourite food?"* recall it straight from storage in ~0.02 s (no LLM); *"forget about …"* / *"clear your memory"* removes facts. Remembered facts are injected into chat prompts when relevant, *"what's my …?"* questions are answered directly from memory, and the previous exchange is restored from `turns.jsonl` after a restart.
- **Weather (≤ ~0.5 s)** — `tools/weather.py`: `termux-location` / IP location → **Open-Meteo** (free, no API key) → card with now / today / tomorrow + one spoken sentence.
- **Nearby shops & places (~0.2–0.6 s)** — `tools/places.py`: location → **OpenStreetMap Overpass API** (free, no key) → distance-sorted list card + the closest 3 spoken. Query words pick the category (restaurants, cafés, pharmacies, ATMs/banks, supermarkets, fuel, hospitals, hotels, parking, gyms, post offices, or a generic shop mix).
- **Web search + summary** — `tools/search.py`: DuckDuckGo top 3 snippets (+ Google News RSS for news-intent queries, Wikipedia fallback, optional Bing image) → summarized in 2 short sentences by Qwen3.5-0.8B → card + TTS.
- **Vision on demand** — `tools/camera.py`: `termux-camera-photo` → ffmpeg downscale to **512 px** → Qwen3.5-0.8B + `mmproj` vision → answer + photo card. Front camera by default (it faces you); rear only when you ask for it. Never streams.
- **Wake word "Echo"** — say *"Echo, what's the weather?"* in one breath, or just *"Echo"* for a soft chime + 10-second listening window. Everything else is silently ignored.
- **Gap-free streaming "ear"** — one continuous Ogg/Opus recording (`termux-microphone-record -e opus`), parsed page-by-page *while it is still being written*. Speech is detected on the live PCM stream, so an utterance is captured as a single seamless slice.
- **Rumble-proof voice detection** — every 0.25 s window is scored by RMS *and* high-frequency content (`hf_ratio = RMS(x[n]−x[n−1]) / rms`): speech 0.4–0.8, desk bumps / fan hum / low-frequency rumble 0.02–0.07 even when louder than your voice.
- **Local STT / TTS** — whisper.cpp (`tiny.en` greedy 1.4–3.2 s gates the wake word, `base.en` transcribes the command); piper TTS with pipelined per-sentence (or per-clause) synthesis.
- **Offline fallback** — connectivity is checked first: weather/places say they need a connection in ~10 ms, search falls back to a local LLM answer, chat answers locally — nothing crashes with Wi-Fi off.
- **OLED eyes UI** — pure `#000000` page, Canvas-drawn eyes in **one fixed color** (cyan `#8fd3ff`) for every normal state; only the animation changes:
  - **idle** — wandering gaze, micro-saccades, breathing glow, finger/pointer tracking, single/double/slow blinks, and random quirks: glance left/right, look up/down, wink, squint, wide, head tilt left/right, cross-eyed peek, happy `⌒ ⌒` arcs, little hop, rapid left-right darts.
  - **listening** — wide attentive eyes, sonar rings from each eye, pulsing focus halo, orbiting iris sparkle, animated double waveform below.
  - **thinking** — squint, pondering left↔right gaze sweep, two orbiting spinner arcs + counter-rotating dotted orbit behind the eyes, bouncing thought dots above, drifting dust particles rising.
  - **speaking** — rhythmic bounce, 7-bar equalizer, pulsing side sound arcs, bouncing iris sparkle, rising sparkle particles.
  - **angry — THE EYES TURN RED (`#ff3e34`)** — insult Echo (*"you are stupid"*, *"shut up"*, *"I hate you"*, …) and it snaps back with a grumpy one-liner while the eyes burn red: furrowed V-shaped brows, narrowed inward-slanted glare, furious trembling, pulsing red aura, a pulsing anime-style anger mark, and red steam puffs rising. The red glare is held for 6 s after the grumpy reply, then cools down to cyan idle. The ear stays responsive — saying *"Echo"* even while it's fuming snaps it straight back to listening.
  - **transitions** — eyes open on boot, scale "pop" + expanding ring flash on every state change, and a **happy `⌒ ⌒` afterglow** when a reply finishes speaking.
  - WebSocket auto-reconnect, tap-to-talk, tap-to-dismiss cards.
- **Zero Python dependencies** — the server is stdlib-only `asyncio` (HTTP + WebSocket on the same port) on Python 3.14 in Termux.

## How it works

```
                 ┌─────────────────────────── Samsung Galaxy S9+ (LineageOS 20, de-Googled) ───────────────────────────┐
                 │                                                                                                      │
  you speak ──►  │  mic ─► termux-microphone-record -e opus ─► live_*.ogg ─► OggStreamReader ─► ffmpeg ─► 16 kHz PCM      │
                 │                                                             │ (every 0.25 s: rms + hf_ratio)         │
                 │                                                             ▼                                        │
                 │   VAD onset ──► capture utterance (0.9 s trailing silence) ──► utt_*.wav                               │
                 │                                                             │                                        │
                 │        whisper tiny.en (wake gate) ──"Echo, …"──┐           └─ no name → ignored                       │
                 │                                                ▼                                                    │
                 │   "Echo" alone → chime + 10 s listening window ─► command utterance ─► whisper base.en              │
                 │                                                                         │                             │
                 │                                                                         ▼                             │
                 │   server.py :8080  ──► route_intent(text)   (keyword router, ~0 ms)                                    │
                 │      ├─ weather ──► termux-location/IP ─► Open-Meteo ─────────────► card + 1 sentence (no LLM)          │
                 │      ├─ places  ──► location ─► Overpass API ─────────────────────► list card + top 3 (no LLM)          │
                 │      ├─ vision  ──► camera 512 px ─► llama-server :8081 (Qwen3.5-0.8B + mmproj) ─► card + speech        │
                 │      ├─ search  ──► DuckDuckGo top 3 ─► llama-server (2-sentence summary) ───► card + speech            │
                 │      └─ chat    ──► llama-server (direct answer) ────────────────► speech (offline fallback too)         │
                 │                                                                         │                             │
                 │   Jelly (fullscreen) ◄── state: idle → listening → thinking → speaking → idle ◄── piper TTS ─► speaker  │
                 └──────────────────────────────────────────────────────────────────────────────────────────────────────┘
```

**Turn lifecycle:** `idle → listening → thinking → speaking → idle`. Insults take the shortcut `thinking → angry → idle`: a canned grumpy reply (no LLM) is spoken with the eyes already RED, then the glare is held for `ANGRY_HOLD_S` (default 6 s) before cooling down; the wake word stays live the whole time.
Voice: ear captures → wake gate → whisper → router → tool / short LLM call → card + pipelined piper TTS → idle. Tap-to-talk records a fixed 5 s clip and skips the wake gate.

### Zero-lag routing examples

| You say | Intent | Handler | What you get |
|---|---|---|---|
| *"Remember that my favourite food is pizza"* / *"my name is Amine"* | `remember` | facts.json | *"Got it. Your favourite food is pizza."* (~0.02 s, no LLM) |
| *"What do you remember?"* / *"what's my name?"* / *"do you remember my favourite food"* | `recall` | facts.json + turns.jsonl | memory card + spoken list / *"Your name is Amine."* (~0.02 s) |
| *"Forget about my favourite food"* / *"clear your memory"* | `forget` | facts.json | *"Okay, I forgot: my favourite food is pizza."* |
| *"You are stupid"* / *"shut up"* / *"I hate you"* / *"nobody asked"* | `angry` | canned grumpy line (no LLM) | *"Hmph. That's not very nice."* spoken with **RED eyes** — brows, glare, shake, aura, anger mark, steam (~0.01 s + TTS; red held 6 s) |
| *"Echo, what's the weather?"* / *"will it rain tomorrow"* | `weather` | Open-Meteo | *"It's 4 degrees and moderate drizzle in Vilnius, with a high of 5 and a low of 2, and a 100 percent chance of rain."* + 4-line card |
| *"Find nearby restaurants"* / *"any pharmacy near me"* | `places` | Overpass | *"Closest restaurants: McDonald's (200 m), Neringa Restoranas (290 m), and 400 laipsnių (290 m)."* + 8-item card |
| *"What do you see?"* / *"how many fingers am I holding"* | `vision` | camera 512 px + 0.8B vision | 1–2 sentence description + photo card |
| *"What is the capital of Australia?"* / *"latest news about OpenAI"* | `search` | DDG ×3 + 0.8B summary | *"The capital of Australia is Canberra."* + summary/sources card |
| *"What is 12 times 12?"* / *"tell me a joke"* / *"hello"* | `chat` | 0.8B chat | short spoken reply, no card |

Offline: `weather` / `places` → *"I'm offline right now, so I can't check the weather…"* in ~10 ms; `search` → local LLM answer; `chat` → local answer.

## Hardware & software stack

| Layer | Choice |
|---|---|
| Device | Samsung Galaxy S9+ `SM-G965F` (`star2lte`) — Exynos 9810, 6 GB RAM, 1440×2960 OLED |
| OS | LineageOS 20.0 (Android 13), **de-Googled**, bootloader unlocked, no root |
| Runtime | Termux 0.119 + Termux:API 0.54 (F-Droid) |
| Brain | `llama-server` (llama.cpp, CPU-only) · **Qwen3.5-0.8B Q4_K_M** + `mmproj` vision projector · `-c 2048 -t 4 -fa on --reasoning off` |
| STT | whisper.cpp — `ggml-base.en.bin` (commands, 148 MB) + `ggml-tiny.en.bin` (wake gate, 78 MB) |
| TTS | piper v2.0 (Termux CLI) + `en_US-lessac-medium` voice |
| Weather / places | Open-Meteo + OpenStreetMap Overpass API (both free, no API key) + ipwho.is / ip-api.com location fallback |
| Companion server | Python 3.14, standard library only (asyncio HTTP + WebSocket, no aiohttp) |
| UI | Plain HTML/CSS/Canvas in the Echo Kiosk WebView shell (or any browser), WebSocket client |
| Audio/vision plumbing | ffmpeg 9.1, Termux:API (`termux-microphone-record`, `termux-media-player`, `termux-camera-photo`, `termux-location`, battery/wifi info) |

Full installation instructions: **[docs/SETUP.md](docs/SETUP.md)** · Device benchmarks, latency budget and war stories: **[docs/DEVICE.md](docs/DEVICE.md)**.

## Repository layout

```
echo-companion/
├── server.py            # stdlib asyncio HTTP + WebSocket daemon (127.0.0.1:8080): ear loop, wake word, fast router, API
├── start.sh / stop.sh   # start/stop the stack (llama-server on :8081 + server.py on :8080)
├── launch.sh            # one-tap launcher for the Termux:Widget shortcut (start if needed + open the eyes UI)
├── static/index.html    # #000000 OLED eyes UI (Canvas) + WS client + content card
├── tools/
│   ├── audio.py         # recording, OggStreamReader, VAD features, whisper, piper TTS + chime
│   ├── camera.py        # on-demand termux-camera-photo → ffmpeg 512 px JPEG → captures/
│   ├── weather.py       # termux-location / IP → Open-Meteo (card + one spoken sentence)
│   ├── places.py        # location → OpenStreetMap Overpass API (list card + top 3 spoken)
│   ├── location.py      # location chain: IP geolocation → termux-location passive/GPS (cached 10 min)
│   ├── memory.py        # long-term memory: facts.json + facts.md + turns.jsonl (add/search/remove/recall)
│   └── search.py        # connectivity check + DuckDuckGo / Google News RSS / Wikipedia / Bing Images
├── tests/
│   ├── gate_d.py        # WebSocket test: 4 eye states, show_card auto/manual hide, ping
│   ├── router_test.py   # unit tests: route_intent, find_wake, _pick_camera (81 checks)
│   ├── memory_test.py   # unit tests: fact storage, search, answers, turn log (20 checks)
│   ├── turn.py          # drive a text/voice turn and print the pipeline summary
│   └── voice_e2e.py     # speaker→mic voice query end-to-end
├── scripts/             # helpers for ~/ai/scripts: start-server.sh (llama-server), chat-test.sh, vision-test.sh, …
├── kiosk/               # Echo Kiosk: 12 KB fullscreen WebView shell app (AndroidManifest.xml, src/, build.ps1, EchoKiosk.apk)
├── docs/
│   ├── SETUP.md         # full from-scratch install on the phone
│   ├── DEVICE.md        # benchmarks, latency budget, engineering notes
│   └── screenshots/
├── LICENSE              # MIT
└── README.md
```

## Quick start (on the phone)

The code expects this layout in Termux's home:

```
~/ai/companion/        ← this repository
~/ai/scripts/          ← scripts/ from this repository (start-server.sh, stop-server.sh, …)
~/ai/models/qwen/      ← Qwen3.5-0.8B-Q4_K_M.gguf + mmproj-08B-F16.gguf
~/ai/models/whisper/   ← ggml-base.en.bin + ggml-tiny.en.bin
~/ai/models/piper/     ← en_US-lessac-medium.onnx + .onnx.json
~/ai/whisper.cpp/build/bin/whisper-cli
```

```bash
bash ~/ai/companion/start.sh      # starts llama-server (:8081, if down) + companion server (:8080)
# open http://127.0.0.1:8080 in Jelly, tap once for full-screen
bash ~/ai/companion/stop.sh       # stop everything
tail -f ~/ai/companion/logs/server.log
```

### One tap on the phone

For day-to-day use there is a one-tap launcher: `launch.sh` starts the stack only if it is not already answering, waits for the API and opens the eyes page **full-screen** in the **Echo Kiosk** app (`kiosk/`). Cold start (stopped → eyes on screen) measured **8 s**; warm start **1 s**.

**Echo Kiosk** is a 12 KB Android app (one `Activity`, one `WebView`): it loads `http://127.0.0.1:8080` with no browser chrome at all — no URL bar, no status bar, no navigation bar, no tap needed — keeps the screen on, retries every 1.5 s while the server is still starting, and sends itself to the background on Back (the page and its WebSocket stay alive, so the next launch is instant). Build it yourself with `kiosk/build.ps1` (javac → d8 → aapt2 → zipalign → apksigner, no Gradle) or install the prebuilt `kiosk/EchoKiosk.apk`. If the kiosk app is not installed, `launch.sh` falls back to Jelly via `termux-open-url`.

One-time setup (already done on the reference phone; reproducible with `scripts/install-phone-shortcuts.sh`):

1. Install **Termux:Widget** and **Termux:Boot** from F-Droid (same shared user as Termux).
2. Run `bash ~/ai/companion/scripts/install-phone-shortcuts.sh` — it creates:
   - `~/.shortcuts/tasks/Echo` → runs `launch.sh` (start + open UI)
   - `~/.shortcuts/tasks/Echo Stop` → runs `stop.sh`
   - `~/.termux/boot/00-companion.sh` → starts the stack ~8 s after boot (Termux:Boot)
   - `allow-external-apps = true` in `~/.termux/termux.properties`
3. **Allow the background task to open the browser** — Android 10+ blocks activities started from a background task (the task runs but the page never appears; logcat shows `Abort background activity starts from 10161`). Grant Termux the *Draw over other apps* appop once from a PC:
   ```bash
   adb shell appops set com.termux SYSTEM_ALERT_WINDOW allow
   adb shell appops set com.termux.api SYSTEM_ALERT_WINDOW allow
   adb shell appops set com.termux.widget SYSTEM_ALERT_WINDOW allow
   ```
   (or on the phone: Settings → Apps → Termux → Advanced → Draw over other apps → Allow). Logcat then confirms: `Background activity start for com.termux allowed because SYSTEM_ALERT_WINDOW permission is granted`.
4. Install **Echo Kiosk** (fullscreen shell, optional but recommended — otherwise Jelly's URL bar shows until you tap): `adb install -r kiosk/EchoKiosk.apk`.
5. On the home screen: touch & hold an empty spot → **Widgets** → **Termux:Widget** → drag the shortcut widget out → pick **Echo**.

After that: tap **Echo** on the home screen → the stack starts (if needed) and **Echo Kiosk opens the eyes full-screen directly** — no URL bar, no extra tap; just say *"Echo, …"*. With Termux:Boot the servers are already running after a reboot, so the tap only opens the UI.

Then just talk:

- **"Echo, what's the weather?"** → weather card + one spoken sentence (no LLM in the loop).
- **"Echo, find nearby restaurants"** → closest 8 places on a card, top 3 spoken.
- **"Echo, what do you see?"** → front camera 512 px photo + 0.8B vision answer on a card, spoken aloud.
- **"Echo, what is the capital of Australia?"** → DuckDuckGo top 3 → 2-sentence summary card + speech.
- Offline → local answers, clean messages, no crashes.

From a PC on the same USB cable: `adb forward tcp:18080 tcp:8080` → `http://127.0.0.1:18080/api/status`.

## HTTP & WebSocket API

Base URL `http://127.0.0.1:8080`.

| Method | Path | Notes |
|---|---|---|
| GET | `/` | eyes UI (`static/index.html`) |
| GET | `/ws` | WebSocket. Server → `state` `{state}`, `show_card` `{title,text,image_url,duration_s}`, `hide_card`, `transcript` `{role,text,final?,note?}`. Client → `tap`, `hello`, `ping`, `card_dismissed`. |
| GET | `/captures/<file>` | camera captures saved by `camera.py` |
| GET | `/api/health` | `{ok, state, clients, busy}` |
| GET | `/api/status` | state, online, wifi, battery, llama health, clients, card, ear summary |
| GET | `/api/battery` | `termux-battery-status` (cached 10 s) |
| GET | `/api/net` | `{online, wifi}` |
| GET | `/api/last_turn` | last turn summary (`input`, `intent`, `reply`, `tools`, `weather`/`places`/`search`/`vision`, `tts`, `stt_seconds`, `started`, `done`, `status`) |
| GET | `/api/weather` | raw weather result (`spoken`, `card_title`, `card_text`, current + today/tomorrow) |
| GET | `/api/places?q=nearby+pharmacy` | raw nearby-places result (`label`, `items`, `spoken`, `card_text`) |
| GET | `/api/memory` | long-term memory: `facts` list + `stats` (`facts`, `turns`, storage paths) |
| POST | `/api/memory` | `{"action":"add","text":"..."}` · `{"action":"forget","query":"..."}` · `{"action":"clear"}` · `{"action":"search","query":"..."}` |
| GET | `/api/ear` | ear + wake state: `mode`, `checks`, `triggers`, `last_score`, thresholds, `wake_enabled`, `wake_names`, `wake_hits`, `last_ignored` |
| POST | `/api/ear` | `{"enabled": false}` — pause/resume hands-free listening |
| GET | `/api/wake` | wake word state: `enabled`, `names`, `window_s`, `hits`, `window_remaining_s`, `last_ignored` |
| POST | `/api/wake` | `{"names": "echo,eko"}` (or list; `""`/`"off"` disables the wake word → any speech triggers) |
| POST | `/api/text` | `{"text":"...", "speak":true}` — run a turn through the router |
| POST | `/api/listen` | record `LISTEN_SECONDS` (default 5 s) → STT → turn |
| POST | `/api/card` | `{"title","text","image_url","duration_s"}` — show card (eyes shrink to the corner) |
| POST | `/api/hide_card` | hide the card now |
| POST | `/api/state` | `{"state":"idle|listening|thinking|speaking|angry"}` — force state (testing; `angry` auto-cools to idle after 6 s) |
| POST | `/api/say` | `{"text":"..."}` — TTS only |
| POST | `/api/search` | `{"query":"...", "want_image":false}` — raw search result |

## Configuration

Environment variables read by `server.py` (all optional):

| Variable | Default | Meaning |
|---|---|---|
| `COMPANION_HOST` / `COMPANION_PORT` | `127.0.0.1` / `8080` | HTTP + WebSocket bind address |
| `COMPANION_LLAMA_URL` | `http://127.0.0.1:8081` | llama-server base URL |
| `COMPANION_LISTEN_SECONDS` | `5` | tap-to-talk recording length |
| `COMPANION_VISION_MAX_DIM` | `512` | max image side sent to the vision model |
| `COMPANION_FRONT_CAMERA_ID` / `COMPANION_REAR_CAMERA_ID` | `1` / `0` | camera ids; the default camera is the **front** one |
| `COMPANION_VISION_CAMERA_ID` | front id | default camera when the request doesn't name one |
| `COMPANION_VAD` | `1` | hands-free ear on/off (`0` = tap-to-talk only) |
| `COMPANION_VAD_RMS` / `COMPANION_VAD_HF` | `350` / `0.22` | speech thresholds (0.25 s window RMS, high-frequency ratio) |
| `COMPANION_VAD_END_SILENCE` / `COMPANION_VAD_MAX_UTTER` | `0.9` / `12` | end-of-utterance silence, max utterance seconds |
| `COMPANION_VAD_ROTATE` / `COMPANION_VAD_COOLDOWN` | `300` / `1.6` | idle stream rotation, pause after speaking |
| `COMPANION_WAKE_WORD` | `echo` | comma-separated wake names/aliases; empty = wake word off |
| `COMPANION_WAKE_WINDOW_S` / `COMPANION_WAKE_CHIME` | `10` / `1` | listening window after the name; chime on/off |
| `COMPANION_ANGRY_HOLD_S` | `6` | seconds the RED angry eyes stay on after an angry reply, then cool down to idle |
| `COMPANION_MEMORY_DIR` | `~/ai/companion/memory` | folder for `facts.json`, `facts.md`, `turns.jsonl` (persistent storage) |

`llama-server` flags (see `scripts/start-server.sh`): `-c 2048 -np 1 -t 4 -tb 6 -fa on --reasoning off --cache-reuse 256 --image-max-tokens 1024 --host 127.0.0.1 --port 8081 --no-webui`.

## Performance (measured on the S9+, Exynos 9810, CPU-only, Qwen3.5-0.8B)

| Path | Time | Notes |
|---|---|---|
| Weather | **0.40 s** cold location · **0.01 s** cached | Open-Meteo + IP location, no LLM |
| Nearby places | **0.22–0.6 s** | Overpass API, no LLM |
| Long-term memory: remember / recall / forget | **0.01–0.03 s** (~0.2 s list with card) | facts.json on internal storage, no LLM |
| Angry reply (insult) | **0.01 s** (+ TTS) | canned grumpy line, no LLM; RED eyes held 6 s after the reply |
| Echo Kiosk one-tap launch (warm / cold) | **1 s** / **8 s** | launch.sh → fullscreen WebView shell, no URL bar |
| Chat with a remembered fact (*"Suggest a dessert after my favourite food"*) | ~5 s | relevant facts injected into the prompt → *"After your pizza, try a chocolate fondant…"* |
| Offline weather / places | **0.01 s** | connectivity cached → instant spoken message |
| Chat reply (*"What is 12 times 12?"*) | **2–4 s** (identical repeat: 1.1 s) | 114-token prompt at ~35 tok/s prefill + ~14 tok/s generation |
| Search + 2-sentence summary | **7–9 s** | DDG fetch ~1.5 s + 0.8B summary (≈218-token prompt, ~0.5 s gen) |
| Vision (512 px, ~330 image tokens) | **17–20 s** | 15 s prompt + 1.6 s gen on the 0.8B model |
| Whisper `base.en` (command) / `tiny.en` (wake gate) | 6–8 s / 1.4–3.2 s | 4–6 s utterance |
| TTS time-to-first-audio | ~1.5–3.1 s | pipelined clauses/sentences, then real-time playback |
| Wake word → command → weather (voice, incl. TTS) | ~19 s total | STT 8.3 s + weather 0.4 s + TTS synth 3–4 s + 7 s playback |
| llama-server (0.8B) | prefill **26–36 tok/s**, generation **14.4 tok/s** | vs 13–14 / 6.8 tok/s for the earlier 2B model |

RAM with llama-server + companion running: ~2.8 GB available of 5.5 GB. The 2018 Exynos 9810 CPU is the limit — see [docs/DEVICE.md](docs/DEVICE.md).

## Testing

```bash
# on the phone (Termux)
python ~/ai/companion/tests/gate_d.py http://127.0.0.1:8080      # WebSocket states + card show/dismiss
python -u ~/ai/companion/tests/turn.py text "What is the weather?"             # routes to weather
python -u ~/ai/companion/tests/turn.py text "Find nearby restaurants"          # routes to places
python -u ~/ai/companion/tests/turn.py text "What do you see?"                 # routes to vision
python -u ~/ai/companion/tests/turn.py text "What is 12 times 12?"             # routes to chat
python -u ~/ai/companion/tests/turn.py text "What is the capital of Australia?"  # routes to search + summary
python -u ~/ai/companion/tests/voice_e2e.py "What is the latest news about OpenAI?"   # speaker → mic E2E
python ~/ai/companion/tools/weather.py                           # raw weather JSON
python ~/ai/companion/tools/places.py "nearby pharmacy"          # raw places JSON
python ~/ai/companion/tools/memory.py list                       # stored facts + stats
python -u ~/ai/companion/tests/turn.py text "Remember that I like coffee"
python -u ~/ai/companion/tests/turn.py text "What do you remember?"
python ~/ai/companion/tests/router_test.py                       # router/wake/camera unit tests (81 checks)
python ~/ai/companion/tests/memory_test.py                       # memory storage unit tests
python -u ~/ai/companion/tests/turn.py text "you are stupid"     # routes to angry -> RED eyes, grumpy reply
python ~/ai/companion/tools/audio.py selftest 3                  # record → STT → piper → play
python ~/ai/companion/tools/camera.py 512 1                      # capture, resize, <300 KB check
python ~/ai/companion/tools/search.py --check                    # connectivity
```

Verified: router/wake/camera unit tests (81/81 incl. 15 angry insults + 4 non-insults), angry mood end-to-end (insult → grumpy TTS reply with RED eyes → 6 s glare hold → idle, ear still responsive; `/api/state angry` auto-cools), weather card + speech, nearby restaurants/pharmacies, search summary, front-camera vision at 512 px, offline fallbacks (Wi-Fi off: weather/places instant message, search/chat local answers), hands-free wake word → weather with card + TTS, WebSocket state/card test, crash-buffer clean.

## Design notes

- **Zero-lag routing:** the old design let the 2B model choose tools over 2–3 LLM rounds (25–80 s per turn). Now a deterministic regex router picks `angry / remember / recall / forget / weather / places / vision / search / chat` in microseconds and only uses the LLM where language is actually needed — angry reactions, memory, weather and places never touch the LLM at all.
- **Angry mood (red eyes):** insults matched by `_RX_ANGER` (checked first in `route_intent`; requires "you're/you are/ur" or an article/noun form like "you idiot", so *"what do you mean"* doesn't false-trigger) skip the LLM entirely: a random grumpy one-liner is spoken with the WebSocket state set to `angry`, which turns the eyes red in the UI (the only state where the colour changes). `_arm_calm_down()` holds the glare for `ANGRY_HOLD_S` after speech and then goes back to idle; the hold timer is cancelled while TTS is still playing so the eyes never flicker back to cyan mid-sentence. In the ear loop `angry` behaves like `idle` (wake word still works while Echo is fuming).
- **Long-term memory on storage:** `memory/facts.json` is written atomically (tmp + rename) with a human-readable `facts.md` mirror; `memory/turns.jsonl` is an append-only log of every completed turn (trimmed to the newest half beyond 5000 lines). Fact retrieval is a stopword-filtered keyword-overlap score (no embeddings, no extra deps). *"What's my …?"* questions whose content words all appear in one fact are answered directly; other chat prompts get up to 4 relevant facts as `Remembered facts: …`; the previous exchange is reloaded from `turns.jsonl` on startup.
- **Qwen3.5-0.8B instead of 2B:** prefill jumps from ~14 to ~26–36 tok/s and generation from ~6.8 to ~14.4 tok/s, with the mmproj vision projector working unchanged. `-fa on` and `--reasoning off` keep it light; `--cache-reuse 256` reuses identical prompt prefixes (a repeated chat prompt processes 4 tokens instead of 114).
- **Location on a de-Googled phone:** LineageOS has no `network` location provider, `termux-location -p passive/gps` times out indoors, so `location.py` gets coordinates from IP geolocation (ipwho.is → ip-api.com) first and only then tries `termux-location` (passive, then GPS). Cached 10 minutes. `ACCESS_BACKGROUND_LOCATION` is granted to Termux:API so the termux-location fallback is allowed to run.
- **Why Ogg/Opus for the live ear?** `termux-microphone-record` m4a files are unreadable until the `moov` atom is written on stop, and stopping/restarting the recorder creates a 0.6–0.9 s dead-air splice that ate words ("fingers", "is it"). `-e opus` writes Ogg pages progressively, so `OggStreamReader` parses complete pages from the growing file, prepends the OpusHead/OpusTags header and pipes chunks through `ffmpeg -f ogg -i pipe:0`. One recording, zero gaps.
- **Why two whisper models?** `base.en` takes 6–8 s per utterance — fine for the command, too slow for a wake gate. `tiny.en` with greedy decoding runs in 1.4–3.2 s and only has to answer "is the name in here?".
- **Why hf_ratio for VAD?** RMS alone can't tell speech from a desk thump or low-frequency rumble (one was RMS 3400+ — whisper called it "(thunder rumbling)"). `RMS(x[n]−x[n−1])/rms` is ~0.03 for rumble and ~0.6 for speech.
- **Front camera by default:** the companion sits facing you, so vision uses camera id 1 unless the phrase names the rear/back camera ("switch to the rear camera…", "what's behind you").
- **Termux:API crash hardening:** `MicRecorderService.onDestroy()` calls `MediaRecorder.stop()` unguarded; stopping a recording younger than ~0.5 s throws `stop failed` and crashes the `com.termux.api` process, after which mic commands hang. `stop_recording(min_age=0.9)` never sends `-q` too early, the ear's cleanup never stops the mic while a turn is busy, and `/api/status` runs termux-api helpers in threads.
- **Search sources:** DuckDuckGo HTML via POST (GET returns a 202 challenge), Google News RSS for news-intent queries, Wikipedia API as fallback, Bing Images for card images; Overpass main endpoint needs a User-Agent header (otherwise 406), with the kumi.systems mirror as fallback.

## Limitations & ideas

- 0.8B model quality: great for short chat and 2-sentence summaries, occasionally quirky; vision is descriptive rather than precise. The 2B model can still be swapped in (`start-server.sh`) for better answers at ~2× the latency.
- Vision at 512 px is prompt-bound (~330 image tokens × ~30 tok/s ≈ 11–15 s). A smaller image or a smaller image-token cap would cut it, at the cost of detail.
- The wake gate still runs a tiny whisper pass on every speech utterance. A dedicated keyword spotter would cut idle CPU further.
- No Android TTS engine is installed, so the `termux-tts-speak` fallback needs eSpeak NG (or similar) if piper ever fails.
- Tested on LineageOS 20 on `star2lte`; other Termux-capable Android devices should work with the same layout (adjust camera ids / thread counts).

## License

[MIT](LICENSE). Built on the shoulders of [llama.cpp](https://github.com/ggml-org/llama.cpp), [whisper.cpp](https://github.com/ggml-org/whisper.cpp), [piper](https://github.com/rhasspy/piper) (Termux CLI build), Qwen3.5-0.8B, [Open-Meteo](https://open-meteo.com), [OpenStreetMap / Overpass](https://overpass-api.de), and [Termux](https://termux.dev) + Termux:API.
