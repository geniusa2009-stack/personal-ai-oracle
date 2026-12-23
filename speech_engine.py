"""Speech in and out: settings, endpointing, local speech backends and their memory use.

Not to be confused with voice_engine.py, which models the owner's *writing* style; nothing here touches it.

Nothing is ever downloaded. A recognition model is used only if the owner has placed it under models_dir(), so
recognition reports itself unavailable until then. Recorded audio stays in memory; only synthesis uses temporary files,
deleted straight after.
"""
from __future__ import annotations

import hashlib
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
PARTIAL_EVERY_SECONDS = 2.5
SHORT_SECONDS, SHORT_CONTEXT = 14, 768
ARABIC_HINT = 0.03     # measured on synthetic speech: mixed sentences 0.06-0.09 here, plain English ~0
_SETTINGS_KEY = "voice_settings"


class SpeechError(ValueError):
    """A voice request that cannot be served; the message is safe to show."""


# ------------------------------------------------------------------------------------------------ models
@dataclass(frozen=True)
class ModelInfo:
    key: str
    filename: str         # under models_dir()
    size: int             # bytes, as published
    sha256: str           # as published for the pinned revision
    ram_mb: int
    ram_measured: bool    # False: an estimate, never measured on this Mac
    license: str
    note: str


SOURCE = "ggerganov/whisper.cpp"
REVISION = "5359861c739e955e79d9a303bcbc70fb988958b1"
ALLOWED_LICENSES = frozenset({"MIT", "Apache-2.0"})
CATALOG: dict[str, ModelInfo] = {m.key: m for m in (
    ModelInfo("turbo-q5", "ggml-large-v3-turbo-q5_0.bin", 574041195,
              "394221709cd5ad1f40c46e6031ca61bce88931e6e088c188294c6d5a55ffa7e2", 850, True, "MIT",
              "large-v3-turbo; the main model"),
    ModelInfo("small", "ggml-small-q8_0.bin", 264464607,
              "49c8fb02b65e6049d5fa6c04f81f53b867b5ec9540406812c643f177317f779f", 600, False, "MIT",
              "lightweight fallback; weaker on Egyptian Arabic"),
)}
AUTO_ORDER = ("turbo-q5", "small")     # best first
HEADROOM_MB = 250                      # left for everything else when a model is loaded
CRITICAL_FREE_MB = 150
WATCH_SECONDS = 5


def models_dir() -> Path:
    return Path(os.environ.get("ORACLE_SPEECH_MODELS", "~/.personal_ai_oracle/models")).expanduser()


# ------------------------------------------------------------------------------------------------ settings
DEFAULTS: dict[str, Any] = {
    "mic_enabled": False, "wake_word_enabled": False, "wake_phrase": "oracle", "model": "auto", "allow_fallback": True,
    "language": "auto", "speak_replies": True, "voice_en": "Samantha", "voice_ar": "Majed",
    "allow_external_ai": False, "idle_unload_seconds": 300,
    "voice_mode": "system", "voice_profile": "", "accept_noncommercial_license": False,
    "clone_speed_percent": 100, "clone_steps": 16, "clone_guidance_tenths": 20,
}


