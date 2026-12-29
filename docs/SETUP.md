# Setup — from a stock phone to a talking desk companion

This guide reproduces the exact stack this project was built and verified on: a **Samsung Galaxy S9+ (`SM-G965F`, codename `star2lte`)** running a de-Googled **LineageOS 20 (Android 13)** with everything inside Termux. It also lists the files, flags and commands so you can adapt it to another Termux-capable Android phone.

> ⚠️ **Never flash `starlte` (SM-G960F, S9) images or any other model's firmware on an S9+.** The two devices share a name but not their partition layout. Unlocking the bootloader wipes all data.

> 💡 **No PC required after setup.** A PC with `adb` is only used to push files, grant runtime permissions and tune kiosk settings.

---

## 1. Operating system

1. Unlock the bootloader (OEM unlock in Developer options → bootloader `Vol Down + Bixby + Power` → confirm).
2. Flash Lineage Recovery for `star2lte`, format data, and sideload an official LineageOS 20 build:
   `adb sideload lineage-20.0-*-nightly-star2lte-signed.zip`.
   (Details and gotchas are in the LineageOS wiki for `star2lte`; the stock ROM overwrites a custom recovery on normal boot, so reboot straight back into recovery after flashing it.)
3. Boot LineageOS, **skip Google services** (the build has none), enable Developer options + USB debugging.

## 2. Termux + Termux:API

Install both from **F-Droid** (same signing key — never mix Play Store and F-Droid builds):

- `com.termux` (0.119.x)
- `com.termux.api` (0.54.x)

Open Termux once so its bootstrap unpacks, then grant the add-on its runtime permissions:

```bash
adb shell pm grant com.termux.api android.permission.RECORD_AUDIO
adb shell pm grant com.termux.api android.permission.CAMERA
adb shell pm grant com.termux.api android.permission.POST_NOTIFICATIONS
adb shell pm grant com.termux.api android.permission.READ_EXTERNAL_STORAGE
adb shell pm grant com.termux.api android.permission.WRITE_EXTERNAL_STORAGE
adb shell pm grant com.termux.api android.permission.ACCESS_FINE_LOCATION
adb shell pm grant com.termux.api android.permission.ACCESS_COARSE_LOCATION
adb shell pm grant com.termux.api android.permission.ACCESS_BACKGROUND_LOCATION   # needed by termux-location
adb shell pm grant com.termux android.permission.READ_EXTERNAL_STORAGE
adb shell pm grant com.termux android.permission.WRITE_EXTERNAL_STORAGE
adb shell appops set com.termux MANAGE_EXTERNAL_STORAGE allow
```

In Termux (`termux-setup-storage` may not create symlinks when permissions were pre-granted; `/sdcard/Download` works directly):

```bash
pkg update && pkg upgrade -y
pkg install -y python git clang cmake make wget curl termux-api openssh ffmpeg espeak llama-cpp
termux-wake-lock
```

Python 3.14 is what ships with Termux today; `server.py` uses only the standard library, so no pip packages are needed.

## 3. Speech recognition — whisper.cpp

```bash
mkdir -p ~/ai/models/whisper ~/ai/scripts ~/ai/logs
git clone https://github.com/ggml-org/whisper.cpp ~/ai/whisper.cpp
cd ~/ai/whisper.cpp
cmake -B build -DCMAKE_BUILD_TYPE=Release -DWHISPER_BUILD_TESTS=OFF -DWHISPER_BUILD_SERVER=OFF
cmake --build build -j4
# → ~/ai/whisper.cpp/build/bin/whisper-cli

cd ~/ai/models/whisper
curl -L -O https://huggingface.co/ggerganov/whisper.cpp/resolve/main/ggml-base.en.bin   # 148 MB, commands
curl -L -O https://huggingface.co/ggerganov/whisper.cpp/resolve/main/ggml-tiny.en.bin   #  78 MB, wake gate
```

Sanity check:

```bash
~/ai/whisper.cpp/build/bin/whisper-cli -m ~/ai/models/whisper/ggml-base.en.bin \
  -f ~/ai/whisper.cpp/samples/jfk.wav -t 4 -nt -l en -nf
```

## 4. Text-to-speech — piper

Piper runs as a native Termux CLI with a bundled ONNX runtime:

1. Install the `piper-tts-cli` **1.2** `.deb` from the `gyroing/piper-tts-for-termux` GitHub release (`apps/piper-tts-cli-1.2.deb` in the original build) with `dpkg -i piper-tts-cli-1.2.deb` (or `pkg install ./piper-tts-cli-1.2.deb`). It pulls in `espeak` data and provides `$PREFIX/bin/piper` + `$PREFIX/lib/libonnxruntime.so`.
2. **Never install the `onnxruntime` or `python-onnxruntime` packages** — they clash with piper's bundled `libonnxruntime.so` and break the CLI.
3. Download a voice:

