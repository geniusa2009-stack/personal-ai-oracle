"""Voice subsystem. Audio is synthetic (tones and silence) and recognition is faked: no microphone, no model."""
import hashlib
import json
import math
import shutil
import sys
import time
from array import array

import pytest
from fastapi.testclient import TestClient

import capability_gateway
import control_center
import database
import db
import local_tools
import oracle_contracts as contracts
import oracle_memory
import speech_api
import speech_commands
import speech_engine

TOKEN = "t" * 40
AUTH = {"Authorization": f"Bearer {TOKEN}"}


def tone(seconds: float, level: int = 6000) -> bytes:
    n = int(speech_engine.RATE * seconds)
    return array("h", (int(level * math.sin(i / 6)) for i in range(n))).tobytes()


def silence(seconds: float) -> bytes:
    return b"\0\0" * int(speech_engine.RATE * seconds)


def chunks(pcm: bytes):
    for i in range(0, len(pcm), 8000):
        yield pcm[i:i + 8000]


class FakeModel:
    def __init__(self, texts):
        self.texts, self.calls, self.closed = texts, [], False

    def transcribe(self, pcm, language, partial=False):
        self.calls.append(len(pcm))
        return self.texts.pop(0) if self.texts else ""

    def close(self):
        self.closed = True


@pytest.fixture(autouse=True)
def fresh(monkeypatch):
    db.init_db()
    database.init_database()
    db.set_setting("voice_settings", "{}")
    for name in ("ORACLE_DEFAULT_PROVIDER", "OLLAMA_MODEL", "OLLAMA_BASE_URL", "ORACLE_TTS_COMMAND"):
        monkeypatch.delenv(name, raising=False)


def recognizer(texts, memory=16000, critical=lambda: False):
    models, script = [], list(texts)

    def load(info):
        models.append(FakeModel(script))
        return models[-1]

    return speech_engine.Recognizer(loader=load, status=lambda key: (True, ""), memory=lambda: memory,
                                    critical=critical), models


def enable(**extra):
    speech_engine.set_settings({"mic_enabled": True, **extra}, owner_authorized=True)


# ---------------------------------------------------------------------------- settings and privacy
def test_microphone_wake_word_and_external_ai_are_off_by_default():
    cfg = speech_engine.settings()
    assert (cfg["mic_enabled"], cfg["wake_word_enabled"], cfg["allow_external_ai"]) == (False, False, False)
    with pytest.raises(speech_engine.SpeechError, match="turned off"):
        speech_api.Voice().start("ptt")


def test_settings_need_the_owner_and_reject_bad_values():
    with pytest.raises(speech_engine.SpeechError):
        speech_engine.set_settings({"mic_enabled": True})
    for bad in ({"mic_enabled": "yes"}, {"model": "huge"}, {"voice_en": "-o /tmp/x"}, {"nope": 1},
                {"idle_unload_seconds": 1}):
        with pytest.raises(speech_engine.SpeechError):
            speech_engine.set_settings(bad, owner_authorized=True)
    assert speech_engine.set_settings({"wake_word_enabled": True}, owner_authorized=True)["wake_word_enabled"] is False


def test_the_microphone_is_not_opened_when_recognition_cannot_run(monkeypatch, tmp_path):
    monkeypatch.setenv("ORACLE_SPEECH_MODELS", str(tmp_path))
    enable()
    with pytest.raises(speech_engine.SpeechError, match="not set up"):
        speech_api.Voice().start("ptt")


def test_turning_the_microphone_off_ends_the_session():
    enable()
    voice = speech_api.Voice()
    voice.recognizer = recognizer([])[0]
    session = voice.start("ptt")
    speech_engine.set_settings({"mic_enabled": False}, owner_authorized=True)
    with pytest.raises(speech_engine.SpeechError, match="turned off"):
        voice.current(session)


