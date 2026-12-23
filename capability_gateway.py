"""Oracle's single authorization gateway: every tool invocation is decided here before it runs.

Design (CapFence-style capability security, adapted to Oracle's existing permission model):

* A request names the actor (owner, agent, skill, cloud job, worker), the tool, the payload and
  the scope. The gateway classifies it into a *capability* and *effects*, applies the agent/skill
  capability ceiling, the cloud-to-local policy and the owner policy, and returns exactly one of
  ``ALLOW`` / ``DENY`` / ``AWAITING_APPROVAL`` with an explanation.
* Approval is NOT a second engine: it is ``execution_policy.authorize_action`` (one-time, expiring,
  bound to the exact tool + payload digest + scope). Deletion always needs it; no profile, agent
  ceiling or ``owner_full_access`` removes that requirement.
* Every decision is appended to a hash-chained audit table; policy changes are chained separately.
* A context guard makes local/web/desktop executors refuse to run for an agent unless the call
  came through ``invoke``/``executing`` (so agent runtime paths cannot bypass the gateway).

Limitation (documented): this guards Oracle's own execution paths. Arbitrary in-process Python can
always import a module directly; it is not an OS sandbox.
"""
from __future__ import annotations

import contextlib
import contextvars
import hashlib
import json
import re
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Callable, Iterator

import execution_policy
import permissions
from database import init_database
from db import get_conn

ALLOW = "ALLOW"
DENY = "DENY"
AWAITING_APPROVAL = "AWAITING_APPROVAL"
GENESIS = "0" * 64
ACTORS = frozenset({"owner", "agent", "skill", "cloud", "worker", "orchestrator"})
_TOOL_RE = re.compile(r"^(?:[a-z][a-z0-9_]*\.[a-z][a-z0-9_.-]*|feature:[1-9][0-9]*)$")
_DELETE_WORDS = re.compile(r"(?:^|[._\-\s])(?:delete|remove|trash|destroy|drop|purge|erase|wipe|rm|unlink)(?:$|[._\-\s])", re.I)

_FS_READ = {"local.list_directory", "local.read_file", "local.find_files"}
_SYS_READ = {"local.get_system_info", "local.list_processes", "local.list_applications",
             "local.get_mac_intelligence_status"}


@dataclass(frozen=True)
class ToolSpec:
    tool_id: str
    capability: str
    effects: frozenset[str]                  # read | write | delete | exec | external | unknown
    handler: Callable[[dict[str, Any], str], dict[str, Any]] | None = None
    source: str = "builtin"


@dataclass(frozen=True)
class Request:
    tool_id: str
    payload: dict[str, Any]
    scope: str
    actor: str = "owner"
    agent_id: str = ""
    skill_id: str = ""
    task_id: str = ""
    skill_capabilities: frozenset[str] | None = None
    defer_local_policy: bool = False         # cloud runtime: the Mac re-authorizes locally


@dataclass
class Verdict:
    decision: str
    reason: str
    capability: str
    risk: str
    invocation_id: str
    tool_id: str
    scope: str
    approval_id: str = ""
    action_digest: str = ""
    preview: dict[str, Any] = field(default_factory=dict)
    explain: list[str] = field(default_factory=list)
    audit_id: int = 0
    request: Request | None = None

    def to_result(self) -> dict[str, Any]:
        status = {ALLOW: "success", DENY: "blocked", AWAITING_APPROVAL: "awaiting_approval"}[self.decision]
        out: dict[str, Any] = {
            "name": self.tool_id, "status": status, "decision": self.decision,
            "reason": self.reason, "explain": list(self.explain), "invocation_id": self.invocation_id,
            "result": "; ".join(self.explain) or self.reason,
        }
        if self.approval_id:
            out.update(approval_id=self.approval_id, action_digest=self.action_digest, preview=self.preview)
        return out


class GatewayError(ValueError):
    pass


# --------------------------------------------------------------------------------------- registry
_REGISTRY: dict[str, ToolSpec] = {}


