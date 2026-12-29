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
| LLM (Q4_K_M) | `Qwen3.5-2B-Q4_K_M.gguf` (unsloth/Qwen3.5-2B-GGUF) | 1,280,835,840 B |
| Vision projector | `mmproj-F16.gguf` | 668,227,264 B |
| STT commands | `ggml-base.en.bin` (whisper.cpp) | 147,964,211 B |
| STT wake gate | `ggml-tiny.en.bin` (whisper.cpp) | 77,704,715 B |
| TTS voice | `en_US-lessac-medium.onnx` + `.onnx.json` (piper) | 63.2 MB |

RAM with llama-server loaded: ~2.6–2.9 GiB available (llama ~2.5 GB used incl. mmproj). Whisper and piper are transient processes; peak use during a voice turn stays within the free headroom — no OOM kills observed.

## Benchmarks

### llama.cpp threads (Q4_K_M, `llama-bench`, pp64 / tg32 tok/s)

| Threads | Prompt (pp64) | Generation (tg32) |
|---|---|---|
| **4** | 13.18 | **6.73** |
| 6 | 14.07 | 6.26 |
| 8 | 14.81 | 5.79 |

Chosen: `-t 4 -tb 6` (generation is the bottleneck; big-core-only wins on this SoC).

### Latency budget

| Stage | Measurement |
|---|---|
| llama-server generation | 5.8–6.8 tok/s (≈150–180 ms/token) |
| llama-server prompt processing | 13–14 tok/s |
| LLM round 1, cold prefix (~700 tok incl. system+tools) | ~52 s |
| LLM round 1, warm (prefix cached; ~150 new tok) | ~12 s |
| LLM tool round (search results fed back, ~250 new tok) | ~19 s |
| Whisper `base.en`, 4–6 s utterance (`-t 4 -nt -l en -nf`) | 6–8 s |
| Whisper `tiny.en`, greedy (`-nf -bs 1 -bo 1`) | 1.4–3.2 s |
| VAD onset detection | 0.5–0.75 s of speech (2–3 windows of 0.25 s) |
| Utterance finalisation after you stop talking | 0.9 s silence + ~0.1–0.3 s slice |
| Piper synthesis | ~0.6× realtime per sentence; first audio 2.7–3.8 s on a 2-sentence reply (pipelined) |
| Vision, 448 px (≈296 image tokens) | ~32.8 s prompt + ~4.4 s generation ≈ 37 s |
| Vision, 640 px (≈587 image tokens) | ~70.5 s — too slow, hence 448 px client-side downscale |
| Full-res camera photo (~4 MB) | exceeds the 2048-token context → 400 error; must be downscaled first |

End-to-end voice turns (wake word → spoken reply): simple local answer **~20–35 s**, web-search answer **~50–80 s**, camera/vision answer **~70–95 s**.

## Verification gates (all passed)

| Gate | What was verified |
|---|---|
| **A** | llama-server on `:8081`, `-c 2048 -t 4`: text smoke 6.4 s; 448 px vision smoke 36.2 s; `free -h` ≈ 2.8 GiB available, no OOM. |
| **B** | `tools/audio.py selftest 3`: record 3 s → ffmpeg → whisper → piper (4.4 s speech) → `termux-media-player`, exit 0. |
| **C** | `tools/camera.py 640 0|1`: 640×854 JPEG, 8.3 KB / 13.2 KB (both < 300 KB). |
| **D** | `tests/gate_d.py`: all four eye states cycled over WebSocket, `show_card` auto-hide after 2.51 s, manual `hide_card`, ping/pong. |
| **E** | Online: real voice query (spoken through the speaker → whisper) → `web_search` → grounded reply + card + piper TTS. Offline (Wi-Fi + data off): `online=false` → local answer ("Canberra … 144 … I am offline"). |

Functional checks after the final changes: wake word *"Echo."* → chime + 10 s window → *"What is the capital of France?"* → *"The capital of France is Paris."*; one-breath *"Echo, what is two plus two?"* → input *"what is 2 plus 2?"* → *"2 plus 2 equals 4."*; non-wake speech *"The quick brown fox…"* → silently ignored; *"Look at me and tell me what you see."* → `camera="front"` id 1; *"switch to the rear camera…"* → `camera="rear"` id 0.

## Engineering notes (what broke and how it was fixed)

### 1. The ear: from clips → one continuous Ogg/Opus stream

- **Clip + extra splice (v1)**: `termux-microphone-record` records m4a; the VAD listened in 1.4 s clips and on speech appended a second 4 s recording. A continuous-tone test showed **0.6–0.9 s of dead air at the splice** (each plugin recording also starts with ~0.27 s of silence) — words like *"fingers"* and *"is it"* vanished. m4a cannot be read while recording (`moov atom not found`).
- **Fix (v2)**: `-e opus -f live.ogg` writes **Ogg pages progressively**, which ffmpeg *can* decode while the file grows (verified live: 2.12 s → 3.68 s → final 5.20 s). `OggStreamReader` parses complete pages, prepends the OpusHead/OpusTags header and decodes only the new pages via `ffmpeg -f ogg -i pipe:0 -f s16le -`. One long recording holds the whole utterance; on 0.9 s of trailing silence the utterance is sliced from the PCM buffer. Zero gaps, ~4–5 s faster per turn.

