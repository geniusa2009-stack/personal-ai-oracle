"""Tests for the unified desktop runtime (router, gate, providers, ledger, cloud). No real Mac is touched:
providers are in-memory mocks or fake child processes, and every database/journal lives in tmp_path."""
from __future__ import annotations

import json
import sys
import textwrap
import threading
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

import agent_orchestrator
import cloud_agent
import cloud_control
import database as db
import desktop_gate
import desktop_router
import execution_policy
import local_tools
import mac_intelligence
import peekaboo_mcp
import workflow_ledger
from desktop_provider import DesktopProvider, Observation, ProviderError, ProviderUnavailable

SCOPE = "user:oracle-owner"


@pytest.fixture(autouse=True)
def _isolated(monkeypatch, tmp_path):
    monkeypatch.setenv("ORACLE_MAC_INTELLIGENCE_POLICY_FILE", str(tmp_path / "policy.json"))
    monkeypatch.setenv("ORACLE_PEEKABOO_JOURNAL_DIR", str(tmp_path / "journal"))
    monkeypatch.setenv("ORACLE_AUDIT_DIR", str(tmp_path / "audit"))
    monkeypatch.setenv("ORACLE_RUNTIME_MODE", "local")
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "ledger.db"))
    yield
    desktop_router.ROUTER = desktop_router.DesktopRouter()
    peekaboo_mcp.shutdown()


def policy(tmp_path, **kw):
    base = {"version": 1, "macwork_enabled": True, "peekaboo_enabled": True, "open_computer_use_enabled": True,
            "allow_screen_capture": True, "owner_full_access": True}
    (tmp_path / "policy.json").write_text(json.dumps({**base, **kw}), encoding="utf-8")


class Fake(DesktopProvider):
    """In-memory desktop: a Finder-like or Terminal-like app with buttons, text and a modal."""

    def __init__(self, name, *, app="Notes", bundle="com.apple.Notes", elements=None, modal="", caps=None,
                 healthy=True, fail=None, focused=None):
        self.name, self.app, self.bundle, self.modal = name, app, bundle, modal
        self.elements = elements if elements is not None else {
            "e1": {"ref": "e1", "role": "AXButton", "label": "Save", "ident": "save"},
            "e2": {"ref": "e2", "role": "AXButton", "label": "Delete", "ident": "del"},
            "e3": {"ref": "e3", "role": "AXButton", "label": "Details", "ident": "info", "help": "Moves item to the Trash"},
            "e4": {"ref": "e4", "role": "AXButton", "label": "OK", "ident": "ok"}}
        self.caps = caps or desktop_router_all()
        self.healthy, self.fail, self.focused = healthy, fail, focused
        self.executed, self.version = [], 0
        self.mutate_state = True

    def capabilities(self):
        return frozenset(self.caps)

    def health(self):
        return {"available": self.healthy, "detail": "ok" if self.healthy else "down"}

    def observe(self, app=None, window=None, *, max_nodes=400):
        els = [dict(e) for e in self.elements.values()]
        return Observation(self.name, self.app, self.bundle, "Main", f"{self.app} v{self.version}", els, None,
                           self.modal, str(self.version))

    def resolve_target(self, app, target):
        return self.elements.get(str(target))

    def focused_text(self, app):
        return self.focused

    def execute(self, verb, args):
        if self.fail:
            raise self.fail
        self.executed.append((verb, dict(args)))
        if self.mutate_state and verb not in {"list_apps", "list_windows", "screenshot", "read_clipboard"}:
            self.version += 1
        return {"ok": True}


def desktop_router_all():
    from desktop_provider import ALL_VERBS
    return set(ALL_VERBS)


def router(*providers):
    r = desktop_router.DesktopRouter({p.name: p for p in providers})
    desktop_router.set_router(r)
    return r


def approve(result):
    assert result.status == "awaiting_approval", result.to_dict()
    assert execution_policy.decide_approval(result.extra["approval_id"], scope=SCOPE, approve=True)


# ---------------------------------------------------------------- success / verification / stale refs
def test_observe_then_click_is_verified_from_state_change(tmp_path):
    policy(tmp_path)
    mw = Fake("macwork")
    r = router(mw)
    assert r.execute("observe", {"app": "Notes"}).status == "success"
    res = r.execute("click", {"target": "e1", "app": "Notes"})
    assert res.status == "success" and res.verified is True
    assert res.provider == "macwork" and res.app == "Notes" and res.target["label"] == "Save"
    assert res.before["digest"] != res.after["digest"] and res.operation_id and res.duration_seconds >= 0
    assert mw.executed == [("click", {"target": "e1", "app": "Notes"})]


