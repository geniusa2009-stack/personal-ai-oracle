"""Tests for the Peekaboo MCP adapter using a fake MCP stdio server (no real Peekaboo, no desktop access)."""
import json
import os
import stat
import sys
import textwrap
import time
from unittest.mock import Mock

import pytest

import agent_orchestrator
import cloud_agent
import db
import local_tools
import mac_intelligence
import peekaboo_mcp
import workflow_ledger
from peekaboo_mcp import (
    CallOutcome, MCPStdioClient, PeekabooConfigurationError, PeekabooOutputTooLarge, PeekabooProtocolError,
    PeekabooRestartLimitError, PeekabooToolNotAllowed, PeekabooValidationError, build_minimal_env,
)

FAKE_SERVER = textwrap.dedent('''
    import json, os, sys, time
    here = os.path.dirname(os.path.abspath(__file__))
    cfg = json.load(open(os.path.join(here, "fake_mode.json")))
    mode = cfg.get("mode", "normal")
    log = open(os.path.join(here, "calls.jsonl"), "a")
    def send(o):
        sys.stdout.write(json.dumps(o) + "\\n"); sys.stdout.flush()
    def schema(props, required=()):
        return {"type": "object", "properties": props, "required": list(required)}
    S, I, B = {"type": "string"}, {"type": "integer", "minimum": 1}, {"type": "boolean"}
    TOOLS = [
        ("see", schema({"app_target": S, "window_id": I, "ocr": B})),
        ("click", schema({"query": S, "on": S, "coords": S, "foreground": B, "snapshot": S, "modifiers": {"type": "array", "items": {"type": "string", "enum": ["cmd", "shift", "option"]}}})),
        ("type", schema({"text": S, "snapshot": S, "clear": B, "foreground": B}, [])),
        ("press", schema({"keys": {"type": "array", "items": S, "minItems": 1}, "key": S, "modifiers": {"type": "array", "items": S}, "snapshot": S, "foreground": B})),
        ("app", schema({"action": {"type": "string", "enum": ["list", "launch", "quit", "hide", "unhide", "focus", "switch", "relaunch"]}, "name": S, "force": B}, ["action"])),
        ("menu", schema({"action": {"type": "string", "enum": ["list", "click"]}, "app": S, "path": S, "item": S}, ["action"])),
        ("dialog", schema({"action": {"type": "string", "enum": ["list", "click", "input", "dismiss"]}, "button": S, "text": S}, ["action"])),
        ("analyze", schema({"image_path": S, "question": S}, ["question"])),
        ("inspect_ui", schema({"app_target": S, "window_id": I, "fresh": B})),
        ("shell", schema({"command": S})),
    ]
    for line in sys.stdin:
        msg = json.loads(line)
        log.write(json.dumps({"argv": sys.argv[1:], "msg": msg}) + "\\n"); log.flush()
        method = msg.get("method")
        if method == "initialize":
            kind = cfg.get("init", "ok")
            if kind == "exit": sys.exit(3)
            if kind == "rpc_error": send({"jsonrpc": "2.0", "id": msg["id"], "error": {"code": -32603, "message": "boom"}}); continue
            if kind == "not_object": send({"jsonrpc": "2.0", "id": msg["id"], "result": "ready"}); continue
            if kind == "no_version": send({"jsonrpc": "2.0", "id": msg["id"], "result": {"capabilities": {}, "serverInfo": {"name": "peekaboo-mcp", "version": "4.9.12"}}}); continue
            if kind == "no_info": send({"jsonrpc": "2.0", "id": msg["id"], "result": {"protocolVersion": "2025-06-18", "capabilities": {}}}); continue
            send({"jsonrpc": "2.0", "id": msg["id"], "result": {
                "protocolVersion": cfg.get("protocol", "2025-06-18"), "capabilities": {"tools": {}},
                "serverInfo": {"name": cfg.get("server_name", "peekaboo-mcp"), "version": cfg.get("version", "4.9.12")}}})
        elif method == "tools/list":
            if mode == "paged" and not msg.get("params", {}).get("cursor"):
                send({"jsonrpc": "2.0", "id": msg["id"], "result": {"tools": [{"name": n, "inputSchema": s} for n, s in TOOLS[:2]], "nextCursor": "p2"}})
            elif mode == "paged":
                send({"jsonrpc": "2.0", "id": msg["id"], "result": {"tools": [{"name": n, "inputSchema": s} for n, s in TOOLS[2:]]}})
            else:
                send({"jsonrpc": "2.0", "id": msg["id"], "result": {"tools": [{"name": n, "inputSchema": s, "description": n} for n, s in TOOLS]}})
        elif method == "tools/call":
            name = msg["params"]["name"]
            if mode == "malformed": sys.stdout.write("this is not json\\n"); sys.stdout.flush(); continue
            if mode == "bad_envelope": send({"id": msg["id"], "result": {}}); continue
            if mode == "exit": sys.exit(3)
            if mode == "hang": time.sleep(60)
            if mode == "oversize_line": sys.stdout.write("x" * 30000 + "\\n"); sys.stdout.flush(); continue
            if mode == "rpc_error": send({"jsonrpc": "2.0", "id": msg["id"], "error": {"code": -32602, "message": "bad params"}}); continue
            if mode == "is_error": send({"jsonrpc": "2.0", "id": msg["id"], "result": {"isError": True, "content": [{"type": "text", "text": "refused"}]}}); continue
            if mode == "bad_result": send({"jsonrpc": "2.0", "id": msg["id"], "result": {"content": "nope"}}); continue
            text = "ok " + name
            if mode == "env": text = json.dumps(sorted(os.environ))
            if mode == "large": text = "A" * 100000
            content = [{"type": "text", "text": text}]
            if name in ("see", "click"): content.append({"type": "image", "mimeType": "image/png", "data": "QUJD" * 100})
            send({"jsonrpc": "2.0", "id": msg["id"], "result": {"content": content}})
''')