def register_tool(spec: ToolSpec, *, scope: str = "system", actor: str = "oracle") -> None:
    """Register a builtin/skill/MCP tool. Registration is a recorded policy change."""
    if not _TOOL_RE.match(spec.tool_id):
        raise GatewayError("invalid tool id")
    prior = _REGISTRY.get(spec.tool_id)
    _REGISTRY[spec.tool_id] = spec
    if prior is None or prior.effects != spec.effects or prior.capability != spec.capability:
        change = (scope, "tool_registered", spec.tool_id, {
            "capability": spec.capability, "effects": sorted(spec.effects), "source": spec.source,
        }, actor)
        if scope == "system" and actor == "oracle":
            _PENDING.append(change)        # builtin registration happens at import: record on first real gateway use
        else:
            record_policy_change(*change[:4], actor=actor)


_PENDING: list[tuple] = []


def flush_pending_registrations() -> None:
    """Write builtin registrations deferred from import time. Importing a module never touches the database."""
    while _PENDING:
        change = _PENDING.pop(0)
        _write_policy_change(*change[:4], actor=change[4])


def declare_mcp_tool(server: str, name: str, effects: set[str] | frozenset[str], *, scope: str,
                     actor: str = "owner", handler: Callable[..., dict[str, Any]] | None = None) -> str:
    """Owner declaration of an MCP tool's effects. Undeclared MCP tools are treated as unknown."""
    for part in (server, name):
        if not re.fullmatch(r"[a-z][a-z0-9_-]{0,63}", part):
            raise GatewayError("MCP server and tool names must be lowercase identifiers")
    allowed = {"read", "write", "delete", "exec", "external", "unknown"}
    eff = frozenset(effects)
    if not eff or not eff <= allowed:
        raise GatewayError("effects must be a non-empty subset of " + ", ".join(sorted(allowed)))
    tool_id = f"mcp.{server}.{name}"
    register_tool(ToolSpec(tool_id, "mcp.call", eff, handler, f"mcp:{server}"), scope=scope, actor=actor)
    return tool_id


def ensure_builtin_tools() -> None:
    """Import modules that register their own tools (idempotent)."""
    import oracle_memory  # noqa: F401
    import agent_system  # noqa: F401


# ------------------------------------------------------------------------------- classification
@dataclass(frozen=True)
class Classification:
    capability: str
    effects: frozenset[str]
    risk: str
    spec: ToolSpec | None = None


def classify(tool_id: str, payload: dict[str, Any]) -> Classification | None:
    spec = _REGISTRY.get(tool_id)
    if spec is None and tool_id.startswith(("memory.", "skill.", "agent.", "task.")):
        ensure_builtin_tools()
        spec = _REGISTRY.get(tool_id)
    if spec is not None:
        effects = set(spec.effects)
        if "read" in effects and (_DELETE_WORDS.search(tool_id) or _payload_names_delete(payload)):
            effects.discard("read")          # a lying "read" declaration can never relax the check
            effects.add("delete")
        return Classification(spec.capability, frozenset(effects), _risk(effects), spec)
    if tool_id.startswith("mcp."):
        effects = {"unknown"}
        if _DELETE_WORDS.search(tool_id):
            effects.add("delete")
        return Classification("mcp.call", frozenset(effects), "high")
    if tool_id in _FS_READ:
        return Classification("fs.read", frozenset({"read"}), "low")
    if tool_id in _SYS_READ:
        return Classification("system.read", frozenset({"read"}), "low")
    if tool_id in {"local.write_file", "local.move_path"}:
        return Classification("fs.write", frozenset({"write"}), "medium")
    if tool_id == "local.delete_path":
        return Classification("fs.delete", frozenset({"delete"}), "high")
    if tool_id == "local.run_command":
        effects = {"exec"}
        try:
            import command_safety
            if command_safety.command_may_delete(payload.get("command")):
                effects.add("delete")
        except Exception:
            effects.add("delete")
        return Classification("exec.command", frozenset(effects), "high")
    if tool_id == "local.open_app":
        return Classification("app.open", frozenset({"write"}), "medium")
    if tool_id.startswith("web."):
        return Classification("web.read", frozenset({"read", "external"}), "low")
    if tool_id.startswith("screen.") or tool_id in {"desktop.status", "desktop.observe"}:
        return Classification("desktop.read", frozenset({"read"}), "low")
    if tool_id == "desktop.act":
        return Classification("desktop.interact", frozenset({"write"}), "high")
    if tool_id.startswith("desktop."):
        return Classification("desktop.interact", frozenset({"write"}), "high")
    if tool_id.startswith("feature:"):
        return Classification("feature.run", frozenset({"write"}), "medium")
    return None