def test_input_sent_without_state_change_is_unverified_not_success(tmp_path):
    policy(tmp_path)
    mw = Fake("macwork")
    mw.mutate_state = False
    r = router(mw)
    r.execute("observe", {"app": "Notes"})
    assert r.execute("click", {"target": "e1"}).status == "unverified"


def test_stale_element_refs_are_rejected_after_any_mutation(tmp_path):
    policy(tmp_path)
    mw = Fake("macwork")
    r = router(mw)
    r.execute("observe", {"app": "Notes"})
    assert r.execute("click", {"target": "e1"}).status == "success"
    stale = r.execute("click", {"target": "e1"})
    assert stale.status == "error" and stale.reason == "stale_element_reference"
    assert len(mw.executed) == 1
    r.execute("observe", {"app": "Notes"})
    assert r.execute("click", {"target": "e1"}).status == "success"


def test_unknown_verbs_and_arguments_are_rejected(tmp_path):
    policy(tmp_path)
    r = router(Fake("macwork"))
    assert r.execute("format_disk", {}).status == "error"
    assert "not permitted" in r.execute("click", {"x": 1, "y": 1, "shell": "x"}).error
    assert "requires" in r.execute("click", {}).error or "needs" in r.execute("click", {}).error


# ---------------------------------------------------------------- policy
def test_provider_disabled_and_missing_grants_block_before_any_provider_call(tmp_path):
    mw = Fake("macwork")
    r = router(mw)
    policy(tmp_path, macwork_enabled=False, owner_full_access=False)
    assert r.execute("press_key", {"combo": "cmd+n"}).status == "blocked"
    policy(tmp_path, owner_full_access=False)  # enabled but no interaction grant
    res = r.execute("press_key", {"combo": "cmd+n"})
    assert res.status == "blocked" and res.reason == "background_interaction_not_granted"
    assert mw.executed == []
    policy(tmp_path, owner_full_access=False, allow_background_interaction=True)
    assert r.execute("press_key", {"combo": "cmd+n"}).status in {"success", "unverified"}


def test_owner_full_access_covers_clipboard_script_window_dialog_but_not_deletion(tmp_path):
    policy(tmp_path)
    mw = Fake("macwork", caps={"write_clipboard", "run_applescript", "observe", "trash_path", "quit_app"})
    pb = Fake("peekaboo", caps={"window_op", "dialog_op", "space_op", "dock_op", "menu_click"})
    r = router(mw, pb)
    assert r.execute("write_clipboard", {"text": "hi"}).status in {"success", "unverified"}
    assert r.execute("run_applescript", {"source": 'tell app "Notes" to activate'}).status in {"success", "unverified"}
    assert r.execute("window_op", {"action": "move", "app": "Notes", "x": 1, "y": 1}).status in {"success", "unverified"}
    assert r.execute("space_op", {"action": "list"}).status == "success"
    res = r.execute("trash_path", {"path": str(tmp_path / "x")})
    assert res.status == "awaiting_approval" and ("trash_path", {"path": str(tmp_path / "x")}) not in mw.executed


def test_without_owner_full_access_clipboard_and_scripts_need_their_own_grants(tmp_path):
    policy(tmp_path, owner_full_access=False, allow_background_interaction=True)
    mw = Fake("macwork")
    r = router(mw)
    assert r.execute("write_clipboard", {"text": "x"}).reason == "clipboard_access_not_granted"
    assert r.execute("run_applescript", {"source": "beep"}).reason == "script_execution_not_granted"
    assert mw.executed == []


# ---------------------------------------------------------------- deletion gate on every path
DELETING = [
    ("trash_path", {"path": "/tmp/x"}, {}),
    ("run_applescript", {"source": 'tell application "Finder" to delete file "x"'}, {}),
    ("run_applescript", {"source": 'do shell script "rm -rf ~/x"'}, {}),
    ("run_applescript", {"source": 'do shell script (some_var)'}, {}),
    ("press_key", {"combo": "cmd+backspace"}, {}),
    ("press_key", {"combo": "cmd+shift+delete"}, {}),
    ("press_key", {"combo": "delete"}, {"app": "Finder", "bundle": "com.apple.finder"}),
    ("type_text", {"text": "rm -rf ~/Documents\n"}, {"app": "Terminal", "bundle": "com.apple.Terminal"}),
    ("type_text", {"text": "find . -delete"}, {"app": "iTerm2", "bundle": "com.googlecode.iterm2"}),
    ("press_key", {"combo": "return"}, {"app": "Terminal", "bundle": "com.apple.Terminal", "focused": "rm -rf x"}),
    ("press_key", {"combo": "return"}, {"app": "Terminal", "bundle": "com.apple.Terminal", "focused": None}),
    ("click", {"target": "e2"}, {}),                       # label "Delete"
    ("click", {"target": "e3"}, {}),                       # innocuous label, help says Trash
    ("menu_click", {"app": "Finder", "path": "File > Move to Trash"}, {}),
    ("drag", {"x1": 1, "y1": 1, "x2": 2, "y2": 2, "to": "Trash"}, {}),
]