# ---------------------------------------------------------------------------- endpointing and models
def test_silence_is_never_sent_to_the_model_and_nothing_loads():
    rec, models = recognizer(["hallucinated"])
    listener = speech_engine.Listener(rec, "ptt")
    for c in chunks(silence(3)):
        listener.feed(c)
    assert listener.stop() == "" and models == [] and rec.loaded() == ""


def test_push_to_talk_gives_partials_then_one_final():
    rec, models = recognizer(["hello", "hello there", "hello there Oracle"])
    listener = speech_engine.Listener(rec, "ptt")
    partials = [listener.feed(c)["partial"] for c in chunks(silence(0.5) + tone(5.5))]
    assert [p for p in partials if p] == ["hello", "hello there"]
    assert listener.stop() == "hello there Oracle" and len(models) == 1


def test_wake_mode_cuts_at_pauses():
    rec, _ = recognizer(["oracle what is pending", "chatter in the room"])
    listener = speech_engine.Listener(rec, "wake")
    final = []
    for c in chunks(tone(1) + silence(1.2) + tone(1) + silence(1.2)):
        final += listener.feed(c)["final"]
    assert final == ["oracle what is pending", "chatter in the room"]


def test_a_long_utterance_is_bounded():
    rec, models = recognizer([""] * 40)
    listener = speech_engine.Listener(rec, "ptt")
    for c in chunks(tone(speech_engine.MAX_UTTERANCE_SECONDS + 5)):
        listener.feed(c)
    listener.stop()
    assert max(models[0].calls) <= speech_engine.MAX_UTTERANCE_SECONDS * speech_engine.RATE * 2


def test_bad_audio_is_refused():
    listener = speech_engine.Listener(recognizer([])[0], "ptt")
    for bad in (b"x", b"\0" * (speech_engine.MAX_CHUNK_BYTES + 2)):
        with pytest.raises(speech_engine.SpeechError):
            listener.feed(bad)


def test_model_loads_once_and_unloads():
    enable(model="small")
    rec, models = recognizer(["a", "b", "c"])
    rec.transcribe(tone(0.2))
    rec.transcribe(tone(0.2))
    assert len(models) == 1 and rec.loaded() == "small"
    enable(model="turbo-q5")
    rec.transcribe(tone(0.2))
    assert len(models) == 2 and models[0].closed
    rec.unload()
    assert models[1].closed and rec.loaded() == ""


def test_the_model_is_chosen_by_free_memory():
    assert recognizer([], memory=8000)[0].plan() == "turbo-q5"
    assert recognizer([], memory=900)[0].plan() == "small"
    with pytest.raises(speech_engine.SpeechError, match="out of memory"):
        recognizer([], memory=200)[0].plan()
    enable(model="turbo-q5", allow_fallback=False)
    with pytest.raises(speech_engine.SpeechError, match="out of memory"):
        recognizer([], memory=900)[0].plan()


def test_memory_pressure_unloads_and_blocks_loading():
    squeezed = []
    rec, models = recognizer(["a", "b"], critical=lambda: bool(squeezed))
    rec.transcribe(tone(0.2))
    rec.watch()
    assert rec.loaded()                      # nothing wrong yet
    squeezed.append(1)
    rec.watch()
    assert rec.loaded() == "" and models[0].closed
    with pytest.raises(speech_engine.SpeechError, match="critically short"):
        rec.transcribe(tone(0.2))


def test_a_model_must_match_its_published_checksum_and_license(tmp_path):
    good = b"weights" * 100
    path = tmp_path / "m.bin"
    path.write_bytes(good)

    def info(sha, license="MIT", size=len(good)):
        return speech_engine.ModelInfo("t", "m.bin", size, sha, 1, False, license, "")

    speech_engine.verify_model(info(hashlib.sha256(good).hexdigest()), path)
    for bad, why in ((info("0" * 64), "checksum"), (info("0" * 64, size=1), "size"),
                     (info(hashlib.sha256(good).hexdigest(), license="CC-BY-NC-4.0"), "license")):
        with pytest.raises(speech_engine.SpeechError, match=why):
            speech_engine.verify_model(bad, path)


