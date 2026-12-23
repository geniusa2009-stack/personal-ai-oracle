"""Voice Studio with generated tones and a stand-in engine: no recording of anyone, no model."""
import base64
import io
import math
import random
import sys
import wave
from array import array

import pytest
from fastapi.testclient import TestClient

import control_center
import database
import db
import oracle_contracts as contracts
import speech_engine
import voice_studio

TOKEN = "t" * 40
AUTH = {"Authorization": f"Bearer {TOKEN}"}
SAID = voice_studio.CONSENT["en"]


def voice_wav(seconds=6.0, hz=150, rate=24000, level=8000) -> bytes:
    # a buzzy periodic tone with a pause, standing in for speech
    pcm = array("h", (max(-32768, min(32767, int(level * (math.sin(2 * math.pi * hz * i / rate)
                                                          + 0.3 * math.sin(4 * math.pi * hz * i / rate)))))
                      if (i / rate) % 2 < 1.6 else 0 for i in range(int(seconds * rate))))
    return speech_engine.wav_bytes(pcm.tobytes(), rate)


@pytest.fixture(autouse=True)
def fresh(tmp_path, monkeypatch):
    db.init_db()
    database.init_database()
    db.set_setting("voice_settings", "{}")
    monkeypatch.setenv("ORACLE_VOICE_KEY_FILE", str(tmp_path / "voice.key"))
    database.panic_wipe(["oracle_speaker_samples", "oracle_speaker_profiles"])


def make_profile():
    return voice_studio.create_profile("Me", "en", voice_wav(), True, lambda pcm: SAID)


class Engine:
    def __init__(self):
        self.said, self.closed = [], False

    def speak(self, text, reference_wav, transcript, cfg):
        assert reference_wav.startswith(b"RIFF") and transcript == SAID
        self.said.append(text)
        return voice_wav(1.0)

    def close(self):
        self.closed = True


def cloner(memory=16000, problem=""):
    engine = Engine()
    rec = speech_engine.Recognizer(loader=lambda i: None, status=lambda k: (True, ""), memory=lambda: memory,
                                   critical=lambda: False)
    return voice_studio.Cloner(rec, loader=lambda: engine, status=lambda cfg: problem), engine


def test_analysis_measures_pitch_and_pauses():
    pcm, rate = voice_studio.read_wav(voice_wav(hz=150))
    found = voice_studio.analyze(pcm, rate)
    assert 140 <= found["pitch_hz"] <= 160 and 10 <= found["pause_percent"] <= 35 and found["seconds"] == 6.0


def test_speech_without_pauses_is_accepted_and_noise_is_not():
    steady = array("h", (int(8000 * math.sin(2 * math.pi * 150 * i / 24000)) for i in range(24000 * 4)))
    assert voice_studio.quality_problem(voice_studio.analyze(steady.tobytes(), 24000)) == ""
    hiss = random.Random(1)
    noise = array("h", (hiss.randint(-3000, 3000) for _ in range(24000 * 4)))
    assert "noise" in voice_studio.quality_problem(voice_studio.analyze(noise.tobytes(), 24000))


def test_a_profile_needs_the_owners_word_and_the_spoken_consent_sentence():
    with pytest.raises(speech_engine.SpeechError, match="your own voice"):
        voice_studio.create_profile("X", "en", voice_wav(), False, lambda pcm: SAID)
    with pytest.raises(speech_engine.SpeechError, match="consent sentence"):
        voice_studio.create_profile("X", "en", voice_wav(), True, lambda pcm: "the weather is nice today")
    assert voice_studio.profiles() == []
    assert voice_studio.consent_matches("انا بسجل صوتي بنفسي و موافق ان اوراكل يعمل نسخه منه", "ar")


@pytest.mark.parametrize("wav,why", [(voice_wav(1.0), "3 to 30"), (voice_wav(level=50), "quiet"),
                                     (voice_wav(level=60000), "clipped"), (b"not audio", "WAV")])
def test_unusable_recordings_are_refused(wav, why):
    pid = make_profile()
    with pytest.raises(speech_engine.SpeechError, match=why):
        voice_studio.add_sample(pid, wav, "words", True, lambda pcm: "")


