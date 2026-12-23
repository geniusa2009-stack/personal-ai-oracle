"""The eight end-to-end scenarios of the master directive (section 20), on an isolated database with stand-ins.

No real contact, account, microphone, model or external service is used. A pass shows the parts work together here;
it is not evidence of how they behave against the real services.
"""
import json
import sys
import time

import pytest

import agent_orchestrator
import agent_system
import capability_gateway as gw
import channel_layer as cl
import database
import db
import durable_tasks
import evaluation
import mcp_tools
import oracle_contracts as contracts
import oracle_memory
import speech_commands
import speech_engine
import voice_engine
import whatsapp_agent
from test_mcp_tools import SERVER
from test_oracle_unification import RefTransport, draft
from test_whatsapp_reliability import _isolated  # noqa: F401

SCOPE = "user:e2e"


class Crash(BaseException):
    """Stands for the process dying: not an Exception, so nothing in Oracle handles it."""


@pytest.fixture(autouse=True)
def clean(monkeypatch):
    db.init_db()
    database.init_database()
    database.panic_wipe(["oracle_tasks"] if "oracle_tasks" in database.SENSITIVE_TABLES else [])
    database.panic_wipe(["oracle_mcp_tools", "oracle_mcp_calls", "oracle_voice_samples", "oracle_voice_profiles",
                         "memories", "oracle_proactive_items", "promises"])
    db.set_setting("mcp_emergency_stop", "0")
    db.set_setting("voice_profile_active:whatsapp_reply", "")
    monkeypatch.setattr("mac_intelligence.owner_full_access_enabled", lambda: False)
    yield
    mcp_tools.shutdown()


@pytest.fixture
def server(tmp_path, monkeypatch):
    script = tmp_path / "server.py"
    script.write_text(SERVER, encoding="utf-8")
    config = tmp_path / "mcp_servers.json"
    config.write_text(json.dumps({"notes": {"command": [sys.executable, str(script)]}}))
    config.chmod(0o600)
    monkeypatch.setenv("ORACLE_MCP_SERVERS_FILE", str(config))
    monkeypatch.setattr("peekaboo_mcp.resolve_executable", lambda value: value)
    return config


def approve_pending():
    approval = next(a for a in contracts.approvals() if a.status == "pending")
    contracts.act("approval", approval.id, "approve")


# 1
def test_message_to_commitment_to_control_center_to_reminder():
    transport = RefTransport()
    cl.register_transport(transport)
    mid = draft("امتى هتبعت الملف؟", msg="wamid.e2e1")
    cl.revise_draft(mid, "هبعتلك الملف بكرة إن شاء الله", owner_authorized=True)
    assert cl.approve_and_send(mid)["ok"]
    import proactive
    proactive.scan()
    item = next(i for i in contracts.commitments() if "confirm" in i.actions)
    assert not database.list_promises()                                   # a candidate is not a promise
    contracts.act("item", item.id, "confirm")
    assert len(database.list_promises()) == 1 and contracts.overview()["counts"]["promises"] >= 1


# 2
def test_spoken_command_to_agent_to_approval_to_tool_to_spoken_reply(server, monkeypatch):
    oracle_memory.remember(contracts.owner_scope(), "Project Falcon lives in the falcon notes", certainty="confirmed")
    mcp_tools.activate("notes", "add", ["write"], say="jot", owner_authorized=True)
    plan = json.dumps({"steps": [{"tool_id": "mcp.notes.add", "input": '{"query": "falcon status"}'}]})
    replies = [plan, json.dumps({"steps": []}), "The Falcon note is saved."]
    monkeypatch.setattr(agent_orchestrator.ai_core, "chat", lambda *a, **k: replies.pop(0))
    speech_engine.set_settings({"allow_external_ai": True}, owner_authorized=True)
    try:
        chat = speech_commands.Conversation()
        assert "Falcon" in chat.handle("What do you know about Project Falcon")["text"]
        proposal = chat.handle("start a task to record the Falcon status")
        paused = chat.confirm(proposal["confirm"]["id"])
        assert "confirm" in paused                                        # waiting: nothing was written
        approve_pending()
        done = chat.confirm(paused["confirm"]["id"])
        assert done["text"] == "The Falcon note is saved."
        assert "mcp.notes.add" in [r["tool_id"] for r in gw.recent_audit(10)]
        monkeypatch.setattr(speech_engine.Synthesizer, "speak", lambda self, text: b"RIFF" + text.encode())
        assert speech_engine.Synthesizer().speak_as_chosen(done["text"])[0].startswith(b"RIFF")
    finally:
        speech_engine.set_settings({"allow_external_ai": False}, owner_authorized=True)


# 3
def test_new_mcp_tool_is_visible_blocked_then_audited_after_approval(server):
    assert [t["state"] for t in mcp_tools.discover("notes")["tools"]] == ["blocked"] * 3
    request = gw.Request("mcp.notes.add", {"query": "x"}, contracts.owner_scope())
    assert gw.invoke(request)["status"] != "success"
    mcp_tools.activate("notes", "add", ["write"], owner_authorized=True)
    assert gw.invoke(request)["status"] == "awaiting_approval"
    approve_pending()
    assert gw.invoke(request)["status"] == "success" and gw.verify_audit()[0]


