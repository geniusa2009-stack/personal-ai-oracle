"""Voice routes of the Control Center. The same owner token and loopback guard as every other /api route."""
from __future__ import annotations

import base64
import secrets
import threading
import time

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, ConfigDict, Field

import oracle_contracts as contracts
import speech_commands
import speech_engine
import voice_studio

SESSION_IDLE_SECONDS = 60


class Settings(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    mic_enabled: bool
    wake_word_enabled: bool
    wake_phrase: str = Field(max_length=40)
    model: str = Field(max_length=20)
    allow_fallback: bool
    language: str = Field(max_length=4)
    speak_replies: bool
    voice_en: str = Field(max_length=40)
    voice_ar: str = Field(max_length=40)
    allow_external_ai: bool
    idle_unload_seconds: int
    voice_mode: str = Field(max_length=8)
    voice_profile: str = Field(max_length=12)
    accept_noncommercial_license: bool
    clone_speed_percent: int
    clone_steps: int
    clone_guidance_tenths: int


class Start(BaseModel):
    model_config = ConfigDict(extra="forbid")
    mode: str = Field(max_length=4)


class Words(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: str = Field(max_length=2000)


class Token(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str = Field(max_length=32)


class Recording(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    wav: str = Field(max_length=12_000_000)          # base64 WAV
    own_voice: bool
    transcript: str = Field(default="", max_length=600)
    profile_id: str = Field(default="", max_length=12)
    name: str = Field(default="", max_length=40)
    language: str = Field(default="en", max_length=2)


class Choice(BaseModel):
    model_config = ConfigDict(extra="forbid")
    profile_id: str = Field(default="", max_length=12)
    sample_id: str = Field(default="", max_length=12)


class Export(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: str = Field(max_length=1000)
    profile_id: str = Field(max_length=12)


class Voice:
    """The one microphone session, recognizer, synthesizer and conversation of this process."""

    def __init__(self) -> None:
        self.recognizer = speech_engine.Recognizer()
        self.cloner = voice_studio.Cloner(self.recognizer)
        self.synthesizer = speech_engine.Synthesizer(self.cloner)
        self.conversation = speech_commands.Conversation()
        self.listener: speech_engine.Listener | None = None
        self.session = ""
        self.lock = threading.Lock()

    def start(self, mode: str) -> str:
        cfg = speech_engine.settings()
        if not cfg["mic_enabled"]:
            raise speech_engine.SpeechError("the microphone is turned off in voice settings")
        if mode == "wake" and not cfg["wake_word_enabled"]:
            raise speech_engine.SpeechError("the wake word is turned off in voice settings")
        self.recognizer.plan(cfg)                        # never record what cannot be processed
        with self.lock:
            busy = self.listener and time.monotonic() - self.listener.seen < SESSION_IDLE_SECONDS
            if busy and self.listener.mode != "wake":
                raise speech_engine.SpeechError("another microphone session is active")
            self.listener = speech_engine.Listener(self.recognizer, mode)
            self.session = secrets.token_urlsafe(12)
            return self.session

    def current(self, session: str) -> speech_engine.Listener:
        with self.lock:
            if not session or session != self.session or not self.listener:
                raise speech_engine.SpeechError("the microphone session has ended")
            if not speech_engine.settings()["mic_enabled"]:        # turned off while listening
                self.listener, self.session = None, ""
                raise speech_engine.SpeechError("the microphone is turned off in voice settings")
            return self.listener

    def end(self) -> None:
        with self.lock:
            self.listener, self.session = None, ""


def register(app: FastAPI, guards: list, voice: Voice | None = None) -> Voice:
    voice = voice or Voice()

    def safely(fn):
        try:
            return fn()
        except speech_engine.SpeechError as exc:
            raise HTTPException(409, str(exc))

    @app.get("/api/voice", dependencies=guards)
    def state():
        return {"settings": speech_engine.settings(), "status": speech_engine.status(voice.recognizer),
                "local_model": speech_commands.local_model()}

    @app.post("/api/voice/settings", dependencies=guards)
    def save(body: Settings):
        saved = safely(lambda: speech_engine.set_settings(body.model_dump(), owner_authorized=True))
        if not saved["mic_enabled"]:
            voice.end()
        return saved

    @app.post("/api/voice/listen", dependencies=guards)
    def listen(body: Start):
        voice.synthesizer.interrupt()          # the owner talking always interrupts Oracle
        return {"session": safely(lambda: voice.start(body.mode))}

    @app.post("/api/voice/audio/{session}", dependencies=guards)
    async def audio(session: str, request: Request):
        chunk = bytearray()
        async for part in request.stream():
            chunk += part
            if len(chunk) > speech_engine.MAX_CHUNK_BYTES:
                raise HTTPException(413, "audio chunk too large")
        from starlette.concurrency import run_in_threadpool

        def work():
            listener = voice.current(session)
            out = listener.feed(bytes(chunk))
            if listener.mode == "wake":
                phrase = speech_engine.settings()["wake_phrase"]
                commands = [speech_commands.strip_wake(t, phrase) for t in out.pop("final")]
                # anything not addressed to Oracle is dropped here: not returned, stored or logged
                out["replies"] = [dict(voice.conversation.handle(c), heard=c) for c in commands if c]
            return out

        return await run_in_threadpool(safely, work)

    @app.post("/api/voice/stop/{session}", dependencies=guards)
    def stop(session: str):
        def work():
            text = voice.current(session).stop()
            voice.end()
            return {"heard": text, "reply": voice.conversation.handle(text)}

        return safely(work)

    @app.post("/api/voice/command", dependencies=guards)
    def command(body: Words):
        return safely(lambda: voice.conversation.handle(body.text))

    @app.post("/api/voice/confirm", dependencies=guards)
    def confirm(body: Token):
        return safely(lambda: voice.conversation.confirm(body.id))

    @app.post("/api/voice/speak", dependencies=guards)
    def speak(body: Words):
        audio, used = safely(lambda: voice.synthesizer.speak_as_chosen(body.text))
        headers = {"X-Oracle-Voice": used}
        if voice.synthesizer.fallback:
            headers["X-Oracle-Voice-Fallback"] = voice.synthesizer.fallback.encode("ascii", "replace").decode()
        return Response(audio, media_type="audio/wav", headers=headers)

    @app.post("/api/voice/interrupt", dependencies=guards)
    def interrupt():
        voice.synthesizer.interrupt()
        return {"ok": True}

    @app.post("/api/voice/reset", dependencies=guards)
    def reset():
        voice.end()
        voice.conversation.reset()
        voice.recognizer.unload()
        voice.cloner.unload()
        return {"ok": True}

    def wav_of(body: Recording) -> bytes:
        try:
            return base64.b64decode(body.wav, validate=True)
        except ValueError:
            raise HTTPException(409, "the recording is not valid base64")

    @app.get("/api/studio", dependencies=guards)
    def studio():
        cfg = speech_engine.settings()
        return safely(lambda: {"consent": voice_studio.CONSENT, "profiles": voice_studio.profiles(), "settings": cfg,
                               "engine_problem": voice_studio.engine_status(cfg), "license": voice_studio.LICENSE_NOTE})

    @app.post("/api/studio/profile", dependencies=guards)
    def create_profile(body: Recording):
        return safely(lambda: {"id": voice_studio.create_profile(
            body.name, body.language, wav_of(body), body.own_voice, voice.recognizer.transcribe)})

    @app.post("/api/studio/sample", dependencies=guards)
    def add_sample(body: Recording):
        return safely(lambda: {"id": voice_studio.add_sample(
            body.profile_id, wav_of(body), body.transcript, body.own_voice, voice.recognizer.transcribe)})

    @app.post("/api/studio/reference", dependencies=guards)
    def choose_reference(body: Choice):
        safely(lambda: voice_studio.set_reference(body.profile_id, body.sample_id))
        return {"ok": True}

    @app.post("/api/studio/delete", dependencies=guards)
    def delete(body: Choice):
        """One sample, one profile, or (with neither named) everything."""
        def work():
            voice.cloner.unload()
            if body.sample_id:
                voice_studio.delete_sample(body.sample_id)
            elif body.profile_id:
                voice_studio.delete_profile(body.profile_id)
            else:
                voice_studio.delete_all()
            cfg = speech_engine.settings()
            if cfg["voice_profile"] and cfg["voice_profile"] not in {p["id"] for p in voice_studio.profiles()}:
                speech_engine.set_settings({"voice_mode": "system", "voice_profile": ""}, owner_authorized=True)

        safely(work)
        return {"ok": True}

    @app.post("/api/studio/export", dependencies=guards)
    def export(body: Export):
        audio, out = safely(lambda: voice_studio.export(voice.cloner, body.text, body.profile_id, contracts.owner_scope()))
        if not audio:
            return JSONResponse({"detail": "Approve this export under Approvals, then export again.",
                                 "approval_id": out.get("approval_id", "")}, status_code=202)
        return Response(audio, media_type="audio/wav", headers={
            "Content-Disposition": 'attachment; filename="oracle-AI-generated-voice.wav"'})

    return voice
