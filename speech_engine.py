"""Speech in and out: settings, endpointing, local speech backends and their memory use.

Not to be confused with voice_engine.py, which models the owner's *writing* style; nothing here touches it.

Nothing is ever downloaded. A recognition model is used only if the owner has placed it under models_dir(), so
recognition reports itself unavailable until then. Recorded audio stays in memory; only synthesis uses temporary files,
deleted straight after.
"""
from __future__ import annotations

import io
import json
import math
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import wave
from array import array
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import db

RATE = 16_000
FRAME = RATE * 30 // 1000 * 2            # bytes in one 30 ms PCM16 mono frame
MAX_UTTERANCE_SECONDS = 30
MAX_CHUNK_BYTES = RATE * 2 * 5           # one upload never holds more than 5 s
END_SILENCE_FRAMES = 27                  # ~0.8 s of quiet closes an utterance
START_FRAMES = 3
PARTIAL_EVERY_SECONDS = 1.5
_SETTINGS_KEY = "voice_settings"


class SpeechError(ValueError):
    """A voice request that cannot be served; the message is safe to show."""


# ------------------------------------------------------------------------------------------------ models
@dataclass(frozen=True)
class ModelInfo:
    key: str
    backend: str          # whispercpp | mlx
    filename: str         # file (whisper.cpp) or directory (MLX) under models_dir()
    download_mb: int
    ram_mb: int           # estimate, not yet measured on this Mac
    license: str
    source: str
    note: str


CATALOG: dict[str, ModelInfo] = {m.key: m for m in (
    ModelInfo("small", "whispercpp", "ggml-small-q8_0.bin", 264, 600, "MIT", "ggerganov/whisper.cpp",
              "fast and light; weaker on Egyptian Arabic"),
    ModelInfo("turbo-q5", "whispercpp", "ggml-large-v3-turbo-q5_0.bin", 574, 1300, "MIT", "ggerganov/whisper.cpp",
              "recommended first choice for Egyptian Arabic and code-switching"),
    ModelInfo("turbo-q8", "whispercpp", "ggml-large-v3-turbo-q8_0.bin", 874, 1700, "MIT", "ggerganov/whisper.cpp",
              "same model, less quantization"),
    ModelInfo("mlx-turbo-q4", "mlx", "whisper-large-v3-turbo-q4", 464, 1400, "MIT (upstream Whisper)",
              "mlx-community/whisper-large-v3-turbo-q4", "needs the mlx-whisper package"),
)}


def models_dir() -> Path:
    return Path(os.environ.get("ORACLE_SPEECH_MODELS", "~/.personal_ai_oracle/models")).expanduser()


# ------------------------------------------------------------------------------------------------ settings
DEFAULTS: dict[str, Any] = {
    "mic_enabled": False, "wake_word_enabled": False, "wake_phrase": "oracle", "model": "turbo-q5",
    "language": "auto", "speak_replies": True, "voice_en": "Samantha", "voice_ar": "Majed",
    "allow_external_ai": False, "idle_unload_seconds": 300,
}