```bash
mkdir -p ~/ai/models/piper && cd ~/ai/models/piper
curl -L -O https://huggingface.co/rhasspy/piper-voices/resolve/main/en/en_US/lessac/medium/en_US-lessac-medium.onnx
curl -L -O https://huggingface.co/rhasspy/piper-voices/resolve/main/en/en_US/lessac/medium/en_US-lessac-medium.onnx.json
```

Quick test (raw float32 at 22.05 kHz → WAV):

```bash
cd ~/ai/models/piper
PIPER_VOICE_PATH=$HOME/ai/models/piper piper -m en_US-lessac-medium -f /tmp/out.f32 -- "Hello from Echo."
ffmpeg -y -f f32le -ar 22050 -ac 1 -i /tmp/out.f32 -c:a pcm_s16le /sdcard/Download/hello.wav
termux-media-player play /sdcard/Download/hello.wav
```

> LineageOS has no Android TTS engine by default; the `termux-tts-speak` fallback in `audio.py` only works if you install one (e.g. eSpeak NG).

## 5. The brain — llama.cpp + Qwen3.5-0.8B (with vision)

```bash
llama-server --help | head -5        # provided by the llama-cpp package (1.2.x tested)

mkdir -p ~/ai/models/qwen && cd ~/ai/models/qwen
# From Hugging Face: unsloth/Qwen3.5-0.8B-GGUF
#   Qwen3.5-0.8B-Q4_K_M.gguf  (~508 MB)  — language model, 4-bit
#   mmproj-08B-F16.gguf       (~196 MB)  — vision projector (saved from mmproj-F16.gguf)
```

Start it with the project's flags (this is what `scripts/start-server.sh` runs):

```bash
llama-server \
  -m ~/ai/models/qwen/Qwen3.5-0.8B-Q4_K_M.gguf \
  --mmproj ~/ai/models/qwen/mmproj-08B-F16.gguf \
  -c 2048 -np 1 -t 4 -tb 6 \
  -fa on \
  --reasoning off \
  --cache-reuse 256 \
  --image-max-tokens 1024 \
  --host 127.0.0.1 --port 8081 \
  --no-webui
```

Why these flags: `-c 2048` (a 512 px image is ~330 tokens), `-t 4 -tb 6` measured fastest on the Exynos 9810, `-fa on` enables flash attention, `--reasoning off` keeps Qwen replies short (no thinking blocks), `--cache-reuse 256` reuses identical prompt prefixes (a repeated chat prompt drops from 114 tokens to 4), and `--no-webui` keeps the API only. The older Qwen3.5-2B Q4_K_M + `mmproj-F16.gguf` (~1.28 GB + 0.67 GB) also works — swap the file names in `start-server.sh` for better answers at roughly half the speed.

## 6. Deploy this repository

From a PC with the phone connected via USB:

```powershell
$adb = "path\to\platform-tools\adb.exe"
& $adb push echo-companion /sdcard/Download/echo-companion
```

In Termux:

```bash
mkdir -p ~/ai/companion ~/ai/scripts
cp -r /sdcard/Download/echo-companion/. ~/ai/companion/
cp ~/ai/companion/scripts/* ~/ai/scripts/
chmod +x ~/ai/companion/start.sh ~/ai/companion/stop.sh ~/ai/scripts/*.sh
```

Expected layout:

```
~/ai/companion/          server.py, static/, tools/, tests/, start.sh, stop.sh
~/ai/scripts/            start-server.sh, stop-server.sh, chat-test.sh, vision-test.sh, wait-health.sh
~/ai/whisper.cpp/        whisper-cli …
~/ai/models/whisper/     ggml-base.en.bin, ggml-tiny.en.bin
~/ai/models/piper/       en_US-lessac-medium.onnx, en_US-lessac-medium.onnx.json
~/ai/models/qwen/        Qwen3.5-2B-Q4_K_M.gguf, mmproj-F16.gguf
~/ai/logs/               llama-server.log, llama-server.pid
```

## 7. Start and verify

```bash
bash ~/ai/companion/start.sh       # llama-server :8081 (if not running) + companion :8080
curl -s http://127.0.0.1:8080/api/status
python ~/ai/companion/tools/search.py --check
python ~/ai/companion/tools/weather.py               # location -> Open-Meteo
python ~/ai/companion/tools/places.py "nearby pharmacy"   # location -> Overpass
python ~/ai/companion/tests/gate_d.py http://127.0.0.1:8080
python ~/ai/companion/tools/audio.py selftest 3      # record → whisper → piper → play
python ~/ai/companion/tools/camera.py 512 1          # front camera, resized JPEG, <300 KB
```

> **Location note:** LineageOS without Google services has no `network` location provider, and
> `termux-location -p passive/gps` often times out indoors. `tools/location.py` therefore uses IP
> geolocation (ipwho.is → ip-api.com) first, then `termux-location` as fallback, cached for 10 minutes.
> If you want GPS to work as a fallback, grant `ACCESS_BACKGROUND_LOCATION` to `com.termux.api` (above)
> and test outdoors.