@pytest.mark.parametrize("verb,args,extra", DELETING)
def test_every_deleting_path_blocks_until_exact_owner_approval(tmp_path, verb, args, extra):
    policy(tmp_path)
    mw = Fake("macwork", app=extra.get("app", "Notes"), bundle=extra.get("bundle", "com.apple.Notes"),
              focused=extra.get("focused"))
    pb = Fake("peekaboo", app=extra.get("app", "Notes"), bundle=extra.get("bundle", "com.apple.Notes"))
    r = router(mw, pb)
    r.execute("observe", {"app": "Notes"})
    res = r.execute(verb, dict(args))
    assert res.status == "awaiting_approval" and res.reason == "explicit_approval_required", res.to_dict()
    assert res.extra["approval_id"] and mw.executed == [] and pb.executed == []
    assert not peekaboo_mcp.list_uncertain_operations()
    # approval is one-time and bound to this exact operation
    assert execution_policy.decide_approval(res.extra["approval_id"], scope=SCOPE, approve=True)
    r.execute("observe", {"app": "Notes"})
    go = r.execute(verb, dict(args))
    assert go.status in {"success", "unverified"}, go.to_dict()
    assert len(mw.executed) + len(pb.executed) == 1
    r.execute("observe", {"app": "Notes"})
    again = r.execute(verb, dict(args))
    assert again.status == "awaiting_approval"            # consumed: not reusable


def test_approval_for_one_target_cannot_authorize_another(tmp_path):
    policy(tmp_path)
    mw = Fake("macwork", elements={
        "a": {"ref": "a", "role": "AXButton", "label": "Delete", "ident": "del-a"},
        "b": {"ref": "b", "role": "AXButton", "label": "Delete", "ident": "del-b"}})
    r = router(mw)
    r.execute("observe", {"app": "Notes"})
    approve(r.execute("click", {"target": "a"}))
    r.execute("observe", {"app": "Notes"})
    other = r.execute("click", {"target": "b"})
    assert other.status == "awaiting_approval" and mw.executed == []
    r.execute("observe", {"app": "Notes"})
    assert r.execute("click", {"target": "a"}).status in {"success", "unverified"}  # the approved one still works


def test_dialog_confirmation_with_innocent_button_label_is_gated_by_modal_text(tmp_path):
    policy(tmp_path)
    mw = Fake("macwork", modal="Are you sure you want to permanently delete 3 items? This cannot be undone.")
    r = router(mw)
    r.execute("observe", {"app": "Notes"})
    res = r.execute("click", {"target": "e4"})            # button is just "OK"
    assert res.status == "awaiting_approval" and "dialog_confirms_deletion" in res.extra["gate_reasons"]
    mw.modal = "Are you sure you want to permanently delete 3 items?"
    r.execute("observe", {"app": "Notes"})
    mw.elements["e5"] = {"ref": "e5", "role": "AXButton", "label": "Cancel", "ident": "cancel"}
    r.execute("observe", {"app": "Notes"})
    assert r.execute("click", {"target": "e5"}).status in {"success", "unverified"}  # cancelling is safe


def test_safe_operations_are_not_gated(tmp_path):
    policy(tmp_path)
    mw = Fake("macwork", app="Terminal", bundle="com.apple.Terminal", focused="ls -la")
    r = router(mw)
    r.execute("observe", {"app": "Terminal"})
    assert r.execute("type_text", {"text": "ls -la"}).status in {"success", "unverified"}
    assert r.execute("press_key", {"combo": "return"}).status in {"success", "unverified"}


def test_deletion_not_runnable_by_removing_policy_grants_or_providers(tmp_path):
    policy(tmp_path, allow_destructive_operations=True, allow_background_interaction=True)
    pb = Fake("peekaboo")
    r = router(pb)
    res = r.execute("menu_click", {"app": "Finder", "path": "File > Move to Trash"})
    assert res.status == "awaiting_approval" and pb.executed == []


