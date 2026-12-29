# Echo Companion

**A fully local, hands-free AI companion that lives on a Samsung Galaxy S9+ (LineageOS 20 / Android 13).**
Full-screen OLED eyes, a wake word ("Echo"), local speech recognition, local LLM + vision, local text-to-speech, an on-demand camera and online/offline web search — no cloud, no Google services, no PC in the loop.

<p align="center">
  <img src="docs/screenshots/idle.png" width="220" alt="Idle eyes"> &nbsp;
  <img src="docs/screenshots/states.png" width="480" alt="Listening / thinking / speaking states"> &nbsp;
  <img src="docs/screenshots/card.png" width="220" alt="Content card with corner eyes">
</p>

<p align="center"><em>idle · listening / thinking / speaking · content card (eyes shrink into the corner)</em></p>

---

## Features

- **Wake word "Echo"** — say *"Echo, what's the weather tomorrow?"* in one breath, or just *"Echo"* to get a soft chime + a 10-second listening window. Everything else is silently ignored. The name is configurable live (`POST /api/wake`).
- **Gap-free streaming "ear"** — one continuous Ogg/Opus recording (`termux-microphone-record -e opus`), parsed page-by-page *while it is still being written*. Speech is detected on the live PCM stream, so an utterance is captured as a single seamless slice — no clipped words.
- **Rumble-proof voice detection** — every 0.25 s window is scored by RMS *and* high-frequency content (`hf_ratio = RMS(x[n]−x[n−1]) / rms`), which separates speech (0.4–0.8) from desk bumps, fan hum and low-frequency rumble (0.02–0.07) even when the rumble is louder than your voice.
- **Local STT** — whisper.cpp: `tiny.en` (greedy, 1.4–3.2 s) gates the wake word, `base.en` transcribes the command.
- **Local LLM with tool calling** — `llama-server` (Qwen3.5-2B Q4_K_M + mmproj vision projector) on `127.0.0.1:8081`, OpenAI-compatible `/v1/chat/completions`, with three tools:
  - `camera_capture` — on-demand photo + vision answer. **Front camera by default** (it faces you); `camera="rear"` only when you ask for the rear/back camera.
  - `web_search` — keyless search (DuckDuckGo HTML, Google News RSS, Wikipedia, Bing Images) with a clean offline fallback.
  - `show_card` — slide a card over the eyes (title, text, image, countdown bar).
- **Local TTS** — piper (`en_US-lessac-medium`) with **pipelined sentence synthesis** (audio starts as soon as the first sentence is ready) and a `termux-tts-speak` fallback.
- **OLED eyes UI** — pure `#000000` page, Canvas-drawn eyes with four animated states, WebSocket auto-reconnect, tap-to-talk, tap-to-dismiss cards.
- **Prompt-cache-friendly brain** — byte-identical system prompt every turn (date/time/network live in the user message) + `--cache-reuse 256`, so the ~500-token system+tools prefix is reused and warm turns skip ~50 s of prefill.
- **Zero Python dependencies** — the server is stdlib-only `asyncio` (HTTP + WebSocket on the same port) and runs on Python 3.14 on Termux.
- **Runs on the phone** — kiosk browsing in LineageOS Jelly (first tap = true fullscreen), always-on charging, Termux wake-lock, optional Termux:Boot autostart.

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
                 │   server.py :8080  ──► llama-server :8081 (Qwen3.5-2B + mmproj) ──► tool loop:                       │
                 │        ▲                     ▲                                     camera_capture │ web_search │ show_card
                 │        │ WebSocket           │ /v1/chat/completions                     │            │           │
                 │        │ (state, show_card,   │                                           ▼            ▼           ▼     │
                 │        │  transcript)         └──────────────────────────────────  vision / search / card         │
                 │        │                                                                              │               │
                 │   Jelly (fullscreen) ◄── state: idle → listening → thinking → speaking → idle ──► piper TTS ─► speaker │
                 └──────────────────────────────────────────────────────────────────────────────────────────────────────┘