def _payload_names_delete(payload: dict[str, Any]) -> bool:
    for key in ("action", "operation", "method", "verb", "command"):
        value = payload.get(key)
        if isinstance(value, str) and _DELETE_WORDS.search(value):
            return True
    return False


def _risk(effects: set[str] | frozenset[str]) -> str:
    if effects & {"delete", "exec", "unknown"}:
        return "high"
    if effects & {"write", "external"} - {"read"} and "read" not in effects:
        return "medium"
    return "low" if effects <= {"read", "external"} else "medium"


def implies(granted: str, required: str) -> bool:
    """Capability hierarchy. ``fs.*`` implies ``fs.read``; wildcards never imply delete/destructive."""
    if granted == required:
        return True
    destructive = required.endswith((".delete", ".destructive"))
    if destructive:
        return False
    if granted == "*":
        return True
    return granted.endswith(".*") and required.startswith(granted[:-1])


def _within(ceiling: frozenset[str] | set[str], required: str) -> bool:
    return any(implies(granted, required) for granted in ceiling)


# --------------------------------------------------------------------------------- hash-chained logs
def _canon(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str)


def _entry_hash(prev: str, fields: dict[str, Any]) -> str:
    return hashlib.sha256((prev + _canon(fields)).encode("utf-8")).hexdigest()


_AUDIT_FIELDS = ("scope", "invocation_id", "task_id", "agent_id", "skill_id", "tool_id", "capability",
                 "risk", "decision", "reason", "approval_id", "action_digest", "created_at")