def _server(tmp_path, mode="normal", **cfg):
    script = tmp_path / "fake_peekaboo.py"
    script.write_text(FAKE_SERVER, encoding="utf-8")
    (tmp_path / "fake_mode.json").write_text(json.dumps({"mode": mode, **cfg}), encoding="utf-8")
    return [sys.executable, str(script)]


def _calls(tmp_path, method=None):
    path = tmp_path / "calls.jsonl"
    rows = [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []
    return [r for r in rows if method is None or r["msg"].get("method") == method]


def _client(tmp_path, mode="normal", **kwargs):
    kwargs.setdefault("request_timeout", 5)
    return MCPStdioClient(_server(tmp_path, mode), env=build_minimal_env(), **kwargs)


ALLOW = frozenset({"see", "click", "type", "press", "app", "menu", "dialog", "analyze"})


@pytest.fixture(autouse=True)
def _isolated(monkeypatch, tmp_path):
    monkeypatch.setenv("ORACLE_MAC_INTELLIGENCE_POLICY_FILE", str(tmp_path / "policy.json"))
    monkeypatch.setenv("ORACLE_PEEKABOO_JOURNAL_DIR", str(tmp_path / "journal"))
    monkeypatch.setenv("ORACLE_AUDIT_DIR", str(tmp_path / "audit"))
    monkeypatch.setenv("ORACLE_RUNTIME_MODE", "local")
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "ledger.db"))
    yield
    peekaboo_mcp.shutdown()


# ------------------------------------------------------------------ protocol / lifecycle
def test_initialize_negotiates_protocol_and_sends_initialized(tmp_path):
    client = _client(tmp_path)
    try:
        client.start()
        assert client.protocol_version == "2025-06-18"
        assert client.server_info == {"name": "peekaboo-mcp", "version": "4.9.12"}
        # A notification has no reply, so start() returning does not mean the server has read it yet. A real round trip
        # does: the server handles its input in order, so everything before tools/list is in its log once it answers.
        client.list_tools()
        methods = [r["msg"].get("method") for r in _calls(tmp_path)]
        assert methods == ["initialize", "notifications/initialized", "tools/list"]
        init = _calls(tmp_path, "initialize")[0]["msg"]["params"]
        assert init["protocolVersion"] in peekaboo_mcp.SUPPORTED_PROTOCOL_VERSIONS
    finally:
        client.close()


def _methods(tmp_path):
    return [r["msg"].get("method") for r in _calls(tmp_path)]


@pytest.mark.parametrize("cfg", [{"init": "rpc_error"}, {"init": "not_object"}, {"init": "no_version"},
                                 {"init": "no_info"}, {"protocol": "1999-01-01"}])
def test_failed_initialization_sends_no_initialized_and_leaves_a_clean_client(tmp_path, cfg):
    client = MCPStdioClient(_server(tmp_path, **cfg), env=build_minimal_env(), request_timeout=5)
    with pytest.raises(peekaboo_mcp.PeekabooError):
        client.start()
    assert not client.running and client.protocol_version == "" and client.server_info == {} and client._pending == {}
    assert _methods(tmp_path) == ["initialize"]   # the child has exited, so its log is complete


