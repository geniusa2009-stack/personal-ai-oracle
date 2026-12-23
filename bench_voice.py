"""Measure cloned speech on this Mac: load time, synthesis time, memory and intelligibility.

    python bench_voice.py                          # reference is a macOS computer voice, not a person
    python bench_voice.py --reference me.wav --transcript "what the recording says" --out folder/

Intelligibility is what the local recognizer hears back. It says whether the words came out, not whether the voice
sounds like the reference: only a listener can judge that.
"""
from __future__ import annotations

import argparse
import io
import json
import statistics
import subprocess
import tempfile
import time
import wave
from array import array
from pathlib import Path

import bench_speech as speech
import speech_engine
import voice_studio

REFERENCE = "The quarterly report is ready, and I will send it to the whole team early tomorrow morning."
TEXTS = [
    ("english", "Your next meeting starts at three this afternoon."),
    ("egyptian", "عندك ميعاد مع الدكتور يوم الحد بعد الضهر"),
    ("mixed", "ابعت ال report قبل ال deadline النهارده"),
]


def pcm_of(wav: bytes) -> tuple[bytes, int]:
    with wave.open(io.BytesIO(wav)) as w:
        if w.getsampwidth() != 2:
            raise SystemExit(f"unexpected {8 * w.getsampwidth()}-bit output")
        frames, rate, channels = w.readframes(w.getnframes()), w.getframerate(), w.getnchannels()
    if channels == 2:
        frames = array("h", array("h", frames)[::2]).tobytes()
    return frames, rate


def synthetic_reference(folder: Path) -> bytes:
    out = folder / "ref.wav"
    subprocess.run(["/usr/bin/say", "-v", "Daniel", "-o", str(out), "--file-format=WAVE", "--data-format=LEI16@24000",
                    REFERENCE], check=True, timeout=60)
    return out.read_bytes()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--reference", type=Path)
    parser.add_argument("--transcript", default=REFERENCE)
    parser.add_argument("--steps", type=int, nargs="+", default=[32, 16, 8])
    parser.add_argument("--out", type=Path, help="keep the generated audio here")
    parser.add_argument("--json", type=Path)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as tmp:
        reference = args.reference.read_bytes() if args.reference else synthetic_reference(Path(tmp))
    path = speech_engine.models_dir() / voice_studio.MODEL["filename"]
    speech_engine.verify_file(voice_studio.MODEL["key"], voice_studio.MODEL["size"], voice_studio.MODEL["sha256"], path)

    free = speech_engine.available_mb()
    started = time.monotonic()
    engine = voice_studio.AudioCpp(voice_studio.engine_binary(), path)
    result = {"available_mb_before": free, "load_s": round(time.monotonic() - started, 1), "rows": []}
    outputs = []
    try:
        cfg = speech_engine.settings()
        for steps in args.steps:
            for category, text in TEXTS:
                began = time.monotonic()
                audio = engine.speak(text, reference, args.transcript, {**cfg, "clone_steps": steps})
                took = time.monotonic() - began
                frames, rate = pcm_of(audio)
                seconds = len(frames) / 2 / rate
                row = {"category": category, "steps": steps, "text": text, "took_s": round(took, 1),
                       "audio_s": round(seconds, 1), "times_realtime": round(took / max(seconds, 0.1), 1),
                       "level": round(speech_engine.rms(frames))}
                result["rows"].append(row)
                outputs.append((row, voice_studio.resample(frames, rate, speech_engine.RATE)))
                if args.out:
                    args.out.mkdir(parents=True, exist_ok=True)
                    (args.out / f"{category}-{steps}steps.wav").write_bytes(audio)
                print(json.dumps(row, ensure_ascii=False), flush=True)
            result["peak_mb"] = speech.peak_mb(engine.proc.pid)
    finally:
        engine.close()

    info = speech_engine.CATALOG["turbo-q5"]                    # the engine is closed: one large model at a time
    recognizer = speech_engine.WhisperCpp(speech_engine.models_dir() / info.filename,
                                          speech_engine.whisper_server_binary())
    try:
        for row, frames in outputs:
            row["heard"] = recognizer.transcribe(frames, "auto")
            said, heard = list("".join(speech.words(row["text"]))), list("".join(speech.words(row["heard"])))
            row["cer"] = round(speech.errors(said, heard) / max(1, len(said)), 2)
    finally:
        recognizer.close()

    if args.json:
        args.json.write_text(json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"\nload {result['load_s']}s  peak memory {result['peak_mb']} MB  available before {free} MB")
    for steps in args.steps:
        rows = [r for r in result["rows"] if r["steps"] == steps]
        print(f"{steps} steps: median {statistics.median(r['times_realtime'] for r in rows)}x realtime")
        for r in rows:
            print(f"  {r['category']:<9} {r['took_s']}s for {r['audio_s']}s audio, CER {r['cer']:.0%}: {r['heard']}")


if __name__ == "__main__":
    main()
