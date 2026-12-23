"""Agents and skills for Oracle (PersonalClaw-inspired), under Oracle's single authority.

* An agent is a *capability-bounded identity*, not a competing planner: it has an objective, a role
  (reusing ``agent_profiles`` roles), a lifecycle and a capability ceiling. Oracle supplies the steps.
* Agents never execute tools themselves. Their durable tasks run through ``durable_tasks`` ->
  ``capability_gateway.invoke`` which enforces the ceiling, the skill ceiling and every approval.
* A child agent's ceiling can only be a subset of its parent's; widening needs an explicit owner call and is
  recorded in the gateway's policy log.
* Skills are SKILL.md documents (same format as PersonalClaw: ``name``/``description`` front matter, plus an
  optional ``capabilities:`` list). They are *data*: loading one grants nothing. A skill can only narrow the agent
  ceiling, and a skill that declares no capabilities can call no tools. A skill's id is bound to its content hash.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import time
import uuid
from pathlib import Path
from typing import Any

import agent_profiles
import capability_gateway as gateway
import durable_tasks
from database import init_database
from db import get_conn

STATES = frozenset({"created", "running", "paused", "stopped", "completed", "failed"})
TRANSITIONS = {
    "created": {"running", "stopped"},
    "running": {"paused", "stopped", "completed", "failed"},
    "paused": {"running", "stopped"},
    "stopped": set(), "completed": set(), "failed": set(),
}
_CAP = re.compile(r"^(?:\*|[a-z][a-z0-9_]*\.(?:\*|[a-z][a-z0-9_.]*))$")
DEFAULT_STEP_BUDGET = 100          # tool calls one agent may make, retries included
DELEGATED_STEP_BUDGET = 20
MAX_SKILL_BYTES = 20_000
_SKILL_NAME = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")


class AgentError(ValueError):
    pass


def _now() -> float:
    return time.time()


def _caps(values: list[str]) -> list[str]:
    if not isinstance(values, (list, tuple, set, frozenset)) or len(values) > 40:
        raise AgentError("capabilities must be a list of at most 40 entries")
    out = sorted({str(v).strip() for v in values})
    for cap in out:
        if not _CAP.match(cap):
            raise AgentError(f"invalid capability: {cap!r}")
    return out


def _check_role(role: str, caps: list[str]) -> None:
    if role in agent_profiles.READ_ONLY_ROLES and any(not c.endswith(".read") for c in caps):
        raise AgentError(f"a {role} agent may only be granted read capabilities")


def spend_step(scope: str, agent_id: str) -> bool:
    """Take one tool call from the agent's budget. False when none is left."""
    conn = get_conn()
    try:
        used = conn.execute("UPDATE oracle_agents SET steps_used=steps_used+1 "
                            "WHERE agent_id=? AND scope=? AND steps_used<step_budget", (agent_id, scope)).rowcount
        conn.commit()
        return used == 1
    finally:
        conn.close()


def spend_time(scope: str, agent_id: str, seconds: float) -> None:
    conn = get_conn()
    try:
        conn.execute("UPDATE oracle_agents SET seconds_used=seconds_used+? WHERE agent_id=? AND scope=?",
                     (max(0.0, seconds), agent_id, scope))
        conn.commit()
    finally:
        conn.close()


def out_of_time(scope: str, agent_id: str) -> bool:
    agent = get_agent(scope, agent_id)
    return bool(agent and agent["time_budget_s"] and agent["seconds_used"] >= agent["time_budget_s"])


def set_limits(scope: str, agent_id: str, *, time_budget_s: int = 0, memory_mb: int = 0) -> None:
    """Seconds of work the agent may use in all, and the largest local model it may load. 0 means no limit."""
    if not (0 <= time_budget_s <= 86_400 and 0 <= memory_mb <= 1_000_000):
        raise AgentError("limits are out of range")
    init_database()
    conn = get_conn()
    try:
        _agent(conn, scope, agent_id)
        conn.execute("UPDATE oracle_agents SET time_budget_s=?, memory_mb=? WHERE agent_id=?",
                     (time_budget_s, memory_mb, agent_id))
        _event(conn, scope, agent_id, "limits", {"time_budget_s": time_budget_s, "memory_mb": memory_mb})
        conn.commit()
    finally:
        conn.close()