def test_initialized_is_sent_exactly_once_per_connection(tmp_path):
    client = _client(tmp_path)
    try:
        client.start()
        client.start()
        client.list_tools()
        client.start()
        client.request("tools/list")
        assert _methods(tmp_path).count("initialize") == 1
        assert _methods(tmp_path).count("notifications/initialized") == 1
    finally:
        client.close()


def test_reconnect_repeats_the_handshake_in_order_on_the_new_process(tmp_path):
    client = _client(tmp_path)
    try:
        client.list_tools()
        first = client._proc
        client.close()
        assert first.poll() is not None and not client.running and client.protocol_version == ""
        client.list_tools()
        assert client._proc is not first and client.starts == 2 and client.protocol_version == "2025-06-18"
        assert _methods(tmp_path) == ["initialize", "notifications/initialized", "tools/list"] * 2
    finally:
        client.close()


def test_failed_reconnect_does_not_keep_the_previous_session_state(tmp_path):
    client = _client(tmp_path)
    client.start()
    client.close()
    (tmp_path / "fake_mode.json").write_text(json.dumps({"init": "rpc_error"}), encoding="utf-8")
    with pytest.raises(peekaboo_mcp.PeekabooError):
        client.start()
    assert client.protocol_version == "" and client.server_info == {} and not client.running


def test_server_exiting_during_initialize_fails_fast_and_reaps_the_child(tmp_path):
    client = MCPStdioClient(_server(tmp_path, init="exit"), env=build_minimal_env(), startup_timeout=15)
    began = time.monotonic()
    with pytest.raises(peekaboo_mcp.PeekabooProcessError):
        client.start()
    assert time.monotonic() - began < 10 and client._proc is None and not client.running


def test_late_reader_of_a_previous_process_cannot_fail_the_new_connection(tmp_path):
    client = _client(tmp_path)
    try:
        client.start()
        pending = peekaboo_mcp._Pending()
        client._pending[999] = pending                       # a request in flight on the current process
        old = Mock()
        old.stdout.readline.return_value = b""               # the previous process's reader only now sees EOF
        client._read_stdout(old)
        assert pending.error is None and not pending.event.is_set() and client._pending == {999: pending}
        assert client.running
    finally:
        client._pending.clear()
        client.close()


def test_connection_that_broke_before_the_request_was_registered_does_not_wait_for_the_timeout(tmp_path):
    client = _client(tmp_path)
    try:
        client.start()

        class BreaksOnRegister(dict):
            def __setitem__(self, key, value):
                super().__setitem__(key, value)
                client._broken = peekaboo_mcp.PeekabooProcessError("reader saw EOF")   # after the check, before the wait

        client._pending = BreaksOnRegister()
        began = time.monotonic()
        with pytest.raises(peekaboo_mcp.PeekabooNotSentError):
            client.request("tools/list", timeout=5)
        assert time.monotonic() - began < 2 and len(client._pending) == 0
    finally:
        client.close()


def test_older_supported_protocol_accepted_and_unsupported_rejected(tmp_path):
    older = MCPStdioClient(_server(tmp_path, protocol="2024-11-05"), env=build_minimal_env(), request_timeout=5)
    older.start()
    assert older.protocol_version == "2024-11-05"
    older.close()
    bad = MCPStdioClient(_server(tmp_path, protocol="1999-01-01"), env=build_minimal_env(), request_timeout=5)
    with pytest.raises(PeekabooProtocolError, match="unsupported MCP protocol"):
        bad.start()
    assert not bad.running


@pytest.mark.parametrize("cfg", [{"version": "9.9.9"}, {"server_name": "someone-else"}])
def test_untested_version_or_wrong_server_identity_rejected(tmp_path, cfg):
    client = MCPStdioClient(_server(tmp_path, **cfg), env=build_minimal_env(), request_timeout=5)
    with pytest.raises(PeekabooProtocolError):
        client.start()
    assert not client.running


def test_tool_discovery_with_pagination(tmp_path):
    client = _client(tmp_path, "paged")
    try:
        tools = client.list_tools()
        assert {"see", "click", "type", "shell"} <= set(tools)
        assert tools["click"].input_schema["type"] == "object"
        assert len(_calls(tmp_path, "tools/list")) == 2
    finally:
        client.close()


