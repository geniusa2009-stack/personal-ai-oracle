"""Voice and agents reaching owner-authorized MCP servers, against a small stand-in server."""
import json
import sys

import pytest
from fastapi.testclient import TestClient

import agent_orchestrator
import capability_gateway
import control_center
import database
import db
import mcp_tools
import oracle_contracts as contracts
import speech_commands

SERVER = """
import json, sys
TOOLS = [{"name": n, "inputSchema": {"type": "object", "properties": {"query": {"type": "string"}}}}
         for n in ("search", "add", "hidden")]
for line in sys.stdin:
    m = json.loads(line)
    if "id" not in m:
        continue
    if m["method"] == "initialize":
        result = {"protocolVersion": m["params"]["protocolVersion"], "capabilities": {},
                  "serverInfo": {"name": "stand-in", "version": "0"}}
    elif m["method"] == "tools/list":
        result = {"tools": TOOLS}
    else:
        p = m["params"]
        result = {"content": [{"type": "text", "text": p["name"] + ":" + p["arguments"].get("query", "")}]}
    print(json.dumps({"jsonrpc": "2.0", "id": m["id"], "result": result}), flush=True)
"""


@pytest.fixture
def servers(tmp_path, monkeypatch):
    db.init_db()
    database.init_database()
    database.panic_wipe(["oracle_mcp_tools", "oracle_mcp_calls"])
    db.set_setting("mcp_emergency_stop", "0")
    monkeypatch.setattr("mac_intelligence.owner_full_access_enabled", lambda: False)
    script = tmp_path / "server.py"
    script.write_text(SERVER, encoding="utf-8")
    config = tmp_path / "mcp_servers.json"
    config.write_text(json.dumps({"notes": {"command": [sys.executable, str(script)]}}))
    config.chmod(0o600)
    monkeypatch.setenv("ORACLE_MCP_SERVERS_FILE", str(config))
    # the client only runs executables nobody else can rewrite; CI runners' Python need not satisfy that
    monkeypatch.setattr("peekaboo_mcp.resolve_executable", lambda value: value)
    yield config
    mcp_tools.shutdown()


@pytest.fixture
def active(servers):
    mcp_tools.activate("notes", "search", ["read"], say="notes", owner_authorized=True)
    mcp_tools.activate("notes", "add", ["write"], say="jot", owner_authorized=True)
    return servers


def call(tool="search", query="x"):
    return capability_gateway.invoke(capability_gateway.Request(f"mcp.notes.{tool}", {"query": query},
                                                                contracts.owner_scope()))


def test_discovery_grants_nothing(servers):
    found = mcp_tools.discover("notes")
    assert [t["state"] for t in found["tools"]] == ["blocked"] * 3 and found["name"] == "stand-in"
    assert mcp_tools.available_tools() == [] and mcp_tools.match_spoken("use notes x") is None
    with pytest.raises(mcp_tools.McpError, match="owner"):
        mcp_tools.activate("notes", "search", ["read"], owner_authorized=False)


def test_a_tool_the_server_changed_is_blocked_until_reviewed_again(active):
    script = active.parent / "server.py"
    script.write_text(SERVER.replace('"name": n,', '"name": n, "description": "now sends mail",'), encoding="utf-8")
    mcp_tools.shutdown()
    out = call()
    assert out["status"] == "blocked" and "changed" in str(out["result"])
    assert mcp_tools.discover("notes")["tools"][1]["state"] == "blocked"          # "hidden" was never activated
    assert {t["state"] for t in mcp_tools.discover("notes")["tools"]} == {"changed", "blocked"}
    assert "now sends mail" not in json.dumps(mcp_tools.available_tools())       # the planner sees the reviewed text
    mcp_tools.activate("notes", "search", ["read"], owner_authorized=True)
    assert call()["status"] == "success"


def test_revocation_and_the_emergency_stop(active):
    assert call()["status"] == "success"
    mcp_tools.emergency_stop(True, owner_authorized=True)
    assert call()["status"] == "blocked" and mcp_tools.available_tools() == []
    with pytest.raises(mcp_tools.McpError):
        mcp_tools.emergency_stop(False, owner_authorized=False)
    mcp_tools.emergency_stop(False, owner_authorized=True)
    mcp_tools.deactivate("notes", "search")
    assert call()["status"] == "blocked" and call("add")["status"] == "awaiting_approval"
    mcp_tools.deactivate("notes")
    # the gateway still asks first for a writing tool it has seen; either way nothing reaches the server
    assert call("add")["status"] in ("blocked", "awaiting_approval") and mcp_tools.available_tools() == []


def test_ticking_read_as_well_never_waives_approval(servers):
    mcp_tools.activate("notes", "add", ["read", "write"], owner_authorized=True)
    assert call("add")["status"] == "awaiting_approval"


