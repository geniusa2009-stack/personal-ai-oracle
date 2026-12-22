"""Control Center over real authorities: temporary database, fake transport, in-process HTTP."""
import os
import stat

import pytest
from fastapi.testclient import TestClient

import capability_gateway as gw
import channel_layer as cl
import control_center
import database
import durable_tasks
import execution_policy
import oracle_contracts as contracts
import whatsapp_agent
from test_whatsapp_reliability import ACCT, SENDER, ScriptedTransport, _isolated, ob, payload, sql, tr  # noqa: F401

TOKEN = "t" * 40


@pytest.fixture
def web():
    client = TestClient(control_center.create_app(TOKEN), base_url=f"http://127.0.0.1:{control_center.PORT}")
    client.headers["Authorization"] = f"Bearer {TOKEN}"
    return client


def act(web, kind, item_id, action, **extra):
    return web.post("/api/action", json={"kind": kind, "id": str(item_id), "action": action, **extra})


def test_every_api_route_needs_the_token_and_a_loopback_host(web):
    for method, path in [("get", "/api/overview"), ("get", "/api/approvals"), ("get", "/api/audit"),
                         ("get", "/api/system"), ("post", "/api/scan"), ("post", "/api/action")]:
        for header in ("", "Bearer wrong"):
            assert getattr(web, method)(path, headers={"Authorization": header}).status_code == 401, path
        assert getattr(web, method)(path, headers={"Host": "attacker.example"}).status_code == 400, path
    assert web.get("/").status_code == 200 and "default-src 'self'" in web.get("/").headers["content-security-policy"]
    assert web.get("/control_center.py").status_code == 404 and web.get("/../database.py").status_code == 404


def test_token_file_is_private_and_stable(monkeypatch, tmp_path):
    monkeypatch.setenv("ORACLE_CONTROL_CENTER_TOKEN_FILE", str(tmp_path / "sub" / "token"))
    first = control_center.owner_token()
    assert len(first) >= 32 and control_center.owner_token() == first
    assert stat.S_IMODE(os.stat(tmp_path / "sub" / "token").st_mode) == 0o600


def test_message_to_approval_to_commitment_to_reminder(web, tr):
    """Scenario 1: a WhatsApp conversation creates a potential commitment; the owner confirms it."""
    whatsapp_agent.handle_incoming(payload("wamid.cc1", text="امتى هتبعت الملف؟"))
    send = web.get("/api/approvals").json()["sends"][0]
    assert send["actions"] == ["approve"]
    reply = "هبعتلك الملف بكرة إن شاء الله"
    out = act(web, "send", send["id"], "approve", text=reply, shown_text=send["detail"]).json()
    assert out["ok"] and tr.accepted == [(SENDER, reply)]
    assert web.post("/api/scan", json={}).json()["created"] == 1
    item = web.get("/api/commitments").json()["items"][0]
    assert item["title"] == "commitment_candidate" and item["confidence"] == 0.7
    assert database.list_promises() == []                     # inferred is not confirmed
    assert act(web, "item", item["id"], "confirm").json()["ok"]
    assert [p["detail"] for p in web.get("/api/commitments").json()["promises"]] == [reply]
    assert web.get("/api/overview").json()["counts"]["promises"] == 1
    assert act(web, "send", send["id"], "approve", text=reply, shown_text=reply).status_code == 409 and tr.calls == 1


def test_unknown_send_outcome_is_shown_and_only_recorded_never_resent(web, tr):
    tr.script = ["timeout_after"]
    whatsapp_agent.handle_incoming(payload("wamid.cc2"))
    send = web.get("/api/approvals").json()["sends"][0]
    act(web, "send", send["id"], "approve", text=send["detail"], shown_text=send["detail"])
    stuck = web.get("/api/approvals").json()["sends"][0]
    assert stuck["actions"] == ["mark_sent", "mark_not_sent"]
    assert act(web, "send", stuck["id"], "approve", text="x", shown_text="x").status_code == 409
    assert act(web, "send", stuck["id"], "mark_sent").json()["ok"] and ob()[0]["status"] == "sent" and tr.calls == 1


@pytest.mark.parametrize("decision,expected", [("approve", "pending"), ("deny", "failed")])
def test_execution_approval_is_decided_by_its_authority_and_moves_the_task(web, decision, expected):
    scope = contracts.owner_scope()
    database.init_database()
    task_id = durable_tasks.create_task(scope, "Ship the report", [{"tool_id": "memory.recall", "input": {"query": "x"}}])
    request = execution_policy.authorize_action("local.delete_path", {"path": "a.txt"}, scope=scope)
    approval_id = request["approval_id"]
    sql("UPDATE oracle_tasks SET status='awaiting_approval', approval_id=? WHERE task_id=?", approval_id, task_id)
    assert web.get("/api/approvals").json()["approvals"][0]["id"] == approval_id
    assert act(web, "approval", approval_id, decision).json()["ok"]
    if decision == "deny":
        durable_tasks.resume_approved(scope, task_id)
    assert durable_tasks.get_task(scope, task_id)["status"] == expected
    assert act(web, "approval", approval_id, decision).status_code == 409


def test_cancel_task_and_audit_and_system(web):
    database.init_database()
    task_id = durable_tasks.create_task(contracts.owner_scope(), "Later", [{"tool_id": "memory.recall", "input": {"query": "x"}}])
    assert act(web, "task", task_id, "cancel").json()["ok"]
    assert web.get("/api/tasks").json()["tasks"][0]["status"] == "cancelled"
    assert act(web, "task", task_id, "cancel").status_code == 409
    audit = web.get("/api/audit").json()
    assert audit["chain_ok"] is True and set(audit) == {"chain_ok", "problems", "gateway", "channels"}
    assert any(c["name"] == "control_center" for c in web.get("/api/system").json()["capabilities"])
    assert web.get("/api/nothing").status_code == 404
    assert web.post("/api/action", json={"kind": "task", "id": "1", "action": "cancel", "extra": 1}).status_code == 422