def test_allowlist_blocks_tools_the_server_advertises(tmp_path):
    client = _client(tmp_path)
    try:
        assert "shell" in client.list_tools()  # advertised by the server...
        with pytest.raises(PeekabooToolNotAllowed):
            client.call_tool("shell", {"command": "rm -rf /"}, allowed=ALLOW, mutation=True)
        with pytest.raises(PeekabooToolNotAllowed):
            client.call_tool("not_offered", {}, allowed=ALLOW | {"not_offered"}, mutation=False)
        assert _calls(tmp_path, "tools/call") == []
        assert "shell" not in peekaboo_mcp.UPSTREAM_ALLOWLIST
        assert {"clipboard", "paste", "agent", "browser", "capture", "set_value", "action", "sleep"}.isdisjoint(
            peekaboo_mcp.UPSTREAM_ALLOWLIST)
    finally:
        client.close()


def test_valid_call_succeeds_and_screenshot_bytes_stay_local(tmp_path):
    client = _client(tmp_path)
    try:
        outcome = client.call_tool("see", {"app_target": "Safari", "ocr": True}, allowed=ALLOW, mutation=False)
        assert outcome.status == "success" and outcome.text == "ok see"
        assert outcome.image_bytes_omitted == 400
        assert "QUJD" not in json.dumps(outcome.__dict__)
    finally:
        client.close()


@pytest.mark.parametrize("name,args", [
    ("click", {"query": "OK", "evil": True}),            # unknown property
    ("click", {"foreground": "yes"}),                      # wrong type
    ("click", {"modifiers": ["hyper"]}),                   # enum
    ("see", {"window_id": 0}),                             # minimum
    ("app", {}),                                           # required
    ("press", {"keys": []}),                               # minItems
])
def test_invalid_arguments_rejected_against_discovered_schema_without_dispatch(tmp_path, name, args):
    client = _client(tmp_path)
    try:
        with pytest.raises(PeekabooValidationError):
            client.call_tool(name, args, allowed=ALLOW, mutation=True)
        assert _calls(tmp_path, "tools/call") == []
    finally:
        client.close()


@pytest.mark.parametrize("mode", ["malformed", "bad_envelope", "oversize_line", "bad_result"])
def test_malformed_server_data_is_uncertain_for_mutations_and_error_for_reads(tmp_path, mode):
    limits = {"max_message_bytes": 12000} if mode == "oversize_line" else {}
    client = _client(tmp_path, mode, **limits)
    try:
        mutation = client.call_tool("click", {"query": "OK"}, allowed=ALLOW, mutation=True)
        assert mutation.status == "uncertain"
        assert not client.running or mode == "bad_result"
    finally:
        client.close()
    client = _client(tmp_path, mode, **limits)
    try:
        read = client.call_tool("see", {}, allowed=ALLOW, mutation=False)
        assert read.status in {"error", "uncertain"}
        assert read.status == "error" or mode == "bad_result"
    finally:
        client.close()


def test_server_exit_mid_mutation_is_uncertain_and_restarts_are_bounded(tmp_path):
    client = _client(tmp_path, "exit", max_starts=2)
    try:
        assert client.call_tool("click", {"query": "OK"}, allowed=ALLOW, mutation=True).status == "uncertain"
        assert client.call_tool("see", {}, allowed=ALLOW, mutation=False).status == "error"
        assert client.starts == 2
        with pytest.raises(PeekabooRestartLimitError):
            client.call_tool("see", {}, allowed=ALLOW, mutation=False)
        assert client.starts == 2
    finally:
        client.close()


def test_timeout_after_mutation_is_uncertain_and_never_replayed(tmp_path):
    client = _client(tmp_path, "hang", request_timeout=0.5)
    try:
        started = time.monotonic()
        outcome = client.call_tool("click", {"query": "OK"}, allowed=ALLOW, mutation=True)
        assert outcome.status == "uncertain" and "do not replay" in outcome.detail
        assert time.monotonic() - started < 10
        assert len(_calls(tmp_path, "tools/call")) == 1  # exactly one dispatch, no automatic replay
        read = client.call_tool("see", {}, allowed=ALLOW, mutation=False, timeout=0.5)
        assert read.status == "error"  # a read timeout is a plain error: safe for the caller to retry
    finally:
        client.close()


def test_output_is_truncated_to_the_configured_limit(tmp_path):
    client = _client(tmp_path, "large", max_output_bytes=1000)
    try:
        outcome = client.call_tool("see", {}, allowed=ALLOW, mutation=False)
        assert outcome.truncated and len(outcome.text.encode()) < 1100
    finally:
        client.close()


