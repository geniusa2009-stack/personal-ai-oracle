"""Control Center routes for the MCP manager. Every change here is the owner's, made with the owner token."""
from __future__ import annotations

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, ConfigDict, Field

import mcp_tools


class Target(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    server: str = Field(default="", max_length=64)
    tool: str = Field(default="", max_length=64)


class Activation(Target):
    effects: list[str] = Field(max_length=6)
    say: str = Field(default="", max_length=32)


class Stop(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    on: bool


class Search(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    term: str = Field(max_length=60)


def safely(work):
    try:
        return work()
    except mcp_tools.McpError as exc:
        raise HTTPException(409, str(exc))


def register(app: FastAPI, guards: list) -> None:
    @app.get("/api/mcp", dependencies=guards)
    def overview():
        return mcp_tools.overview()

    @app.post("/api/mcp/discover", dependencies=guards)
    def discover(body: Target):
        return safely(lambda: mcp_tools.discover(body.server))

    @app.post("/api/mcp/activate", dependencies=guards)
    def activate(body: Activation):
        safely(lambda: mcp_tools.activate(body.server, body.tool, body.effects, say=body.say, owner_authorized=True))
        return {"ok": True}

    @app.post("/api/mcp/revoke", dependencies=guards)
    def revoke(body: Target):
        mcp_tools.deactivate(body.server, body.tool)
        return {"ok": True}

    @app.post("/api/mcp/stop", dependencies=guards)
    def stop(body: Stop):
        mcp_tools.emergency_stop(body.on, owner_authorized=True)
        return {"ok": True}

    @app.post("/api/mcp/registry", dependencies=guards)
    def registry(body: Search):
        return safely(lambda: {"servers": mcp_tools.registry_search(body.term)})