def _validate(values: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(values, dict) or set(values) - set(DEFAULTS):
        raise SpeechError("unknown voice setting")
    for key, value in values.items():
        ok = type(value) is type(DEFAULTS[key])
        if ok and key == "model":
            ok = value in CATALOG
        elif ok and key == "language":
            ok = value in ("auto", "ar", "en")
        elif ok and key == "wake_phrase":
            ok = 3 <= len(value.strip()) <= 40
        elif ok and key.startswith("voice_"):
            ok = bool(re.fullmatch(r"[\w][\w ()\-]{0,39}", value))
        elif ok and key == "idle_unload_seconds":
            ok = 30 <= value <= 3600
        if not ok:
            raise SpeechError(f"invalid value for {key}")
    return values


def settings() -> dict[str, Any]:
    db.init_db()
    try:
        return {**DEFAULTS, **_validate(json.loads(db.get_setting(_SETTINGS_KEY) or "{}"))}
    except (ValueError, TypeError):
        return dict(DEFAULTS)              # unreadable settings fall back to microphone off


def set_settings(changes: dict[str, Any], *, owner_authorized: bool = False) -> dict[str, Any]:
    if not owner_authorized:
        raise SpeechError("changing voice settings requires the owner")
    merged = {**settings(), **_validate(changes)}
    if not merged["mic_enabled"]:
        merged["wake_word_enabled"] = False
    db.set_setting(_SETTINGS_KEY, json.dumps(merged, ensure_ascii=False))
    return merged


# ------------------------------------------------------------------------------------------------ audio
def rms(pcm: bytes) -> float:
    samples = array("h", pcm[: len(pcm) // 2 * 2])
    if sys.byteorder == "big":
        samples.byteswap()
    return math.sqrt(sum(s * s for s in samples) / len(samples)) if samples else 0.0


def wav_bytes(pcm: bytes, rate: int = RATE) -> bytes:
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm)
    return out.getvalue()


class Endpointer:
    """Energy-based speech detection over 30 ms frames, with an adapting noise floor."""

    def __init__(self) -> None:
        self.noise = 100.0
        self.loud = self.quiet = 0
        self.speaking = False

    def push(self, frame: bytes) -> str:
        """Returns "start", "end" or ""."""
        level = rms(frame)
        voiced = level > max(350.0, self.noise * 3)
        if not voiced and not self.speaking:
            self.noise = 0.95 * self.noise + 0.05 * level
        if voiced:
            self.loud, self.quiet = self.loud + 1, 0
        else:
            self.loud, self.quiet = 0, self.quiet + 1
        if not self.speaking and self.loud >= START_FRAMES:
            self.speaking = True
            return "start"
        if self.speaking and self.quiet >= END_SILENCE_FRAMES:
            self.speaking = False
            return "end"
        return ""


# ------------------------------------------------------------------------------------------------ memory
def available_mb() -> int:
    """Memory the system could hand a new model now; 0 when it cannot be determined."""
    try:
        if sys.platform == "darwin":
            out = subprocess.run(["/usr/bin/vm_stat"], capture_output=True, text=True, timeout=5, check=True).stdout
            page = int(re.search(r"page size of (\d+)", out)[1])
            names = ("free", "inactive", "speculative", "purgeable")
            pages = sum(int(re.search(rf"Pages {n}:\s+(\d+)", out)[1]) for n in names)
            return pages * page // 2**20
        for line in Path("/proc/meminfo").read_text().splitlines():
            if line.startswith("MemAvailable:"):
                return int(line.split()[1]) // 1024
    except (OSError, ValueError, TypeError, subprocess.SubprocessError):
        pass
    return 0


# ------------------------------------------------------------------------------------------------ recognition
def clean_transcript(text: str) -> str:
    """Drop the non-speech markers Whisper emits for silence and noise."""
    return " ".join(re.sub(r"\[[^\]]*\]|\([A-Za-z_ ]*(?:music|noise|silence)[A-Za-z_ ]*\)|♪", " ", text,
                           flags=re.I).split())


class WhisperCpp:
    """whisper.cpp's whisper-server on a loopback port: the model loads once and is freed by stopping the process."""

    def __init__(self, model: Path, binary: str) -> None:
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            self.port = s.getsockname()[1]
        self.proc = subprocess.Popen([binary, "-m", str(model), "--host", "127.0.0.1", "--port", str(self.port)],
                                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline and self.proc.poll() is None:
            try:
                socket.create_connection(("127.0.0.1", self.port), 0.2).close()
                return
            except OSError:
                time.sleep(0.2)
        self.close()
        raise SpeechError("whisper-server did not start")

    def transcribe(self, pcm: bytes, language: str) -> str:
        import httpx
        try:
            r = httpx.post(f"http://127.0.0.1:{self.port}/inference", timeout=60, trust_env=False,
                           files={"file": ("speech.wav", wav_bytes(pcm), "audio/wav")},
                           data={"response_format": "json", "language": language, "temperature": "0"})
            r.raise_for_status()
            return clean_transcript(str(r.json().get("text", "")))
        except (httpx.HTTPError, ValueError) as exc:
            raise SpeechError(f"speech recognition failed: {type(exc).__name__}") from exc

    def close(self) -> None:
        if self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait()


class MlxWhisper:
    """mlx-whisper on a local model directory (never a repository name, which would download)."""

    def __init__(self, model: Path) -> None:
        import mlx_whisper
        self.lib, self.model = mlx_whisper, str(model)

    def transcribe(self, pcm: bytes, language: str) -> str:
        import numpy as np
        audio = np.frombuffer(pcm, dtype="<i2").astype("float32") / 32768.0
        out = self.lib.transcribe(audio, path_or_hf_repo=self.model, language=None if language == "auto" else language)
        return clean_transcript(str(out.get("text", "")))

    def close(self) -> None:
        holder = getattr(sys.modules.get("mlx_whisper.transcribe"), "ModelHolder", None)
        if holder is not None:
            holder.model = holder.model_path = None


def whisper_server_binary() -> str:
    return os.environ.get("ORACLE_WHISPER_SERVER", "") or shutil.which("whisper-server") or ""


def recognition_status(key: str) -> tuple[bool, str]:
    info = CATALOG[key]
    path = models_dir() / info.filename
    if info.backend == "whispercpp":
        if not whisper_server_binary():
            return False, "whisper-server is not installed"
    else:
        import importlib.util
        if importlib.util.find_spec("mlx_whisper") is None:
            return False, "mlx-whisper is not installed"
    if not path.exists():
        return False, "model is not downloaded"
    return True, ""


def _load(info: ModelInfo):
    path = models_dir() / info.filename
    return WhisperCpp(path, whisper_server_binary()) if info.backend == "whispercpp" else MlxWhisper(path)


class Recognizer:
    """Loads one model on first use, frees it when idle, and refuses to load into too little memory."""

    def __init__(self, loader=None, status=None, memory=None) -> None:
        self.loader, self.status, self.memory = loader or _load, status or recognition_status, memory or available_mb
        self.lock = threading.RLock()
        self.backend, self.key, self.used = None, "", 0.0
        self.timer: threading.Timer | None = None

    def transcribe(self, pcm: bytes) -> str:
        cfg = settings()
        with self.lock:
            if self.backend is None or self.key != cfg["model"]:
                self.unload()
                ready, why = self.status(cfg["model"])
                if not ready:
                    raise SpeechError(f"speech recognition is not set up: {why}")
                info, free = CATALOG[cfg["model"]], self.memory()
                if 0 < free < info.ram_mb:
                    raise SpeechError(f"not enough free memory for this model (needs ~{info.ram_mb} MB, {free} MB free)")
                self.backend, self.key = self.loader(info), cfg["model"]
            text = self.backend.transcribe(pcm, cfg["language"])
            self.used = time.monotonic()
            self._arm(cfg["idle_unload_seconds"])
            return text

    def _arm(self, seconds: float) -> None:
        if self.timer:
            self.timer.cancel()
        self.timer = threading.Timer(seconds, self.unload)
        self.timer.daemon = True
        self.timer.start()

    def unload(self) -> None:
        with self.lock:
            if self.timer:
                self.timer.cancel()
                self.timer = None
            if self.backend is not None:
                self.backend.close()
                self.backend, self.key = None, ""

    def loaded(self) -> str:
        return self.key


# ------------------------------------------------------------------------------------------------ listening
class Listener:
    """One microphone stream. ``ptt`` collects until stop(); ``wake`` cuts utterances at pauses."""

    def __init__(self, recognizer: Recognizer, mode: str) -> None:
        if mode not in ("ptt", "wake"):
            raise SpeechError("unknown listening mode")
        self.recognizer, self.mode = recognizer, mode
        self.lock = threading.Lock()
        self.endpointer = Endpointer()
        self.pending = bytearray()           # bytes short of a whole frame
        self.audio = bytearray()             # the current utterance, with a little lead-in
        self.heard = False
        self.partial_at = 0
        self.seen = time.monotonic()

    def feed(self, pcm: bytes) -> dict[str, Any]:
        if len(pcm) > MAX_CHUNK_BYTES or len(pcm) % 2:
            raise SpeechError("audio must be PCM16 in chunks of at most 5 seconds")
        with self.lock:
            self.seen = time.monotonic()
            self.pending += pcm
            out: dict[str, Any] = {"speaking": False, "partial": "", "final": []}
            while len(self.pending) >= FRAME:
                frame = bytes(self.pending[:FRAME])
                del self.pending[:FRAME]
                event = self.endpointer.push(frame)
                self.audio += frame
                if event == "start":
                    self.heard = True
                if not self.heard:
                    del self.audio[:-10 * FRAME]                       # 300 ms of lead-in
                too_long = len(self.audio) >= MAX_UTTERANCE_SECONDS * RATE * 2
                if self.mode == "wake" and self.heard and (event == "end" or too_long):
                    text = self.recognizer.transcribe(bytes(self.audio))
                    if text:
                        out["final"].append(text)
                    self._reset()
                elif too_long:
                    del self.audio[MAX_UTTERANCE_SECONDS * RATE * 2:]  # push-to-talk keeps the first 30 s
            out["speaking"] = self.endpointer.speaking
            if (self.mode == "ptt" and self.endpointer.speaking
                    and len(self.audio) - self.partial_at >= PARTIAL_EVERY_SECONDS * RATE * 2):
                self.partial_at = len(self.audio)
                out["partial"] = self.recognizer.transcribe(bytes(self.audio))
            return out

    def stop(self) -> str:
        with self.lock:
            # silence is never sent to the model: Whisper invents sentences for it
            text = self.recognizer.transcribe(bytes(self.audio)) if self.heard else ""
            self._reset()
            return text

    def _reset(self) -> None:
        self.audio.clear()
        self.heard, self.partial_at = False, 0


# ------------------------------------------------------------------------------------------------ speaking
def language_of(text: str) -> str:
    arabic = sum("\u0600" <= c <= "\u06FF" for c in text)
    return "ar" if arabic > sum(c.isascii() and c.isalpha() for c in text) else "en"


def _tts_command() -> list[str]:
    """An owner-configured synthesizer, e.g. a local VoiceTut server client: a JSON argv with {text_file} and {out}."""
    try:
        argv = json.loads(os.environ.get("ORACLE_TTS_COMMAND", "") or "[]")
    except ValueError:
        return []
    return argv if isinstance(argv, list) and all(isinstance(a, str) for a in argv) else []


def synthesis_status() -> str:
    if _tts_command():
        return "owner command"
    return "macOS say" if shutil.which("say") else ""


class Synthesizer:
    """Text to WAV, one utterance at a time; interrupt() kills the one in progress."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.proc: subprocess.Popen | None = None

    def speak(self, text: str) -> bytes:
        engine = synthesis_status()
        if not engine:
            raise SpeechError("no speech synthesizer on this system")
        text = text.strip()[:1500]
        if not text:
            raise SpeechError("nothing to say")
        cfg = settings()
        with tempfile.TemporaryDirectory() as tmp:
            source, out = Path(tmp, "say.txt"), Path(tmp, "say.wav")
            source.write_text(text, encoding="utf-8")
            if engine == "macOS say":
                voice = cfg["voice_ar"] if language_of(text) == "ar" else cfg["voice_en"]
                argv = ["/usr/bin/say", "-v", voice, "-f", str(source), "-o", str(out),
                        "--file-format=WAVE", "--data-format=LEI16@22050"]
            else:
                argv = [a.replace("{text_file}", str(source)).replace("{out}", str(out)) for a in _tts_command()]
            with self.lock:
                self.interrupt()
                proc = self.proc = subprocess.Popen(argv, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            try:
                code = proc.wait(timeout=120)
            except subprocess.TimeoutExpired:
                proc.kill()
                raise SpeechError("speech synthesis timed out") from None
            if code != 0 or not out.is_file():
                raise SpeechError("speech was interrupted" if code < 0 else "speech synthesis failed")
            return out.read_bytes()

    def interrupt(self) -> None:
        if self.proc and self.proc.poll() is None:
            self.proc.kill()


# ------------------------------------------------------------------------------------------------ status
def status(recognizer: Recognizer) -> dict[str, Any]:
    models = []
    for m in CATALOG.values():
        ready, why = recognizer.status(m.key)
        models.append({"key": m.key, "backend": m.backend, "download_mb": m.download_mb, "ram_mb": m.ram_mb,
                       "license": m.license, "source": m.source, "note": m.note, "ready": ready, "reason": why})
    return {"models": models, "models_dir": str(models_dir()), "loaded": recognizer.loaded(),
            "available_mb": available_mb(), "synthesis": synthesis_status()}
