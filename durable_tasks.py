"""Durable task execution for Oracle (Cayu-inspired), built on the existing workflow ledger.

What it adds over the ledger/orchestrator: tasks that survive restarts, lease-based workers,
dependency tracking, retry policy, approval waits that keep their state, and crash recovery that
never replays a step whose outcome is unknown.

Rules enforced here:
* Every step runs through ``capability_gateway.invoke`` (no private execution path).
* A step is persisted as *in flight* before it is dispatched. If a worker dies after that, a
  mutating step becomes ``uncertain``; only the owner can reconcile it. Read-only steps may be retried.
* Step inputs are stored only inside the existing encrypted checkpoint store, never in plain columns.
* Only verified steps (status ``success``) advance the checkpoint or become trusted memory.
"""
from __future__ import annotations

import hashlib
import json
import re
import time
import uuid
from typing import Any

import capability_gateway as gateway
import workflow_checkpoints
import workflow_ledger
from database import init_database
from db import get_conn

MAX_STEPS = 30
LEASE_SECONDS = 120
TERMINAL = frozenset({"completed", "failed", "cancelled", "unverified", "uncertain"})
OK_STATUSES = frozenset({"success", "completed", "active"})
RECONCILE = {"verified_applied", "verified_not_applied", "abandoned"}
_ID = re.compile(r"^[a-f0-9]{32}$")


class TaskError(ValueError):
    pass


def _now() -> float:
    return time.time()


def _digest(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, default=str, ensure_ascii=False).encode()).hexdigest()


def _row(row) -> dict[str, Any]:
    d = dict(row)
    for key in ("steps_json", "deps_json", "results_json", "memory_refs_json"):
        d[key[:-5]] = json.loads(d.pop(key))
    return d


def _fetch(conn, scope: str, task_id: str):
    row = conn.execute("SELECT * FROM oracle_tasks WHERE task_id=? AND scope=?", (task_id, scope)).fetchone()
    return row


def get_task(scope: str, task_id: str) -> dict[str, Any] | None:
    init_database()
    conn = get_conn()
    try:
        row = _fetch(conn, scope, task_id)
        return _row(row) if row else None
    finally:
        conn.close()


def list_tasks(scope: str, *, status: str | None = None, limit: int = 50) -> list[dict[str, Any]]:
    init_database()
    conn = get_conn()
    try:
        sql, args = "SELECT * FROM oracle_tasks WHERE scope=?", [scope]
        if status:
            sql += " AND status=?"
            args.append(status)
        rows = conn.execute(sql + " ORDER BY created_at DESC LIMIT ?", (*args, max(1, min(limit, 200)))).fetchall()
        return [_row(r) for r in rows]
    finally:
        conn.close()


