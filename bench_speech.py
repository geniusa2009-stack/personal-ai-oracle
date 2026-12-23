"""Measure speech recognition on this Mac: error rates, latency and memory.

    python bench_speech.py                      # synthetic speech from the macOS voices
    python bench_speech.py --clips folder/      # your own recordings: name.wav (16 kHz mono) + name.txt

Synthetic voices are clean and are not an Egyptian accent (macOS has no Egyptian voice), so their numbers are an upper
bound, not the accuracy to expect on a person.
"""
from __future__ import annotations

import argparse
import json
import re
import statistics
import subprocess
import tempfile
import time
import wave
from pathlib import Path

import speech_commands
import speech_engine

EN, AR = "Samantha", "Majed"
# (category, [(voice, words), ...]): mixed sentences switch voice with the language
SAMPLES = [
    ("english", [(EN, "Open Safari and remind me about the meeting tomorrow.")]),
    ("english", [(EN, "What do you remember about the dentist appointment?")]),
    ("english", [("Daniel", "Start a task to organise the project notes by date.")]),
    ("arabic", [(AR, "ذكرني بالاجتماع غدا في الساعة العاشرة صباحا")]),
    ("arabic", [(AR, "ما هي المهام التي تنتظر موافقتي اليوم")]),
    ("egyptian", [(AR, "ايه اللي مستنيني النهارده")]),
    ("egyptian", [(AR, "افتكر ان ميعاد الدكتور يوم الحد بعد الضهر")]),
    ("egyptian", [(AR, "عايز اعرف انا وعدت احمد بايه امبارح")]),
    ("mixed", [(AR, "افتح"), (EN, "Safari"), (AR, "وشوف"), (EN, "the latest email")]),
    ("mixed", [(AR, "ميعاد ال"), (EN, "meeting"), (AR, "اتغير لبكره")]),
    ("mixed", [(AR, "ابعت ال"), (EN, "report"), (AR, "قبل ال"), (EN, "deadline")]),
]


def words(text: str) -> list[str]:
    text = speech_commands.normalize(text)
    return re.sub(r"\bال (?=[a-z])", "ال", text).split()


def errors(reference: list, heard: list) -> int:
    row = list(range(len(heard) + 1))
    for i, r in enumerate(reference, 1):
        prev, row[0] = row[0], i
        for j, h in enumerate(heard, 1):
            prev, row[j] = row[j], min(row[j] + 1, row[j - 1] + 1, prev + (r != h))
    return row[-1]


def say(voice: str, text: str, folder: Path) -> bytes:
    out = folder / "s.wav"
    subprocess.run(["/usr/bin/say", "-v", voice, "-o", str(out), "--file-format=WAVE", "--data-format=LEI16@16000", text],
                   check=True, timeout=60)
    with wave.open(str(out)) as w:
        return w.readframes(w.getnframes())


def synthetic(folder: Path):
    for category, parts in SAMPLES:
        pcm = b"".join(say(v, t, folder) for v, t in parts)
        yield category, " ".join(t for _, t in parts), pcm


def recordings(folder: Path):
    for path in sorted(folder.glob("*.wav")):
        with wave.open(str(path)) as w:
            if (w.getframerate(), w.getnchannels(), w.getsampwidth()) != (16000, 1, 2):
                raise SystemExit(f"{path.name}: needs 16 kHz mono 16-bit")
            pcm = w.readframes(w.getnframes())
        yield path.stem.split("-")[0], path.with_suffix(".txt").read_text(encoding="utf-8").strip(), pcm


def peak_mb(pid: int) -> int:
    out = subprocess.run(["/usr/bin/footprint", str(pid)], capture_output=True, text=True, timeout=30).stdout
    found = re.search(r"phys_footprint_peak:\s+([\d.]+) (MB|GB)", out)
    return round(float(found[1]) * (1024 if found[2] == "GB" else 1)) if found else 0


def run(key: str, clips: list, language: str) -> dict:
    info = speech_engine.CATALOG[key]
    path = speech_engine.models_dir() / info.filename
    speech_engine.verify_model(info, path)
    free = speech_engine.available_mb()
    started = time.monotonic()
    model = speech_engine.WhisperCpp(path, speech_engine.whisper_server_binary())
    load = time.monotonic() - started
    rows = []
    try:
        for category, reference, pcm in clips:
            began = time.monotonic()
            heard = model.transcribe(pcm, language)
            took = time.monotonic() - began
            w_ref, w_heard = words(reference), words(heard)
            c_ref, c_heard = list("".join(w_ref)), list("".join(w_heard))
            rows.append({"category": category, "seconds": round(len(pcm) / 32000, 1), "latency": round(took, 2),
                         "wer": errors(w_ref, w_heard) / max(1, len(w_ref)), "cer": errors(c_ref, c_heard) / max(1, len(c_ref)),
                         "reference": reference, "heard": heard})
        peak = peak_mb(model.proc.pid)
    finally:
        model.close()
    return {"model": key, "language": language, "load_s": round(load, 2), "peak_mb": peak,
            "available_mb_before": free, "rows": rows}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", default="turbo-q5", choices=sorted(speech_engine.CATALOG))
    parser.add_argument("--language", default="auto", choices=("auto", "ar", "en"))
    parser.add_argument("--clips", type=Path, help="recordings named category-anything.wav")
    parser.add_argument("--json", type=Path)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as tmp:
        clips = list(recordings(args.clips) if args.clips else synthetic(Path(tmp)))
    result = run(args.model, clips, args.language)
    if args.json:
        args.json.write_text(json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"model {result['model']}  language {result['language']}  load {result['load_s']}s  "
          f"peak memory {result['peak_mb']} MB  available before {result['available_mb_before']} MB")
    for category in dict.fromkeys(r["category"] for r in result["rows"]):
        group = [r for r in result["rows"] if r["category"] == category]
        print(f"{category:<9} n={len(group)}  WER {statistics.mean(r['wer'] for r in group):.0%}  "
              f"CER {statistics.mean(r['cer'] for r in group):.0%}  median latency "
              f"{statistics.median(r['latency'] for r in group):.2f}s for {statistics.mean(r['seconds'] for r in group):.1f}s audio")
    for r in result["rows"]:
        if r["wer"]:
            print(f"  [{r['category']}] said: {r['reference']}\n  {' ' * len(r['category'])}  heard: {r['heard']}")


if __name__ == "__main__":
    main()
