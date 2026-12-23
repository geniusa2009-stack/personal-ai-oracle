"""One shape for everything an Oracle interface shows or acts on.

A contract is a read model over the module that already owns the state (the *authority*). Nothing here stores anything:
every list is read from its authority on each call, and every action is executed by that authority, so a second interface
can never disagree with the first.

    kind        authority
    send        channel_layer        (drafts and unresolved sends)
    approval    execution_policy     (tool execution approvals)
    item        proactive            (commitment candidates, unanswered, overdue)
    task        durable_tasks
    notification  notifications
    promise     database.promises    (confirmed commitments)
    audit       capability_gateway, channel_layer
    capability  integrations
"""
from __future__ import annotations

import os
import time
from dataclasses import asdict, dataclass, field
from typing import Any

import capability_gateway
import channel_layer
import database
import db
import durable_tasks
import execution_policy
import integrations
import notifications
import proactive
import whatsapp_agent

WORKSPACES = ("overview", "notifications", "approvals", "commitments", "tasks", "audit", "system")


def owner_scope() -> str:
    return os.environ.get("ORACLE_MEMORY_SCOPE", "").strip() or "user:oracle-owner"


@dataclass(frozen=True)
class Item:
    kind: str
    id: str
    title: str
    status: str
    detail: str = ""
    created_at: float = 0.0
    source: str = ""                 # the authority's own reference (conversation, tool, workflow)
    confidence: float | None = None  # only for inferred things; None means it is not an inference
    actions: tuple[str, ...] = ()    # exactly what the authority will accept now
    data: dict[str, Any] = field(default_factory=dict)


class ContractError(ValueError):
    """The action is not available for this item in its current state."""


def _ready() -> None:
    db.init_db()
    database.init_database()


def sends() -> list[Item]:
    out = []
    for r in channel_layer.owner_outbound():
        pending = r["status"] == "draft"
        out.append(Item("send", str(r["draft_id"]), f"{r['transport']} · {r['account']} → {r['recipient']}", r["status"],
                        detail=r["body"], created_at=r["created_at"], source=r["conversation_id"],
                        actions=("approve",) if pending else ("mark_sent", "mark_not_sent"),
                        data={"transport": r["transport"], "account": r["account"], "recipient": r["recipient"],
                              "expires_at": r["expires_at"]}))
    return out


def approvals() -> list[Item]:
    return [Item("approval", a["approval_id"], a["tool_id"], a["status"], detail=str(a["preview"]),
                 created_at=a["created_at"], source=a["tool_id"], actions=("approve", "deny"),
                 data={"expires_at": a["expires_at"]})
            for a in execution_policy.list_approvals(owner_scope(), include_decided=False, limit=100)]


def commitments() -> list[Item]:
    out = []
    for i in proactive.open_items(200):
        actions = ("confirm", "dismissed") if i["kind"] == "commitment_candidate" else ("done", "dismissed")
        out.append(Item("item", str(i["id"]), i["kind"], i["status"], detail=i.get("excerpt") or "",
                        created_at=i["created_at"], source=i.get("conversation_id") or "",
                        confidence=i.get("confidence") if i["kind"] == "commitment_candidate" else None,
                        actions=actions, data={"due_at": i.get("due_at") or 0, "priority": i.get("priority")}))
    return out


def promises() -> list[Item]:
    return [Item("promise", str(p["id"]), p["person"] or "", p["status"] or "open", detail=p["promise"] or "",
                 actions=("done",) if p["status"] == "open" else (), data={"due": p["due"] or ""})
            for p in database.list_promises(100)]


def tasks() -> list[Item]:
    cancellable = {"pending", "blocked", "awaiting_approval", "running"}
    return [Item("task", t["task_id"], t["title"], t["status"], detail=t.get("last_error") or "",
                 created_at=t["created_at"], source=t.get("workflow_id") or "",
                 actions=("cancel",) if t["status"] in cancellable else (),
                 data={"next_step": t.get("next_step"), "approval_id": t.get("approval_id") or ""})
            for t in durable_tasks.list_tasks(owner_scope(), limit=100)]


def reminders() -> list[Item]:
    return [Item("notification", str(n["id"]), n["title"], n["status"], detail=n["body"], created_at=n["created_at"],
                 actions=() if n["status"] == "sending" else ("snooze_hour", "snooze_tomorrow", "dismiss"),
                 data={"not_before": n["not_before"], "attempts": n["attempts"]})
            for n in notifications.listing(50)]


def overview() -> dict[str, Any]:
    _ready()
    counts = {"sends": len(sends()), "approvals": len(approvals()), "items": len(commitments()),
              "promises": sum(p.status == "open" for p in promises()),
              "tasks": sum(t.status not in {"completed", "cancelled", "failed"} for t in tasks())}
    return {"generated_at": time.time(), "scope": owner_scope(), "counts": counts}


def audit() -> dict[str, Any]:
    _ready()
    ok, problems = capability_gateway.verify_audit()
    return {"chain_ok": ok, "problems": problems[:20], "gateway": capability_gateway.recent_audit(50),
            "channels": channel_layer.recent_audit(50)}


def system() -> dict[str, Any]:
    _ready()
    return {"capabilities": integrations.health(), "transports": channel_layer.health()}


def listing(workspace: str) -> dict[str, Any]:
    _ready()
    sources = {"approvals": {"sends": sends, "approvals": approvals},
               "commitments": {"items": commitments, "promises": promises},
               "tasks": {"tasks": tasks},
               "notifications": {"reminders": reminders}}
    if workspace not in sources:
        raise ContractError("unknown workspace")
    return {name: [asdict(i) for i in fn()] for name, fn in sources[workspace].items()}


def scan() -> dict[str, int]:
    _ready()
    out = proactive.scan()
    notifications.collect(scope=owner_scope())      # refresh the list; delivery happens in the background loop
    return out


def act(kind: str, item_id: str, action: str, *, text: str | None = None, shown_text: str | None = None) -> dict[str, Any]:
    """Run one owner action through its authority. The caller must already have authenticated the owner."""
    _ready()
    current = {"send": sends, "approval": approvals, "item": commitments, "promise": promises, "task": tasks,
               "notification": reminders}
    if kind not in current:
        raise ContractError("unknown item kind")
    item = next((i for i in current[kind]() if i.id == item_id), None)
    if item is None or action not in item.actions:
        raise ContractError("that action is not available for this item")
    if kind == "send":
        if action == "approve":
            if shown_text is None or text is None:
                raise ContractError("the text you saw and the text to send are both required")
            return whatsapp_agent.approve_edited_draft(int(item_id), item.data["recipient"], shown_text, text)
        channel_layer.resolve_unknown(int(item_id), "sent" if action == "mark_sent" else "not_sent", owner_authorized=True,
                                      transport=item.data["transport"], account=item.data["account"],
                                      recipient=item.data["recipient"])
        return {"ok": True}
    if kind == "notification":
        notifications.act(int(item_id), action, owner_authorized=True)
        return {"ok": True}
    if kind == "approval":
        ok = execution_policy.decide_approval(item_id, scope=owner_scope(), approve=action == "approve")
        resumed = [t.id for t in tasks() if t.data["approval_id"] == item_id
                   and durable_tasks.resume_approved(owner_scope(), t.id)] if ok else []
        return {"ok": ok, "resumed_tasks": resumed}
    if kind == "item":
        return {"ok": True, "promise_id": proactive.resolve_item(int(item_id), action, owner_authorized=True)}
    if kind == "promise":
        database.set_promise_status(int(item_id), "done")
        return {"ok": True}
    return {"ok": durable_tasks.cancel_task(owner_scope(), item_id)}
