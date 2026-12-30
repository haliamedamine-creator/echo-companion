#!/usr/bin/env python3
"""Audio pipeline for the AI companion (Termux / Android).

- record():  termux-microphone-record  ->  m4a (16 kHz mono)
- convert:   ffmpeg                    ->  16 kHz mono PCM WAV
- stt():     whisper.cpp whisper-cli   ->  text
- tts():     piper (en_US-lessac-medium) -> raw float32 -> WAV
- play():    termux-media-player play   -> audio out
- fallback:  termux-tts-speak when piper is unavailable

CLI:
  python tools/audio.py selftest [seconds]   # Gate B round-trip
  python tools/audio.py listen [seconds]     # record + transcribe -> JSON
  python tools/audio.py say "text"           # synthesize + play
  python tools/audio.py stt <wav>            # transcribe an existing wav
"""
from __future__ import annotations

import asyncio
import json
import os
import queue
import re
import subprocess
import sys
import threading
import time
import wave
from array import array
from pathlib import Path

HOME = Path(os.environ.get("HOME") or "/data/data/com.termux/files/home")
AI = HOME / "ai"

WHISPER_BIN = AI / "whisper.cpp" / "build" / "bin" / "whisper-cli"
WHISPER_MODEL = AI / "models" / "whisper" / "ggml-base.en.bin"
WHISPER_WAKE_MODEL = AI / "models" / "whisper" / "ggml-tiny.en.bin"
WHISPER_THREADS = "4"

WHISPER_WAKE_SERVER = "http://127.0.0.1:8082/inference"   # tiny.en
WHISPER_BASE_SERVER = "http://127.0.0.1:8083/inference"   # base.en
PIPER_VOICE = "en_US-lessac-medium"
PIPER_SAMPLE_RATE = 22050
PIPER_DIR = AI / "models" / "piper"

# termux-api plugin processes run in their own uid, so shared storage is used
# for files handed to termux-microphone-record / termux-media-player.
SHARED_TMP = Path("/sdcard/Download/companion-tmp")
LOCAL_TMP = AI / "companion" / "tmp"

SILENCE_RMS = 70.0  # below this (s16 amplitude) we treat the clip as silence

# Only one microphone recording may run at a time (hands-free ear clip vs. a
# tap-triggered listen). Threads wait for each other instead of colliding.
_REC_LOCK = threading.Lock()
# time.monotonic() when the latest recording was started; used by stop_recording()
# to never stop a recording that is still too young (crashes the Termux:API process).
_LAST_REC_START = 0.0

_MUSIC_RE = re.compile(r"^[\[\(].*[\]\)]$")


class AudioError(RuntimeError):
    pass


def _ensure_dirs() -> None:
    SHARED_TMP.mkdir(parents=True, exist_ok=True)
    LOCAL_TMP.mkdir(parents=True, exist_ok=True)


def _run(cmd, timeout=120, **kw):
    return subprocess.run(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        timeout=timeout,
        **kw,
    )


def _stamp() -> str:
    return f"{int(time.time() * 1000)}"