```

**Turn lifecycle:** `idle → listening → thinking → speaking → idle`.
Voice: ear captures → wake gate → whisper → LLM (≤3 tool rounds) → pipelined piper TTS → idle. Tap-to-talk records a fixed 5 s clip instead and skips the wake gate.

### Wake word flows

| You say | What happens |
|---|---|
| *"Echo, what is two plus two?"* | `tiny.en` sees the name + remainder → `base.en` re-transcribes the same WAV, the wake prefix is stripped → normal turn. |
| *"Echo."* | Soft two-note chime (392→494 Hz, too low-frequency to be mistaken for speech) + aqua listening eyes for 10 s. Your next sentence is the command. Silence → back to idle. |
| *"The quick brown fox…"* | No wake word → silently ignored (`last_ignored` on `/api/wake`). Eyes stay idle, no reply, no card, no TTS. |
| Tap the screen | Push-to-talk: records 5 s and runs it directly (no wake word needed). |

The matcher accepts the name as the first word or as the second word after a filler (`hey`, `ok`, `okay`, `hi`, `yo`, `um`, …), exact or within edit-distance similarity ≥ 0.7 of the configured aliases — so "ecko"/"ecco" match "echo", while "each", "gecko" or "please echo back…" do not.

## Hardware & software stack

| Layer | Choice |
|---|---|
| Device | Samsung Galaxy S9+ `SM-G965F` (`star2lte`) — Exynos 9810, 6 GB RAM, 1440×2960 OLED |
| OS | LineageOS 20.0 (Android 13), **de-Googled**, bootloader unlocked, no root |
| Runtime | Termux 0.119 + Termux:API 0.54 (F-Droid) |
| Brain | `llama-server` (llama.cpp, CPU-only) · Qwen3.5-2B Q4_K_M + `mmproj-F16` vision projector |
| STT | whisper.cpp — `ggml-base.en.bin` (commands, 148 MB) + `ggml-tiny.en.bin` (wake gate, 78 MB) |
| TTS | piper v2.0 (Termux CLI) + `en_US-lessac-medium` voice |
| Companion server | Python 3.14, standard library only (asyncio HTTP + WebSocket, no aiohttp) |
| UI | Plain HTML/CSS/Canvas in WebView (LineageOS Jelly), WebSocket client |
| Audio/vision plumbing | ffmpeg 9.1, Termux:API (`termux-microphone-record`, `termux-media-player`, `termux-camera-photo`, battery/wifi info) |

Full installation instructions: **[docs/SETUP.md](docs/SETUP.md)** · Device benchmarks, latency budget and war stories: **[docs/DEVICE.md](docs/DEVICE.md)**.

## Repository layout

```
echo-companion/
├── server.py            # stdlib asyncio HTTP + WebSocket daemon (127.0.0.1:8080): ear loop, wake word, tool loop, API
├── start.sh / stop.sh   # start/stop the stack (llama-server on :8081 + server.py on :8080)
├── static/index.html    # #000000 OLED eyes UI (Canvas) + WS client + content card
├── tools/
│   ├── audio.py         # recording, OggStreamReader, VAD features, whisper, piper TTS + chime
│   ├── camera.py        # on-demand termux-camera-photo → ffmpeg ≤640 px JPEG → captures/
│   └── search.py        # connectivity check + DuckDuckGo / Google News RSS / Wikipedia / Bing Images
├── tests/
│   ├── gate_d.py        # WebSocket test: 4 eye states, show_card auto/manual hide, ping
│   ├── turn.py          # drive a text/voice turn and print the pipeline summary
│   └── voice_e2e.py     # speaker→mic voice query end-to-end
├── scripts/             # helpers for ~/ai/scripts: start-server.sh (llama-server), chat-test.sh, vision-test.sh, …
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
~/ai/models/qwen/      ← Qwen3.5-2B-Q4_K_M.gguf + mmproj-F16.gguf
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

Then just talk:

- **"Echo, what do you see?"** → front camera photo + vision answer on a card, spoken aloud.
- **"Echo, what's the latest news about OpenAI?"** → web search (Google News RSS + DuckDuckGo) → short answer + results card.
- **"Echo, switch to the rear camera and describe what you see."** → rear camera (id 0).
- Offline → answers from local knowledge and says it is offline.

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
| GET | `/api/last_turn` | last pipeline summary (`input`, `reply`, `tools`, `vision`, `search`, `tts`, `stt_seconds`, `status`) |
| GET | `/api/ear` | ear + wake state: `mode`, `checks`, `triggers`, `last_score`, thresholds, `wake_enabled`, `wake_names`, `wake_hits`, `last_ignored` |
| POST | `/api/ear` | `{"enabled": false}` — pause/resume hands-free listening |
| GET | `/api/wake` | wake word state: `enabled`, `names`, `window_s`, `hits`, `window_remaining_s`, `last_ignored` |
| POST | `/api/wake` | `{"names": "echo,eko"}` (or list; `""`/`"off"` disables the wake word → any speech triggers) |
| POST | `/api/text` | `{"text":"...", "speak":true}` — run a chat turn |
| POST | `/api/listen` | record `LISTEN_SECONDS` (default 5 s) → STT → turn |
| POST | `/api/card` | `{"title","text","image_url","duration_s"}` — show card (eyes shrink to the corner) |
| POST | `/api/hide_card` | hide the card now |
| POST | `/api/state` | `{"state":"idle|listening|thinking|speaking"}` — force state (testing) |
| POST | `/api/say` | `{"text":"..."}` — TTS only |
| POST | `/api/search` | `{"query":"...", "want_image":false}` — raw search result |

## Configuration

Environment variables read by `server.py` (all optional):

| Variable | Default | Meaning |
|---|---|---|
| `COMPANION_HOST` / `COMPANION_PORT` | `127.0.0.1` / `8080` | HTTP + WebSocket bind address |
| `COMPANION_LLAMA_URL` | `http://127.0.0.1:8081` | llama-server base URL |
| `COMPANION_LISTEN_SECONDS` | `5` | tap-to-talk recording length |
| `COMPANION_VISION_MAX_DIM` | `448` | max image side sent to the vision model (≈300 image tokens ≈ 37 s) |
| `COMPANION_FRONT_CAMERA_ID` / `COMPANION_REAR_CAMERA_ID` | `1` / `0` | camera ids; the default camera is the **front** one |
| `COMPANION_VISION_CAMERA_ID` | front id | default camera when the model does not pass `camera` |
| `COMPANION_VAD` | `1` | hands-free ear on/off (`0` = tap-to-talk only) |
| `COMPANION_VAD_RMS` / `COMPANION_VAD_HF` | `350` / `0.22` | speech thresholds (0.25 s window RMS, high-frequency ratio) |
| `COMPANION_VAD_END_SILENCE` / `COMPANION_VAD_MAX_UTTER` | `0.9` / `12` | end-of-utterance silence, max utterance seconds |
| `COMPANION_VAD_ROTATE` / `COMPANION_VAD_COOLDOWN` | `300` / `1.6` | idle stream rotation, pause after speaking |
| `COMPANION_WAKE_WORD` | `echo` | comma-separated wake names/aliases; empty = wake word off |
| `COMPANION_WAKE_WINDOW_S` / `COMPANION_WAKE_CHIME` | `10` / `1` | listening window after the name; chime on/off |

`llama-server` flags (see `scripts/start-server.sh`): `-c 2048 -np 1 -t 4 -tb 6 --cache-reuse 256 --image-max-tokens 1024 -rea off --host 127.0.0.1 --port 8081 --no-webui`.

## Performance (measured on the S9+, Exynos 9810, CPU-only)

| Stage | Time |
|---|---|
| llama-server generation / prefill | **5.8–6.8 tok/s** / 13–14 tok/s |
| LLM round 1 (cold prefix ≈ 700 tok) | ~52 s → **~12 s warm** (prompt cache + `--cache-reuse 256`) |
| LLM tool round (search results in, ≈ 250 new tok) | ~19 s |
| Whisper `base.en` (command, 4–6 s audio) | 6–8 s (`-nf` skips temperature fallback) |
| Whisper `tiny.en` greedy (wake gate) | 1.4–3.2 s |
| Ear: speech onset → `listening` | ≤ 1 s; utterance finalized 0.9–1.1 s after you stop talking |
| TTS time to first audio (2-sentence reply) | 2.7–3.8 s (pipelined), then real-time playback |
| Vision (448 px ≈ 296 image tokens) | ~37 s prompt+gen, 40–55 s for the whole camera turn |
| Simple voice question, end to end | ~20–30 s |
| Web-search voice question | ~50–80 s |
| Camera/vision voice question | ~70–95 s |

RAM with llama-server + companion running: ~2.6–2.9 GB available of 5.5 GB. The remaining latency is the 2B model on a 2018 phone CPU — see [docs/DEVICE.md](docs/DEVICE.md) for the budget and the tuning that got here.

## Testing