def test_gate_unit_assessments():
    a = desktop_gate.assess("click", {"target": "x"}, target={"role": "AXButton", "label": "Remove", "ident": ""})
    assert a.destructive and "target_label_deletes" in a.reasons
    assert not desktop_gate.assess("click", {"target": "x"}, target={"role": "AXButton", "label": "Save"}).destructive
    assert desktop_gate.assess("run_applescript", {"source": "tell app \"Finder\" to delete x"}).destructive
    assert not desktop_gate.assess("run_applescript", {"source": 'tell app "Notes" to activate'}).destructive
    assert desktop_gate.script_may_delete('do shell script "rm x"')
    assert not desktop_gate.script_may_delete('do shell script "ls"')
    d1 = desktop_gate.assess("click", {"target": "1", "snapshot": "s1"}, target={"label": "Delete"}).descriptor
    d2 = desktop_gate.assess("click", {"target": "1", "snapshot": "s2"}, target={"label": "Delete"}).descriptor
    d3 = desktop_gate.assess("click", {"target": "2"}, target={"label": "Delete"}).descriptor
    assert d1["args_sha256"] == d2["args_sha256"] != d3["args_sha256"]


# ---------------------------------------------------------------- uncertain outcomes / recovery
def test_timeout_after_dispatch_is_uncertain_blocks_mutations_never_replays_and_reconciles(tmp_path):
    policy(tmp_path)
    mw = Fake("macwork", fail=ProviderError("timeout", "slow", sent=True))
    pb = Fake("peekaboo")
    r = router(mw, pb)
    res = r.execute("press_key", {"combo": "cmd+n"})
    assert res.status == "uncertain" and res.uncertain and res.extra["recovery_required"]
    assert pb.executed == []                                   # no fallback / replay after an uncertain mutation
    blocked = r.execute("press_key", {"combo": "cmd+t"})
    assert blocked.status == "blocked" and blocked.reason == "uncertain_operation_requires_recovery"
    assert r.execute("observe", {"app": "Notes"}).status == "success"      # reads still work
    ops = peekaboo_mcp.list_uncertain_operations()
    assert [o["op_id"] for o in ops] == [res.operation_id]
    r.reconcile(res.operation_id, "verified_not_applied", "checked screen")
    assert peekaboo_mcp.list_uncertain_operations() == []
    mw.fail = None
    assert r.execute("press_key", {"combo": "cmd+t"}).status in {"success", "unverified"}


def test_unexpected_exception_after_dispatch_is_uncertain(tmp_path):
    policy(tmp_path)
    r = router(Fake("macwork", fail=RuntimeError("boom")))
    assert r.execute("press_key", {"combo": "cmd+n"}).status == "uncertain"


def test_uncertain_state_survives_a_restart_of_the_runtime(tmp_path):
    policy(tmp_path)
    router(Fake("macwork", fail=ProviderError("timeout", sent=True))).execute("press_key", {"combo": "cmd+n"})
    fresh = router(Fake("macwork"))               # new router object, same on-disk journal
    assert fresh.execute("press_key", {"combo": "cmd+t"}).reason == "uncertain_operation_requires_recovery"


def test_reconcile_updates_the_workflow_ledger_step(tmp_path):
    policy(tmp_path)
    scope = "owner:t"
    wf = workflow_ledger.start_run(scope, "task", 3)
    r = router(Fake("macwork", fail=ProviderError("timeout", sent=True)))
    workflow_ledger.begin_step(scope, wf, 0, "desktop.act", {"verb": "press_key"})
    with peekaboo_mcp.correlation_context(wf, 0, scope):
        res = r.execute("press_key", {"combo": "cmd+n"})
    workflow_ledger.complete_step(scope, wf, 0, {"status": "uncertain", "operation_id": res.operation_id}, duration_ms=5)
    assert workflow_ledger.list_steps(scope, wf)[0]["status"] == "uncertain"
    out = r.reconcile(res.operation_id, "verified_applied", scope=scope)
    assert out["ledger_updated"] is True
    assert workflow_ledger.list_steps(scope, wf)[0]["status"] == "reconciled_applied"
    assert workflow_ledger.reconcile_step(scope, wf, 0, "abandoned") is False   # only an uncertain step can be reconciled
    assert peekaboo_mcp.list_uncertain_operations() == []