def record(scope: str, agent_id: str, event: str, detail: dict[str, Any]) -> None:
    conn = get_conn()
    try:
        _event(conn, scope, agent_id, event, detail)
        conn.commit()
    finally:
        conn.close()


def _event(conn, scope: str, agent_id: str, event: str, detail: dict[str, Any] | None = None) -> None:
    conn.execute("INSERT INTO oracle_agent_events(agent_id,scope,event,detail_json,created_at) VALUES(?,?,?,?,?)",
                 (agent_id, scope, event, json.dumps(detail or {}, sort_keys=True), _now()))


def _agent(conn, scope: str, agent_id: str):
    row = conn.execute("SELECT * FROM oracle_agents WHERE agent_id=? AND scope=?", (agent_id, scope)).fetchone()
    if row is None:
        raise AgentError("agent not found in this scope")
    return row


def get_agent(scope: str, agent_id: str) -> dict[str, Any] | None:
    init_database()
    conn = get_conn()
    try:
        row = conn.execute("SELECT * FROM oracle_agents WHERE agent_id=? AND scope=?", (agent_id, scope)).fetchone()
        if row is None:
            return None
        d = dict(row)
        d["capabilities"] = json.loads(d.pop("capabilities_json"))
        return d
    finally:
        conn.close()


def list_agents(scope: str, *, state: str | None = None) -> list[dict[str, Any]]:
    init_database()
    conn = get_conn()
    try:
        sql, args = "SELECT agent_id FROM oracle_agents WHERE scope=?", [scope]
        if state:
            sql += " AND state=?"
            args.append(state)
        ids = [r["agent_id"] for r in conn.execute(sql + " ORDER BY created_at", args).fetchall()]
    finally:
        conn.close()
    return [a for a in (get_agent(scope, i) for i in ids) if a]


