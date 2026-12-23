"""Oracle Control Center: a local web interface over oracle_contracts.

    python3 control_center.py            # http://127.0.0.1:8765

Loopback only. Every /api call needs the owner token (a 0600 file created on first run), and the Host header must be a
loopback name, so a web page you visit can neither read nor drive it (including by DNS rebinding).
"""
from __future__ import annotations

import os
import secrets
import threading
from pathlib import Path

from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, ConfigDict, Field

import notifications
import oracle_contracts as contracts
import evaluation
import governance_api
import knowledge_api
import mcp_api
import speech_api

PORT = int(os.environ.get("ORACLE_CONTROL_CENTER_PORT", "8765"))
WEB = Path(__file__).resolve().parent / "web" / "control_center"
ASSETS = {"": "index.html", "app.js": "app.js", "app.css": "app.css", "voice.js": "voice.js",
          "voice-capture.js": "voice-capture.js", "studio.js": "studio.js", "mcp.js": "mcp.js", "learning.js": "learning.js", "knowledge.js": "knowledge.js",
          "governance.js": "governance.js"}


def token_path() -> Path:
    return Path(os.environ.get("ORACLE_CONTROL_CENTER_TOKEN_FILE",
                               "~/.personal_ai_oracle/control_center.token")).expanduser()


def owner_token() -> str:
    path = token_path()
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        pass
    else:
        with os.fdopen(fd, "w") as f:
            f.write(secrets.token_urlsafe(32))
    token = path.read_text().strip()
    if len(token) < 32:
        raise RuntimeError(f"{path} does not hold a usable token; delete it and start again")
    return token


class Action(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: str = Field(max_length=20)
    id: str = Field(max_length=64)
    action: str = Field(max_length=20)
    text: str | None = Field(default=None, max_length=4096)
    shown_text: str | None = Field(default=None, max_length=4096)


class Preferences(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    enabled: bool
    quiet_hours: str = Field(max_length=11)
    daily_briefing: str = Field(max_length=5)
    weekly_briefing_day: int
    daily_cap: int
    show_details: bool
    language: str = Field(max_length=2)


def create_app(token: str | None = None) -> FastAPI:
    token = token or owner_token()
    app = FastAPI(title="Oracle Control Center", docs_url=None, redoc_url=None, openapi_url=None)
    hosts = {f"127.0.0.1:{PORT}", f"localhost:{PORT}"}

    @app.middleware("http")
    async def guard(request: Request, call_next):
        if request.headers.get("host", "") not in hosts:
            return JSONResponse({"detail": "unexpected host"}, status_code=400)
        response = await call_next(request)
        response.headers.update({"Content-Security-Policy": "default-src 'self'; media-src blob:; frame-ancestors 'none'",
                                 "Permissions-Policy": "microphone=(self), camera=(), geolocation=()",
                                 "X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer",
                                 "Cache-Control": "no-store"})
        return response

    def owner(authorization: str = Header(default="")):
        if not secrets.compare_digest(authorization.encode(), f"Bearer {token}".encode()):
            raise HTTPException(401, "owner token required")

    api = [Depends(owner)]
    mcp_api.register(app, api)
    evaluation.register(app, api)
    knowledge_api.register(app, api)
    governance_api.register(app, api)
    app.state.voice = speech_api.register(app, api)        # before /api/{workspace}, which would catch /api/voice

    @app.get("/api/overview", dependencies=api)
    def overview():
        return contracts.overview()

    @app.get("/api/audit", dependencies=api)
    def audit():
        return contracts.audit()

    @app.get("/api/system", dependencies=api)
    def system():
        return contracts.system()

    @app.get("/api/preferences", dependencies=api)
    def preferences():
        return notifications.preferences()

    @app.post("/api/preferences", dependencies=api)
    def save_preferences(body: Preferences):
        try:
            return notifications.set_preferences(body.model_dump(), owner_authorized=True)
        except ValueError as exc:
            raise HTTPException(409, str(exc))

    @app.get("/api/{workspace}", dependencies=api)
    def listing(workspace: str):
        try:
            return contracts.listing(workspace)
        except contracts.ContractError as exc:
            raise HTTPException(404, str(exc))

    @app.post("/api/scan", dependencies=api)
    def scan():
        return contracts.scan()

    @app.post("/api/action", dependencies=api)
    def action(body: Action):
        try:
            return contracts.act(body.kind, body.id, body.action, text=body.text, shown_text=body.shown_text)
        except ValueError as exc:   # ContractError and the authorities' own refusals
            raise HTTPException(409, str(exc))

    @app.get("/{name:path}")
    def asset(name: str):
        if name not in ASSETS:
            raise HTTPException(404)
        return FileResponse(WEB / ASSETS[name])

    return app


if __name__ == "__main__":
    import uvicorn
    app = create_app()
    notifications.start_thread(scope=contracts.owner_scope())
    threading.Thread(target=governance_api.run_tasks, args=(threading.Event(), contracts.owner_scope()),
                     name="oracle-tasks", daemon=True).start()
    print(f"Oracle Control Center: http://127.0.0.1:{PORT}\nOwner token file: {token_path()}")
    uvicorn.run(app, host="127.0.0.1", port=PORT, log_level="warning")