Open `http://127.0.0.1:8080` in a browser on the phone → the eyes appear → say **"Echo, what is two plus two?"**.

## 8. Kiosk mode (full-screen eyes)

LineageOS ships **Jelly** (`org.lineageos.jelly`). On first load it shows its URL bar; **the first tap on the page switches to true full-screen** (HTML5 Fullscreen API — URL bar, status bar and navigation bar all disappear). That tap also starts one 5 s push-to-talk listen (harmless if you say nothing).

```bash
adb shell settings put global policy_control immersive.full=*
adb shell settings put global stay_on_while_plugged_in 7          # stay awake while charging
adb shell settings put system accelerometer_rotation 0            # lock portrait
adb shell settings put system user_rotation 0
adb shell am start -a android.intent.action.VIEW -d "http://127.0.0.1:8080" org.lineageos.jelly
# tap the screen once → full-screen eyes
adb shell cmd media_session volume --stream 3 --set 15            # louder speaker (optional)
```

To control/inspect from a PC over USB: `adb forward tcp:18080 tcp:8080` then `http://127.0.0.1:18080/api/status`.

## 9. One-tap launcher + autostart on boot

`launch.sh` in the repo root starts llama-server + companion only if the API is not already answering, waits for it and opens `http://127.0.0.1:8080` in the default browser (cold start ~8 s, warm ~1 s).

1. Install **Termux:Widget** and **Termux:Boot** from F-Droid (they share the Termux shared user when installed from the same source as Termux).
2. Run the setup script in Termux:

```bash
bash ~/ai/companion/scripts/install-phone-shortcuts.sh
```

It creates the Termux:Widget shortcuts `~/.shortcuts/tasks/Echo` (runs `launch.sh`) and `~/.shortcuts/tasks/Echo Stop` (runs `stop.sh`), the Termux:Boot script `~/.termux/boot/00-companion.sh` (starts the stack ~8 s after boot), and sets `allow-external-apps = true` in `~/.termux/termux.properties` (then `termux-reload-settings`).
3. Open the Termux:Boot app once so Android registers its boot receiver.
4. **Grant "Draw over other apps" to Termux** (required: the widget task runs in the background and Android 10+ otherwise aborts its attempt to open the browser — the task executes but nothing appears):
   ```bash
   adb shell appops set com.termux SYSTEM_ALERT_WINDOW allow
   adb shell appops set com.termux.api SYSTEM_ALERT_WINDOW allow
   adb shell appops set com.termux.widget SYSTEM_ALERT_WINDOW allow
   ```
5. Install the **Echo Kiosk** fullscreen shell (recommended — without it Jelly's URL bar shows until you tap the page once):
   ```bash
   adb install -r kiosk/EchoKiosk.apk
   ```
   Rebuild it any time with `powershell -File kiosk/build.ps1` (needs JDK 17+, Android SDK build-tools + a platform `android.jar`). `launch.sh` opens `com.echo.kiosk/.MainActivity` and falls back to Jelly/`termux-open-url` if the kiosk app is missing.
6. On the home screen: touch & hold → **Widgets** → **Termux:Widget** → drag the shortcut widget → choose **Echo**.

Tap **Echo** → the stack starts if needed and the eyes open **full-screen** in Echo Kiosk (no URL bar, no status bar, no extra tap). Keep the phone on USB/mains power with `stay_on_while_plugged_in 7`.

## 10. Troubleshooting

| Symptom | Fix |
|---|---|
| `Address already in use` on 8080 | An old `server.py` is still alive: `pkill -f 'ai/companion/server.py'` then `start.sh`. |
| Mic commands hang ~20 s / `stop failed` crash in `com.termux.api` | Stop the plugin cleanly: `adb shell am force-stop com.termux.api`. The companion already guards against stopping a recording younger than 0.9 s (the cause). |
| Interactive Termux shell says `/sdcard: No such file or directory` while the companion still works | Termux's per-app storage mount view got lost: `adb shell am force-stop com.termux`, reopen Termux, `bash ~/ai/companion/start.sh`. |
| llama-server `/health` returns 503 loading | Wait a few seconds; model load takes ~4–11 s. |
| No speaker sound | `cmd media_session volume --stream 3 --get` and raise with `--set 15`; check `termux-media-player info`. |
| Jelly URL bar stays visible | Tap the page once (Fullscreen API); or use any single-URL kiosk WebView app pointing at `http://127.0.0.1:8080`. |
| Search returns nothing | Check `search.py --check`; DuckDuckGo HTML requires POST (GET returns a 202 challenge), which `search.py` handles. |
| Overpass returns 406 | The main endpoint requires a `User-Agent` header — `places.py` sends one and falls back to `overpass.kumi.systems`. |
| Weather/places say "no location available" | You are offline (IP geolocation needs internet) or all IP providers are rate-limited; wait a minute or check `python tools/location.py`. |