def test_recordings_are_encrypted_at_rest_and_fully_deletable():
    pid = make_profile()
    sid = voice_studio.add_sample(pid, voice_wav(5), "my very private words", True, lambda pcm: "")
    conn = database.get_conn()
    stored = b"".join(bytes(r["audio"]) + bytes(r["meta"]) for r in conn.execute("SELECT * FROM oracle_speaker_samples"))
    conn.close()
    assert b"WAVEfmt " not in stored and b"private words" not in stored    # spaces never occur in ciphertext
    assert voice_studio.key_path().stat().st_mode & 0o077 == 0
    voice_studio.set_reference(pid, sid)
    assert voice_studio.reference(pid)[1] == "my very private words"
    voice_studio.delete_sample(sid)
    with pytest.raises(speech_engine.SpeechError):
        voice_studio.reference(pid)
    voice_studio.delete_all()
    assert voice_studio.profiles() == [] and not voice_studio.key_path().exists()


def test_panic_wipe_takes_the_voice_too():
    make_profile()
    database.panic_wipe()
    assert voice_studio.profiles() == []


def test_the_engine_needs_license_acceptance_and_the_published_model(tmp_path, monkeypatch):
    monkeypatch.setenv("ORACLE_AUDIOCPP_SERVER", sys.executable)
    monkeypatch.setenv("ORACLE_SPEECH_MODELS", str(tmp_path))
    assert "not downloaded" in voice_studio.engine_status(speech_engine.settings())
    (tmp_path / voice_studio.MODEL["filename"]).touch()
    monkeypatch.setitem(voice_studio.MODEL, "size", 0)
    assert "non-commercial" in voice_studio.engine_status(speech_engine.settings())
    with pytest.raises(speech_engine.SpeechError, match="checksum"):
        voice_studio._load_engine()


def test_cloning_shares_memory_with_recognition():
    pid = make_profile()
    cfg = speech_engine.settings()
    clone, engine = cloner()
    clone.recognizer.backend, clone.recognizer.key = Engine(), "small"
    listening = clone.recognizer.backend
    assert clone.speak("hello", pid, cfg).startswith(b"RIFF")
    assert listening.closed and clone.recognizer.loaded() == ""
    clone.unload()
    assert engine.closed
    low, engine = cloner(memory=900)
    with pytest.raises(speech_engine.SpeechError, match="not enough free memory"):
        low.speak("hello", pid, cfg)
    assert engine.said == []


def test_the_voice_model_is_freed_when_idle_or_when_listening_needs_the_room():
    pid = make_profile()
    cfg = speech_engine.settings()
    clone, engine = cloner()
    clone.speak("hello", pid, cfg)
    clone.used -= cfg["idle_unload_seconds"]
    clone.watch()
    assert engine.closed and clone.engine is None

    clone, engine = cloner()
    clone.speak("hello", pid, cfg)
    rec = clone.recognizer
    rec.status, rec.loader = lambda key: (True, ""), lambda info: Words()
    rec.memory = lambda: 16000
    rec.transcribe(b"\0\0" * 16000)
    assert not engine.closed                       # room for both
    rec.unload()
    rec.memory = lambda: 500 if clone.engine else 16000
    rec.plan = lambda cfg=None: "small"
    rec.transcribe(b"\0\0" * 16000)
    assert engine.closed
    rec.unload()


class Words:
    def transcribe(self, pcm, language, partial=False):
        return "words"

    def close(self):
        pass


def test_long_replies_are_spoken_whole():
    pid = make_profile()
    clone, engine = cloner()
    text = " ".join(f"This is sentence number {i}." for i in range(40))
    audio = clone.speak(text, pid, speech_engine.settings())
    assert len(engine.said) > 1 and " ".join(engine.said) == text and max(map(len, engine.said)) <= 250
    with wave.open(io.BytesIO(audio)) as w:
        assert w.getnframes() == 24000 * len(engine.said)
    clone.unload()