# 4
def test_specialists_share_a_project_with_isolated_permissions():
    written = []
    gw.register_tool(gw.ToolSpec("task.e2e_read", "fs.read", frozenset({"read"}),
                                 lambda p, s: {"status": "success", "result": "spec"}, "e2e"), scope=SCOPE)
    gw.register_tool(gw.ToolSpec("task.e2e_write", "fs.write", frozenset({"write"}),
                                 lambda p, s: written.append(p) or {"status": "success", "result": "ok"}, "e2e"),
                     scope=SCOPE)
    lead = agent_system.create_agent(SCOPE, "lead", "planner", "ship it", ["fs.read", "fs.write"])
    reader, read = agent_system.delegate(SCOPE, lead, "reader", "researcher", "read the spec", ["fs.read"],
                                         [{"tool_id": "task.e2e_read", "input": {}}])
    _, forbidden = agent_system.delegate(SCOPE, lead, "sneaky", "researcher", "write anyway", ["fs.read"],
                                         [{"tool_id": "task.e2e_write", "input": {}}])
    with pytest.raises(agent_system.AgentError):
        agent_system.create_agent(SCOPE, "greedy", "coder", "x", ["fs.delete"], parent_agent_id=reader)
    after = durable_tasks.create_task(SCOPE, "review after reading", [{"tool_id": "task.e2e_read", "input": {}}], deps=[read])
    while durable_tasks.run_next(SCOPE, "w1"):
        pass
    summary = agent_system.coordinate(SCOPE, [read, forbidden, after])
    assert summary["completed"] == [read, after] and summary["failed"] == [forbidden] and written == []


# 5
def test_corrections_improve_the_profile_without_disclosing_text():
    for i in range(3):
        voice_engine.add_sample("owner_manual", f"Dear sir, I formally confirm arrangement number {i} is acceptable.",
                                content_type="whatsapp_reply")
    first = voice_engine.build_profile("whatsapp_reply")["version"]
    for i in range(14):
        voice_engine.add_sample("owner_approved_sent", f"تمام {i} خلاص ماشي", content_type="whatsapp_reply")
    found = evaluation.proposal("whatsapp_reply")
    evaluation.promote("whatsapp_reply", first, owner_authorized=True)
    assert found["candidate_distance"] < found["current_distance"]
    shown = json.dumps(evaluation.report(), ensure_ascii=False)
    assert "arrangement" not in shown and "ماشي" not in shown
    assert "ماشي" not in voice_engine.style_context("whatsapp_reply", refresh_entries=False).split("\n")[0]


# 6
def test_missing_components_degrade_without_breaking_the_rest(server, monkeypatch, tmp_path):
    mcp_tools.activate("notes", "search", ["read"], owner_authorized=True)
    server.write_text(json.dumps({"notes": {"command": [sys.executable, str(tmp_path / "gone.py")]}}))
    mcp_tools.shutdown()
    out = gw.invoke(gw.Request("mcp.notes.search", {"query": "x"}, contracts.owner_scope()))
    assert out["status"] == "error" and mcp_tools.overview()["servers"][0]["health"]["last"] == "unreachable"
    monkeypatch.setenv("ORACLE_SPEECH_MODELS", str(tmp_path))             # no recognition model
    with pytest.raises(speech_engine.SpeechError, match="not set up"):
        speech_engine.Recognizer().plan()
    assert speech_commands.Conversation().handle("What is pending?")["intent"] == "status"
    assert contracts.overview()["counts"] is not None


# 7
def test_cancelling_stops_later_steps_and_does_not_claim_to_undo():
    sent, ids = [], {}

    def send(payload, scope):
        sent.append(payload["n"])
        assert durable_tasks.cancel_task(SCOPE, ids["task"])              # the owner cancels while step 1 is out
        return {"status": "success", "result": "delivered"}

    gw.register_tool(gw.ToolSpec("task.e2e_send", "fs.read", frozenset({"read"}), send, "e2e"), scope=SCOPE)
    ids["task"] = durable_tasks.create_task(SCOPE, "two sends", [{"tool_id": "task.e2e_send", "input": {"n": 1}},
                                                                 {"tool_id": "task.e2e_send", "input": {"n": 2}}])
    task = durable_tasks.run_next(SCOPE, "w1")
    assert sent == [1] and task["status"] == "cancelled" and "not_undone" in task["last_error"]
    assert [r["status"] for r in task["results"]] == ["success"]
    assert durable_tasks.run_next(SCOPE, "w1") is None


# 8
def test_restart_keeps_tasks_approvals_and_memory_without_resending():
    sent = []

    def send(payload, scope):
        sent.append(1)
        raise Crash                                                      # the process dies mid-send

    gw.register_tool(gw.ToolSpec("task.e2e_mail", "fs.write", frozenset({"unknown"}), send, "e2e"), scope=SCOPE)
    oracle_memory.remember(SCOPE, "the invoice goes to accounts", certainty="confirmed")
    task_id = durable_tasks.create_task(SCOPE, "send invoice", [{"tool_id": "task.e2e_mail", "input": {}}])
    durable_tasks.run_next(SCOPE, "w1")
    assert durable_tasks.get_task(SCOPE, task_id)["status"] == "awaiting_approval"
    approval = durable_tasks.get_task(SCOPE, task_id)["approval_id"]
    import execution_policy
    assert execution_policy.decide_approval(approval, scope=SCOPE, approve=True)
    assert durable_tasks.resume_approved(SCOPE, task_id)
    with pytest.raises(Crash):
        durable_tasks.run_next(SCOPE, "w1")
    conn = database.get_conn()
    conn.execute("UPDATE oracle_tasks SET lease_expires=? WHERE task_id=?", (time.time() - 1, task_id))
    conn.commit()
    conn.close()
    assert durable_tasks.recover(SCOPE)["uncertain"] == [task_id]        # what a fresh process does first
    assert durable_tasks.run_next(SCOPE, "w2") is None and sent == [1]
    assert durable_tasks.get_task(SCOPE, task_id)["status"] == "uncertain"
    assert oracle_memory.recall(SCOPE, "invoice accounts")