# ----------------------------------------------------------------------------
# Recording / conversion
# ----------------------------------------------------------------------------
def record(seconds: float = 5.0, margin: float = 0.7) -> Path:
    """Record from the default microphone for `seconds` and return a 16 kHz mono WAV path.

    `margin` is the extra safety sleep before stopping the plugin (0.7 s for normal
    recordings, smaller for the short hands-free ear clips).
    """
    _ensure_dirs()
    seconds = max(0.8, float(seconds))
    with _REC_LOCK:
        last_err = "recording file missing or empty"
        for attempt in range(2):
            m4a = SHARED_TMP / f"rec_{_stamp()}.m4a"
            wav = LOCAL_TMP / m4a.with_suffix(".wav").name
            for p in (m4a, wav):
                try:
                    p.unlink()
                except FileNotFoundError:
                    pass

            if attempt > 0:
                # a previous recording (possibly from a just-killed server process)
                # may still hold the microphone: stop it safely and give it a moment
                stop_recording()
                time.sleep(0.4)

            limit = int(round(seconds)) + 1  # plugin-side safety limit
            _mark_rec_start()
            try:
                r = _run(
                    [
                        "termux-microphone-record",
                        "-f", str(m4a),
                        "-l", str(limit),
                        "-e", "aac",
                        "-r", "16000",
                        "-c", "1",
                    ],
                    timeout=12,
                )
            except Exception as e:
                last_err = f"termux-microphone-record failed: {type(e).__name__}: {e}"
                continue
            if r.returncode != 0:
                last_err = f"termux-microphone-record failed rc={r.returncode}: {(r.stderr or r.stdout).strip()[:200]}"
                continue

            time.sleep(seconds + margin)
            # make sure it's stopped (prints "No recording to stop" if it already ended);
            # the recording is at least ~1.15 s old here, so a direct -q is safe
            try:
                _run(["termux-microphone-record", "-q"], timeout=8)
            except Exception:
                pass
            time.sleep(0.25)

            if not m4a.exists() or m4a.stat().st_size < 512:
                last_err = "recording file missing or empty"
                continue

            r = _run(
                [
                    "ffmpeg", "-y", "-loglevel", "error",
                    "-i", str(m4a),
                    "-ar", "16000", "-ac", "1", "-c:a", "pcm_s16le",
                    str(wav),
                ],
                timeout=60,
            )
            if r.returncode != 0 or not wav.exists():
                last_err = f"ffmpeg convert failed: {r.stderr.strip()[:200]}"
                continue
            try:
                m4a.unlink()
            except OSError:
                pass
            return wav
        raise AudioError(last_err)


def pcm_window_features(seg) -> tuple[float, float]:
    """(rms, hf_ratio) of a window of 16-bit mono samples.

    rms      = RMS amplitude of the window.
    hf_ratio = RMS(x[n]-x[n-1]) / rms, i.e. how much high-frequency content the
               window has. Measured on this phone: low-frequency rumble / thunder /
               hum is 0.02-0.07 even at RMS 3400+, speech is 0.54-0.79.
    """
    if not seg:
        return 0.0, 0.0
    acc = 0
    dacc = 0
    prev = seg[0]
    for s in seg:
        acc += s * s
        d = s - prev
        dacc += d * d
        prev = s
    rms = (acc / len(seg)) ** 0.5
    drms = (dacc / len(seg)) ** 0.5
    return rms, (drms / rms) if rms > 1 else 0.0


def clip_window_features(wav: Path, window_s: float = 0.5) -> list[tuple[float, float]]:
    """Per-window (rms, hf_ratio) of a 16-bit WAV, in time order (see pcm_window_features)."""
    try:
        with wave.open(str(wav), "rb") as w:
            sr = w.getframerate() or 16000
            n = w.getnframes()
            if w.getsampwidth() != 2 or n == 0:
                return []
            data = w.readframes(n)
        samples = array("h")
        samples.frombytes(data)
        if sys.byteorder != "little":
            samples.byteswap()
        win = max(1, int(sr * window_s))
        feats = []
        for i in range(0, len(samples) - win + 1, win):
            feats.append(pcm_window_features(samples[i:i + win]))
        return feats
    except Exception:
        return []


def clip_speech_score(wav: Path, window_s: float = 0.5) -> float:
    """Peak window RMS after the first window (logging/status helper).

    The first ~0.5 s of a clip often contains the microphone-plugin start transient
    (observed RMS up to ~800 on this phone), so it is skipped everywhere.
    """
    feats = clip_window_features(wav, window_s)
    if not feats:
        return 0.0
    if len(feats) == 1:
        return feats[0][0]
    return max(r for r, _ in feats[1:])


def clip_is_speech(
    wav: Path,
    threshold: float = 350.0,
    hf_ratio: float = 0.22,
    window_s: float = 0.5,
) -> tuple[bool, float]:
    """Decide whether a short ear clip contains speech.

    Returns (is_speech, peak_rms). The first window is ignored (start transient).
    A window counts as speech only if its RMS >= threshold AND its hf_ratio >= 0.22
    (rejects loud low-frequency rumble/thunder/hum, ratio 0.02-0.07). One speech
    window is enough if it is clearly loud (>= 2.5 x threshold); otherwise at least
    two windows must qualify (rejects one-window bumps/clicks).
    """
    feats = clip_window_features(wav, window_s)[1:]
    if not feats:
        return False, 0.0
    peak = max(r for r, _ in feats)
    good = [r for r, ratio in feats if r >= threshold and ratio >= hf_ratio]
    if not good:
        return False, peak
    if max(good) >= threshold * 2.5:
        return True, peak
    return len(good) >= 2, peak