# ---------------------------------------------------------------- selection / fallback / lease
def test_selection_prefers_native_ax_then_visual_and_falls_back_when_unhealthy(tmp_path):
    policy(tmp_path)
    mw, pb, oc = Fake("macwork"), Fake("peekaboo"), Fake("open_computer_use")
    r = router(mw, pb, oc)
    assert r.execute("observe", {"app": "Notes"}).provider == "macwork"
    assert r.execute("observe", {"app": "Notes", "mode": "visual"}).provider == "peekaboo"
    assert r.execute("screenshot", {}).provider == "peekaboo"
    assert r.execute("menu_click", {"app": "Notes", "path": "File > New"}).provider == "peekaboo"
    mw.healthy = False
    r._health.clear()
    res = r.execute("observe", {"app": "Notes"})
    assert res.provider == "open_computer_use"
    assert r.status()["providers"]["macwork"]["health"]["available"] is False


def test_read_falls_back_on_provider_error_but_names_the_failure(tmp_path):
    policy(tmp_path)
    mw = Fake("macwork", fail=ProviderError("tool_error", "AX failure"))
    pb = Fake("peekaboo")
    r = router(mw, pb)
    res = r.execute("list_windows", {})
    assert res.status == "success" and res.provider == "peekaboo" and res.fallback_from == "macwork"


def test_unsent_mutation_failure_falls_back_but_sent_failure_does_not(tmp_path):
    policy(tmp_path)
    pb = Fake("peekaboo", fail=ProviderUnavailable("peekaboo vanished"))   # preferred for coordinates
    mw = Fake("macwork")
    r = router(mw, pb)
    res = r.execute("click", {"x": 5, "y": 5})
    assert res.status in {"success", "unverified"} and res.provider == "macwork" and res.fallback_from == "peekaboo"
    assert len(mw.executed) == 1 and pb.executed == []
    # once a request may have been sent, no other provider is tried
    pb.fail = ProviderError("timeout", sent=True)
    mw.executed.clear()
    assert r.execute("click", {"x": 5, "y": 5}).status == "uncertain" and mw.executed == []


def test_no_provider_supports_verb(tmp_path):
    policy(tmp_path)
    r = router(Fake("macwork", caps={"observe"}))
    assert r.execute("space_op", {"action": "list"}).reason == "no_provider"


def test_exclusive_lease_prevents_two_controllers(tmp_path, monkeypatch):
    policy(tmp_path)
    monkeypatch.setattr(desktop_router, "LEASE_TIMEOUT", 0.05)
    mw = Fake("macwork")
    r = router(mw)
    assert r.lease.acquire("other", "peekaboo", timeout=0.1)
    try:
        monkeypatch.setattr(r.lease, "acquire", lambda op, prov, timeout=0.05: desktop_router.DesktopLease.acquire(r.lease, op, prov, 0.05))
        res = r.execute("press_key", {"combo": "cmd+n"})
        assert res.status == "blocked" and res.reason == "desktop_busy" and mw.executed == []
    finally:
        r.lease.release()
    assert r.execute("press_key", {"combo": "cmd+n"}).status in {"success", "unverified"}


def test_concurrent_mutations_never_overlap(tmp_path):
    policy(tmp_path)
    active, peak, lock = [0], [0], threading.Lock()

    class Slow(Fake):
        def execute(self, verb, args):
            with lock:
                active[0] += 1
                peak[0] = max(peak[0], active[0])
            import time; time.sleep(0.05)
            with lock:
                active[0] -= 1
            return super().execute(verb, args)

    r = router(Slow("macwork"))
    ts = [threading.Thread(target=r.execute, args=("press_key", {"combo": "cmd+n"})) for _ in range(4)]
    [t.start() for t in ts]; [t.join() for t in ts]
    assert peak[0] == 1


# ---------------------------------------------------------------- tools, ledger, orchestrator, cloud
def test_local_tools_expose_unified_tools_and_route_to_router(tmp_path):
    policy(tmp_path)
    r = router(Fake("macwork"))
    ids = {t["tool_id"] for t in local_tools.available_tools()}
    assert {"desktop.status", "desktop.observe", "desktop.act"} <= ids
    status = json.loads(local_tools.execute("desktop.status", {})["result"])
    assert "macwork" in status["providers"]
    out = local_tools.execute("desktop.act", {"verb": "trash_path", "path": "/tmp/q"})
    assert out["status"] == "awaiting_approval" and out["approval_id"]


