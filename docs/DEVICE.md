# Device & engineering notes

Everything here was measured on the reference device. Numbers are medians of a few runs on mains power, Wi-Fi on, llama-server warm.

## Device

| Property | Value |
|---|---|
| Model | Samsung Galaxy S9+ `SM-G965F`, codename `star2lte` |
| SoC | Exynos 9810 (arm64-v8a) — 4 performance + 4 efficiency cores, CPU-only inference |
| RAM | 6 GB (5.5 GiB visible); ~3.3 GB available on an idle LineageOS install |
| Storage / display | 64 GB (51 GB `/data`), 1440×2960 OLED (420 dpi) |
| OS | LineageOS 20.0 (`20.0-20241227-NIGHTLY-star2lte`), Android 13, **no GApps/GMS** |
| Bootloader / root | unlocked, no root |
| Termux | `com.termux` 0.119.0-beta.3 + `com.termux.api` 0.54.1 (F-Droid) |
| Toolchain | Python 3.14.11, ffmpeg 9.1, clang 21.1.8, cmake 4.5.2, llama-cpp 1.2.0, espeak 1.52 |

## Models

| Role | File | Size |
|---|---|---|
| LLM (Q4_K_M) | `Qwen3.5-0.8B-Q4_K_M.gguf` (unsloth/Qwen3.5-0.8B-GGUF) | 532,517,120 B |
| Vision projector | `mmproj-08B-F16.gguf` (from the same repo, `mmproj-F16.gguf`) | 204,987,232 B |
| STT commands | `ggml-base.en.bin` (whisper.cpp) | 147,964,211 B |
| STT wake gate | `ggml-tiny.en.bin` (whisper.cpp) | 77,704,715 B |
| TTS voice | `en_US-lessac-medium.onnx` + `.onnx.json` (piper) | 63.2 MB |

The previous brain — `Qwen3.5-2B-Q4_K_M.gguf` (1.28 GB) + `mmproj-F16.gguf` (668 MB) — is still on disk and can be swapped back into `scripts/start-server.sh` for better answer quality at roughly half the speed.

RAM with llama-server (0.8B) + companion running: **~2.8 GiB available** of 5.5 GiB.

## Benchmarks

### llama-server (Qwen3.5-0.8B Q4_K_M, `-c 2048 -np 1 -t 4 -tb 6 -fa on --reasoning off --cache-reuse 256`, CPU-only)

| Metric | 0.8B (current) | 2B (previous) |
|---|---|---|
| Prompt processing (prefill) | **26–36 tok/s** | 13–14 tok/s |
| Generation | **14.4 tok/s** | 5.8–6.8 tok/s |
| Model load → `/health` ok | ~4 s | ~5 s |
| Chat prompt (114 tok) | 3.3 s | ~8–12 s warm |
| Identical repeated prompt | 4 new tokens (cache hit) + gen | similar with `--cache-reuse` |

Thread tuning (from the 2B `llama-bench` run, pp64 / tg32 tok/s): 4 threads 13.18 / **6.73** · 6 threads 14.07 / 6.26 · 8 threads 14.81 / 5.79 → big cores only, `-t 4 -tb 6`.

### End-to-end latency (text turns, no TTS)

| Path | Measured | Breakdown |
|---|---|---|
| **Weather** (`route_intent → weather`) | **0.40 s** cold location, **0.01 s** cached | IP geolocation (ipwho.is ~0.3 s) + Open-Meteo (~0.1 s); no LLM |
| **Places** (`route_intent → places`) | **0.22–0.6 s** | Overpass API query + sort; no LLM |
| **Chat** (*"What is 12 times 12?"*) | **2–4 s** (identical repeat 1.1 s) | 114-token prompt × ~35 tok/s + 13 tokens × 14.6 tok/s |
| **Chat** (*"Tell me a joke"*) | **2 s** | 40-token prompt + 15 tokens gen |
| **Search + summary** (*"What is the capital of Australia?"*) | **7–9 s** | DuckDuckGo fetch ~1.5 s + 218-token summary prompt (6.1 s) + 8 tokens gen (0.5 s) |
| **Vision** (512 px, ~330 image tokens) | **17–20 s** | 397-token prompt (15.3 s @ 26 tok/s) + 24 tokens gen (1.6 s) + camera 1–2 s |
| **Offline weather / places** | **0.01 s** | connectivity check cached → instant spoken message |
| **Offline search** → local chat answer | ~2.2 s | 0.8B direct chat |