def test_without_a_downloaded_model_recognition_says_so(monkeypatch, tmp_path):
    monkeypatch.setenv("ORACLE_SPEECH_MODELS", str(tmp_path))
    monkeypatch.setenv("ORACLE_WHISPER_SERVER", sys.executable)
    with pytest.raises(speech_engine.SpeechError, match="not downloaded"):
        speech_engine.Recognizer().transcribe(tone(0.2))


FAKE_SERVER = """
import sys
from http.server import BaseHTTPRequestHandler
from socketserver import TCPServer        # HTTPServer resolves the host name on start: ~30 s on macOS CI runners
class H(BaseHTTPRequestHandler):
    def do_POST(self):
        body = self.rfile.read(int(self.headers["Content-Length"]))
        assert b"RIFF" in body
        self.send_response(200); self.end_headers()
        self.wfile.write('{"text": " [MUSIC] افتح Safari "}'.encode())
    def log_message(self, *a): pass
TCPServer(("127.0.0.1", int(sys.argv[sys.argv.index("--port") + 1])), H).serve_forever()
"""


@pytest.mark.parametrize("detected,ar,en,chosen", [("english", 0.0, 1.0, "en"), ("english", 0.06, 0.9, "ar"),
                                                   ("arabic", 0.99, 0.0, "ar"), ("urdu", 0.02, 0.01, "ar"),
                                                   ("french", 0.0, 0.02, "en")])
def test_any_real_sign_of_arabic_selects_arabic(detected, ar, en, chosen):
    backend = speech_engine.WhisperCpp.__new__(speech_engine.WhisperCpp)
    calls = []

    def infer(pcm, language, short, **extra):
        calls.append(language)
        return {"detected_language": detected, "language_probabilities": {"ar": ar, "en": en}, "text": "x"}

    backend._infer, backend.last = infer, "ar"
    backend.transcribe(tone(0.2), "auto")
    assert calls == ["auto", chosen]
    backend.transcribe(tone(0.2), "auto", partial=True)
    assert calls[2:] == [chosen]                                  # previews never pay for detection


# The stand-ins run as "python script.py": executing a script the test has just written is the one step here with no
# time limit of its own, and the likeliest cause of a test run that once hung for 14 minutes.
def stand_in(tmp_path, source):
    script = tmp_path / "server.py"
    script.write_text(source, encoding="utf-8")
    return [sys.executable, str(script)]


def test_whisper_cpp_adapter_against_a_stand_in_server(tmp_path):
    backend = speech_engine.WhisperCpp(tmp_path / "model.bin", stand_in(tmp_path, FAKE_SERVER), start_timeout=30)
    try:
        assert backend.transcribe(tone(0.2), "auto") == "افتح Safari"
    finally:
        backend.close()
    assert backend.proc.poll() is not None


@pytest.mark.parametrize("source", ["import time; time.sleep(60)", "raise SystemExit(3)"])
def test_a_server_that_never_listens_fails_in_bounded_time(tmp_path, source):
    started = time.monotonic()
    with pytest.raises(speech_engine.SpeechError, match="did not start"):
        speech_engine.WhisperCpp(tmp_path / "model.bin", stand_in(tmp_path, source), start_timeout=2)
    assert time.monotonic() - started < 15


# ---------------------------------------------------------------------------- synthesis
def test_owner_tts_command_gets_the_text_in_a_file_and_no_shell(monkeypatch):
    script = "import sys,shutil; shutil.copy(sys.argv[1], sys.argv[2])"
    monkeypatch.setenv("ORACLE_TTS_COMMAND", json.dumps([sys.executable, "-c", script, "{text_file}", "{out}"]))
    words = "$(echo not-expanded) `echo nor-this` أهلا"
    assert speech_engine.Synthesizer().speak(words).decode() == words