def create_task(scope: str, title: str, steps: list[dict[str, Any]], *, deps: list[str] | None = None,
                agent_id: str = "", skill_id: str = "", parent_task_id: str = "", max_attempts: int = 3,
                not_before: float = 0.0, skill_capabilities: list[str] | None = None) -> str:
    """Persist a multi-step task. Nothing executes until a worker claims it."""
    if not isinstance(scope, str) or not scope.strip():
        raise TaskError("scope is required")
    if not isinstance(title, str) or not title.strip() or len(title) > 500:
        raise TaskError("title must be 1-500 characters")
    if not isinstance(steps, list) or not 1 <= len(steps) <= MAX_STEPS:
        raise TaskError(f"a task needs 1-{MAX_STEPS} steps")
    deps = list(deps or [])
    clean_steps, inputs = [], []
    for step in steps:
        tool_id, data = step.get("tool_id"), step.get("input", {})
        if not isinstance(tool_id, str) or not isinstance(data, dict):
            raise TaskError("each step needs a tool_id and an object input")
        clean_steps.append({"tool_id": tool_id, "input_digest": _digest(data)})
        inputs.append(data)
    init_database()
    task_id = uuid.uuid4().hex
    checkpoint = workflow_checkpoints.save_checkpoint(
        scope, {"inputs": inputs, "skill_capabilities": skill_capabilities}, ttl_hours=168)
    now = _now()
    conn = get_conn()
    try:
        for dep in deps:
            if not _ID.match(dep) or _fetch(conn, scope, dep) is None:
                raise TaskError("dependency does not exist in this scope")
        conn.execute(
            """INSERT INTO oracle_tasks(task_id,scope,goal_digest,title,status,steps_json,deps_json,
               parent_task_id,agent_id,skill_id,max_attempts,not_before,created_at,updated_at)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (task_id, scope, _digest(title), title.strip(), "pending",
             json.dumps({"checkpoint": checkpoint, "steps": clean_steps, "ledger_base": 0}),
             json.dumps(deps), parent_task_id, agent_id, skill_id, max(1, min(int(max_attempts), 10)),
             float(not_before), now, now),
        )
        conn.commit()
    finally:
        conn.close()
    return task_id


def _inputs(scope: str, task: dict[str, Any]) -> dict[str, Any]:
    return workflow_checkpoints.load_checkpoint(scope, task["steps"]["checkpoint"])


def _set(conn, task_id: str, **fields: Any) -> None:
    fields["updated_at"] = _now()
    cols = ", ".join(f"{k}=?" for k in fields)
    conn.execute(f"UPDATE oracle_tasks SET {cols} WHERE task_id=?", (*fields.values(), task_id))


def _deps_state(conn, scope: str, deps: list[str]) -> str:
    """ready | waiting | blocked"""
    state = "ready"
    for dep in deps:
        row = conn.execute("SELECT status FROM oracle_tasks WHERE task_id=? AND scope=?", (dep, scope)).fetchone()
        status = row["status"] if row else "missing"
        if status == "completed":
            continue
        if status in {"failed", "cancelled", "unverified", "uncertain", "missing"}:
            return "blocked"
        state = "waiting"
    return state


_OUTPUTS: dict[str, str] = {}      # what the last step returned, for review in this process only; never stored


def last_output(task_id: str) -> str:
    return _OUTPUTS.pop(task_id, "")


def claim_next(scope: str, worker_id: str, *, lease_seconds: int = LEASE_SECONDS,
               only: str = "") -> dict[str, Any] | None:
    """Atomically lease the oldest runnable task (deps complete, not delayed, no live lease)."""
    init_database()
    conn = get_conn()
    try:
        conn.execute("BEGIN IMMEDIATE")
        now = _now()
        rows = conn.execute(
            """SELECT * FROM oracle_tasks WHERE scope=? AND status IN ('pending','blocked')
               AND not_before<=? AND (lease_owner='' OR lease_expires<?) ORDER BY created_at""",
            (scope, now, now)).fetchall()
        for row in rows:
            if only and row["task_id"] != only:
                continue
            state = _deps_state(conn, scope, json.loads(row["deps_json"]))
            if state == "blocked":
                if row["status"] != "blocked":
                    _set(conn, row["task_id"], status="blocked", last_error="dependency_not_completed")
                continue
            if state == "waiting":
                continue
            _set(conn, row["task_id"], status="running", lease_owner=worker_id,
                 lease_expires=now + lease_seconds, attempts=row["attempts"] + 1, last_error="")
            conn.commit()
            return get_task(scope, row["task_id"])
        conn.commit()
        return None
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def _finish_ledger(scope: str, task: dict[str, Any], status: str, code: str = "") -> None:
    if task["workflow_id"]:
        try:
            workflow_ledger.finish_run(scope, task["workflow_id"], status, error_code=code)
        except workflow_ledger.WorkflowLedgerError:
            pass


def _promote(scope: str, task: dict[str, Any]) -> list[int]:
    """Only a fully verified task becomes trusted execution knowledge."""
    try:
        import oracle_memory
        ref = oracle_memory.record_task_outcome(scope, task["task_id"], task["title"], task["results"],
                                                workflow_id=task["workflow_id"], agent_id=task["agent_id"],
                                                skill_id=task["skill_id"])
        return [ref] if ref else []
    except Exception:
        return []


def run_task(scope: str, task: dict[str, Any], worker_id: str) -> dict[str, Any]:
    """Run a claimed task from its last verified checkpoint until it stops, completes or must wait."""
    task_id = task["task_id"]
    steps = task["steps"]["steps"]
    try:
        blob = _inputs(scope, task)
    except workflow_checkpoints.CheckpointError:
        return _stop(scope, task_id, "failed", "checkpoint_expired")
    caps = blob.get("skill_capabilities")
    skill_caps = frozenset(caps) if caps is not None else None
    if not task["workflow_id"]:
        workflow_id = workflow_ledger.start_run(scope, task["title"], MAX_STEPS)
        conn = get_conn()
        try:
            _set(conn, task_id, workflow_id=workflow_id)
            conn.commit()
        finally:
            conn.close()
        task["workflow_id"] = workflow_id

    while True:
        current = get_task(scope, task_id)
        if current is None or current["status"] != "running" or current["lease_owner"] != worker_id:
            return current or {}
        idx = current["next_step"]
        if idx >= len(steps):
            return _complete(scope, current)
        if current["agent_id"]:   # pause/stop of an agent takes effect between steps, never mid-step
            _ceiling, agent_state = gateway._agent_ceiling(current["agent_id"], scope)
            if agent_state == "paused":
                conn = get_conn()
                try:
                    _set(conn, task_id, status="pending", lease_owner="", lease_expires=0, not_before=_now() + 30,
                         last_error="agent_paused")
                    conn.commit()
                finally:
                    conn.close()
                return get_task(scope, task_id) or {}
            if agent_state != "running":
                return _stop(scope, task_id, "cancelled", f"agent_{agent_state}")
        tool_id, data = steps[idx]["tool_id"], blob["inputs"][idx]
        ledger_idx = idx - current["steps"].get("ledger_base", 0)
        if (get_task(scope, task_id) or {}).get("status") != "running":      # cancelled since the check above
            return get_task(scope, task_id) or {}
        if current["agent_id"]:
            import agent_system
            if agent_system.out_of_time(scope, current["agent_id"]):
                return _stop(scope, task_id, "failed", "agent_time_budget_exhausted")
            if not agent_system.spend_step(scope, current["agent_id"]):
                return _stop(scope, task_id, "failed", "agent_step_budget_exhausted")
        workflow_ledger.begin_step(scope, current["workflow_id"], ledger_idx, tool_id, data)
        results = current["results"] + [{"i": idx, "status": "running", "tool_id": tool_id}]
        conn = get_conn()
        try:  # persisted BEFORE dispatch: this is what makes recovery tell "not sent" from "maybe sent"
            _set(conn, task_id, results_json=json.dumps(results), lease_expires=_now() + LEASE_SECONDS)
            conn.commit()
        finally:
            conn.close()

        started = time.monotonic()
        actor = "agent" if current["agent_id"] else "worker"
        result = gateway.invoke(gateway.Request(
            tool_id, data, scope, actor=actor, agent_id=current["agent_id"], skill_id=current["skill_id"],
            task_id=task_id, skill_capabilities=skill_caps))
        status = str(result.get("status", "unknown")).lower()
        ms = int((time.monotonic() - started) * 1000)
        _OUTPUTS[task_id] = str(result.get("result", ""))[:12_000]
        while len(_OUTPUTS) > 50:
            _OUTPUTS.pop(next(iter(_OUTPUTS)))
        if current["agent_id"]:
            agent_system.spend_time(scope, current["agent_id"], ms / 1000)
        entry = {"i": idx, "status": status, "tool_id": tool_id, "result_digest": _digest(result.get("result", "")),
                 "invocation_id": result.get("invocation_id", "")}
        results = current["results"] + [entry]
        ledger_status = {"blocked": "blocked"}.get(status, status)
        try:
            workflow_ledger.complete_step(scope, current["workflow_id"], ledger_idx,
                                          {"status": ledger_status, "result": result.get("result", "")}, duration_ms=ms)
        except workflow_ledger.WorkflowLedgerError:
            pass

        conn = get_conn()
        try:
            if (get_task(scope, task_id) or {}).get("status") == "cancelled":
                # cancelled while this step was out: record what really happened and start nothing else
                _set(conn, task_id, results_json=json.dumps(results),
                     next_step=idx + 1 if status in OK_STATUSES else idx)
                conn.commit()
                _finish_ledger(scope, current, "partial", "cancelled")
                return get_task(scope, task_id) or {}
            if status in OK_STATUSES:
                _set(conn, task_id, results_json=json.dumps(results), next_step=idx + 1,
                     lease_expires=_now() + LEASE_SECONDS)
                conn.commit()
                continue
            if status == "awaiting_approval":
                _set(conn, task_id, status="awaiting_approval", results_json=json.dumps(results),
                     approval_id=str(result.get("approval_id", "")), lease_owner="", lease_expires=0)
                conn.commit()
                _finish_ledger(scope, current, "partial", "awaiting_approval")
                return get_task(scope, task_id) or {}
            if status in {"uncertain", "timeout"}:
                _set(conn, task_id, status="uncertain", results_json=json.dumps(results),
                     last_error="outcome_unknown_requires_reconciliation", lease_owner="", lease_expires=0)
                conn.commit()
                _finish_ledger(scope, current, "partial", "uncertain")
                return get_task(scope, task_id) or {}
            if status == "unverified":
                _set(conn, task_id, status="unverified", results_json=json.dumps(results),
                     last_error="state_change_not_verified", lease_owner="", lease_expires=0)
                conn.commit()
                _finish_ledger(scope, current, "partial", "unverified")
                return get_task(scope, task_id) or {}
            read_only = (gateway.classify(tool_id, data) or gateway.Classification("", frozenset(), "high")).effects <= {"read", "external"}
            if status == "error" and read_only and current["attempts"] < current["max_attempts"]:
                backoff = min(300, 5 * 2 ** current["attempts"])   # retry only provably side-effect-free steps
                _set(conn, task_id, status="pending", results_json=json.dumps(results), lease_owner="",
                     lease_expires=0, not_before=_now() + backoff, last_error="retry_read_only_step")
                conn.commit()
                _finish_ledger(scope, current, "partial", "retry_scheduled")
                _reopen_ledger(scope, task_id)
                return get_task(scope, task_id) or {}
            code = "denied_by_gateway" if status == "blocked" else "step_failed"
            _set(conn, task_id, status="failed", results_json=json.dumps(results), last_error=code,
                 lease_owner="", lease_expires=0)
            conn.commit()
            _finish_ledger(scope, current, "failed", code)
            return get_task(scope, task_id) or {}
        finally:
            conn.close()


def _reopen_ledger(scope: str, task_id: str) -> None:
    """A retried task gets a fresh ledger run so step rows never collide."""
    task = get_task(scope, task_id)
    if task is None:
        return
    workflow_id = workflow_ledger.start_run(scope, task["title"], MAX_STEPS)
    steps = task["steps"]
    steps["ledger_base"] = task["next_step"]
    conn = get_conn()
    try:
        _set(conn, task_id, workflow_id=workflow_id, steps_json=json.dumps(steps))
        conn.commit()
    finally:
        conn.close()


def _stop(scope: str, task_id: str, status: str, code: str) -> dict[str, Any]:
    conn = get_conn()
    try:
        _set(conn, task_id, status=status, last_error=code, lease_owner="", lease_expires=0)
        conn.commit()
    finally:
        conn.close()
    return get_task(scope, task_id) or {}


def _complete(scope: str, task: dict[str, Any]) -> dict[str, Any]:
    last = {r["i"]: r["status"] for r in task["results"]}   # a read-only retry may have earlier errors
    verified = len(last) == len(task["steps"]["steps"]) and all(v in OK_STATUSES for v in last.values())
    refs = _promote(scope, task) if verified else []
    conn = get_conn()
    try:
        _set(conn, task["task_id"], status="completed", lease_owner="", lease_expires=0,
             memory_refs_json=json.dumps(refs))
        conn.commit()
    finally:
        conn.close()
    _finish_ledger(scope, task, "completed")
    try:
        workflow_checkpoints.delete_checkpoint(scope, task["steps"]["checkpoint"])
    except workflow_checkpoints.CheckpointError:
        pass
    return get_task(scope, task["task_id"]) or {}


def run_next(scope: str, worker_id: str, *, only: str = "") -> dict[str, Any] | None:
    task = claim_next(scope, worker_id, only=only)
    return run_task(scope, task, worker_id) if task else None


def recover(scope: str | None = None) -> dict[str, list[str]]:
    """Startup recovery. Expired leases: unsent/read-only work becomes pending, anything that may
    have been dispatched and mutates becomes ``uncertain``. Nothing is replayed here."""
    init_database()
    report: dict[str, list[str]] = {"requeued": [], "uncertain": []}
    conn = get_conn()
    try:
        sql = "SELECT * FROM oracle_tasks WHERE status='running' AND lease_expires<?"
        args: list[Any] = [_now()]
        if scope:
            sql += " AND scope=?"
            args.append(scope)
        tasks = [_row(r) for r in conn.execute(sql, args).fetchall()]
    finally:
        conn.close()
    for task in tasks:       # one task at a time; ledger calls use their own connections, so no write txn is held
        idx, tscope = task["next_step"], task["scope"]
        base = task["steps"].get("ledger_base", 0)
        in_flight = None
        if task["results"] and task["results"][-1]["status"] == "running" and task["results"][-1]["i"] == idx:
            in_flight = task["results"][-1]
        updates: dict[str, Any] = {"lease_owner": "", "lease_expires": 0}
        if in_flight is None:
            updates["status"] = "pending"
            report["requeued"].append(task["task_id"])
        else:
            cls = gateway.classify(in_flight["tool_id"], {})
            if cls is not None and cls.effects <= {"read", "external"}:
                try:
                    workflow_ledger.mark_uncertain(tscope, task["workflow_id"], idx - base)
                    workflow_ledger.reconcile_step(tscope, task["workflow_id"], idx - base, "verified_not_applied")
                    workflow_ledger.finish_run(tscope, task["workflow_id"], "partial", error_code="recovered_read_only")
                except workflow_ledger.WorkflowLedgerError:
                    pass
                steps = dict(task["steps"])
                steps["ledger_base"] = idx
                updates.update(status="pending", results_json=json.dumps(task["results"][:-1]),
                               workflow_id=workflow_ledger.start_run(tscope, task["title"], MAX_STEPS),
                               steps_json=json.dumps(steps))
                report["requeued"].append(task["task_id"])
            else:
                try:
                    workflow_ledger.mark_uncertain(tscope, task["workflow_id"], idx - base)
                except workflow_ledger.WorkflowLedgerError:
                    pass
                task["results"][-1]["status"] = "uncertain"
                updates.update(status="uncertain", results_json=json.dumps(task["results"]),
                               last_error="worker_lost_after_dispatch")
                report["uncertain"].append(task["task_id"])
        conn = get_conn()
        try:
            _set(conn, task["task_id"], **updates)
            conn.commit()
        finally:
            conn.close()
    return report


def resume_approved(scope: str, task_id: str) -> bool:
    """awaiting_approval -> pending once the owner approved that exact approval id (not consumed here)."""
    task = get_task(scope, task_id)
    if task is None or task["status"] != "awaiting_approval":
        return False
    conn = get_conn()
    try:
        row = conn.execute("SELECT status, expires_at FROM oracle_execution_approvals WHERE approval_id=? AND scope=?",
                           (task["approval_id"], scope)).fetchone()
        if row is None:
            return False
        if row["status"] in {"denied", "rejected", "expired"} or (row["status"] == "pending" and row["expires_at"] < _now()):
            _set(conn, task_id, status="failed", last_error="approval_denied_or_expired")
            conn.commit()
            return False
        if row["status"] != "approved":
            return False
        _set(conn, task_id, status="pending", approval_id="", last_error="")
        conn.commit()
    finally:
        conn.close()
    _reopen_ledger(scope, task_id)
    return True


def reconcile_task(scope: str, task_id: str, resolution: str) -> bool:
    """Owner decision about an ``uncertain`` task's in-flight step. Never re-executes by itself."""
    if resolution not in RECONCILE:
        raise TaskError("resolution must be verified_applied, verified_not_applied or abandoned")
    task = get_task(scope, task_id)
    if task is None or task["status"] != "uncertain":
        return False
    idx = task["next_step"]
    base = task["steps"].get("ledger_base", 0)
    try:
        workflow_ledger.reconcile_step(scope, task["workflow_id"], idx - base, resolution)
    except workflow_ledger.WorkflowLedgerError:
        pass
    conn = get_conn()
    try:
        if task["results"]:
            task["results"][-1]["status"] = {"verified_applied": "reconciled_applied",
                                             "verified_not_applied": "reconciled_not_applied",
                                             "abandoned": "reconciled_abandoned"}[resolution]
        if resolution == "abandoned":
            _set(conn, task_id, status="cancelled", last_error="abandoned_by_owner", results_json=json.dumps(task["results"]))
        elif resolution == "verified_applied":
            nxt = idx + 1
            done = nxt >= len(task["steps"]["steps"])
            _set(conn, task_id, next_step=nxt, results_json=json.dumps(task["results"]),
                 status="unverified" if done else "pending", last_error="owner_verified" if not done else "owner_verified_final_step")
        else:
            _set(conn, task_id, status="pending", results_json=json.dumps(task["results"]), last_error="owner_verified_not_applied")
        conn.commit()
    finally:
        conn.close()
    if resolution != "abandoned":
        _reopen_ledger(scope, task_id)
    return True


def cancel_task(scope: str, task_id: str) -> bool:
    """Stop further steps. A step already sent is not undone; its real result is still recorded."""
    conn = get_conn()
    try:
        cur = conn.execute(
            """UPDATE oracle_tasks SET status='cancelled', lease_owner='', lease_expires=0, updated_at=?,
               last_error=CASE WHEN status='running' THEN 'cancelled_while_running_dispatched_steps_not_undone'
                               ELSE 'cancelled_by_owner' END
               WHERE task_id=? AND scope=? AND status IN ('pending','blocked','awaiting_approval','running')""",
            (_now(), task_id, scope))
        conn.commit()
        return cur.rowcount == 1
    finally:
        conn.close()


def run_worker(scope: str, worker_id: str, stop_event, *, poll_seconds: float = 2.0) -> None:
    """Background worker loop: recover once on start, then run tasks until ``stop_event`` is set.

    Approval waits are resumed here as soon as the owner approves them; uncertain tasks stay parked.
    """
    recover(scope)
    while not stop_event.is_set():
        for task in list_tasks(scope, status="awaiting_approval", limit=50):
            resume_approved(scope, task["task_id"])
        if run_next(scope, worker_id) is None:
            stop_event.wait(poll_seconds)