Voice adds: wake gate whisper `tiny.en` 1.4–3.2 s per utterance (greedy), command whisper `base.en` 6–8 s (4–6 s utterance, `-nf`), piper synthesis ~0.6× realtime (pipelined per sentence / comma clause: first audio 1.5–3.1 s for a multi-clause reply). A complete wake-word → weather → spoken reply turn measured **~19 s** end-to-end (STT 8.3 s, weather 0.4 s, TTS synth ~3–4 s, playback 7.0 s).

### Vision image tokens

| Image | Image tokens | 2B time | 0.8B time |
|---|---|---|---|
| full-res camera photo (~4 MB) | >2048 → 400 error | — | — |
| 640 px | ~587 | ~70 s | (too slow) |
| 512 px (current default) | ~330 | — | **~17–20 s** total |
| 448 px | ~296 | 37 s | ~12–14 s |

Client-side ffmpeg downscaling is mandatory (the server's image token grid scales with pixel count).

## Verification record

| Check | Result |
|---|---|
| Router unit tests (30 phrases) | 30/30 intents correct (`weather` / `places` / `vision` / `search` / `chat`) |
| Weather | *"What is the weather?"* → intent `weather`, card + *"It's 4 degrees and moderate drizzle in Vilnius, with a high of 5 and a low of 2, and a 100 percent chance of rain."* |
| Places | *"Find nearby restaurants"* → *"Closest restaurants: McDonald's (200 m), Neringa Restoranas (290 m), and 400 laipsnių (290 m)."* + 8-item card; *"nearby pharmacy"* → Camelia 290 m, Gamybinė vaistinė 350 m, Lukiškių vaistinė 440 m + card |
| Search | *"What is the capital of Australia?"* → DuckDuckGo 3 results (+ image) → *"The capital of Australia is Canberra."* + card |
| Vision | *"What do you see?"* → `camera=front id=1`, 512 px capture, vision answer + photo card |
| Chat | *"What is 12 times 12?"* → *"12 times 12 equals 144."* (4 s, repeat 1.1 s); *"Tell me a joke"* → 2 s |
| Offline (Wi-Fi + data off) | weather → *"I'm offline right now, so I can't check the weather…"* (0.01 s); places → offline message; *"What is the capital of Australia?"* → *"Australia's capital is Canberra."* (local, 2.2 s); math → correct |
| Voice E2E (speaker → mic) | *"Echo, what's the weather?"* → wake stripped → intent `weather` → card + piper TTS (6.98 s speech), ~19 s total |
| Long-term memory | `Remember that my favourite food is pizza` → *"Got it. Your favourite food is pizza."* (0.29 s); `My name is Amine` → *"Got it. Your name is Amine."* (0.02 s); `Remember that I like coffee`; `What do you remember?` → card + *"I remember 3 things. Your favourite food is pizza. Your name is Amine. You like coffee."* (0.03 s); `What's my name?` → *"Your name is Amine."* (0.02 s); `What's my favourite food?` → *"Your favourite food is pizza."* (direct, chat intent, 0.01 s); `Do I like coffee?` → *"You like coffee."*; `Do you remember my favourite food?` / `What did I tell you about coffee?` → answered from memory; **facts survived a companion restart**; `Suggest a dessert after my favourite food` → *"After your pizza, try a chocolate fondant with vanilla ice cream."* (fact injected into the 0.8B prompt, 5 s); `Forget about my favourite food.` → *"Okay, I forgot: my favourite food is pizza."*; `Forget everything.` → *"Okay, I cleared all 2 of my memories."*; voice `Echo, remember that I like tea.` → *"Got it. You like tea."* + TTS (first audio 2.4 s); `turns.jsonl` logged all 16+ turns; `facts.md` mirror on disk. Unit tests: `memory_test.py` 20/20, `router_test.py` 62/62. |
| Hands-free ear (earlier) | *"Echo."* → chime + 10 s window → *"What is the capital of France?"* → *"Paris."*; *"Echo, what is two plus two?"* → *"2 plus 2 equals 4."*; non-wake speech ignored |
| One-tap launcher | `launch.sh` warm: **1 s** → Jelly focused on `http://127.0.0.1:8080`; cold (stack stopped, `before_http=000`): **8 s** → llama-server + companion up, UI opened, `turns.jsonl` (17 turns) intact. Termux:Widget 0.15.0 + Termux:Boot 0.8.1 installed (same shared user as Termux, uid 10161), shortcuts `~/.shortcuts/tasks/{Echo,Echo Stop}`, boot script `~/.termux/boot/00-companion.sh`, `allow-external-apps=true`; widget provider `com.termux.widget/.TermuxWidgetProvider` registered |
| Echo Kiosk (fullscreen shell) | Jelly shows its URL bar until the page receives a tap (browsers require a user gesture for the Fullscreen API), so `kiosk/` was built: a 12.7 KB APK (single `MainActivity` + `EchoWebClient`, immersive sticky fullscreen via `WindowInsetsController` + legacy flags, `FLAG_KEEP_SCREEN_ON`, `usesCleartextTraffic`, back = `moveTaskToBack`, main-frame error → retry every 1.5 s). Built without Gradle: `javac --release 11` (JDK 21) → `d8` 8.2.2 → `aapt2 link` → `aapt add classes.dex` → `zipalign` → `apksigner` (debug keystore). Gotchas: d8 8.2.2 throws an NPE on javac's anonymous inner class (`MainActivity$1`) → replaced with named top-level `EchoWebClient` + `MainActivity implements Runnable`; `pm path` fails from the Termux uid (`Failed transaction`) → `launch.sh` tests `am start -n com.echo.kiosk/.MainActivity` (rc=2 when missing) for the fallback instead. Verified: warm launch → focus `com.echo.kiosk/.MainActivity`, screenshot 1440×2960 with pure-black top band 110–260 px (no URL bar), pure-black bottom band (no nav bar), eyes centred; cold launch (stack stopped) **8 s** → kiosk in front, `state=idle`, ear listening, memory turns intact |
| Angry mood (red eyes) | Insult → `intent=angry` (no LLM) → grumpy one-liner spoken with the WebSocket state `angry`. UI `angry` state is the only one that changes colour: cyan `#8fd3ff` → **red `#ff3e34`**; narrowed eyes slanted inward (rotation via `drawEye(..., rot)` with local coordinates), thick V-shaped brows, furious tremble, pulsing red aura, anime anger mark (4 quadratic strokes), red steam particles; `COL` module var selects the active palette in `draw()`. Server: `_RX_ANGER` checked first in `route_intent` (requires "you're/you are/ur" or article/noun forms so *"what do you mean"* doesn't match), `ANGRY_HOLD_S=6`, `_arm_calm_down()`/`_cancel_calm_down()` timers (cancelled during TTS so the glare never flickers mid-reply, re-armed after speech), `angry` treated like `idle` in the ear loop so the wake word stays live. Verified: `POST /api/text "you are stupid"` → response 0.01 s, timeline `thinking → angry → idle`, TTS `ok`, no mid-TTS idle, ear listening; screenshot 98.6 % red pixels avg RGB (202,55,48); auto cool-down via `/api/state angry` verified; 81/81 router tests (15 insults + 4 non-insults) |
| Widget tap fix (BAL) | First real widget taps ran the task (`launch.log` entries, stack restarted when needed) but the UI never opened: logcat `E/ActivityTaskManager: Abort background activity starts from 10161` blocked `termux-open-url` from the background task. Fix: `appops set com.termux|com.termux.api|com.termux.widget SYSTEM_ALERT_WINDOW allow` (Draw over other apps). Re-verified from a background process: logcat `Background activity start for com.termux allowed because SYSTEM_ALERT_WINDOW permission is granted`, Jelly came to the front. Also noted: swiping Termux out of recents kills its child processes (llama-server/companion) — `launch.sh` then restarts the stack automatically in ~8 s |
| WebSocket / UI | 4 eye states, `show_card` auto-hide 2.5 s, manual hide, ping/pong; screenshots in `docs/screenshots/` |
| TTS pipelining | 2-sentence reply: first audio 2.66–3.8 s; long single sentence split at commas: first audio 3.11 s for a 7.2 s reply |
| Crashes | logcat crash buffer clean since the Termux:API hardening (see below) |

## Engineering notes (what broke and how it was fixed)

### 1. Zero-lag router (v3 architecture)

The v1/v2 pipeline let the LLM pick tools (`camera_capture`, `web_search`, `show_card`) over up to 3 rounds — 25–80 s per turn and occasional wrong tool choices. v3 replaces that with `route_intent(text)` in `server.py`: ordered regex matching → `weather`, `places`, `vision`, `search`, else `chat`. Weather and places never call the LLM. Chat/summary/vision prompts were shortened to cut prefill (0.8B prefill is ~30 tok/s, so every 30 tokens ≈ 1 s). Follow-up history is only attached to chat messages that look like follow-ups (pronouns, "and", "why", "more", …), keeping normal chat prompts at ~100 tokens.

### 2. Location on a de-Googled phone

`termux-location -p network` fails (`provider "network" does not exist` — no Google network location provider), `-p passive` hangs until timeout (no last-known fix), and `-p gps` returned nothing in 10 s indoors. `ACCESS_BACKGROUND_LOCATION` was granted to `com.termux.api` via `pm grant` so `termux-location` is at least allowed to run. `tools/location.py` therefore tries **IP geolocation first** (ipwho.is HTTPS → ip-api.com HTTP fallback; ipapi.co was rate-limited), then `termux-location -p passive` (1.5 s), then `-p gps` (4 s), and caches the result for 10 minutes. Cold weather call: 0.40 s (vs 3.1 s when `passive` was probed first).

### 3. Weather — Open-Meteo

`https://api.open-meteo.com/v1/forecast` with `current=temperature_2m,apparent_temperature,relative_humidity_2m,precipitation,weather_code,wind_speed_10m,is_day` and `daily=weather_code,temperature_2m_max,temperature_2m_min,precipitation_probability_max&forecast_days=2&timezone=auto`. WMO codes mapped to short descriptions (0 clear sky … 95 thunderstorm). Place name comes from the IP-geo city or Nominatim reverse geocoding.

### 4. Nearby places — Overpass API

- The main endpoint `https://overpass-api.de/api/interpreter` returns **406 Not Acceptable** unless a `User-Agent` header is sent (curl without UA fails; with UA it works). `places.py` sends `User-Agent: EchoCompanion/1.0 (Termux; Android)` and falls back to `https://overpass.kumi.systems/api/interpreter`.
- Query text maps to OSM filters: restaurants, cafés, pharmacy, ATM/bank, supermarket, fuel, hospital/clinic, hotel, parking, gym, post office, or a generic shop+amenity mix for "nearby shops".
- Radius 1200 m (retries with 3000 m if fewer than 3 named results), haversine distance, dedupe by name, top 8 on the card, top 3 spoken with distances and (when tagged) street addresses. Data © OpenStreetMap contributors.

### 5. The ear: from clips → one continuous Ogg/Opus stream

- **Clip + extra splice (v1)**: m4a is unreadable while recording (`moov atom not found`); the splice between the 1.4 s detection clip and the appended 4 s recording had **0.6–0.9 s of dead air** — words like *"fingers"* and *"is it"* vanished.
- **Fix (v2)**: `-e opus -f live.ogg` writes Ogg pages progressively, which ffmpeg *can* decode while the file grows. `OggStreamReader` parses complete pages, prepends the OpusHead/OpusTags header and decodes only new pages via `ffmpeg -f ogg -i pipe:0 -f s16le -`. One long recording holds the whole utterance; on 0.9 s of trailing silence it is sliced from the PCM buffer. Zero gaps, ~4–5 s faster per turn.

### 6. Voice activity detection: rms + high-frequency ratio

Room floor ~30–180 RMS; speech 500–7000+. Desk bumps reach 360–860 RMS and low-frequency rumble hit 3400+ (whisper: "(thunder rumbling)"). Per 0.25 s window:

```
hf_ratio = RMS(x[n] - x[n-1]) / rms      # ~0.02–0.07 for rumble/thumps, 0.4–0.8 for speech
```

A window counts as speech only if `rms >= 350 and hf_ratio >= 0.22`. Onset needs 3 consecutive qualifying windows (2 if one is ≥ 2.5× threshold); because the stream keeps recording, the confirmation window costs no audio. Chime tones (392/494 Hz → hf 0.15–0.19) sit below the threshold by design.

### 7. Wake word with whisper tiny.en

`base.en` takes 6–8 s — too slow for a wake gate — so every utterance is first checked with `tiny.en` greedy (1.4–3.2 s). `find_wake()` looks at the first word (or the second after a filler `hey/ok/yo/um/...`), exact or edit-distance similarity ≥ 0.7 ("ecko"/"ecco" match "echo"; "each" is distance 3/4 and does not). *"Echo"* alone → chime + 10 s listening window; *"Echo, …"* → command in the same utterance (base.en re-transcribes the same WAV; wake prefix stripped); anything else is ignored.

### 8. Termux:API crash hardening

`com.termux.api`'s `MicRecorderService.onDestroy()` calls `MediaRecorder.stop()` without catching exceptions. Stopping a recording younger than ~0.5 s throws `RuntimeException: stop failed` and crashes the plugin process; afterwards mic commands hang until their timeout (one cascade also left the interactive Termux shell without its `/sdcard` mount view until Termux was force-stopped and restarted). Protections:

- `audio.stop_recording(min_age=0.9)` refuses to send `-q` until the active recording is ≥ 0.9 s old (`_LAST_REC_START`), short 6 s timeout;
- the ear's cleanup never stops the mic while a turn is busy;
- `/api/status`, `/api/battery`, `/api/net` run termux-api helpers in worker threads so a slow plugin can never stall the HTTP/WS event loop;
- recovery: `adb shell am force-stop com.termux.api`; if the Termux shell loses `/sdcard`: `adb shell am force-stop com.termux` + reopen + `start.sh`.

### 9. Search sources (keyless, tested)

| Source | Works? | Notes |
|---|---|---|
| DuckDuckGo HTML | ✅ POST only | `POST https://html.duckduckgo.com/html/` with `q=…`; GET returns a 202 challenge. Titles/snippets parsed, `uddg=` links decoded. |
| Google News RSS | ✅ | Fresh dated headlines; used first for news-intent queries. |
| Wikipedia API | ✅ | Search + extracts + page thumbnails. |
| Bing Images HTML | ✅ | `murl` extraction for an optional card image. |
| SearXNG instances, Mojeek, Ecosia, Qwant, Brave, Startpage, Yahoo, Bing web | ❌ | challenges / 403 / 429 / JS-only / junk results |

### 10. Long-term memory (storage)

- Files under `~/ai/companion/memory/`: `facts.json` (`[{"id","text","created","source"}]`, written atomically via tmp + rename), `facts.md` (human-readable mirror), `turns.jsonl` (append-only log of every completed turn: `ts, source, intent, input, reply, tools, online`; trimmed to the newest 2500 lines beyond 5000). Folder override: `COMPANION_MEMORY_DIR`; excluded from git via `.gitignore`.
- Memory intents are routed before everything else: `remember` (*"remember that …"*, *"note that …"*, *"don't forget …"*, *"my name is …"*, *"call me …"*), `forget` (*"forget about …"*, *"forget everything"*, *"clear your memory"*), `recall` (*"what do you remember"*, *"what's my name"*, *"who am I"*, *"do you remember X"*, *"what do you know about X"*, *"what did I tell you about X"*, *"list memory"*). All three are answered in 0.01–0.03 s with no LLM call.
- Retrieval is a stopword-filtered keyword-overlap score (no embeddings, no extra dependencies). `answer_from_facts()` answers possessive questions (*"what's my favourite food?"*) directly when every content word matches one fact, rewriting first person → second person ("my name is Amine" → "Your name is Amine."); other chat prompts receive up to 4 relevant facts as `Remembered facts: …`; topic recall falls back to `search_turns()` (*"Earlier you said: …"*).
- Facts persist across restarts (verified), the last exchange is reloaded into `history` from `turns.jsonl` on startup, and *"what do you remember?"* shows a memory card with the latest facts and their save dates.
- Controlled via `GET/POST /api/memory` (`add`, `forget`, `clear`, `search`) or the CLI: `python tools/memory.py list|add|search|turns|clear`.

### 11. Misc

- llama.cpp on Termux has no GPU backend (`-ngl` ignored); `--reasoning off` suppresses Qwen thinking blocks; `llama-cli` in non-TTY prints nothing — always use `llama-server`'s HTTP API.
- Jelly (LineageOS browser) does not request `RECORD_AUDIO`, so browser-side mic capture isn't possible; the Termux ear does the listening and the browser is purely the eyes.
- Screen rotation locked to portrait; `policy_control immersive.full=*` is set, but the real fullscreen comes from the page's own `requestFullscreen()` on first tap.
- Piper TTS splits replies into sentences, and long single sentences at commas/semicolons, synthesising the next chunk while the previous one plays (`tts.first_audio_s`).