```bash
# on the phone (Termux)
python ~/ai/companion/tests/gate_d.py http://127.0.0.1:8080      # WebSocket states + card show/dismiss
python -u ~/ai/companion/tests/turn.py text "What is the capital of France?"   # add --speak for TTS
python -u ~/ai/companion/tests/turn.py listen                    # tap-style 5 s voice turn
python -u ~/ai/companion/tests/voice_e2e.py "What is the latest news about OpenAI?"   # speaker → mic E2E
python ~/ai/companion/tools/audio.py selftest 3                  # record → STT → piper → play
python ~/ai/companion/tools/camera.py 640 1                      # capture, resize, <300 KB check
python ~/ai/companion/tools/search.py --check                    # connectivity
python ~/ai/companion/tools/search.py "latest news about OpenAI" --image
```

The project was verified against five gates (all passing): **A** llama-server on 8081 with `-c 2048 -t 4`, text + 448 px vision, no OOM · **B** audio round-trip (record 3 s → whisper → piper → play) · **C** camera capture resized to 640 px, 8–13 KB JPEG < 300 KB · **D** WebSocket all four eye states + `show_card` auto-hide 2.5 s + manual hide · **E** online voice query → `web_search` → grounded answer + card + TTS, and Wi-Fi-off → local answer.

## Design notes

- **Why Ogg/Opus for the live ear?** `termux-microphone-record` m4a files are unreadable until the `moov` atom is written on stop (`moov atom not found`), and stopping/restarting the recorder creates a 0.6–0.9 s dead-air splice that ate words ("fingers", "is it"). `-e opus` writes Ogg pages progressively, so `OggStreamReader` parses complete pages from the growing file, prepends the OpusHead/OpusTags header and pipes chunks through `ffmpeg -f ogg -i pipe:0`. One recording, zero gaps.
- **Why two whisper models?** `base.en` takes 6–8 s per utterance — fine for the command, too slow for a wake gate. `tiny.en` with greedy decoding runs in 1.4–3.2 s and only has to answer "is the name in here?".
- **Why hf_ratio for VAD?** RMS alone can't tell speech from a desk thump or low-frequency rumble (one was RMS 3400+ — whisper called it "(thunder rumbling)"). `RMS(x[n]−x[n−1])/rms` is ~0.03 for rumble and ~0.6 for speech.
- **Prompt caching:** `_system_prompt()` must stay byte-identical between turns. Date/time/network status are prepended to the user message instead; with `--cache-reuse 256` the ~500-token system+tools prefix is reused, which is the single biggest latency win on this hardware.
- **Front camera by default:** the companion sits facing you, so `camera_capture` uses camera id 1 unless the model passes `camera="rear"` — which the prompt only allows when you explicitly ask for the rear/back camera.
- **Termux:API crash hardening:** `MicRecorderService.onDestroy()` calls `MediaRecorder.stop()` unguarded; stopping a recording younger than ~0.5 s throws `stop failed` and crashes the `com.termux.api` process, after which mic commands hang. `stop_recording(min_age=0.9)` never sends `-q` too early, the ear's cleanup never stops the mic while a turn is busy, and `/api/status` runs termux-api helpers in threads.
- **Offline-first search fallback:** `search.py` does a fast TCP/HEAD connectivity check; offline it returns a clean note that the system prompt and tool message both surface ("answer from your own knowledge and say you are offline").

## Limitations & ideas

- 2B model quality: tool calling and factual grounding are decent but sometimes quirky; vision is descriptive rather than precise (finger counting is hit-or-miss).
- Latency is dominated by CPU-only inference (no usable GPU in Termux for llama.cpp). A smaller quant or model would speed it up at a quality cost; streaming the reply into TTS per clause is the next software win.
- The wake gate still runs a tiny whisper pass on every speech utterance (CPU ~1.5–3 s of 4 cores). A dedicated keyword spotter would cut idle CPU further.
- No Android TTS engine is installed, so the `termux-tts-speak` fallback needs eSpeak NG (or similar) if piper ever fails.
- Tested on LineageOS 20 on `star2lte`; other Termux-capable Android devices should work with the same layout (adjust camera ids / thread counts).

## License

[MIT](LICENSE). Built on the shoulders of [llama.cpp](https://github.com/ggml-org/llama.cpp), [whisper.cpp](https://github.com/ggml-org/whisper.cpp), [piper](https://github.com/rhasspy/piper) (Termux CLI build), Qwen3.5-2B, and [Termux](https://termux.dev) + Termux:API.