def test_orchestrator_records_desktop_step_and_awaiting_approval_in_ledger(tmp_path, monkeypatch):
    policy(tmp_path)
    router(Fake("macwork"))
    plan = json.dumps({"steps": [{"tool_id": "desktop.act", "input": json.dumps({"verb": "trash_path", "path": "/tmp/q"})}],
                       "clarifying_question": ""})
    monkeypatch.setattr(agent_orchestrator.ai_core, "chat", Mock(side_effect=[plan, "done", "done"]))
    result = agent_orchestrator.run("remove q", max_steps=2, workflow_scope="owner:t3")
    assert result["steps"][0]["status"] == "awaiting_approval"
    run = workflow_ledger.list_runs("owner:t3")[0]
    assert workflow_ledger.list_steps("owner:t3", run["workflow_id"])[0]["tool_id"] == "desktop.act"


def test_ledger_accepts_desktop_and_screen_ids(tmp_path):
    scope = "owner:l"
    wf = workflow_ledger.start_run(scope, "t", 3)
    workflow_ledger.begin_step(scope, wf, 0, "desktop.click", {"x": 1})
    workflow_ledger.begin_step(scope, wf, 1, "screen.inspect", {})
    assert [s["tool_id"] for s in workflow_ledger.list_steps(scope, wf)] == ["desktop.click", "screen.inspect"]
    with pytest.raises(Exception):
        workflow_ledger.reconcile_step(scope, wf, 0, "made_up")


def test_cloud_job_passes_local_gate_and_policy(tmp_path):
    policy(tmp_path)
    mw = Fake("macwork")
    router(mw)
    assert {"desktop.status", "desktop.observe", "desktop.act"} <= set(cloud_agent.REMOTE_TOOLS)
    assert {"desktop.status", "desktop.observe", "desktop.act"} <= set(cloud_control.ALLOWED_REMOTE_TOOLS)
    res = cloud_agent._execute({"tool_id": "desktop.act", "input": {"verb": "trash_path", "path": "/tmp/q"}})
    assert res["status"] == "awaiting_approval" and mw.executed == []
    # nothing enabled locally: cloud cannot override the Mac's policy
    policy(tmp_path, macwork_enabled=False, peekaboo_enabled=False, open_computer_use_enabled=False)
    desktop_router.set_router(desktop_router.DesktopRouter({"macwork": Fake("macwork")}))
    blocked = cloud_agent._execute({"tool_id": "desktop.act", "input": {"verb": "press_key", "combo": "cmd+n"}})
    assert blocked["status"] in {"blocked", "error"} and "executed" not in blocked


def test_cloud_outbox_maps_awaiting_approval_to_blocked(tmp_path, monkeypatch):
    posted = {}

    class S:
        def post(self, url, json=None, timeout=None):
            posted.update(json)
            return SimpleNamespace(raise_for_status=lambda: None)

    monkeypatch.setattr(cloud_agent, "_read_outbox", lambda: {"j1": {"state": "done", "lease_token": "t",
                                                                      "result": {"status": "awaiting_approval"}}})
    monkeypatch.setattr(cloud_agent, "_write_outbox", lambda o: None)
    cloud_agent._flush_outbox(S(), "http://x")
    assert posted["status"] == "blocked"


def test_remote_authorization_does_not_extend_to_raw_peekaboo_tools():
    assert mac_intelligence.authorize_remote_action("desktop.act", {})["allowed"]
    assert not mac_intelligence.authorize_remote_action("desktop.click", {})["allowed"]
    assert desktop_router.REMOTE_TOOL_IDS >= {"desktop.act"}


# ---------------------------------------------------------------- provider adapters over fake child processes
FAKE_HELPER = textwrap.dedent('''
    import json, os, sys
    here = os.path.dirname(os.path.abspath(__file__))
    log = open(os.path.join(here, "helper.jsonl"), "a")
    mode = json.load(open(os.path.join(here, "helper_mode.json")))["mode"]
    for line in sys.stdin:
        m = json.loads(line); log.write(json.dumps(m) + "\\n"); log.flush()
        meth, p = m["method"], m.get("params", {})
        def ok(r): sys.stdout.write(json.dumps({"id": m["id"], "result": r}) + "\\n"); sys.stdout.flush()
        def err(c, t): sys.stdout.write(json.dumps({"id": m["id"], "error": {"code": c, "message": t}}) + "\\n"); sys.stdout.flush()
        if mode == "hang" and meth == "input.key": import time; time.sleep(60)
        if mode == "exit" and meth == "input.key": sys.exit(1)
        if meth == "ping": ok({"version": "0.2.0", "pid": 1, "ax_trusted": mode != "no_ax", "screen_capture": True,
                               "screen_locked": False, "secure_input": False, "methods": ["ping"]})
        elif meth == "apps.running": ok([{"pid": 7, "name": "Notes", "bundle_id": "com.apple.Notes"}])
        elif meth == "apps.frontmost": ok({"app": {"pid": 7, "name": "Notes", "bundle_id": "com.apple.Notes"}})
        elif meth == "ax.snapshot": ok({"gen": "g1", "pid": p["pid"], "truncated": False, "nodes": [
            {"ref": "r1", "role": "AXButton", "title": "Save", "enabled": True, "ident": "save"},
            {"ref": "r2", "role": "AXButton", "title": "Move to Trash", "enabled": True}]})
        elif meth == "ax.perform": ok({"performed": p["action"]})
        elif meth == "input.key": ok({"sent": p["combo"]})
        elif meth == "clipboard.read": ok({"has_text": True, "chars": 5} if "preview_chars" not in p else {"text": "hello"})
        elif meth == "file.trash": ok({"trashed": p["path"]})
        else: err("unknown_method", meth)
''')