def create_agent(scope: str, name: str, role: str, objective: str, capabilities: list[str], *,
                 parent_agent_id: str = "", start: bool = True, step_budget: int | None = None) -> str:
    """Create a specialist agent. Its ceiling must fit inside its parent's, or Oracle's own (no parent)."""
    if role not in agent_profiles.ROLE_DEFAULTS:
        raise AgentError("unknown agent role")
    if not isinstance(name, str) or not name.strip() or len(name) > 80:
        raise AgentError("name must be 1-80 characters")
    if not isinstance(objective, str) or not objective.strip() or len(objective) > 2000:
        raise AgentError("objective must be 1-2000 characters")
    caps = _caps(capabilities)
    _check_role(role, caps)
    if step_budget is None:        # a child takes a small share, so one delegation does not drain its parent
        step_budget = DELEGATED_STEP_BUDGET if parent_agent_id else DEFAULT_STEP_BUDGET
    if not isinstance(step_budget, int) or not 1 <= step_budget <= 1000:
        raise AgentError("the step budget must be 1-1000")
    init_database()
    conn = get_conn()
    try:
        if parent_agent_id:
            parent = _agent(conn, scope, parent_agent_id)
            if parent["state"] != "running":
                raise AgentError("only a running agent can delegate")
            ceiling = frozenset(json.loads(parent["capabilities_json"]))
            for cap in caps:
                if not any(gateway.implies(g, cap) for g in ceiling):
                    raise AgentError(f"child capability {cap!r} exceeds the parent's ceiling")
            # a child's steps come out of the parent's, so delegating cannot enlarge a budget
            step_budget = min(step_budget, parent["step_budget"] - parent["steps_used"])
            if step_budget < 1 or not conn.execute(
                    "UPDATE oracle_agents SET step_budget=step_budget-? WHERE agent_id=? AND step_budget-steps_used>=?",
                    (step_budget, parent_agent_id, step_budget)).rowcount:
                raise AgentError("the parent has no step budget left to delegate")
        agent_id = uuid.uuid4().hex
        now = _now()
        conn.execute(
            """INSERT INTO oracle_agents(agent_id,scope,name,role,objective,capabilities_json,parent_agent_id,state,created_at,updated_at,
               step_budget)
               VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
            (agent_id, scope, name.strip(), role, objective.strip(), json.dumps(caps), parent_agent_id,
             "running" if start else "created", now, now, step_budget))
        _event(conn, scope, agent_id, "created", {"role": role, "parent": parent_agent_id})
        conn.commit()
    finally:
        conn.close()
    gateway.record_policy_change(scope, "agent_ceiling_granted", agent_id, {"capabilities": caps, "parent": parent_agent_id},
                                 actor="agent:" + parent_agent_id if parent_agent_id else "owner")
    return agent_id


def set_state(scope: str, agent_id: str, new_state: str, *, reason: str = "") -> bool:
    if new_state not in STATES:
        raise AgentError("unknown state")
    init_database()
    conn = get_conn()
    try:
        row = _agent(conn, scope, agent_id)
        if new_state not in TRANSITIONS[row["state"]]:
            return False
        conn.execute("UPDATE oracle_agents SET state=?, updated_at=? WHERE agent_id=?", (new_state, _now(), agent_id))
        _event(conn, scope, agent_id, f"state:{new_state}", {"from": row["state"], "reason": reason[:200]})
        conn.commit()
    finally:
        conn.close()
    if new_state in {"stopped", "completed", "failed"}:
        for task in durable_tasks.list_tasks(scope, limit=200):
            if task["agent_id"] == agent_id:
                durable_tasks.cancel_task(scope, task["task_id"])
        for child in list_agents(scope):
            if child["parent_agent_id"] == agent_id and child["state"] in {"created", "running", "paused"}:
                set_state(scope, child["agent_id"], "stopped", reason="parent_stopped")
    return True


def narrow_capabilities(scope: str, agent_id: str, capabilities: list[str]) -> None:
    """Shrink a ceiling (always allowed). Widening is deliberately not offered here."""
    caps = _caps(capabilities)
    agent = get_agent(scope, agent_id)
    if agent is None:
        raise AgentError("agent not found in this scope")
    current = frozenset(agent["capabilities"])
    for cap in caps:
        if not any(gateway.implies(g, cap) for g in current):
            raise AgentError("narrowing may not introduce a capability")
    conn = get_conn()
    try:
        conn.execute("UPDATE oracle_agents SET capabilities_json=?, updated_at=? WHERE agent_id=?",
                     (json.dumps(caps), _now(), agent_id))
        _event(conn, scope, agent_id, "ceiling_narrowed", {"capabilities": caps})
        conn.commit()
    finally:
        conn.close()
    gateway.record_policy_change(scope, "agent_ceiling_narrowed", agent_id, {"capabilities": caps}, actor="owner")


def widen_capabilities(scope: str, agent_id: str, capabilities: list[str], *, owner_authorized: bool) -> None:
    """Owner-only. Recorded in the policy log. Never allowed to exceed the parent's ceiling."""
    if owner_authorized is not True:
        raise AgentError("widening an agent's ceiling requires explicit owner authorization")
    caps = _caps(capabilities)
    agent = get_agent(scope, agent_id)
    if agent is None:
        raise AgentError("agent not found in this scope")
    _check_role(agent["role"], caps)
    if agent["parent_agent_id"]:
        parent = get_agent(scope, agent["parent_agent_id"])
        if parent is None or not all(any(gateway.implies(g, c) for g in parent["capabilities"]) for c in caps):
            raise AgentError("a child cannot exceed its parent's ceiling")
    merged = sorted(set(agent["capabilities"]) | set(caps))
    conn = get_conn()
    try:
        conn.execute("UPDATE oracle_agents SET capabilities_json=?, updated_at=? WHERE agent_id=?",
                     (json.dumps(merged), _now(), agent_id))
        _event(conn, scope, agent_id, "ceiling_widened", {"capabilities": caps})
        conn.commit()
    finally:
        conn.close()
    gateway.record_policy_change(scope, "agent_ceiling_widened", agent_id, {"added": caps}, actor="owner")


def history(scope: str, agent_id: str, *, limit: int = 100) -> list[dict[str, Any]]:
    init_database()
    conn = get_conn()
    try:
        rows = conn.execute("SELECT event, detail_json, created_at FROM oracle_agent_events WHERE scope=? AND agent_id=? "
                            "ORDER BY id DESC LIMIT ?", (scope, agent_id, max(1, min(limit, 500)))).fetchall()
        return [{"event": r["event"], "detail": json.loads(r["detail_json"]), "at": r["created_at"]} for r in rows]
    finally:
        conn.close()


# ------------------------------------------------------------------------------------------ delegation
def assign_task(scope: str, agent_id: str, title: str, steps: list[dict[str, Any]], *, skill: str = "",
                deps: list[str] | None = None, parent_task_id: str = "") -> str:
    """Give an agent a durable, resumable task. The agent's ceiling (and the skill's) bound every step."""
    agent = get_agent(scope, agent_id)
    if agent is None or agent["state"] not in {"created", "running", "paused"}:
        raise AgentError("agent cannot accept tasks in its current state")
    skill_id, skill_caps = "", None
    if skill:
        info = load_skill(skill, include_body=False)
        skill_id, skill_caps = info["skill_id"], info["capabilities"]
    task_id = durable_tasks.create_task(scope, title, steps, deps=deps, agent_id=agent_id, skill_id=skill_id,
                                        parent_task_id=parent_task_id, skill_capabilities=skill_caps)
    conn = get_conn()
    try:
        _event(conn, scope, agent_id, "task_assigned", {"task_id": task_id, "skill_id": skill_id})
        conn.commit()
    finally:
        conn.close()
    return task_id


def delegate(scope: str, parent_agent_id: str, name: str, role: str, objective: str, capabilities: list[str],
             steps: list[dict[str, Any]], *, skill: str = "", parent_task_id: str = "") -> tuple[str, str]:
    """Spawn a sub-agent (ceiling within the parent's) and give it a task. Returns (agent_id, task_id)."""
    child = create_agent(scope, name, role, objective, capabilities, parent_agent_id=parent_agent_id)
    task = assign_task(scope, child, objective[:200], steps, skill=skill, parent_task_id=parent_task_id)
    return child, task


def coordinate(scope: str, task_ids: list[str]) -> dict[str, Any]:
    """Combine delegated results: which are verified-complete, which need the owner, which failed."""
    summary: dict[str, Any] = {"completed": [], "waiting_for_owner": [], "failed": [], "pending": [], "all_verified": True}
    for tid in task_ids:
        task = durable_tasks.get_task(scope, tid)
        if task is None:
            summary["failed"].append(tid)
            summary["all_verified"] = False
            continue
        bucket = {"completed": "completed", "awaiting_approval": "waiting_for_owner", "uncertain": "waiting_for_owner",
                  "unverified": "waiting_for_owner", "failed": "failed", "cancelled": "failed"}.get(task["status"], "pending")
        summary[bucket].append(tid)
        if bucket != "completed":
            summary["all_verified"] = False
    return summary


def lessons(scope: str, objective: str, *, limit: int = 4) -> list[dict[str, Any]]:
    """Verified outcomes and known error solutions relevant to an objective (agents learn only from verified facts)."""
    import oracle_memory
    items = oracle_memory.recall(scope, objective, limit=limit * 3)
    return [m for m in items if m["certainty"] == "confirmed"
            and m["memory_type"] in {"execution_result", "error_solution", "decision"}][:limit]


# --------------------------------------------------------------------------------------------- skills
def skill_roots() -> list[Path]:
    roots = [Path(__file__).resolve().parent / "skills"]
    extra = os.environ.get("ORACLE_SKILLS_DIR", "").strip()
    if extra:
        roots.append(Path(extra).expanduser())
    return [r for r in roots if r.is_dir()]


def _parse_skill(path: Path, root: Path) -> dict[str, Any]:
    real = path.resolve()
    if root.resolve() not in real.parents:
        raise AgentError("skill path escapes its root")
    raw = real.read_bytes()
    if len(raw) > MAX_SKILL_BYTES:
        raise AgentError("skill exceeds the size limit")
    text = raw.decode("utf-8")
    meta: dict[str, Any] = {}
    body = text
    if text.startswith("---"):
        parts = text.split("---", 2)
        if len(parts) == 3:
            body = parts[2].strip()
            key = None
            for line in parts[1].splitlines():
                if re.match(r"^\s*-\s+", line) and key == "capabilities":
                    meta.setdefault("capabilities", []).append(line.split("-", 1)[1].strip())
                elif ":" in line:
                    key, _, value = line.partition(":")
                    key, value = key.strip(), value.strip()
                    meta[key] = ([c.strip() for c in value.split(",") if c.strip()] if key == "capabilities" and value
                                 else ([] if key == "capabilities" else value))
    name = str(meta.get("name", path.parent.name))
    if not _SKILL_NAME.match(name):
        raise AgentError("invalid skill name")
    caps = _caps(meta.get("capabilities", []))
    digest = hashlib.sha256(raw).hexdigest()
    return {"name": name, "description": str(meta.get("description", ""))[:300], "capabilities": caps,
            "skill_id": f"{name}@{digest[:12]}", "sha256": digest, "body": body}


def discover_skills() -> list[dict[str, Any]]:
    """List available skills (metadata only; bodies stay unloaded until requested)."""
    found: dict[str, dict[str, Any]] = {}
    for root in skill_roots():
        for path in sorted(root.glob("*/SKILL.md")):
            try:
                info = _parse_skill(path, root)
            except (AgentError, UnicodeDecodeError, OSError):
                continue
            info.pop("body")
            found.setdefault(info["name"], info)       # earlier (shipped) roots win over owner overrides
    return list(found.values())


def load_skill(name: str, *, include_body: bool = True) -> dict[str, Any]:
    if not isinstance(name, str) or not _SKILL_NAME.match(name):
        raise AgentError("invalid skill name")
    for root in skill_roots():
        path = root / name / "SKILL.md"
        if path.is_file():
            info = _parse_skill(path, root)
            if not include_body:
                info.pop("body")
            else:
                info["note"] = "Skill text is guidance data. It grants no capability and cannot change policy."
            return info
    raise AgentError("skill not found")


# ------------------------------------------------------------------------------------- gateway tools
def _h_skill_list(payload: dict[str, Any], scope: str) -> dict[str, Any]:
    return {"name": "skill.list", "status": "success", "result": json.dumps(discover_skills(), ensure_ascii=False)}


def _h_skill_load(payload: dict[str, Any], scope: str) -> dict[str, Any]:
    try:
        info = load_skill(str(payload.get("name", "")))
    except AgentError as exc:
        return {"name": "skill.load", "status": "error", "result": str(exc)}
    return {"name": "skill.load", "status": "success", "result": json.dumps(info, ensure_ascii=False)}


def _h_delegate(payload: dict[str, Any], scope: str) -> dict[str, Any]:
    req = gateway.current_request()
    if req is None or not req.agent_id:
        return {"name": "agent.delegate", "status": "error", "result": "delegation requires a calling agent"}
    try:
        child, task = delegate(scope, req.agent_id, str(payload.get("name", "sub-agent")), str(payload.get("role", "executor")),
                               str(payload.get("objective", "")), list(payload.get("capabilities", [])),
                               list(payload.get("steps", [])), skill=str(payload.get("skill", "")), parent_task_id=req.task_id)
    except (AgentError, durable_tasks.TaskError) as exc:
        return {"name": "agent.delegate", "status": "error", "result": str(exc)}
    return {"name": "agent.delegate", "status": "success", "result": json.dumps({"agent_id": child, "task_id": task})}


def _h_status(payload: dict[str, Any], scope: str) -> dict[str, Any]:
    agent = get_agent(scope, str(payload.get("agent_id", "")))
    return {"name": "agent.status", "status": "success" if agent else "error",
            "result": json.dumps(agent, default=str) if agent else "not found"}


gateway.register_tool(gateway.ToolSpec("skill.list", "skill.read", frozenset({"read"}), _h_skill_list, "agent_system"))
gateway.register_tool(gateway.ToolSpec("skill.load", "skill.read", frozenset({"read"}), _h_skill_load, "agent_system"))
gateway.register_tool(gateway.ToolSpec("agent.delegate", "agent.manage", frozenset({"write"}), _h_delegate, "agent_system"))
gateway.register_tool(gateway.ToolSpec("agent.status", "agent.read", frozenset({"read"}), _h_status, "agent_system"))
