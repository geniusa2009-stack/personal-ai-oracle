"""Control Center routes for teams, privacy and permissions, memory, the Mac and backups. Owner only."""
from __future__ import annotations

import json
import re
import threading
import time
from pathlib import Path

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, ConfigDict, Field

import agent_profiles
import agent_system
import ai_core
import backup
import capability_gateway as gateway
import database
import db
import durable_tasks
import llm_provider
import local_models
import mac_system
import memory
import oracle_contracts as contracts
import oracle_memory
import permissions
import privacy
import speech_engine
import team as team_work
import workbench

BACKUPS = Path("~/OracleBackups")
CAPABILITY_CHOICES = ("fs.read", "fs.write", "memory.read", "memory.write", "web.read", "system.read",
                      "command.run", "app.open", "desktop.read", "desktop.interact", "mac.read")


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class NewAgent(Strict):
    name: str = Field(max_length=80)
    role: str = Field(max_length=20)
    objective: str = Field(max_length=2000)
    capabilities: list[str] = Field(max_length=20)
    budget: int = 100
    parent: str = Field(default="", max_length=40)
    minutes: int = 0
    memory_mb: int = 0


class Goal(Strict):
    goal: str = Field(max_length=2000)


class ModelChoice(Strict):
    provider: str = Field(max_length=20)
    model: str = Field(default="", max_length=100)


class AgentChange(Strict):
    id: str = Field(max_length=40)
    state: str = Field(max_length=20)


class NewTask(Strict):
    agent: str = Field(max_length=40)
    title: str = Field(max_length=200)
    tool: str = Field(max_length=120)
    input: str = Field(default="{}", max_length=8000)
    after: str = Field(default="", max_length=40)


class Toggle(Strict):
    on: bool


class Mode(Strict):
    mode: str = Field(max_length=20)


class Rule(Strict):
    kind: str = Field(max_length=20)
    subject: str = Field(max_length=200)
    resource: str = Field(max_length=100)
    allowed: bool = False
    hours: int = 0
    remove: bool = False


class MemoryChange(Strict):
    id: int
    action: str = Field(max_length=20)


class MacAction(Strict):
    tool: str = Field(max_length=40)
    input: str = Field(default="{}", max_length=2000)


class Service(Strict):
    label: str = Field(max_length=128)
    allowed: bool


class Work(Strict):
    id: str = Field(max_length=40)
    values: dict[str, str] = Field(default_factory=dict, max_length=20)


class Folder(Strict):
    name: str = Field(max_length=40)
    with_keys: bool = False


def safely(work):
    try:
        return work()
    except (ValueError, RuntimeError, OSError) as exc:      # the refusals of every authority used below
        raise HTTPException(409, str(exc))


def worker_enabled() -> bool:
    try:
        return db.get_setting("task_worker", "1") == "1"
    except Exception:
        return False


def run_tasks(stop: threading.Event, scope: str, poll: float = 2.0) -> None:
    """The one place queued tasks are run. Approvals and permissions still apply to every step."""
    durable_tasks.recover(scope)
    while not stop.is_set():
        try:
            if worker_enabled() and durable_tasks.run_next(scope, "control-center") is not None:
                continue
        except Exception as exc:                            # one bad task must not end the worker
            print(f"task worker: {type(exc).__name__}")
        stop.wait(poll)