@pytest.mark.skipif(not shutil.which("say"), reason="macOS only")
@pytest.mark.parametrize("text", ["Hello, this is Oracle.", "أهلا، أنا أوراكل"])
def test_macos_voice_produces_audio(text):
    audio = speech_engine.Synthesizer().speak(text)
    assert audio[:4] == b"RIFF" and speech_engine.rms(audio[4096:]) > 100


# ---------------------------------------------------------------------------- commands
@pytest.mark.parametrize("heard,rest", [("Oracle, what's pending?", "what's pending"), ("يا أوراكل افتح Safari", "افتح Safari"),
                                        ("I asked the oracle yesterday", None), ("hello", None)])
def test_wake_phrase(heard, rest):
    assert speech_commands.strip_wake(heard, "oracle") == rest


@pytest.mark.parametrize("words", ["approve", "send it", "وافق", "ابعت الرسالة"])
def test_nothing_is_approved_or_sent_by_voice(words, monkeypatch):
    monkeypatch.setattr(contracts, "act", lambda *a, **k: pytest.fail("voice executed an owner action"))
    assert speech_commands.Conversation().handle(words)["intent"] == "screen_only"


def test_remember_and_recall_go_through_the_gateway_in_both_languages():
    chat = speech_commands.Conversation()
    saved = chat.handle("remember that the dentist is on Sunday")
    assert saved["intent"] == "remember" and "dentist" in saved["text"]
    chat.handle("افتكر ان ميعاد الـ standup الساعة عشرة")
    assert "dentist" in chat.handle("what do you remember about dentist")["text"]
    assert "standup" in chat.handle("فاكر إيه عن standup")["text"]
    tools = [r["tool_id"] for r in capability_gateway.recent_audit(10)]
    assert "memory.remember" in tools and "memory.recall" in tools
    assert oracle_memory.recall(contracts.owner_scope(), "dentist")[0]["certainty"] == "unverified"


@pytest.mark.parametrize("heard", ["إي إلي مستنين إي النهار ده", "في حاجة مستنياني ايه"])
def test_status_survives_how_the_question_is_actually_heard(heard):
    assert speech_commands.Conversation().handle(heard)["intent"] == "status"


def test_status_is_counted_from_the_authorities():
    reply = speech_commands.Conversation().handle("ايه اللي مستنيني")
    assert (reply["intent"], reply["lang"]) == ("status", "ar")


def test_opening_an_app_needs_a_screen_confirmation_and_the_approval(monkeypatch):
    ran = []
    monkeypatch.setattr(local_tools, "execute", lambda tool, payload: ran.append((tool, payload)) or
                        {"name": tool, "status": "success", "result": "", "exit_code": 0})
    chat = speech_commands.Conversation()
    proposal = chat.handle("open Safari")
    assert proposal["confirm"]["value"] == "Safari" and ran == []
    waiting = chat.confirm(proposal["confirm"]["id"])
    assert ran == [] and "confirm" in waiting                       # the gateway asked for the owner's approval
    approval = next(a for a in contracts.approvals() if a.title == "local.open_app")
    contracts.act("approval", approval.id, "approve")
    assert chat.confirm(waiting["confirm"]["id"])["text"] == "Done." and ran[0][1] == {"application": "Safari"}
    assert chat.confirm(waiting["confirm"]["id"])["intent"] == "expired"      # a proposal runs once


def test_without_consent_or_a_local_model_nothing_leaves_the_mac(monkeypatch):
    import agent_orchestrator
    import ai_core
    monkeypatch.setattr(ai_core, "chat", lambda *a, **k: pytest.fail("words sent to an outside service"))
    monkeypatch.setattr(agent_orchestrator, "run", lambda *a, **k: pytest.fail("agents ran without consent"))
    chat = speech_commands.Conversation()
    assert chat.handle("tell me a joke")["intent"] == "external"
    proposal = chat.handle("start a task to tidy my notes")
    assert chat.confirm(proposal["confirm"]["id"])["intent"] == "external"