def _combine_wavs(paths, out: Path) -> None:
    """Concatenate PCM WAV files with identical format into `out`."""
    with wave.open(str(paths[0]), "rb") as first:
        params = first.getparams()
    with wave.open(str(out), "wb") as o:
        o.setparams(params)
        for p in paths:
            with wave.open(str(p), "rb") as w:
                o.writeframes(w.readframes(w.getnframes()))


def cleanup_tmp(max_age_s: float = 1800.0) -> int:
    """Delete scratch recordings older than `max_age_s` from the local and shared tmp dirs."""
    removed = 0
    cutoff = time.time() - max_age_s
    for d in (LOCAL_TMP, SHARED_TMP):
        try:
            for p in d.iterdir():
                try:
                    if p.is_file() and p.stat().st_mtime < cutoff and p.suffix in (".wav", ".f32", ".m4a", ".ogg"):
                        p.unlink()
                        removed += 1
                except OSError:
                    pass
        except OSError:
            pass
    return removed


# ----------------------------------------------------------------------------
# Streaming ear: continuous Ogg/Opus recording that can be read while growing
# ----------------------------------------------------------------------------
class OggStreamReader:
    """Incrementally parse a growing Ogg/Opus file and decode new audio to PCM.

    `termux-microphone-record -e opus -f live.ogg` writes Ogg pages progressively
    (unlike m4a, which is unreadable until its `moov` atom is written on stop), so
    the same recording session can be inspected while it is still running. The
    first two pages (OpusHead + OpusTags) are kept as a header and prepended to
    every chunk of new audio pages before handing them to ffmpeg.
    """

    def __init__(self, path: Path):
        self.path = Path(path)
        self.pos = 0
        self.header = b""
        self.header_pages = 0
        self.pcm = array("h")  # decoded 16 kHz mono samples since session start

    def _read_new_pages(self) -> list[bytes]:
        try:
            size = self.path.stat().st_size
        except OSError:
            return []
        if size <= self.pos:
            return []
        with open(self.path, "rb") as f:
            f.seek(self.pos)
            data = f.read(size - self.pos)
        pages: list[bytes] = []
        off = 0
        n = len(data)
        while True:
            idx = data.find(b"OggS", off)
            if idx < 0 or idx + 27 > n:
                break
            nsegs = data[idx + 26]
            if idx + 27 + nsegs > n:
                break
            body = 0
            for k in range(nsegs):
                body += data[idx + 27 + k]
            total = 27 + nsegs + body
            if idx + total > n:
                break
            pages.append(data[idx:idx + total])
            off = idx + total
        self.pos += off
        return pages

    def poll(self) -> int:
        """Consume newly completed pages, decode their audio, return new sample count."""
        pages = self._read_new_pages()
        if not pages:
            return 0
        audio_pages: list[bytes] = []
        for p in pages:
            if self.header_pages < 2:
                self.header += p
                self.header_pages += 1
            else:
                audio_pages.append(p)
        if not audio_pages:
            return 0
        chunk = self.header + b"".join(audio_pages)
        try:
            r = subprocess.run(
                [
                    "ffmpeg", "-hide_banner", "-loglevel", "error",
                    "-f", "ogg", "-i", "pipe:0",
                    "-ar", "16000", "-ac", "1", "-f", "s16le", "-",
                ],
                input=chunk, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=20,
            )
        except Exception:
            return 0
        if not r.stdout:
            return 0
        samples = array("h")
        samples.frombytes(r.stdout[: len(r.stdout) // 2 * 2])
        if sys.byteorder != "little":
            samples.byteswap()
        self.pcm.extend(samples)
        return len(samples)


def _mark_rec_start() -> None:
    """Remember when the latest recording was started (see stop_recording)."""
    global _LAST_REC_START
    _LAST_REC_START = time.monotonic()


def stop_recording(min_age: float = 0.9) -> None:
    """Stop any active termux-microphone-record session safely.

    Termux:API's MicRecorderService calls MediaRecorder.stop() in onDestroy without
    catching exceptions; stopping a recording that is younger than ~0.5 s (or one
    whose recorder is already in a bad state) throws "stop failed" and crashes the
    whole com.termux.api process, after which microphone commands hang. Therefore:
    never send -q until the current recording is at least `min_age` seconds old,
    and use a short timeout so a wedged plugin cannot stall the caller.
    """
    age = time.monotonic() - _LAST_REC_START
    if 0.0 <= age < min_age:
        time.sleep(min_age - age)
    try:
        _run(["termux-microphone-record", "-q"], timeout=6)
    except Exception:
        pass


def start_stream_recording(path: Path) -> bool:
    """Start one continuous Ogg/Opus recording to `path` (termux plugin, unlimited)."""
    _ensure_dirs()
    stop_recording()  # clear any stale session ("Recording already in progress!")
    time.sleep(0.35)
    try:
        path.unlink()
    except FileNotFoundError:
        pass
    _mark_rec_start()
    r = _run(
        [
            "termux-microphone-record",
            "-e", "opus", "-r", "16000", "-c", "1", "-b", "48",
            "-f", str(path),
        ],
        timeout=12,
    )
    if r.returncode != 0:
        raise AudioError(f"termux-microphone-record failed rc={r.returncode}: {(r.stderr or r.stdout).strip()[:200]}")
    for _ in range(40):
        if path.exists() and path.stat().st_size > 0:
            return True
        time.sleep(0.05)
    if not path.exists():
        raise AudioError("recording file not created")
    return True


def write_wav(samples, path: Path, sr: int = 16000) -> None:
    """Write 16-bit mono samples to a WAV file."""
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes(samples.tobytes())


def _wav_rms(wav: Path) -> float:
    """Rough RMS amplitude of a 16-bit PCM wav (0..32768)."""
    try:
        with wave.open(str(wav), "rb") as w:
            n = w.getnframes()
            sw = w.getsampwidth()
            if sw != 2 or n == 0:
                return 0.0
            data = w.readframes(min(n, 16000 * 30))
        samples = array("h")
        samples.frombytes(data)
        if sys.byteorder != "little":
            samples.byteswap()
        if not samples:
            return 0.0
        acc = 0
        for s in samples[::2]:  # every other sample is plenty for a level check
            acc += s * s
        return (acc / (len(samples) // 2 + 1)) ** 0.5
    except Exception:
        return 9999.0  # on any doubt, let whisper decide


# ----------------------------------------------------------------------------
# STT
# ----------------------------------------------------------------------------
def _clean_transcript(text: str) -> str:
    text = (text or "").strip()
    lines = []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        if line.startswith("whisper_") or "-->" in line:
            continue
        lines.append(line)
    text = " ".join(lines).strip()
    if not text:
        return ""
    if _MUSIC_RE.match(text):
        return ""
    low = text.lower()
    if "blank_audio" in low or "music playing" in low or low in {"[silence]", "(silence)"}:
        return ""
    return text


def stt(wav: Path, timeout: int = 240) -> str:
    """Transcribe a 16 kHz mono WAV with whisper.cpp."""
    wav = Path(wav)
    if not wav.exists() or wav.stat().st_size < 1000:
        raise AudioError("wav file missing/empty")
    if _wav_rms(wav) < SILENCE_RMS:
        return ""  # skip whisper on silence (avoids hallucinations and saves time)
    r = _run(
        [
            str(WHISPER_BIN),
            "-m", str(WHISPER_MODEL),
            "-f", str(wav),
            "-t", WHISPER_THREADS,
            "-nt",
            "-l", "en",
            "-nf",  # skip temperature fallback: ~1.2 s faster, same accuracy on clean speech
        ],
        timeout=timeout,
    )
    if r.returncode != 0:
        raise AudioError(f"whisper-cli failed rc={r.returncode}: {(r.stderr or r.stdout).strip()[-200:]}")
    return _clean_transcript(r.stdout)


def listen(seconds: float = 5.0, pre_roll: Path | None = None, extra_seconds: float | None = None) -> dict:
    """Record -> convert -> transcribe. Returns {"text", "seconds", "wav"}.

    With `pre_roll` (the short clip that triggered hands-free detection) only
    `extra_seconds` (default 4.0 s) are recorded and appended after it, so the
    start of the utterance is not lost while detection was running.
    """
    t0 = time.time()
    if pre_roll is not None:
        pre_roll = Path(pre_roll)
        extra = record(float(extra_seconds if extra_seconds is not None else 4.0), margin=0.6)
        wav = LOCAL_TMP / f"utt_{_stamp()}.wav"
        _combine_wavs([pre_roll, extra], wav)
        for p in (pre_roll, extra):
            try:
                p.unlink()
            except OSError:
                pass
    else:
        wav = record(seconds)
    text = stt(wav)
    return {
        "text": text,
        "seconds": round(time.time() - t0, 2),
        "wav": str(wav),
    }


def transcribe(wav: Path, timeout: int = 240) -> dict:
    """Transcribe an already-recorded WAV (used by the streaming ear)."""
    t0 = time.time()
    wav = Path(wav)
    text = stt(wav, timeout=timeout)
    return {
        "text": text,
        "seconds": round(time.time() - t0, 2),
        "wav": str(wav),
    }


def quick_transcribe(wav: Path, timeout: int = 60) -> str:
    """Fast wake-word transcription with whisper tiny.en (falls back to base.en).

    Greedy decoding (-bs 1 -bo 1) + no temperature fallback: measured 1.4-3.2 s per
    utterance on the S9+ (vs 6-8 s with base.en). Used only to decide whether an
    utterance contains the wake word / to read the remainder; the command itself is
    always re-transcribed with base.en for accuracy.
    """
    wav = Path(wav)
    if not wav.exists() or wav.stat().st_size < 1000:
        return ""
    if _wav_rms(wav) < SILENCE_RMS:
        return ""
    model = WHISPER_WAKE_MODEL if WHISPER_WAKE_MODEL.exists() else WHISPER_MODEL
    r = _run(
        [
            str(WHISPER_BIN),
            "-m", str(model),
            "-f", str(wav),
            "-t", WHISPER_THREADS,
            "-nt",
            "-l", "en",
            "-nf",
            "-bs", "1",
            "-bo", "1",
        ],
        timeout=timeout,
    )
    if r.returncode != 0:
        raise AudioError(f"whisper-cli (wake) failed rc={r.returncode}: {(r.stderr or r.stdout).strip()[-200:]}")
    return _clean_transcript(r.stdout)


    if r.returncode != 0:
        raise AudioError(f"whisper-cli (wake) failed rc={r.returncode}: {(r.stderr or r.stdout).strip()[-200:]}")
    return _clean_transcript(r.stdout)


# ----------------------------------------------------------------------------
# Persistent whisper-server transcription (fast, no model reload)
# ----------------------------------------------------------------------------
WHISPER_WAKE_SERVER = "http://127.0.0.1:8082/inference"   # tiny.en
WHISPER_BASE_SERVER = "http://127.0.0.1:8083/inference"   # base.en

def _transcribe_server(wav: Path, server_url: str, timeout: int = 30) -> str:
    """Transcribe a WAV using a persistent whisper-server via HTTP POST."""
    import urllib.request
    import urllib.parse
    wav = Path(wav)
    if not wav.exists() or wav.stat().st_size < 1000:
        return ""
    if _wav_rms(wav) < SILENCE_RMS:
        return ""
    boundary = "----WebKitFormBoundary" + _stamp()
    body_start = f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"{wav.name}\"\r\nContent-Type: audio/wav\r\n\r\n".encode()
    body_end = f"\r\n--{boundary}--\r\n".encode()
    wav_data = wav.read_bytes()
    body = body_start + wav_data + body_end
    headers = {"Content-Type": f"multipart/form-data; boundary={boundary}"}
    req = urllib.request.Request(server_url, data=body, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8", "replace"))
            return _clean_transcript(data.get("text", ""))
    except Exception as e:
        raise AudioError(f"whisper-server failed: {e}")


def transcribe_server(wav: Path, timeout: int = 30) -> dict:
    """Transcribe using persistent base.en server (for commands)."""
    t0 = time.time()
    wav = Path(wav)
    text = _transcribe_server(wav, WHISPER_BASE_SERVER, timeout)
    return {"text": text, "seconds": round(time.time() - t0, 2), "wav": str(wav)}


def quick_transcribe_server(wav: Path, timeout: int = 15) -> str:
    """Fast wake-word transcription using persistent tiny.en server."""
    wav = Path(wav)
    return _transcribe_server(wav, WHISPER_WAKE_SERVER, timeout)


# ----------------------------------------------------------------------------
# TTS
# ----------------------------------------------------------------------------
def clean_for_speech(text: str) -> str:
    text = text or ""
    text = re.sub(r"```.*?```", " ", text, flags=re.S)
    text = re.sub(r"[*_`#>]+", "", text)
    text = re.sub(r"[\U0001F000-\U0001FAFF\u2600-\u27BF\uFE0F]", "", text)
    text = re.sub(r"\s+", " ", text).strip()
    if len(text) > 900:
        cut = text[:900]
        cut = cut[: cut.rfind(" ")] if " " in cut else cut
        text = cut + "…"
    return text


def synthesize(text: str) -> Path:
    """piper -> raw float32 -> WAV (in shared storage for termux-media-player)."""
    _ensure_dirs()
    text = clean_for_speech(text)
    if not text:
        raise AudioError("empty text")
    base = f"tts_{_stamp()}"
    f32 = LOCAL_TMP / (base + ".f32")
    wav = SHARED_TMP / (base + ".wav")
    for p in (f32, wav):
        try:
            p.unlink()
        except FileNotFoundError:
            pass

    env = os.environ.copy()
    env["PIPER_VOICE_PATH"] = str(PIPER_DIR)
    r = _run(
        ["piper", "-m", PIPER_VOICE, "-f", str(f32), "--", text],
        timeout=150,
        cwd=str(PIPER_DIR),
        env=env,
    )
    if r.returncode != 0 or not f32.exists() or f32.stat().st_size == 0:
        raise AudioError(f"piper failed rc={r.returncode}: {(r.stderr or r.stdout).strip()[-300:]}")

    r = _run(
        [
            "ffmpeg", "-y", "-loglevel", "error",
            "-f", "f32le", "-ar", str(PIPER_SAMPLE_RATE), "-ac", "1",
            "-i", str(f32),
            "-c:a", "pcm_s16le",
            str(wav),
        ],
        timeout=60,
    )
    try:
        f32.unlink()
    except OSError:
        pass
    if r.returncode != 0 or not wav.exists() or wav.stat().st_size == 0:
        raise AudioError(f"ffmpeg wav encode failed: {r.stderr.strip()[-200:]}")
    return wav


def _wav_duration(wav: Path) -> float:
    with wave.open(str(wav), "rb") as w:
        return w.getnframes() / float(w.getframerate())


def play(wav: Path, timeout_extra: float = 5.0) -> float:
    """Play WAV via termux-media-player and wait until it finishes. Returns duration (s)."""
    wav = Path(wav)
    dur = _wav_duration(wav)
    r = _run(["termux-media-player", "play", str(wav)], timeout=20)
    if r.returncode != 0:
        raise AudioError(f"termux-media-player failed: {(r.stderr or r.stdout).strip()[:200]}")
    # wait for the clip, then poll until the player reports it's no longer playing
    time.sleep(max(0.2, dur + 0.25))
    deadline = time.time() + timeout_extra
    while time.time() < deadline:
        try:
            info = _run(["termux-media-player", "info"], timeout=10)
        except Exception:
            break
        out = (info.stdout or "") + (info.stderr or "")
        if "Status: Playing" not in out:
            break
        time.sleep(0.25)
    try:
        _run(["termux-media-player", "stop"], timeout=10)
    except Exception:
        pass
    return dur


def stop_tts() -> bool:
    """Stop any currently playing TTS via termux-media-player."""
    try:
        r = _run(["termux-media-player", "stop"], timeout=5)
        return r.returncode == 0
    except Exception:
        return False


def wake_chime() -> None:
    """Play a short soft two-note acknowledgement chime (392 Hz -> 494 Hz).

    The tones are deliberately low (hf_ratio ~0.15-0.19, below the ear's 0.22 speech
    threshold) so the microphone never mistakes the chime for speech. The ear still
    restarts its stream around the chime for a clean slate.
    """
    _ensure_dirs()
    wav = SHARED_TMP / "chime_echo.wav"
    if not wav.exists():
        try:
            r = _run(
                [
                    "ffmpeg", "-y", "-loglevel", "error",
                    "-f", "lavfi", "-i", "sine=frequency=392:duration=0.16",
                    "-f", "lavfi", "-i", "sine=frequency=494:duration=0.24",
                    "-filter_complex", "[0:a][1:a]concat=n=2:v=0:a=1,afade=t=out:st=0.30:d=0.10,volume=0.5",
                    "-ar", "16000", "-ac", "1", "-c:a", "pcm_s16le", str(wav),
                ],
                timeout=20,
            )
            if r.returncode != 0 or not wav.exists():
                return
        except Exception:
            return
    try:
        _run(["termux-media-player", "play", str(wav)], timeout=10)
        time.sleep(0.55)
        _run(["termux-media-player", "stop"], timeout=10)
    except Exception:
        pass


def _split_sentences(text: str, max_len: int = 260) -> list[str]:
    """Split cleaned text into sentence-sized chunks (for pipelined TTS)."""
    parts = re.split(r"(?<=[.!?…])\s+", text.strip())
    out: list[str] = []
    for p in parts:
        p = p.strip()
        while len(p) > max_len:
            cut = p.rfind(" ", 0, max_len)
            if cut < 80:
                cut = max_len
            out.append(p[:cut].strip())
            p = p[cut:].strip()
        if p:
            out.append(p)
    if len(out) == 1 and len(out[0]) > 80:
        # one long sentence: split at commas/semicolons so piper can start playing
        # the first clause while the rest is still being synthesised
        clauses = [c.strip() for c in re.split(r"(?<=[,;:])\s+", out[0]) if c.strip()]
        chunks: list[str] = []
        cur = ""
        for c in clauses:
            if cur and len(cur) + 1 + len(c) > 110:
                chunks.append(cur)
                cur = c
            else:
                cur = (cur + " " + c).strip()
        if cur:
            chunks.append(cur)
        if len(chunks) > 1:
            return chunks
    return out or [text]


def _fallback_speak(text: str, wait: bool = True) -> dict:
    """Android TTS fallback (needs an installed TTS engine; usually absent here)."""
    try:
        r = _run(["termux-tts-speak", "-l", "en", text], timeout=20)
        est = min(40.0, max(1.0, len(text) / 14.0))
        if wait:
            time.sleep(est)
        return {
            "ok": r.returncode == 0,
            "engine": "termux-tts-speak",
            "error": None if r.returncode == 0 else (r.stderr or r.stdout).strip()[:200],
        }
    except Exception as e:
        return {"ok": False, "engine": "termux-tts-speak", "error": str(e)[:200]}


def say(text: str, wait: bool = True) -> dict:
    """Speak `text`: piper preferred, termux-tts-speak fallback.

    For multi-sentence replies, sentences are synthesised in a background thread
    while earlier ones are already playing, so audio starts as soon as the first
    sentence is ready instead of waiting for the whole reply to be synthesised.
    """
    text = clean_for_speech(text)
    if not text:
        return {"ok": True, "skipped": True}
    sentences = _split_sentences(text)
    if not wait or len(sentences) <= 1:
        try:
            wav = synthesize(text)
            if wait:
                dur = play(wav)
                return {"ok": True, "engine": "piper", "wav": str(wav), "duration_s": round(dur, 2)}
            _run(["termux-media-player", "play", str(wav)], timeout=15)
            return {"ok": True, "engine": "piper", "wav": str(wav), "duration_s": 0.0}
        except Exception as e:
            res = _fallback_speak(text, wait=wait)
            res.setdefault("fallback_reason", str(e)[:200])
            return res

    q: "queue.Queue" = queue.Queue()

    def producer():
        for i, s in enumerate(sentences):
            try:
                w = synthesize(s)
                q.put((i, w, _wav_duration(w), None))
            except Exception as e:
                q.put((i, None, 0.0, str(e)[:160]))
        q.put(None)

    t0 = time.time()
    th = threading.Thread(target=producer, daemon=True)
    th.start()
    total = 0.0
    first_audio = None
    engine = "piper"
    errors: list[str] = []
    while True:
        item = q.get()
        if item is None:
            break
        i, w, dur, err = item
        if w is None:
            errors.append(str(err))
            engine = "termux-tts-speak"
            fb = _fallback_speak(sentences[i], wait=True)
            total += min(30.0, max(1.0, len(sentences[i]) / 14.0))
            if not fb.get("ok") and fb.get("error"):
                errors.append(fb["error"])
            continue
        if first_audio is None:
            first_audio = time.time() - t0
        total += play(w)
    th.join(timeout=1.0)
    if total <= 0:
        res = _fallback_speak(text, wait=True)
        res["errors"] = errors[:3]
        return res
    return {
        "ok": True,
        "engine": engine,
        "sentences": len(sentences),
        "duration_s": round(total, 2),
        "first_audio_s": round(first_audio or 0.0, 2),
        "errors": errors[:3],
    }


# ----------------------------------------------------------------------------
# Streaming TTS: play sentences as they arrive from LLM
# ----------------------------------------------------------------------------
async def say_streaming(sentence_gen, wait: bool = True) -> dict:
    """Consume an async generator of sentence strings, synthesise and play each
    as it arrives. Returns aggregate stats like `say()`."""
    t0 = time.time()
    first_audio = None
    total = 0.0
    engine = "piper"
    errors: list[str] = []
    count = 0

    async for sentence in sentence_gen:
        if not sentence:
            continue
        count += 1
        try:
            wav = await asyncio.to_thread(synthesize, sentence)
            if first_audio is None:
                first_audio = time.time() - t0
            dur = await asyncio.to_thread(play, wav)
            total += dur
        except Exception as e:
            errors.append(str(e)[:160])
            engine = "termux-tts-speak"
            fb = await asyncio.to_thread(_fallback_speak, sentence, wait=True)
            if not fb.get("ok") and fb.get("error"):
                errors.append(fb["error"])

    if count == 0:
        return {"ok": True, "skipped": True}

    if total <= 0:
        return {"ok": False, "engine": engine, "errors": errors[:3]}

    return {
        "ok": True,
        "engine": engine,
        "sentences": count,
        "duration_s": round(total, 2),
        "first_audio_s": round(first_audio or 0.0, 2),
        "errors": errors[:3],
    }


# ----------------------------------------------------------------------------
# CLI
# ----------------------------------------------------------------------------
def _cli(argv) -> int:
    if len(argv) < 2:
        print(__doc__)
        return 1
    cmd = argv[1]
    if cmd == "listen":
        secs = float(argv[2]) if len(argv) > 2 else 5.0
        try:
            res = listen(secs)
        except Exception as e:
            print(json.dumps({"ok": False, "error": str(e)}))
            return 1
        print(json.dumps({"ok": True, **res}))
        return 0
    if cmd == "stt":
        if len(argv) < 3:
            print("usage: audio.py stt <wav>")
            return 1
        try:
            print(stt(Path(argv[2])))
            return 0
        except Exception as e:
            print(json.dumps({"ok": False, "error": str(e)}))
            return 1
    if cmd == "say":
        text = " ".join(argv[2:])
        res = say(text)
        print(json.dumps(res))
        return 0 if res.get("ok") else 1
    if cmd == "selftest":
        # Gate B: record 3s -> STT -> piper -> play, exit 0 on success
        secs = float(argv[2]) if len(argv) > 2 else 3.0
        report = {"record": False, "stt": False, "transcript": "", "tts": False, "play": False}
        try:
            t0 = time.time()
            wav = record(secs)
            report["record"] = True
            report["record_seconds"] = round(time.time() - t0, 2)
            report["rms"] = round(_wav_rms(wav), 1)
            report["transcript"] = stt(wav)
            report["stt"] = True

            line = "Hello! Audio round trip is working. I can hear, think, and speak."
            wav2 = synthesize(line)
            report["tts"] = True
            report["wav_bytes"] = wav2.stat().st_size
            dur = play(wav2)
            report["play"] = dur > 0.3
            report["audio_seconds"] = round(dur, 2)
            report["ok"] = all([report["record"], report["stt"], report["tts"], report["play"]])
        except Exception as e:
            report["error"] = str(e)
            report["ok"] = False
        print(json.dumps(report, indent=2))
        return 0 if report.get("ok") else 1
    print(f"unknown command: {cmd}")
    return 1


if __name__ == "__main__":
    sys.exit(_cli(sys.argv))