def _helper(tmp_path, mode="normal"):
    script = tmp_path / "fake_helper.py"
    script.write_text(FAKE_HELPER, encoding="utf-8")
    (tmp_path / "helper_mode.json").write_text(json.dumps({"mode": mode}))
    exe = tmp_path / "macwork-helper"
    exe.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{script}" "$@"\n')
    exe.chmod(0o755)
    return str(exe)


def _helper_log(tmp_path):
    p = tmp_path / "helper.jsonl"
    return [json.loads(x) for x in p.read_text().splitlines()] if p.exists() else []


def test_macwork_provider_health_observe_and_actions(tmp_path):
    from macwork_provider import MacWorkProvider
    prov = MacWorkProvider(_helper(tmp_path))
    try:
        h = prov.health()
        assert h["available"] and h["permissions"]["accessibility"]
        obs = prov.observe("Notes")
        assert obs.app == "Notes" and [e["label"] for e in obs.elements] == ["Save", "Move to Trash"]
        assert prov.resolve_target("Notes", "r2")["label"] == "Move to Trash"
        assert prov.execute("click", {"target": "r1"}) == {"performed": "AXPress"}
        assert prov.execute("press_key", {"combo": "cmd+n"}) == {"sent": "cmd+n"}
        assert "text" not in prov.execute("read_clipboard", {})        # helper default hides contents
    finally:
        prov.close()


def test_macwork_provider_reports_missing_accessibility_permission_truthfully(tmp_path):
    from macwork_provider import MacWorkProvider
    prov = MacWorkProvider(_helper(tmp_path, "no_ax"))
    try:
        h = prov.health()
        assert h["available"] is False and "Accessibility" in h["detail"]
    finally:
        prov.close()


def test_macwork_timeout_is_a_sent_error_and_router_marks_uncertain(tmp_path):
    from macwork_provider import MacWorkProvider
    policy(tmp_path, macwork_enabled=True)
    prov = MacWorkProvider(_helper(tmp_path, "hang"), timeout=30)
    prov.rpc.start()          # starting the helper may take seconds; only the action gets the short limit
    prov.rpc.timeout = 1
    r = router(prov)
    res = r.execute("press_key", {"combo": "cmd+n"})
    assert res.status == "uncertain" and not [c for c in _helper_log(tmp_path) if c["method"] == "input.key"][1:]
    assert r.execute("press_key", {"combo": "cmd+n"}).status == "blocked"
    prov.close()


def test_macwork_end_to_end_trash_button_is_gated_through_real_adapter(tmp_path):
    from macwork_provider import MacWorkProvider
    policy(tmp_path)
    prov = MacWorkProvider(_helper(tmp_path))
    r = router(prov)
    r.execute("observe", {"app": "Notes"})
    res = r.execute("click", {"target": "r2", "app": "Notes"})
    assert res.status == "awaiting_approval"
    assert not [c for c in _helper_log(tmp_path) if c["method"] == "ax.perform"]
    res = r.execute("trash_path", {"path": str(tmp_path / "f")})
    assert res.status == "awaiting_approval" and not [c for c in _helper_log(tmp_path) if c["method"] == "file.trash"]
    prov.close()