def test_an_outside_service_gets_the_conversation_but_no_memories(monkeypatch):
    import ai_core
    sent = []
    monkeypatch.setattr(ai_core, "chat", lambda messages, **kw: sent.append((messages, kw)) or "sure")
    speech_engine.set_settings({"allow_external_ai": True}, owner_authorized=True)
    chat = speech_commands.Conversation()
    chat.handle("remember that my secret project is called Falcon")
    chat.handle("give me an idea")
    chat.handle("and another")
    messages, kwargs = sent[-1]
    assert "Falcon" not in json.dumps(messages) and not kwargs.get("memory_scope")
    assert [m["content"] for m in messages[1:]] == ["give me an idea", "sure", "and another"]
    chat.reset()
    chat.handle("fresh")
    assert len(sent[-1][0]) == 2


def test_local_model_is_called_directly_with_no_fallback(monkeypatch):
    import ai_core
    import llm_provider
    monkeypatch.setenv("ORACLE_DEFAULT_PROVIDER", "ollama")
    monkeypatch.setenv("OLLAMA_MODEL", "local-test")
    monkeypatch.setattr(ai_core, "chat", lambda *a, **k: pytest.fail("routed through the fallback chain"))

    class Down:
        def chat(self, messages):
            raise llm_provider.OracleProviderError("ollama request failed")

    monkeypatch.setattr(llm_provider, "build_provider", lambda name: Down())
    assert speech_commands.local_model()
    assert "ollama request failed" in speech_commands.Conversation().handle("hello there")["text"]
    monkeypatch.setenv("OLLAMA_BASE_URL", "https://example.com/v1")
    assert not speech_commands.local_model()


# ---------------------------------------------------------------------------- over HTTP
def test_voice_routes_end_to_end():
    app = control_center.create_app(TOKEN)
    client = TestClient(app, base_url=f"http://127.0.0.1:{control_center.PORT}")
    assert client.get("/api/voice").status_code == 401
    assert client.post("/api/voice/listen", headers=AUTH, json={"mode": "ptt"}).status_code == 409
    state = client.get("/api/voice", headers=AUTH).json()
    body = {**state["settings"], "mic_enabled": True, "wake_word_enabled": True}
    assert client.post("/api/voice/settings", headers=AUTH, json=body).status_code == 200

    app.state.voice.recognizer, _ = recognizer(["what is pending", "not for you", "oracle what is pending"])
    session = client.post("/api/voice/listen", headers=AUTH, json={"mode": "ptt"}).json()["session"]
    for c in chunks(tone(1)):
        assert client.post(f"/api/voice/audio/{session}", headers=AUTH, content=c).status_code == 200
    out = client.post(f"/api/voice/stop/{session}", headers=AUTH).json()
    assert out["heard"] == "what is pending" and out["reply"]["intent"] == "status"
    assert client.post(f"/api/voice/audio/{session}", headers=AUTH, content=b"\0\0").status_code == 409

    session = client.post("/api/voice/listen", headers=AUTH, json={"mode": "wake"}).json()["session"]
    seen = []
    for c in chunks(tone(1) + silence(1.2) + tone(1) + silence(1.2)):
        r = client.post(f"/api/voice/audio/{session}", headers=AUTH, content=c)
        assert "not for you" not in r.text                           # unaddressed speech is dropped
        seen += r.json()["replies"]
    assert [x["intent"] for x in seen] == ["status"]
    big = b"\0" * (speech_engine.MAX_CHUNK_BYTES + 2)
    assert client.post(f"/api/voice/audio/{session}", headers=AUTH, content=big).status_code == 413
    assert client.get("/voice.js").status_code == 200 and client.get("/voice-capture.js").status_code == 200
    assert client.post("/api/voice/reset", headers=AUTH).status_code == 200