def register(app: FastAPI, guards: list) -> None:
    db.init_db()              # a fresh database must show the real setting, not look switched off

    def scope() -> str:
        return contracts.owner_scope()

    # ---- specialist team
    @app.get("/api/team", dependencies=guards)
    def team():
        gateway.ensure_builtin_tools()
        return {"roles": sorted(agent_profiles.ROLE_DEFAULTS), "capabilities": list(CAPABILITY_CHOICES),
                "tools": sorted(set(gateway._REGISTRY) | {"local.list_directory", "local.read_file",
                                                          "local.find_files", "local.get_system_info",
                                                          "local.write_file", "local.run_command"}),
                "categories": list(permissions.CATEGORIES), "worker": worker_enabled(),
                "agents": [{**a, "blocked": sorted(permissions.blocked("agent", a["agent_id"]))}
                           for a in agent_system.list_agents(scope())],
                "tasks": [{k: t[k] for k in ("task_id", "title", "status", "agent_id", "last_error")}
                          for t in durable_tasks.list_tasks(scope(), limit=30)]}

    @app.post("/api/team/agent", dependencies=guards)
    def agent(body: NewAgent):
        def make():
            if not (0 <= body.minutes <= 1440 and 0 <= body.memory_mb <= 1_000_000):
                raise ValueError("limits are out of range")
            agent_id = agent_system.create_agent(scope(), body.name, body.role, body.objective, body.capabilities,
                                                 parent_agent_id=body.parent, step_budget=body.budget)
            agent_system.set_limits(scope(), agent_id, time_budget_s=body.minutes * 60, memory_mb=body.memory_mb)
            return agent_id
        return {"id": safely(make)}

    @app.post("/api/team/goal", dependencies=guards)
    def goal(body: Goal):
        return safely(lambda: team_work.handle(scope(), body.goal))

    @app.get("/api/models", dependencies=guards)
    def models():
        return {"provider": ai_core.default_provider_name(), "model": db.get_setting("model_name", ""),
                "providers": llm_provider.configured_provider_names(), "local": local_models.installed(),
                "loaded": local_models.loaded(), "free_mb": speech_engine.available_mb()}

    @app.post("/api/models", dependencies=guards)
    def choose(body: ModelChoice):
        if body.provider not in ("ollama", "openrouter", "openai", "gemini"):
            raise HTTPException(409, "unknown provider")
        db.set_setting("model_provider", body.provider)
        db.set_setting("model_name", body.model.strip())
        return {"ok": True}

    @app.post("/api/models/unload", dependencies=guards)
    def unload():
        local_models.unload()
        return {"ok": True}

    @app.post("/api/team/state", dependencies=guards)
    def state(body: AgentChange):
        if not safely(lambda: agent_system.set_state(scope(), body.id, body.state, reason="owner")):
            raise HTTPException(409, "that change is not possible from the agent's current state")
        return {"ok": True}

    @app.post("/api/team/task", dependencies=guards)
    def task(body: NewTask):
        def make():
            gateway.ensure_builtin_tools()
            data = json.loads(body.input or "{}")
            return agent_system.assign_task(scope(), body.agent, body.title,
                                            [{"tool_id": body.tool, "input": data}],
                                            deps=[body.after] if body.after else None)
        return {"id": safely(make)}

    @app.post("/api/team/worker", dependencies=guards)
    def worker(body: Toggle):
        db.set_setting("task_worker", "1" if body.on else "0")
        return {"ok": True}

    # ---- privacy and permissions
    @app.get("/api/privacy", dependencies=guards)
    def overview():
        database.init_database()
        return {"mode": privacy.mode(), "modes": list(privacy.MODES), "local_models_only": privacy.only_local_models(),
                "categories": list(permissions.CATEGORIES), "kinds": list(permissions.KINDS[1:]),
                "rules": permissions.rules(), "sent": privacy.recent(20),
                "model": {"provider": ai_core.default_provider_name(), "name": db.get_setting("model_name", ""),
                          "local": local_models.installed(), "loaded": local_models.loaded()}}

    @app.post("/api/privacy/mode", dependencies=guards)
    def mode(body: Mode):
        safely(lambda: privacy.set_mode(body.mode, owner_authorized=True))
        return {"ok": True}

    @app.post("/api/privacy/rule", dependencies=guards)
    def rule(body: Rule):
        if body.remove:
            safely(lambda: permissions.remove_rule(body.kind, body.subject, body.resource, owner_authorized=True))
        else:
            safely(lambda: permissions.set_rule(body.kind, body.subject, body.resource, body.allowed,
                                                owner_authorized=True, hours=body.hours))
        return {"ok": True}

    # ---- memory
    @app.get("/api/memory", dependencies=guards)
    def memories():
        records = memory.list_memories(scope(), limit=200)
        shareable = memory.shareable_ids([r.id for r in records])
        return {"memories": [{"id": r.id, "content": r.content, "type": r.memory_type, "source": r.source,
                              "shareable": r.id in shareable} for r in records],
                "conflicts": oracle_memory.list_conflicts(scope())}

    @app.post("/api/memory/change", dependencies=guards)
    def change(body: MemoryChange):
        def work():
            if body.action == "delete":
                return memory.delete_memory(body.id, scope())
            if body.action == "keep":
                return oracle_memory.resolve_conflict(scope(), body.id)
            if body.action in ("shareable", "private"):
                return memory.set_sensitivity(body.id, scope(), body.action)
            raise ValueError("unknown action")
        if not safely(work):
            raise HTTPException(409, "no such memory")
        return {"ok": True}

    # ---- this Mac
    @app.get("/api/mac", dependencies=guards)
    def mac():
        def read(work):
            try:
                return work(), ""
            except Exception as exc:
                return [], str(exc)[:200]
        screens, screen_error = read(mac_system.displays)
        services, service_error = read(mac_system.services)
        return {"displays": screens, "display_error": screen_error, "services": services,
                "service_error": service_error, "allowed": mac_system.allowed_services()}

    @app.post("/api/mac/service", dependencies=guards)
    def service(body: Service):
        safely(lambda: mac_system.allow_service(body.label, body.allowed, owner_authorized=True))
        return {"ok": True}

    @app.post("/api/mac/do", dependencies=guards)
    def do(body: MacAction):
        if body.tool not in ("mac.set_display_mode", "mac.service_control", "mac.notify"):
            raise HTTPException(409, "not a Mac action")
        data = safely(lambda: json.loads(body.input))
        out = gateway.invoke(gateway.Request(body.tool, data, scope(), actor="owner"))
        status = out.get("status")
        if status == "awaiting_approval":
            return {"state": "awaiting_approval"}
        if status != "success":
            raise HTTPException(409, str(out.get("result", status))[:300])
        return {"state": "done"}

    # ---- everything the older screens did
    @app.get("/api/workbench", dependencies=guards)
    def bench():
        return {"actions": workbench.catalog()}

    @app.post("/api/workbench/run", dependencies=guards)
    def bench_run(body: Work):
        try:
            return {"text": workbench.as_text(workbench.run(body.id, body.values))[:100_000]}
        except ValueError as exc:
            raise HTTPException(409, str(exc))
        except Exception as exc:                       # a failing outside service must not show its details
            raise HTTPException(502, f"the action failed ({type(exc).__name__})")

    # ---- backups
    @app.get("/api/backup", dependencies=guards)
    def backups():
        root = BACKUPS.expanduser()
        found = sorted((p.name for p in root.iterdir() if (p / "oracle.db").is_file()), reverse=True) \
            if root.is_dir() else []
        return {"folder": str(root), "backups": found}

    @app.post("/api/backup/save", dependencies=guards)
    def save(body: Folder):
        name = body.name or time.strftime("%Y-%m-%d_%H%M%S")
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,40}", name):
            raise HTTPException(409, "use letters, numbers, - and _ for the name")
        return {"files": safely(lambda: backup.save(str(BACKUPS.expanduser() / name), with_keys=body.with_keys))}