def _validate(values: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(values, dict) or set(values) - set(DEFAULTS):
        raise SpeechError("unknown voice setting")
    for key, value in values.items():
        ok = type(value) is type(DEFAULTS[key])
        if ok and key == "model":
            ok = value == "auto" or value in CATALOG
        elif ok and key == "language":
            ok = value in ("auto", "ar", "en")
        elif ok and key == "wake_phrase":
            ok = 3 <= len(value.strip()) <= 40
        elif ok and key in ("voice_en", "voice_ar"):
            ok = bool(re.fullmatch(r"[\w][\w ()\-]{0,39}", value))
        elif ok and key == "idle_unload_seconds":
            ok = 30 <= value <= 3600
        elif ok and key == "voice_mode":
            ok = value in ("system", "personal")
        elif ok and key == "voice_profile":
            ok = bool(re.fullmatch(r"[0-9a-f]{0,12}", value))
        elif ok and key.startswith("clone_"):
            low, high = {"clone_speed_percent": (50, 150), "clone_steps": (8, 64), "clone_guidance_tenths": (10, 40)}[key]
            ok = low <= value <= high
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


def memory_critical() -> bool:
    """macOS's own memory-pressure signal (4 is critical), or almost nothing left."""
    if sys.platform == "darwin":
        try:
            out = subprocess.run(["/usr/sbin/sysctl", "-n", "kern.memorystatus_vm_pressure_level"],
                                 capture_output=True, text=True, timeout=5, check=True).stdout
            if int(out) >= 4:
                return True
        except (OSError, ValueError, subprocess.SubprocessError):
            pass
    free = available_mb()
    return 0 < free < CRITICAL_FREE_MB


# ------------------------------------------------------------------------------------------------ recognition
def clean_transcript(text: str) -> str:
    """Drop the non-speech markers Whisper emits for silence and noise."""
    return " ".join(re.sub(r"\[[^\]]*\]|\([A-Za-z_ ]*(?:music|noise|silence)[A-Za-z_ ]*\)|♪", " ", text,
                           flags=re.I).split())


class WhisperCpp:
    """whisper.cpp's whisper-server on a loopback port: the model loads once and is freed by stopping the process."""

    def __init__(self, model: Path, command: str | list[str], start_timeout: float = 60) -> None:
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            self.port = s.getsockname()[1]
        argv = [command] if isinstance(command, str) else list(command)
        self.last = "ar"
        self.proc = subprocess.Popen([*argv, "-m", str(model), "--host", "127.0.0.1", "--port", str(self.port)],
                                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        deadline = time.monotonic() + start_timeout
        while time.monotonic() < deadline and self.proc.poll() is None:
            try:
                socket.create_connection(("127.0.0.1", self.port), 0.2).close()
                return
            except OSError:
                time.sleep(0.1)
        self.close()
        raise SpeechError("whisper-server did not start")

    def _infer(self, pcm: bytes, language: str, short_context: bool, **extra: str) -> dict[str, Any]:
        import httpx
        data = {"language": language, "temperature": "0", "no_timestamps": "true", "response_format": "json", **extra}
        if short_context and len(pcm) <= SHORT_SECONDS * RATE * 2:
            data["audio_ctx"] = str(SHORT_CONTEXT)        # encode 15 s instead of 30 s: about twice as fast
        try:
            r = httpx.post(f"http://127.0.0.1:{self.port}/inference", timeout=60, trust_env=False,
                           files={"file": ("speech.wav", wav_bytes(pcm), "audio/wav")}, data=data)
            r.raise_for_status()
            return r.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise SpeechError(f"speech recognition failed: {type(exc).__name__}") from exc

    def detect(self, pcm: bytes) -> str:
        """"ar" or "en". Whisper calls a sentence mixing both "English" and then drops the Arabic half, while
        transcribing it as Arabic keeps both, so any real sign of Arabic selects Arabic."""
        out = self._infer(pcm, "auto", True, response_format="verbose_json")
        probabilities = out.get("language_probabilities") or {}
        arabic, english = probabilities.get("ar", 0.0), probabilities.get("en", 0.0)
        return "ar" if out.get("detected_language") == "arabic" or arabic >= ARABIC_HINT or arabic > english else "en"

    def transcribe(self, pcm: bytes, language: str, partial: bool = False) -> str:
        if language == "auto":
            # a partial result is only a preview: reuse the last decision instead of detecting again
            language = self.last if partial else self.detect(pcm)
            self.last = language
        return clean_transcript(str(self._infer(pcm, language, partial).get("text", "")))

    def close(self) -> None:
        if self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait(timeout=5)


def whisper_server_binary() -> str:
    return os.environ.get("ORACLE_WHISPER_SERVER", "") or shutil.which("whisper-server") or ""


def recognition_status(key: str) -> tuple[bool, str]:
    """Cheap readiness check. The checksum is verified at load time, not here."""
    info = CATALOG[key]
    path = models_dir() / info.filename
    if not whisper_server_binary():
        return False, "whisper-server is not installed"
    if not path.is_file():
        return False, "model is not downloaded"
    if path.stat().st_size != info.size:
        return False, "model file has the wrong size"
    return True, ""


_VERIFIED: set[tuple[str, int, int, str]] = set()


def verify_file(name: str, size: int, sha256: str, path: Path) -> None:
    """Refuse anything but the published bytes. A file unchanged since it last passed is not hashed again."""
    try:
        st = path.stat()
        key = (str(path), st.st_size, st.st_mtime_ns, sha256)
        if key in _VERIFIED:
            return
        if st.st_size != size:
            raise SpeechError(f"model {name} failed its integrity check (size)")
        with path.open("rb") as f:
            digest = hashlib.file_digest(f, "sha256").hexdigest()
    except OSError as exc:
        raise SpeechError(f"model {name} cannot be read") from exc
    if digest != sha256:
        raise SpeechError(f"model {name} failed its integrity check (checksum)")
    _VERIFIED.add(key)


def verify_model(info: ModelInfo, path: Path) -> None:
    if info.license not in ALLOWED_LICENSES:
        raise SpeechError(f"the license of model {info.key} is not accepted")
    verify_file(info.key, info.size, info.sha256, path)


def _load(info: ModelInfo):
    path = models_dir() / info.filename
    verify_model(info, path)
    return WhisperCpp(path, whisper_server_binary())


class Recognizer:
    """Loads one model on first use, frees it when idle or when memory runs short."""

    def __init__(self, loader=None, status=None, memory=None, critical=None) -> None:
        self.loader, self.status = loader or _load, status or recognition_status
        self.memory, self.critical = memory or available_mb, critical or memory_critical
        self.lock = threading.RLock()
        self.backend, self.key, self.used, self.idle = None, "", 0.0, 300.0
        self.sharer = None                   # another large model (the cloned voice) that can be evicted
        self.evict_llm = lambda: None        # and the local language model, when this is the real recognizer
        if loader is None:
            import local_models
            self.evict_llm = local_models.unload
            local_models.holds("speech", self.unload)
        self.timer: threading.Timer | None = None

    def plan(self, cfg: dict[str, Any] | None = None) -> str:
        """The model to use now. Raises SpeechError when none can be used."""
        cfg = cfg or settings()
        wanted = list(AUTO_ORDER) if cfg["model"] == "auto" else [cfg["model"]]
        if cfg["model"] != "auto" and cfg["allow_fallback"] and "small" not in wanted:
            wanted.append("small")
        free, problems = self.memory(), []
        for key in wanted:
            ready, why = self.status(key)
            need = CATALOG[key].ram_mb + HEADROOM_MB
            if ready and (key == self.key or free <= 0 or free >= need):
                return key
            problems.append(f"{key}: {why or f'needs ~{need} MB free, {free} MB available'}")
        raise SpeechError("speech recognition is not set up or out of memory (" + "; ".join(problems) + ")")

    def transcribe(self, pcm: bytes, partial: bool = False) -> str:
        cfg = settings()
        with self.lock:
            key = self.plan(cfg)
            if self.backend is None or self.key != key:
                self.unload()
                if self.sharer and 0 < self.memory() < CATALOG[key].ram_mb + HEADROOM_MB:
                    self.sharer.unload()
                if 0 < self.memory() < CATALOG[key].ram_mb + HEADROOM_MB:
                    self.evict_llm()
                if self.critical():
                    raise SpeechError("the Mac is critically short of memory; close some apps and try again")
                self.backend, self.key = self.loader(CATALOG[key]), key
            try:
                text = self.backend.transcribe(pcm, cfg["language"], partial)
            except SpeechError:
                self.unload()              # a failed server is restarted on the next request
                raise
            self.used, self.idle = time.monotonic(), cfg["idle_unload_seconds"]
            self._arm()
            return text

    def _arm(self) -> None:
        if self.timer:
            self.timer.cancel()
        self.timer = threading.Timer(min(WATCH_SECONDS, self.idle), self.watch)
        self.timer.daemon = True
        self.timer.start()

    def watch(self) -> None:
        with self.lock:
            if self.backend is None:
                return
            if time.monotonic() - self.used >= self.idle or self.critical():
                self.unload()
            else:
                self._arm()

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
                out["partial"] = self.recognizer.transcribe(bytes(self.audio), partial=True)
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

    def __init__(self, cloner=None) -> None:
        self.lock = threading.Lock()
        self.proc: subprocess.Popen | None = None
        self.cloner = cloner                 # voice_studio.Cloner: the owner's own voice, when chosen
        self.fallback = ""                   # why the last reply used a system voice instead

    def speak_as_chosen(self, text: str) -> tuple[bytes, str]:
        """(WAV, "personal" | "system"). A reply is never lost because cloning is unavailable."""
        cfg = settings()
        self.fallback = ""
        if cfg["voice_mode"] == "personal" and self.cloner is not None:
            try:
                return self.cloner.speak(text.strip()[:1500], cfg["voice_profile"], cfg), "personal"
            except SpeechError as exc:
                self.fallback = str(exc)
        return self.speak(text), "system"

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
        models.append({"key": m.key, "download_mb": round(m.size / 1e6), "ram_mb": m.ram_mb,
                       "ram_measured": m.ram_measured, "license": m.license, "source": SOURCE, "note": m.note,
                       "ready": ready, "reason": why})
    try:
        selected, problem = recognizer.plan(), ""
    except SpeechError as exc:
        selected, problem = "", str(exc)
    return {"models": models, "selected": selected, "problem": problem, "models_dir": str(models_dir()), "loaded": recognizer.loaded(),
            "available_mb": available_mb(), "synthesis": synthesis_status()}