### 2. Voice activity detection: rms + high-frequency ratio

Room floor is ~30–180 RMS; speech is 500–7000+. But desk bumps/Termux thumps reach 360–860 RMS and a loud low-frequency rumble hit RMS 3400+ (whisper transcribed it as "(thunder rumbling)"). Per 0.25 s window:

```
hf_ratio = RMS(x[n] - x[n-1]) / rms      # ~0.02–0.07 for rumble/thumps, 0.4–0.8 for speech
```

A window counts as speech only if `rms >= 350 and hf_ratio >= 0.22`. Onset needs 3 consecutive qualifying windows (2 if one is ≥ 2.5× threshold); because the stream keeps recording, the extra confirmation window costs no audio (utterance start is set back to the first qualifying window − 0.2 s). Chime tones (392/494 Hz → hf 0.15–0.19) sit below the threshold by design.

### 3. Wake word with whisper tiny.en

`base.en` takes 6–8 s — too slow for a wake gate — so every utterance is first checked with `tiny.en` greedy (1.4–3.2 s). `find_wake()` looks at the first word (or the second after a filler `hey/ok/yo/um/...`), exact or edit-distance similarity ≥ 0.7 ("ecko"/"ecco" match "echo"; "each" is distance 3/4 and does not). *"Echo"* alone → chime + 10 s listening window; *"Echo, …"* → command in the same utterance (base.en re-transcribes the same WAV; wake prefix stripped); anything else is ignored.

### 4. Prompt caching & latency

- System prompt + tool schemas (~500 tokens) are byte-identical every turn: date/time/network go into the user message. With `--cache-reuse 256`, round 1 drops from ~52 s (cold) to ~12 s (warm).
- History keeps only the previous exchange (`history[-2:]`); `max_tokens` 240.
- Whisper `-nf` skips temperature fallback (−1.2 s, same accuracy on clean speech).
- TTS is pipelined per sentence (synthesise next while the current one plays).
- Camera default is the **front** camera (the companion faces the user); `camera="rear"` only on explicit request.

### 5. Termux:API crash hardening

`com.termux.api`'s `MicRecorderService.onDestroy()` calls `MediaRecorder.stop()` without catching exceptions. Stopping a recording younger than ~0.5 s throws `RuntimeException: stop failed` and **crashes the whole plugin process**; afterwards mic commands hang until their timeout (and in one cascade the interactive Termux shell also lost its `/sdcard` mount view until Termux was restarted). Protections now in place:

- `audio.stop_recording(min_age=0.9)` refuses to send `-q` until the active recording is ≥ 0.9 s old (`_LAST_REC_START`), with a short 6 s timeout;
- the ear's cleanup never stops the mic while a turn is busy (the original race stopped a tap-turn's recording 0.3 s after it started);
- `/api/status`, `/api/battery`, `/api/net` run termux-api helpers in worker threads so a slow plugin can never stall the HTTP/WS event loop;
- recovery commands if the plugin ever wedges: `adb shell am force-stop com.termux.api`, and if the Termux shell lost `/sdcard`: `adb shell am force-stop com.termux` + reopen + `start.sh`.

### 6. Search sources (keyless, tested)

| Source | Works? | Notes |
|---|---|---|
| DuckDuckGo HTML | ✅ POST only | `POST https://html.duckduckgo.com/html/` with `q=…`; GET returns a 202 challenge. Titles/snippets parsed, `uddg=` links decoded. |
| Google News RSS | ✅ | Fresh dated headlines; used first for news-intent queries. |
| Wikipedia API | ✅ | Search + extracts + page thumbnails. |
| Bing Images HTML | ✅ | `murl` extraction for an optional card image. |
| SearXNG instances, Mojeek, Ecosia, Qwant, Brave, Startpage, Yahoo, Bing web | ❌ | challenges / 403 / 429 / JS-only / junk results |

### 7. Misc

- llama.cpp on Termux has no GPU backend (`-ngl` ignored); `-rea off` suppresses Qwen thinking blocks; `llama-cli` in non-TTY prints nothing — always use `llama-server`'s HTTP API.
- `-rea off` + `--no-webui` + `LLAMA_ARG_REPACK=0` are required for clean, stable operation on this device.
- Jelly (LineageOS browser) does not request `RECORD_AUDIO`, so browser-side mic capture isn't possible; the Termux ear does the listening and the browser is purely the eyes.
- Screen rotation locked to portrait; `policy_control immersive.full=*` is set, but the real fullscreen comes from the page's own `requestFullscreen()` on first tap.