def test_rpc_errors_and_tool_errors_are_reported_not_hidden(tmp_path):
    client = _client(tmp_path, "rpc_error")
    try:
        outcome = client.call_tool("click", {"query": "OK"}, allowed=ALLOW, mutation=True)
        assert outcome.status == "error" and "-32602" in outcome.detail
    finally:
        client.close()
    client = _client(tmp_path, "is_error")
    try:
        outcome = client.call_tool("see", {}, allowed=ALLOW, mutation=False)
        assert outcome.status == "error" and outcome.text == "refused"
    finally:
        client.close()


def test_close_is_deterministic_and_idempotent(tmp_path):
    client = _client(tmp_path)
    client.start()
    proc = client._proc
    client.close()
    assert proc.poll() is not None and not client.running
    client.close()
    hang = _client(tmp_path, "hang", request_timeout=0.3)
    hang.call_tool("click", {}, allowed=ALLOW, mutation=True)
    hang.close()


def test_child_gets_minimal_environment_without_secrets(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-should-not-leak")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "should-not-leak")
    client = _client(tmp_path, "env")
    try:
        text = client.call_tool("see", {}, allowed=ALLOW, mutation=False).text
        assert "API_KEY" not in text and "HOME" in text
    finally:
        client.close()
    with pytest.raises(PeekabooConfigurationError):
        build_minimal_env({"PEEKABOO_API_KEY": "x"})
    with pytest.raises(PeekabooConfigurationError):
        build_minimal_env({"OPENAI_BASE": "x"})


def test_executable_resolution_is_strict(tmp_path):
    with pytest.raises(PeekabooConfigurationError):
        peekaboo_mcp.resolve_executable("peekaboo")
    with pytest.raises(PeekabooConfigurationError):
        peekaboo_mcp.resolve_executable(str(tmp_path / "missing"))
    target = tmp_path / "bin"
    target.write_text("#!/bin/sh\n")
    target.chmod(0o777)
    with pytest.raises(PeekabooConfigurationError):
        peekaboo_mcp.resolve_executable(str(target))
    target.chmod(0o755)
    assert peekaboo_mcp.resolve_executable(str(target)) == str(target.resolve())


# ---------------------------------------------------- Oracle policy, journal, orchestration
def _install(tmp_path, mode="normal", **policy):
    exe = tmp_path / "peekaboo"
    (tmp_path / "fake_peekaboo.py").write_text(FAKE_SERVER, encoding="utf-8")
    # /bin/sh launcher: a shebang cannot hold an interpreter path that contains spaces
    exe.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{tmp_path / "fake_peekaboo.py"}" "$@"\n', encoding="utf-8")
    exe.chmod(0o755)
    (tmp_path / "fake_mode.json").write_text(json.dumps({"mode": mode}), encoding="utf-8")
    base = {"version": 1, "peekaboo_enabled": True, "peekaboo_executable": str(exe), "allow_screen_capture": True,
            "peekaboo_request_timeout_seconds": 1}
    (tmp_path / "policy.json").write_text(json.dumps({**base, **policy}), encoding="utf-8")


def _set_mode(tmp_path, mode):
    (tmp_path / "fake_mode.json").write_text(json.dumps({"mode": mode}), encoding="utf-8")
    peekaboo_mcp.shutdown()


def _dispatches(tmp_path):
    return _calls(tmp_path, "tools/call")


def test_policy_denial_happens_before_peekaboo_is_even_started(tmp_path):
    # no policy file at all: Peekaboo disabled by default
    result = local_tools.execute("desktop.click", {"query": "OK"})
    assert result["status"] == "blocked" and result["reason"] == "peekaboo_disabled_in_local_policy"
    assert not (tmp_path / "calls.jsonl").exists()
    _install(tmp_path)  # enabled + screen capture, but no interaction grant
    result = local_tools.execute("desktop.click", {"query": "OK"})
    assert result["status"] == "blocked" and result["reason"] == "background_interaction_not_granted"
    assert not (tmp_path / "calls.jsonl").exists()


def test_owner_full_access_does_not_imply_interaction_foreground_or_ai(tmp_path):
    _install(tmp_path, owner_full_access=True, allow_screen_capture=False)
    assert local_tools.execute("desktop.inspect_ui", {})["status"] == "success"  # observation only
    for tool, args, reason in [
        ("desktop.click", {"query": "OK"}, "background_interaction_not_granted"),
        ("desktop.click", {"query": "OK", "foreground": True}, "foreground_interaction_not_granted"),
        ("desktop.analyze_image", {"image_path": "/tmp/x.png", "question": "?"}, "external_ai_image_analysis_disabled"),
    ]:
        if tool == "desktop.analyze_image":
            args = {"image_path": os.path.join(os.path.realpath(os.environ.get("TMPDIR", "/tmp")), "x.png"), "question": "?"}
        result = local_tools.execute(tool, args)
        assert result["status"] == "blocked" and result["reason"] == reason, (tool, result)
    assert _dispatches(tmp_path)[0]["msg"]["params"]["name"] == "inspect_ui"
    assert len(_dispatches(tmp_path)) == 1


def test_foreground_requires_explicit_grant_and_only_then_launches_with_flag(tmp_path):
    _install(tmp_path, allow_background_interaction=True)
    denied = local_tools.execute("desktop.click", {"query": "OK", "foreground": True})
    assert denied["reason"] == "foreground_interaction_not_granted" and not _dispatches(tmp_path)
    allowed = local_tools.execute("desktop.click", {"query": "OK"})
    assert allowed["status"] == "success"
    assert "--allow-foreground" not in _calls(tmp_path)[0]["argv"]  # background-only server by default
    assert _calls(tmp_path)[0]["argv"] == ["mcp", "serve", "--transport", "stdio"]
    peekaboo_mcp.shutdown()
    (tmp_path / "calls.jsonl").unlink()
    _install(tmp_path, allow_background_interaction=True, allow_foreground_interaction=True)
    granted = local_tools.execute("desktop.click", {"query": "OK", "foreground": True})
    assert granted["status"] == "success"
    assert "--allow-foreground" in _calls(tmp_path)[0]["argv"]


def test_external_ai_analysis_is_disabled_by_default_and_needs_its_own_opt_in(tmp_path):
    shot = os.path.join(os.path.realpath(__import__("tempfile").gettempdir()), "capture.png")
    args = {"image_path": shot, "question": "what is this?"}
    _install(tmp_path, owner_full_access=True, allow_background_interaction=True, allow_foreground_interaction=True)
    denied = local_tools.execute("desktop.analyze_image", args)
    assert denied["reason"] == "external_ai_image_analysis_disabled" and not _dispatches(tmp_path)
    _install(tmp_path, allow_external_ai_image_analysis=True)
    assert local_tools.execute("desktop.analyze_image", args)["status"] == "success"
    assert _dispatches(tmp_path)[0]["msg"]["params"]["name"] == "analyze"
    for bad in ({"image_path": "/etc/passwd.png", "question": "x"}, {"image_path": shot, "question": "x", "provider_config": {}}):
        assert local_tools.execute("desktop.analyze_image", bad)["status"] == "error"
    assert len(_dispatches(tmp_path)) == 1


@pytest.mark.parametrize("tool,args", [
    ("desktop.menu", {"action": "click", "app": "Finder", "path": "File > Move to Trash"}),
    ("desktop.menu", {"action": "click", "app": "Finder", "item": "Empty Trash"}),
    ("desktop.press", {"keys": ["cmd+backspace"], "snapshot": "s"}),
    ("desktop.press", {"key": "delete", "modifiers": ["cmd", "shift"], "snapshot": "s"}),
    ("desktop.type_text", {"text": "rm -rf ~/Documents\n", "snapshot": "s"}),
    ("desktop.dialog", {"action": "click", "button": "Delete"}),
    ("desktop.click", {"query": "Remove"}),
])
def test_peekaboo_cannot_bypass_deletion_approval_even_with_every_grant(tmp_path, tool, args):
    _install(tmp_path, owner_full_access=True, allow_background_interaction=True, allow_foreground_interaction=True,
             allow_app_window_mutation=True, allow_dialog_actions=True, allow_destructive_operations=True,
             allow_external_ai_image_analysis=True)
    result = local_tools.execute(tool, args)
    assert result["status"] == "blocked" and result["reason"] == "explicit_approval_required"
    assert not (tmp_path / "calls.jsonl").exists()


def test_existing_deletion_approval_flow_is_unchanged(tmp_path):
    assert mac_intelligence.authorize_workspace_action("local.delete_path", {"path": "/x"}) == {
        "allowed": False, "reason": "explicit_approval_required"}
    assert mac_intelligence.authorize_workspace_action(
        "local.run_command", {"command": ["rm", "-rf", "/tmp/x"]})["reason"] == "explicit_approval_required"
    import execution_policy
    request = execution_policy.authorize_action("local.delete_path", {"path": "/tmp/x", "recursive": False},
                                                scope="user:oracle-owner")
    assert request["allowed"] is False and request["reason"] == "human_approval_required"


def test_non_deleting_mutations_still_need_their_specific_grants(tmp_path):
    _install(tmp_path, allow_background_interaction=True)
    assert local_tools.execute("desktop.app", {"action": "launch", "name": "Notes"})["reason"] == "app_window_mutation_not_granted"
    assert local_tools.execute("desktop.dialog", {"action": "click", "button": "OK"})["reason"] == "dialog_actions_not_granted"
    _install(tmp_path, allow_background_interaction=True, allow_app_window_mutation=True, allow_dialog_actions=True)
    assert local_tools.execute("desktop.app", {"action": "quit", "name": "Notes"})["reason"] == "destructive_operations_not_granted"
    assert local_tools.execute("desktop.app", {"action": "launch", "name": "Notes"})["status"] == "success"
    assert local_tools.execute("desktop.dialog", {"action": "click", "button": "OK"})["status"] == "success"


def test_logical_requests_are_restricted_to_reviewed_arguments_and_actions(tmp_path):
    _install(tmp_path, allow_background_interaction=True, allow_app_window_mutation=True, allow_dialog_actions=True)
    for tool, args in [
        ("desktop.inspect_screen", {"path": "/Users/x/out.png"}),       # arbitrary file write
        ("desktop.app", {"action": "open", "name": "Safari"}),            # arbitrary file/URL open
        ("desktop.dialog", {"action": "file", "text": "/etc"}),           # file dialog route
        ("desktop.capture_screenshot", {"format": "data"}),               # inline image data
        ("desktop.click", {"snapshot": "s", "bogus": 1}),
        ("desktop.shell", {"command": "ls"}),
        ("desktop.clipboard", {}),
    ]:
        assert local_tools.execute(tool, args)["status"] == "error", tool
    assert not (tmp_path / "calls.jsonl").exists()
    ids = {tool["tool_id"] for tool in local_tools.available_tools() if tool["tool_id"].startswith("desktop.")}
    assert "desktop.shell" not in ids and "desktop.click" in ids and "desktop.mcp_status" in ids


def test_mutation_timeout_is_uncertain_blocks_further_mutations_until_explicit_recovery(tmp_path):
    _install(tmp_path, "hang", allow_background_interaction=True)
    first = local_tools.execute("desktop.click", {"query": "OK"})
    assert first["status"] == "uncertain" and first["recovery_required"] is True
    assert len(_dispatches(tmp_path)) == 1
    op_id = first["operation_id"]
    # same request again: refused, not replayed
    again = local_tools.execute("desktop.click", {"query": "OK"})
    assert again["status"] == "blocked" and again["reason"] == "uncertain_operation_requires_recovery"
    assert len(_dispatches(tmp_path)) == 1
    # read-only verification is still possible
    _set_mode(tmp_path, "normal")
    assert local_tools.execute("desktop.inspect_ui", {})["status"] == "success"
    assert [o["op_id"] for o in peekaboo_mcp.list_uncertain_operations()] == [op_id]
    with pytest.raises(PeekabooValidationError):
        peekaboo_mcp.resolve_uncertain_operation(op_id, "retry_it")
    peekaboo_mcp.resolve_uncertain_operation(op_id, "verified_not_applied", "checked screenshot")
    assert peekaboo_mcp.list_uncertain_operations() == []
    assert local_tools.execute("desktop.click", {"query": "OK"})["status"] == "success"


def test_crash_between_journal_start_and_finish_requires_recovery(tmp_path):
    _install(tmp_path, allow_background_interaction=True)
    c = peekaboo_mcp.classify("desktop.click", {"query": "OK"})
    peekaboo_mcp.JOURNAL.begin("a" * 32, "wf:1", c)  # process died before recording an outcome
    result = local_tools.execute("desktop.click", {"query": "OK"})
    assert result["reason"] == "uncertain_operation_requires_recovery"
    assert not (tmp_path / "calls.jsonl").exists()


def test_journal_is_content_free(tmp_path):
    _install(tmp_path, allow_background_interaction=True)
    local_tools.execute("desktop.type_text", {"text": "secret-password-123", "snapshot": "s"})
    raw = (tmp_path / "journal" / "peekaboo-operations.jsonl").read_text()
    assert "secret-password-123" not in raw and '"state":"started"' in raw and '"state":"completed"' in raw
    assert oct(os.stat(tmp_path / "journal" / "peekaboo-operations.jsonl").st_mode & 0o777) == "0o600"


def _plan(*steps):
    return json.dumps({"steps": [{"tool_id": t, "input": json.dumps(i)} for t, i in steps], "clarifying_question": ""})


def test_workflow_ledger_records_uncertain_step_and_run_stops_without_replay(tmp_path, monkeypatch):
    _install(tmp_path, "hang", allow_background_interaction=True)
    chat = Mock(side_effect=[_plan(("desktop.click", {"query": "OK"})), "Final answer"])
    monkeypatch.setattr(agent_orchestrator.ai_core, "chat", chat)
    result = agent_orchestrator.run("click OK in the test app", max_steps=4, workflow_scope="owner:test")
    assert [s["status"] for s in result["steps"]] == ["uncertain"]
    assert chat.call_count == 2  # planner was NOT asked for another step after the uncertain mutation
    assert len(_dispatches(tmp_path)) == 1
    run = workflow_ledger.list_runs("owner:test")[0]
    step = workflow_ledger.list_steps("owner:test", run["workflow_id"])[0]
    assert step["tool_id"] == "local.desktop_click" and step["status"] == "unknown"  # ledger has no 'uncertain'; digest recorded
    assert step["output_digest"]
    journal = (tmp_path / "journal" / "peekaboo-operations.jsonl").read_text()
    assert f'"correlation_id":"{run["workflow_id"]}:0"' in journal
    assert result["steps"][0]["operation_id"] in journal


def test_orchestrator_routes_successful_desktop_step_and_blocks_it_in_cloud_runtime(tmp_path, monkeypatch):
    _install(tmp_path, allow_background_interaction=True)
    monkeypatch.setattr(agent_orchestrator.ai_core, "chat",
                        Mock(side_effect=[_plan(("desktop.click", {"query": "OK"})), _plan(), "done"]))
    result = agent_orchestrator.run("click OK", max_steps=3, workflow_scope="owner:test2")
    assert result["steps"][0]["status"] == "success" and result["steps"][0]["tool_id"] == "desktop.click"
    monkeypatch.setenv("ORACLE_RUNTIME_MODE", "cloud")
    blocked = agent_orchestrator._execute_step(
        {"tool_id": "desktop.click", "input": "{}", "tool": {"name": "desktop.click"}}, task="t", memory_scope=None)
    assert blocked["status"] == "blocked"


def test_remote_dispatch_of_desktop_tools_stays_disabled():
    assert not any(t.startswith("desktop.") for t in cloud_agent.REMOTE_TOOLS)
    assert mac_intelligence.authorize_remote_action("desktop.click", {"query": "x"}) == {
        "allowed": False, "reason": "remote_tool_not_enabled"}
    assert cloud_agent._execute({"tool_id": "desktop.click", "input": {}})["status"] == "blocked"


def test_policy_file_validation_for_peekaboo_keys(tmp_path):
    path = tmp_path / "policy.json"
    for bad in ({"peekaboo_enabled": "yes"}, {"allow_foreground_interaction": 1}, {"peekaboo_executable": 7},
                {"peekaboo_request_timeout_seconds": 0}, {"peekaboo_request_timeout_seconds": True}):
        path.write_text(json.dumps({"version": 1, **bad}))
        assert mac_intelligence.get_peekaboo_status() == {"status": "invalid_policy"}
        assert local_tools.execute("desktop.click", {"query": "x"})["reason"] == "invalid_local_policy"
    path.unlink()
    status = mac_intelligence.get_peekaboo_status()
    assert status["status"] == "disabled" and status["external_ai_image_analysis"] is False
    assert status["foreground_interaction"] is False
    assert json.loads(local_tools.execute("desktop.mcp_status", {})["result"])["status"] == "disabled"
    assert not (tmp_path / "calls.jsonl").exists()


def test_json_schema_subset_validator():
    schema = {"type": "object", "required": ["a"], "properties": {
        "a": {"type": "integer", "minimum": 1}, "b": {"oneOf": [{"type": "string", "enum": ["x"]}, {"type": "boolean"}]}}}
    peekaboo_mcp.validate_json_schema({"a": 1, "b": True}, schema)
    for bad in ({"a": True}, {"a": 1.5}, {"a": 1, "b": "y"}, {"a": 1, "c": 1}, {}):
        with pytest.raises(PeekabooValidationError):
            peekaboo_mcp.validate_json_schema(bad, schema)