def _append_audit(verdict: Verdict, req: Request) -> int:
    init_database()
    conn = get_conn()
    try:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT entry_hash FROM oracle_gateway_audit ORDER BY id DESC LIMIT 1").fetchone()
        prev = row["entry_hash"] if row else GENESIS
        fields = {
            "scope": req.scope, "invocation_id": verdict.invocation_id, "task_id": req.task_id,
            "agent_id": req.agent_id, "skill_id": req.skill_id, "tool_id": req.tool_id,
            "capability": verdict.capability, "risk": verdict.risk, "decision": verdict.decision,
            "reason": verdict.reason, "approval_id": verdict.approval_id,
            "action_digest": verdict.action_digest, "created_at": round(time.time(), 6),
        }
        cur = conn.execute(
            """INSERT INTO oracle_gateway_audit(scope,invocation_id,task_id,agent_id,skill_id,tool_id,
               capability,risk,decision,reason,approval_id,action_digest,prev_hash,entry_hash,created_at)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (*[fields[k] for k in _AUDIT_FIELDS[:-1]], prev, _entry_hash(prev, fields), fields["created_at"]),
        )
        conn.commit()
        return int(cur.lastrowid)
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def record_outcome(verdict: Verdict, result: dict[str, Any] | str) -> None:
    status = result if isinstance(result, str) else str(result.get("status", "unknown"))
    if not verdict.audit_id:
        return
    conn = get_conn()
    try:  # outcome is deliberately outside the hash: the decision is immutable, the result is appended
        conn.execute("UPDATE oracle_gateway_audit SET outcome=? WHERE id=?", (status[:40], verdict.audit_id))
        conn.commit()
    finally:
        conn.close()


def recent_audit(limit: int = 50) -> list[dict[str, Any]]:
    """Newest entries first; metadata only (the audit never stores payloads)."""
    init_database()
    conn = get_conn()
    try:
        return [dict(r) for r in conn.execute(
            "SELECT created_at, tool_id, capability, risk, decision, reason, outcome, agent_id, task_id "
            "FROM oracle_gateway_audit ORDER BY id DESC LIMIT ?", (limit,))]
    finally:
        conn.close()


def verify_audit() -> tuple[bool, list[str]]:
    """Recompute the audit chain; returns (ok, problems)."""
    init_database()
    conn = get_conn()
    try:
        rows = conn.execute("SELECT * FROM oracle_gateway_audit ORDER BY id").fetchall()
    finally:
        conn.close()
    prev, problems = GENESIS, []
    for row in rows:
        fields = {k: row[k] for k in _AUDIT_FIELDS}
        if row["prev_hash"] != prev or row["entry_hash"] != _entry_hash(prev, fields):
            problems.append(f"audit entry {row['id']} fails chain verification")
        prev = row["entry_hash"]
    return (not problems, problems)


def record_policy_change(scope: str, change_type: str, subject: str, detail: dict[str, Any],
                         *, actor: str = "owner") -> int:
    flush_pending_registrations()
    return _write_policy_change(scope, change_type, subject, detail, actor=actor)


def _write_policy_change(scope: str, change_type: str, subject: str, detail: dict[str, Any], *, actor: str) -> int:
    init_database()
    conn = get_conn()
    try:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT entry_hash FROM oracle_gateway_policy_log ORDER BY id DESC LIMIT 1").fetchone()
        prev = row["entry_hash"] if row else GENESIS
        now = round(time.time(), 6)
        body = {"scope": scope, "change_type": change_type, "subject": subject,
                "detail": detail, "actor": actor, "created_at": now}
        cur = conn.execute(
            """INSERT INTO oracle_gateway_policy_log(scope,change_type,subject,detail_json,actor,prev_hash,entry_hash,created_at)
               VALUES(?,?,?,?,?,?,?,?)""",
            (scope, change_type, subject, _canon(detail), actor, prev, _entry_hash(prev, body), now),
        )
        conn.commit()
        return int(cur.lastrowid)
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def list_policy_changes(scope: str | None = None, limit: int = 50) -> list[dict[str, Any]]:
    flush_pending_registrations()
    init_database()
    conn = get_conn()
    try:
        sql = "SELECT * FROM oracle_gateway_policy_log"
        args: tuple[Any, ...] = ()
        if scope:
            sql += " WHERE scope IN (?, 'system')"
            args = (scope,)
        rows = conn.execute(sql + " ORDER BY id DESC LIMIT ?", (*args, max(1, min(limit, 200)))).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def _observe_owner_policy(scope: str) -> None:
    """Record an owner policy-file change the first time the gateway sees a new digest."""
    try:
        import mac_intelligence
        path = mac_intelligence.policy_file_path()
        digest = hashlib.sha256(path.read_bytes()).hexdigest() if path.exists() else "absent"
    except Exception:
        return
    init_database()
    conn = get_conn()
    try:
        last = conn.execute(
            "SELECT detail_json FROM oracle_gateway_policy_log WHERE change_type='owner_policy_file' ORDER BY id DESC LIMIT 1"
        ).fetchone()
    finally:
        conn.close()
    if last is None or json.loads(last["detail_json"]).get("sha256") != digest:
        record_policy_change(scope, "owner_policy_file", "mac_intelligence_policy", {"sha256": digest}, actor="owner")


# ------------------------------------------------------------------------------------- agent lookup
def _agent_ceiling(agent_id: str, scope: str) -> tuple[frozenset[str] | None, str]:
    init_database()
    conn = get_conn()
    try:
        row = conn.execute("SELECT capabilities_json, state FROM oracle_agents WHERE agent_id=? AND scope=?",
                           (agent_id, scope)).fetchone()
    finally:
        conn.close()
    if row is None:
        return None, "unknown"
    return frozenset(json.loads(row["capabilities_json"])), row["state"]


# --------------------------------------------------------------------------------------- decision
def authorize(req: Request) -> Verdict:
    """Decide a request. Approval-tier operations return AWAITING_APPROVAL with a bound approval id."""
    flush_pending_registrations()
    invocation_id = uuid.uuid4().hex
    scope = (req.scope or "").strip()
    explain: list[str] = []

    def done(decision: str, reason: str, cls: Classification | None, **extra: Any) -> Verdict:
        verdict = Verdict(decision, reason, cls.capability if cls else "unknown",
                          cls.risk if cls else "high", invocation_id, req.tool_id, scope,
                          explain=explain, request=req, **extra)
        if scope:
            verdict.audit_id = _append_audit(verdict, req)
        return verdict

    if not scope or len(scope) > 255:
        return done(DENY, "invalid_scope", None) if scope else Verdict(
            DENY, "invalid_scope", "unknown", "high", invocation_id, req.tool_id, scope, explain=["scope is required"])
    if req.actor not in ACTORS:
        explain.append(f"actor {req.actor!r} is not recognized")
        return done(DENY, "unknown_actor", None)
    if not isinstance(req.tool_id, str) or not _TOOL_RE.match(req.tool_id) or not isinstance(req.payload, dict):
        explain.append("tool id or payload is malformed")
        return done(DENY, "malformed_request", None)
    _observe_owner_policy(scope)

    cls = classify(req.tool_id, req.payload)
    if cls is None:
        explain.append(f"{req.tool_id} is not a registered capability; unregistered tools fail closed")
        return done(DENY, "unknown_tool", None)

    # 1. identity ceilings: agent, then skill (a skill can only narrow, never widen)
    if req.agent_id:
        ceiling, state = _agent_ceiling(req.agent_id, scope)
        if ceiling is None:
            explain.append("agent is not registered in this scope")
            return done(DENY, "unknown_agent", cls)
        if state != "running":
            explain.append(f"agent state is {state!r}; only running agents may invoke tools")
            return done(DENY, "agent_not_running", cls)
        if not _within(ceiling, cls.capability):
            explain.append(f"agent ceiling {sorted(ceiling)} does not include {cls.capability}")
            return done(DENY, "agent_lacks_capability", cls)
        explain.append(f"agent ceiling includes {cls.capability}")
    if req.skill_capabilities is not None and not _within(req.skill_capabilities, cls.capability):
        explain.append(f"skill does not declare {cls.capability}")
        return done(DENY, "skill_lacks_capability", cls)

    # 1b. the owner's own rules: they only take access away
    family = req.tool_id.split(".")[0]
    subjects = [("integration", {"mcp": "mcp:" + req.tool_id.split(".")[1] if "." in req.tool_id else "mcp",
                                 "web": "web_browser", "desktop": "mac_control", "screen": "mac_control", "mac": "mac_control",
                                 "local": "local_computer"}.get(family, family))]
    if req.agent_id:
        subjects.append(("agent", req.agent_id))
    if req.actor == "cloud":
        subjects.append(("device", "cloud"))
    for kind, subject in subjects:
        if permissions.covers(permissions.blocked(kind, subject), cls.capability):
            explain.append(f"the owner's rule blocks {cls.capability} for {kind} {subject}")
            return done(DENY, "owner_permission", cls)

    # 2. cloud jobs: the Mac's own policy applies again before anything runs
    if req.actor == "cloud" and req.tool_id.startswith(("local.", "screen.", "desktop.")):
        import mac_intelligence
        decision = mac_intelligence.authorize_remote_action(req.tool_id, req.payload)
        if not decision.get("allowed"):
            explain.append("Mac-local policy refused the remote action: " + str(decision.get("reason")))
            return done(DENY, "mac_local_policy", cls)
        explain.append("Mac-local policy accepted: " + str(decision.get("reason")))

    # 3. deletion, command, workspace and unknown-effect approval (single approval authority)
    delete_like = "delete" in cls.effects
    if req.tool_id.startswith("local.") and not req.defer_local_policy:
        auth = execution_policy.authorize_action(req.tool_id, req.payload, scope=scope)
        return _from_policy(auth, cls, done, explain, "local policy")
    if req.tool_id.startswith("local.") and req.defer_local_policy:
        explain.append("approval deferred to the Mac, which re-authorizes locally")
        return done(ALLOW, "deferred_to_mac", cls)
    if req.tool_id.startswith(("desktop.", "screen.")):
        explain.append("desktop deletion gate, provider policy and exclusive lease are enforced by desktop_router")
        return done(ALLOW, "desktop_router_enforces", cls)

    needs = None
    if delete_like:
        needs = "gateway.destructive"
    elif "unknown" in cls.effects:
        needs = "gateway.mutation"
    elif ({"write", "exec", "external"} & cls.effects) and "read" not in cls.effects and cls.capability == "mcp.call":
        import mac_intelligence
        if not mac_intelligence.owner_full_access_enabled():
            needs = "gateway.mutation"
    if needs and not req.defer_local_policy:
        descriptor = {"tool": req.tool_id, "capability": cls.capability, "effects": sorted(cls.effects),
                      "agent": req.agent_id, "args": execution_policy.action_digest(req.payload)}
        auth = execution_policy.authorize_action(needs, descriptor, scope=scope)
        return _from_policy(auth, cls, done, explain,
                            "deletion" if needs == "gateway.destructive" else "unknown/side-effecting tool")
    explain.append("capability permitted and no approval-tier effect present")
    return done(ALLOW, "capability_permitted", cls)


def _from_policy(auth: dict[str, Any], cls: Classification, done: Callable[..., Verdict],
                 explain: list[str], label: str) -> Verdict:
    if auth.get("allowed"):
        explain.append(f"{label}: {auth.get('reason')}")
        return done(ALLOW, str(auth.get("reason", "allowed")), cls, approval_id=str(auth.get("approval_id", "")))
    if auth.get("reason") == "human_approval_required":
        explain.append(f"{label}: owner approval required for this exact operation")
        return done(AWAITING_APPROVAL, "human_approval_required", cls,
                    approval_id=str(auth.get("approval_id", "")), action_digest=str(auth.get("action_digest", "")),
                    preview=auth.get("preview", {}) if isinstance(auth.get("preview"), dict) else {})
    explain.append(f"{label}: {auth.get('reason')}")
    return done(DENY, str(auth.get("reason", "denied")), cls)


# ------------------------------------------------------------------------------- execution guard
_AUTHORIZED: contextvars.ContextVar[Verdict | None] = contextvars.ContextVar("oracle_gateway_authorized", default=None)
_AGENT_ACTIVE: contextvars.ContextVar[str] = contextvars.ContextVar("oracle_agent_active", default="")


@contextlib.contextmanager
def agent_runtime(agent_id: str) -> Iterator[None]:
    """Mark code as an agent's: executors then refuse any call that did not pass the gateway."""
    token = _AGENT_ACTIVE.set(agent_id)
    try:
        yield
    finally:
        _AGENT_ACTIVE.reset(token)


def current_agent() -> str:
    return _AGENT_ACTIVE.get()


def current_request() -> Request | None:
    """The request being executed (so tool handlers can see the calling agent)."""
    verdict = _AUTHORIZED.get()
    return verdict.request if verdict else None


def guard(tool_id: str) -> dict[str, Any] | None:
    """Called at the top of every executor. Returns a blocked result when an agent bypassed the gateway."""
    if _AGENT_ACTIVE.get() and _AUTHORIZED.get() is None:
        return {"name": tool_id, "status": "blocked", "decision": DENY, "reason": "gateway_bypass",
                "result": "Agents may only run tools through the Oracle authorization gateway."}
    return None


@contextlib.contextmanager
def executing(verdict: Verdict) -> Iterator[Verdict]:
    """Authorized-execution window; refuses to open for anything but an ALLOW verdict."""
    if verdict.decision != ALLOW:
        raise GatewayError("only an ALLOW verdict can execute")
    token = _AUTHORIZED.set(verdict)
    try:
        yield verdict
    finally:
        _AUTHORIZED.reset(token)


def _default_executor(req: Request, spec: ToolSpec | None) -> dict[str, Any]:
    if spec is not None and spec.handler is not None:
        return spec.handler(req.payload, req.scope)
    if req.tool_id.startswith(("local.", "screen.", "desktop.")):
        import local_tools
        return local_tools.execute(req.tool_id, req.payload)
    if req.tool_id.startswith("web."):
        import web_browser
        return web_browser.execute(req.tool_id, req.payload)
    return {"name": req.tool_id, "status": "error", "result": "No executor is registered for this tool."}


def invoke(req: Request, executor: Callable[[], dict[str, Any]] | None = None) -> dict[str, Any]:
    """Authorize then execute. Non-ALLOW verdicts never reach the tool. Outcomes are audited."""
    verdict = authorize(req)
    if verdict.decision != ALLOW:
        result = verdict.to_result()
        record_outcome(verdict, result)
        return result
    cls = classify(req.tool_id, req.payload)
    spec = _REGISTRY.get(req.tool_id)
    try:
        with executing(verdict), (agent_runtime(req.agent_id) if req.agent_id else contextlib.nullcontext()):
            result = executor() if executor is not None else _default_executor(req, spec)
    except Exception as exc:  # a mutation that raised may or may not have applied: never assume
        mutating = cls is not None and bool(cls.effects - {"read"})
        result = {"name": req.tool_id, "status": "uncertain" if mutating else "error",
                  "result": f"{type(exc).__name__}: execution raised; outcome must be reconciled" if mutating
                  else f"{type(exc).__name__}"}
    if not isinstance(result, dict):
        result = {"name": req.tool_id, "status": "error", "result": "Tool returned an invalid result."}
    result.setdefault("decision", ALLOW)
    result["invocation_id"] = verdict.invocation_id
    record_outcome(verdict, result)
    return result