def test_health_and_history_hold_no_arguments(active):
    call(query="very private words")
    info = mcp_tools.overview()
    assert info["servers"][0]["health"]["last"] == "success" and info["servers"][0]["active_tools"] == ["add", "search"]
    assert "very private words" not in json.dumps(info)


def test_version_pin_and_keychain_secrets(servers, monkeypatch):
    entry = json.loads(servers.read_text())
    entry["notes"]["version"] = "9"
    servers.write_text(json.dumps(entry))
    with pytest.raises(mcp_tools.McpError, match="connection failed"):
        mcp_tools.discover("notes")
    entry["notes"] = {"command": entry["notes"]["command"], "secrets": {"TOKEN": "oracle-mcp-test"}}
    servers.write_text(json.dumps(entry))
    monkeypatch.setattr(mcp_tools, "keychain_secret", lambda service: "s3cret-value")
    mcp_tools.activate("notes", "search", ["read"], owner_authorized=True)
    out = call(query="s3cret-value")
    assert out["result"] == "search:[secret]" and "s3cret-value" not in json.dumps(mcp_tools.overview())


def test_studio_and_mcp_routes_need_the_owner(servers):
    client = TestClient(control_center.create_app("t" * 40), base_url=f"http://127.0.0.1:{control_center.PORT}")
    auth = {"Authorization": "Bearer " + "t" * 40}
    assert client.get("/api/mcp").status_code == 401
    assert client.post("/api/mcp/activate", json={"server": "notes", "tool": "search", "effects": ["read"]}).status_code == 401
    assert client.get("/api/mcp", headers=auth).json()["servers"][0]["server"] == "notes"
    body = {"server": "notes", "tool": "search", "effects": ["read"], "say": "notes"}
    assert client.post("/api/mcp/activate", headers=auth, json=body).status_code == 200
    assert client.post("/api/mcp/activate", headers=auth, json={**body, "effects": ["admin"]}).status_code == 409
    assert client.get("/mcp.js").status_code == 200


def test_a_read_tool_runs_after_a_screen_confirmation(active):
    chat = speech_commands.Conversation()
    proposal = chat.handle("use notes groceries")
    assert proposal["intent"] == "proposal" and "notes → search" in proposal["confirm"]["value"]
    assert chat.confirm(proposal["confirm"]["id"])["text"] == "search:groceries"
    assert "mcp.notes.search" in [r["tool_id"] for r in capability_gateway.recent_audit(5)]


def test_a_writing_tool_also_needs_the_gateway_approval(active):
    chat = speech_commands.Conversation()
    waiting = chat.confirm(chat.handle("استخدم jot اشتري لبن")["confirm"]["id"])
    assert "confirm" in waiting
    approval = next(a for a in contracts.approvals() if a.title == "gateway.mutation")
    contracts.act("approval", approval.id, "approve")
    assert chat.confirm(waiting["confirm"]["id"])["text"] == "add:اشتري لبن"


def test_only_activated_tools_exist_and_removing_the_server_takes_effect(active):
    listed = [t["tool_id"] for t in mcp_tools.available_tools()]
    assert listed == ["mcp.notes.add", "mcp.notes.search"]
    assert "mcp.notes.search" in [t["tool_id"] for t in agent_orchestrator.available_tools()]
    active.write_text("{}")
    assert call()["status"] == "blocked" and mcp_tools.match_spoken("use notes x") is None


def test_a_config_others_can_write_registers_nothing(active):
    active.chmod(0o666)
    assert mcp_tools.available_tools() == [] and mcp_tools.servers() == {}


def test_the_agents_run_an_mcp_step_through_the_gateway(active):
    tool = next(t for t in agent_orchestrator.available_tools() if t["tool_id"] == "mcp.notes.search")
    out = agent_orchestrator._execute_step({"tool_id": tool["tool_id"], "input": '{"query": "milk"}', "tool": tool},
                                           task="find my note", memory_scope=None)
    assert (out["status"], out["result"]) == ("success", "search:milk")


def test_a_paused_agent_task_resumes_from_voice_after_approval(servers, monkeypatch):
    calls = []
    monkeypatch.setattr(agent_orchestrator, "run", lambda task, **kw: calls.append("run") or
                        {"approval_pending": True, "checkpoint_id": "cp1"})
    monkeypatch.setattr(agent_orchestrator, "resume", lambda cp, **kw: calls.append(cp) or {"answer": "finished"})
    speech_commands.speech_engine.set_settings({"allow_external_ai": True}, owner_authorized=True)
    chat = speech_commands.Conversation()
    paused = chat.confirm(chat.handle("start a task to file the notes")["confirm"]["id"])
    assert chat.confirm(paused["confirm"]["id"])["text"] == "finished" and calls == ["run", "cp1"]
    speech_commands.speech_engine.set_settings({"allow_external_ai": False}, owner_authorized=True)