def test_macwork_helper_environment_has_no_secrets(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-secret")
    env = peekaboo_mcp.build_minimal_env()
    assert "OPENAI_API_KEY" not in env


FAKE_OCU = textwrap.dedent('''
    import json, os, sys
    here = os.path.dirname(os.path.abspath(__file__))
    log = open(os.path.join(here, "ocu.jsonl"), "a")
    def send(o): sys.stdout.write(json.dumps(o) + "\\n"); sys.stdout.flush()
    S = {"type": "string"}
    names = ["get_app_state", "list_apps", "list_windows", "get_window", "get_window_state", "capture_display", "click", "drag",
             "press_key", "scroll", "set_value", "type_text", "perform_secondary_action", "launch_app", "activate_window"]
    props = {"app": S, "element_index": S, "x": {"type": "number"}, "y": {"type": "number"}, "click_count": {"type": "integer"},
             "key": S, "text": S, "value": S, "action": S, "mouse_button": S, "max_tree_nodes": {"type": "integer"}}
    for line in sys.stdin:
        m = json.loads(line); log.write(json.dumps(m) + "\\n"); log.flush()
        if m.get("method") == "initialize":
            send({"jsonrpc": "2.0", "id": m["id"], "result": {"protocolVersion": "2025-03-26", "capabilities": {"tools": {}},
                  "serverInfo": {"name": "open-computer-use", "version": "1.3.0"}}})
        elif m.get("method") == "tools/list":
            send({"jsonrpc": "2.0", "id": m["id"], "result": {"tools": [{"name": n, "inputSchema": {"type": "object", "properties": props}} for n in names]}})
        elif m.get("method") == "tools/call":
            send({"jsonrpc": "2.0", "id": m["id"], "result": {"content": [{"type": "text", "text": "ok " + m["params"]["name"]}]}})
''')


def test_open_computer_use_provider_over_real_mcp_framing(tmp_path):
    from open_computer_use_provider import OpenComputerUseProvider
    (tmp_path / "fake_ocu.py").write_text(FAKE_OCU)
    exe = tmp_path / "open-computer-use"
    exe.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{tmp_path / "fake_ocu.py"}" "$@"\n')
    exe.chmod(0o755)
    prov = OpenComputerUseProvider(str(exe), timeout=5)
    try:
        assert prov.health()["available"]
        assert "ok get_app_state" in prov.observe("Notes").text
        assert prov.execute("press_key", {"combo": "cmd+n"})["text"] == "ok press_key"
        assert prov.execute("click", {"x": 3, "y": 4})["text"] == "ok click"
        with pytest.raises(Exception):
            prov.execute("click", {"x": 1, "y": 1, "bogus": 1}) if False else prov.execute("run_applescript", {"source": "x"})
        calls = [json.loads(x) for x in (tmp_path / "ocu.jsonl").read_text().splitlines()]
        assert any(c.get("method") == "tools/call" and c["params"]["name"] == "click" for c in calls)
    finally:
        prov.close()


def test_open_computer_use_rejects_unexpected_server_identity(tmp_path):
    from open_computer_use_provider import OpenComputerUseProvider
    (tmp_path / "fake_ocu.py").write_text(FAKE_OCU.replace('"open-computer-use"', '"imposter"'))
    exe = tmp_path / "open-computer-use"
    exe.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{tmp_path / "fake_ocu.py"}" "$@"\n')
    exe.chmod(0o755)
    prov = OpenComputerUseProvider(str(exe), timeout=5)
    try:
        assert prov.health()["available"] is False
    finally:
        prov.close()


def test_loader_builds_only_providers_the_owner_enabled(tmp_path):
    exe = _helper(tmp_path)
    policy(tmp_path, macwork_helper_executable=exe, peekaboo_enabled=False, open_computer_use_enabled=False)
    provs = desktop_router.load_providers_from_policy()
    assert list(provs) == ["macwork"]
    for p in provs.values():
        p.close()
    policy(tmp_path, macwork_enabled=False, peekaboo_enabled=False, open_computer_use_enabled=False)
    assert desktop_router.load_providers_from_policy() == {}


def test_policy_validation_for_new_provider_keys(tmp_path):
    (tmp_path / "policy.json").write_text(json.dumps({"version": 1, "macwork_enabled": "yes"}))
    assert mac_intelligence.authorize_desktop_action(SimpleNamespace(provider="macwork"))["reason"] == "invalid_local_policy"
    (tmp_path / "policy.json").write_text(json.dumps({"version": 1, "macwork_helper_executable": 7}))
    assert mac_intelligence.authorize_desktop_action(SimpleNamespace(provider="macwork"))["reason"] == "invalid_local_policy"
    from macwork_provider import MacWorkProvider
    with pytest.raises(peekaboo_mcp.PeekabooConfigurationError):
        MacWorkProvider("relative/path")