def test_a_reply_falls_back_to_the_system_voice(monkeypatch):
    pid = make_profile()
    speech_engine.set_settings({"voice_mode": "personal", "voice_profile": pid}, owner_authorized=True)
    monkeypatch.setattr(speech_engine.Synthesizer, "speak", lambda self, text: b"system")
    synth = speech_engine.Synthesizer(cloner(problem="the VoiceTut model is not downloaded")[0])
    assert synth.speak_as_chosen("hello") == (b"system", "system") and "not downloaded" in synth.fallback
    synth = speech_engine.Synthesizer(cloner()[0])
    assert synth.speak_as_chosen("hello")[1] == "personal"


def test_export_waits_for_approval_and_says_it_is_ai(monkeypatch):
    pid = make_profile()
    clone, engine = cloner()
    audio, out = voice_studio.export(clone, "see you tomorrow", pid, contracts.owner_scope())
    assert audio == b"" and out["status"] == "awaiting_approval" and engine.said == []
    approval = next(a for a in contracts.approvals() if a.title == "gateway.mutation")
    contracts.act("approval", approval.id, "approve")
    audio, out = voice_studio.export(clone, "see you tomorrow", pid, contracts.owner_scope())
    assert engine.said == ["This message was generated by AI. see you tomorrow"]
    assert b"AI-generated synthetic voice" in audio
    with wave.open(io.BytesIO(audio)) as w:
        assert w.getnframes() == 24000
    again, out = voice_studio.export(clone, "see you tomorrow", pid, contracts.owner_scope())
    assert again == b"" and out["status"] == "awaiting_approval"          # one approval, one file


def test_studio_routes():
    app = control_center.create_app(TOKEN)
    client = TestClient(app, base_url=f"http://127.0.0.1:{control_center.PORT}")
    assert client.get("/api/studio").status_code == 401
    app.state.voice.recognizer.transcribe = lambda pcm, partial=False: SAID
    body = {"wav": base64.b64encode(voice_wav()).decode(), "own_voice": True, "name": "Me", "language": "en"}
    pid = client.post("/api/studio/profile", headers=AUTH, json=body).json()["id"]
    assert client.post("/api/studio/profile", headers=AUTH, json={**body, "own_voice": False}).status_code == 409
    listed = client.get("/api/studio", headers=AUTH).json()
    assert listed["profiles"][0]["id"] == pid and "audio" not in listed["profiles"][0]["samples"][0]
    r = client.post("/api/studio/export", headers=AUTH, json={"text": "hi", "profile_id": pid})
    assert r.status_code == 409                                     # no engine here, so no approval is requested
    speech_engine.set_settings({"voice_mode": "personal", "voice_profile": pid}, owner_authorized=True)
    assert client.post("/api/studio/delete", headers=AUTH, json={"profile_id": pid}).status_code == 200
    assert speech_engine.settings()["voice_mode"] == "system"
    assert client.get("/studio.js").status_code == 200


STAND_IN = """
import base64, json, sys
from http.server import BaseHTTPRequestHandler
from socketserver import TCPServer        # HTTPServer resolves the host name on start: ~30 s on macOS CI runners
config = json.load(open(sys.argv[sys.argv.index("--config") + 1]))
assert config["host"] == "127.0.0.1" and config["models"][0]["family"] == "omnivoice"
class H(BaseHTTPRequestHandler):
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        ref = base64.b64decode(body["voice_ref"]["data"])
        ok = (self.path == "/v1/audio/speech" and body["model"] == "voicetut" and body["language"] == "arz"
              and body["speed"] == 1.0 and body["options"] == {"num_inference_steps": 16, "guidance_scale": 2.0})
        self.send_response(200 if ok else 400); self.end_headers()
        self.wfile.write(b"RIFF" + body["reference_text"].encode() + b"|" + ref[:4])
    def log_message(self, *a): pass
TCPServer(("127.0.0.1", config["port"]), H).serve_forever()
"""


def test_the_engine_request_matches_the_documented_api(tmp_path):
    script = tmp_path / "engine.py"
    script.write_text(STAND_IN, encoding="utf-8")
    engine = voice_studio.AudioCpp([sys.executable, str(script)], tmp_path / "m.gguf", start_timeout=30)
    try:
        assert engine.speak("أهلا", voice_wav(), "ref words", speech_engine.settings()) == b"RIFFref words|RIFF"
    finally:
        engine.close()
    assert engine.proc.poll() is not None
