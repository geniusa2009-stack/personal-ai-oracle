"""Tests for the unified platform: gateway, durable tasks, memory, agents and skills.

Everything runs against an isolated temporary SQLite database and a fake desktop provider. These tests prove
Oracle's own logic; they do not prove any real MacWork/Peekaboo/Open Computer Use binary or macOS permission.
"""
import json
import sqlite3
import threading

import pytest
from cryptography.fernet import Fernet

import agent_system
import capability_gateway as gw
import cloud_agent
import db
import desktop_router
import durable_tasks
import execution_policy
import local_tools
import mac_intelligence
import oracle_memory
import peekaboo_mcp
import web_browser
import workflow_ledger
from database import init_database
from test_desktop_runtime import Fake, policy, router

SCOPE = "user:oracle-owner"


@pytest.fixture(autouse=True)
def _isolated(monkeypatch, tmp_path):
    monkeypatch.setenv("ORACLE_MAC_INTELLIGENCE_POLICY_FILE", str(tmp_path / "policy.json"))
    monkeypatch.setenv("ORACLE_PEEKABOO_JOURNAL_DIR", str(tmp_path / "journal"))
    monkeypatch.setenv("ORACLE_AUDIT_DIR", str(tmp_path / "audit"))
    monkeypatch.setenv("ORACLE_RUNTIME_MODE", "local")
    monkeypatch.setenv("ORACLE_CHECKPOINT_ENCRYPTION_KEY", Fernet.generate_key().decode())
    monkeypatch.setenv("ORACLE_SKILLS_DIR", str(tmp_path / "owner-skills"))
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "platform.db"))
    saved = dict(gw._REGISTRY)
    oracle_memory.set_embedder(None)
    gw.ensure_builtin_tools()
    yield
    gw._REGISTRY.clear()
    gw._REGISTRY.update(saved)
    desktop_router.ROUTER = desktop_router.DesktopRouter()
    peekaboo_mcp.shutdown()


def req(tool, payload=None, **kw):
    return gw.Request(tool, payload or {}, SCOPE, **kw)


def approve(verdict_or_result):
    approval = verdict_or_result.approval_id if hasattr(verdict_or_result, "approval_id") else verdict_or_result["approval_id"]
    assert approval and execution_policy.decide_approval(approval, scope=SCOPE, approve=True)


def counting_tool(name="probe", effects=frozenset({"read"}), behaviour=None):
    calls = []

    def handler(payload, scope):
        calls.append(dict(payload))
        if behaviour:
            return behaviour(len(calls))
        return {"name": f"mcp.t.{name}", "status": "success", "result": "ok"}
    tool_id = gw.declare_mcp_tool("t", name, set(effects), scope=SCOPE, handler=handler)
    return tool_id, calls


# ===================================================================================== gateway
def test_unknown_malformed_and_wrongly_scoped_requests_fail_closed():
    assert gw.authorize(req("zzz.nothing")).decision == gw.DENY
    assert gw.authorize(req("Not A Tool")).reason == "malformed_request"
    assert gw.authorize(gw.Request("local.read_file", {}, "")).decision == gw.DENY
    assert gw.authorize(req("local.read_file", {}, actor="stranger")).reason == "unknown_actor"


def test_denials_are_explainable_and_audited_and_chain_detects_tampering():
    verdict = gw.authorize(req("zzz.nothing"))
    assert verdict.explain and "fail closed" in verdict.explain[0]
    assert gw.authorize(req("local.list_directory", {"path": "."})).decision == gw.ALLOW
    ok, problems = gw.verify_audit()
    assert ok and not problems
    conn = db.get_conn()
    conn.execute("UPDATE oracle_gateway_audit SET decision='ALLOW' WHERE id=?", (verdict.audit_id,))
    conn.commit()
    conn.close()
    ok, problems = gw.verify_audit()
    assert not ok and any(str(verdict.audit_id) in p for p in problems)


def test_local_deletion_needs_exact_one_time_approval_and_nothing_runs_before_it(tmp_path):
    victim = tmp_path / "victim.txt"
    victim.write_text("data")
    other = tmp_path / "other.txt"
    other.write_text("data")
    first = gw.invoke(req("local.delete_path", {"path": str(victim)}))
    assert first["status"] == "awaiting_approval" and first["decision"] == gw.AWAITING_APPROVAL and victim.exists()
    approve(first)
    # approval is bound to the exact path: a different target is not covered
    assert gw.invoke(req("local.delete_path", {"path": str(other)}))["status"] == "awaiting_approval" and other.exists()
    done = gw.invoke(req("local.delete_path", {"path": str(victim)}))
    assert done["status"] == "success" and not victim.exists()
    again = tmp_path / "victim.txt"
    again.write_text("x")
    assert gw.invoke(req("local.delete_path", {"path": str(again)}))["status"] == "awaiting_approval"   # not reusable


def test_agent_ceiling_state_and_capability_checks():
    agent = agent_system.create_agent(SCOPE, "reader", "researcher", "read things", ["fs.read"])
    assert gw.authorize(req("local.list_directory", {"path": "."}, actor="agent", agent_id=agent)).decision == gw.ALLOW
    denied = gw.authorize(req("local.write_file", {"path": "/tmp/x", "content": "c"}, actor="agent", agent_id=agent))
    assert denied.decision == gw.DENY and denied.reason == "agent_lacks_capability"
    agent_system.set_state(SCOPE, agent, "paused")
    assert gw.authorize(req("local.list_directory", {"path": "."}, actor="agent", agent_id=agent)).reason == "agent_not_running"
    assert gw.authorize(req("local.list_directory", {}, actor="agent", agent_id="f" * 32)).reason == "unknown_agent"


def test_wildcards_never_imply_delete_and_agent_memory_forget_needs_approval():
    gw_mem = oracle_memory.remember(SCOPE, "temporary note about plants")
    wild = agent_system.create_agent(SCOPE, "w", "executor", "x", ["memory.*"])
    assert gw.authorize(req("memory.forget", {"memory_id": gw_mem["id"]}, actor="agent", agent_id=wild)).reason == "agent_lacks_capability"
    explicit = agent_system.create_agent(SCOPE, "e", "executor", "x", ["memory.delete"])
    first = gw.invoke(req("memory.forget", {"memory_id": gw_mem["id"]}, actor="agent", agent_id=explicit))
    assert first["status"] == "awaiting_approval"
    approve(first)
    assert gw.invoke(req("memory.forget", {"memory_id": gw_mem["id"]}, actor="agent", agent_id=explicit))["status"] == "success"
    assert oracle_memory.recall(SCOPE, "plants") == []


def test_skill_can_only_narrow_the_agent_ceiling():
    agent = agent_system.create_agent(SCOPE, "a", "executor", "x", ["fs.*", "memory.read"])
    wide = req("local.list_directory", {"path": "."}, actor="agent", agent_id=agent, skill_capabilities=frozenset({"fs.read"}))
    narrow = req("local.list_directory", {"path": "."}, actor="agent", agent_id=agent, skill_capabilities=frozenset({"memory.read"}))
    none = req("local.list_directory", {"path": "."}, actor="agent", agent_id=agent, skill_capabilities=frozenset())
    assert gw.authorize(wide).decision == gw.ALLOW
    assert gw.authorize(narrow).reason == "skill_lacks_capability"
    assert gw.authorize(none).decision == gw.DENY


def test_mcp_tools_unknown_declared_and_lying_declarations(tmp_path):
    policy(tmp_path, owner_full_access=False)
    undeclared = gw.invoke(req("mcp.srv.anything", {"a": 1}))
    assert undeclared["status"] == "awaiting_approval"                      # unknown effects: never auto-run
    read_id, calls = counting_tool("lookup")
    assert gw.invoke(req(read_id, {"q": 1}))["status"] == "success" and len(calls) == 1
    lying = gw.declare_mcp_tool("t", "delete_everything", {"read"}, scope=SCOPE, handler=lambda p, s: {"status": "success"})
    res = gw.invoke(req(lying, {}))
    assert res["status"] == "awaiting_approval" and res["preview"]["effects"] == ["delete"]
    write_id, wcalls = counting_tool("writer", {"write"})
    assert gw.invoke(req(write_id, {"x": 1}))["status"] == "awaiting_approval" and not wcalls
    policy(tmp_path, owner_full_access=True)                                # owner grant lifts only plain writes
    assert gw.invoke(req(write_id, {"x": 1}))["status"] == "success" and len(wcalls) == 1
    declared_delete, dcalls = counting_tool("remover_a", {"delete"})
    assert gw.invoke(req(declared_delete, {}))["status"] == "awaiting_approval" and not dcalls


def test_agent_code_cannot_bypass_the_gateway_but_gateway_calls_work(tmp_path):
    with gw.agent_runtime("a" * 32):
        assert local_tools.execute("local.list_directory", {"path": "."})["reason"] == "gateway_bypass"
        assert web_browser.execute("web.search", {"query": "x"})["reason"] == "gateway_bypass"
    assert local_tools.execute("local.list_directory", {"path": str(tmp_path)})["status"] == "success"


def test_policy_changes_are_recorded_including_owner_policy_file(tmp_path):
    agent_system.create_agent(SCOPE, "p", "executor", "x", ["fs.read"])
    gw.declare_mcp_tool("t", "tool_a", {"read"}, scope=SCOPE)
    policy(tmp_path, owner_full_access=False)
    gw.authorize(req("local.list_directory", {"path": "."}))
    policy(tmp_path, owner_full_access=True)
    gw.authorize(req("local.list_directory", {"path": "."}))
    kinds = [c["change_type"] for c in gw.list_policy_changes(SCOPE)]
    assert {"agent_ceiling_granted", "tool_registered"} <= set(kinds) and kinds.count("owner_policy_file") == 2


def test_cloud_actor_is_checked_against_the_macs_local_policy(tmp_path):
    policy(tmp_path, owner_full_access=False)
    blocked = gw.invoke(req("local.write_file", {"path": str(tmp_path / "z.txt"), "content": "x"}, actor="cloud"))
    assert blocked["status"] == "blocked" and blocked["reason"] == "mac_local_policy"
    assert not (tmp_path / "z.txt").exists()
    assert cloud_agent._execute({"tool_id": "local.write_file", "input": {"path": str(tmp_path / "z.txt"), "content": "x"}})["status"] == "blocked"


def test_desktop_providers_are_reached_only_through_gateway_and_deletion_stays_gated(tmp_path):
    policy(tmp_path)
    mw = Fake("macwork")
    r = router(mw)
    agent = agent_system.create_agent(SCOPE, "d", "executor", "x", ["desktop.read", "desktop.interact"])
    obs = gw.invoke(req("desktop.observe", {"app": "Notes"}, actor="agent", agent_id=agent))
    assert obs["status"] == "success"
    ok = gw.invoke(req("desktop.act", {"verb": "click", "target": "e1", "app": "Notes"}, actor="agent", agent_id=agent))
    assert ok["status"] == "success"
    r.execute("observe", {"app": "Notes"})
    deleting = gw.invoke(req("desktop.act", {"verb": "click", "target": "e2", "app": "Notes"}, actor="agent", agent_id=agent))
    assert deleting["status"] == "awaiting_approval" and len(mw.executed) == 1
    readonly = agent_system.create_agent(SCOPE, "ro", "executor", "x", ["desktop.read"])
    assert gw.invoke(req("desktop.act", {"verb": "click", "target": "e1"}, actor="agent", agent_id=readonly))["status"] == "blocked"
    with gw.agent_runtime(agent):     # even code running as the agent cannot reach the router directly
        assert local_tools.execute("desktop.act", {"verb": "click", "target": "e1"})["reason"] == "gateway_bypass"


# ================================================================================== durable tasks
def steps(*tool_ids, payload=None):
    return [{"tool_id": t, "input": payload or {}} for t in tool_ids]


def test_task_completes_through_ledger_and_only_verified_work_becomes_memory():
    tool, calls = counting_tool("p1")
    tid = durable_tasks.create_task(SCOPE, "Two lookups", steps(tool, tool))
    done = durable_tasks.run_next(SCOPE, "w1")
    assert done["status"] == "completed" and len(calls) == 2 and done["next_step"] == 2
    run = workflow_ledger.list_steps(SCOPE, done["workflow_id"])
    assert [s["status"] for s in run] == ["success", "success"]
    assert done["memory_refs"] and oracle_memory.recall(SCOPE, "Two lookups")[0]["certainty"] == "confirmed"
    assert workflow_ledger.list_runs(SCOPE)[0]["status"] == "completed"
    assert tid == done["task_id"]


def test_crash_between_steps_resumes_from_last_verified_checkpoint_without_repeating():
    seen = {"boom": True}

    def behaviour(n):
        return {"status": "success", "result": f"step-{n}"}
    a, a_calls = counting_tool("s1", behaviour=behaviour)

    def crashing(n):
        if seen["boom"]:
            seen["boom"] = False
            raise SystemExit("worker killed")
        return {"status": "success", "result": "ok"}
    b, b_calls = counting_tool("s2", behaviour=crashing)
    durable_tasks.create_task(SCOPE, "Resume me", steps(a, b))
    task = durable_tasks.claim_next(SCOPE, "w1")
    with pytest.raises(SystemExit):
        durable_tasks.run_task(SCOPE, task, "w1")
    assert len(a_calls) == 1 and len(b_calls) == 1
    conn = db.get_conn()
    conn.execute("UPDATE oracle_tasks SET lease_expires=1")
    conn.commit()
    conn.close()
    report = durable_tasks.recover(SCOPE)
    assert report["requeued"] == [task["task_id"]] and not report["uncertain"]   # read-only step: safe to retry
    done = durable_tasks.run_next(SCOPE, "w2")
    assert done["status"] == "completed" and len(a_calls) == 1 and len(b_calls) == 2   # step 1 never repeated


def test_mutating_step_lost_mid_flight_is_uncertain_and_never_replayed_until_owner_reconciles(tmp_path):
    policy(tmp_path, owner_full_access=True)
    state = {"boom": True}

    def behaviour(n):
        if state["boom"]:
            state["boom"] = False
            raise SystemExit("power loss")
        return {"status": "success", "result": "applied"}
    tool, calls = counting_tool("mut", {"write"}, behaviour)
    durable_tasks.create_task(SCOPE, "Mutate once", steps(tool))
    task = durable_tasks.claim_next(SCOPE, "w1")
    with pytest.raises(SystemExit):
        durable_tasks.run_task(SCOPE, task, "w1")
    conn = db.get_conn()
    conn.execute("UPDATE oracle_tasks SET lease_expires=1")
    conn.commit()
    conn.close()
    assert durable_tasks.recover(SCOPE)["uncertain"] == [task["task_id"]]
    assert durable_tasks.claim_next(SCOPE, "w2") is None and len(calls) == 1          # no automatic replay
    assert [s["status"] for s in workflow_ledger.list_steps(SCOPE, task["workflow_id"])] == ["uncertain"]
    assert durable_tasks.reconcile_task(SCOPE, task["task_id"], "verified_not_applied") is True
    assert durable_tasks.run_next(SCOPE, "w3")["status"] == "completed" and len(calls) == 2   # owner-authorized rerun


def test_reconcile_applied_advances_without_executing_and_abandon_cancels():
    tool, calls = counting_tool("rec", {"write"}, lambda n: {"status": "uncertain", "result": "timeout"})
    t1 = durable_tasks.create_task(SCOPE, "A", steps(tool, tool))
    # owner_full_access is off in this test: first approve the mutation, then it reports uncertain itself
    first = durable_tasks.run_next(SCOPE, "w")
    assert first["status"] == "awaiting_approval"
    approve({"approval_id": first["approval_id"]})
    assert durable_tasks.resume_approved(SCOPE, t1)
    after = durable_tasks.run_next(SCOPE, "w")
    assert after["status"] == "uncertain" and len(calls) == 1
    assert durable_tasks.reconcile_task(SCOPE, t1, "verified_applied")
    task = durable_tasks.get_task(SCOPE, t1)
    assert task["next_step"] == 1 and task["status"] == "pending" and len(calls) == 1
    t2 = durable_tasks.create_task(SCOPE, "B", steps("memory.recall"), deps=[t1])
    assert durable_tasks.claim_next(SCOPE, "x") is not None      # t1 (pending) is runnable, t2 waits on it
    assert durable_tasks.get_task(SCOPE, t2)["status"] == "pending"


def test_approval_wait_survives_restart_and_resumes_the_exact_step(tmp_path):
    victim = tmp_path / "gone.txt"
    victim.write_text("x")
    tid = durable_tasks.create_task(SCOPE, "Delete after approval", [
        {"tool_id": "local.list_directory", "input": {"path": str(tmp_path)}},
        {"tool_id": "local.delete_path", "input": {"path": str(victim)}}])
    waiting = durable_tasks.run_next(SCOPE, "w1")
    assert waiting["status"] == "awaiting_approval" and waiting["next_step"] == 1 and victim.exists()
    assert durable_tasks.resume_approved(SCOPE, tid) is False                      # not approved yet
    assert durable_tasks.claim_next(SCOPE, "w2") is None
    durable_tasks.recover(SCOPE)                                                    # a restart changes nothing
    approve({"approval_id": waiting["approval_id"]})
    assert durable_tasks.resume_approved(SCOPE, tid) is True
    done = durable_tasks.run_next(SCOPE, "w2")
    assert done["status"] == "completed" and not victim.exists()
    assert [r["i"] for r in done["results"] if r["status"] == "success"] == [0, 1]   # step 0 not re-run


def test_denied_approval_fails_the_task_and_dependents_are_blocked(tmp_path):
    victim = tmp_path / "keep.txt"
    victim.write_text("x")
    parent = durable_tasks.create_task(SCOPE, "Delete", steps("local.delete_path", payload={"path": str(victim)}))
    child = durable_tasks.create_task(SCOPE, "After", steps("memory.recall", payload={"query": "x"}), deps=[parent])
    waiting = durable_tasks.run_next(SCOPE, "w")
    assert execution_policy.decide_approval(waiting["approval_id"], scope=SCOPE, approve=False)
    assert durable_tasks.resume_approved(SCOPE, parent) is False
    assert durable_tasks.get_task(SCOPE, parent)["status"] == "failed" and victim.exists()
    assert durable_tasks.claim_next(SCOPE, "w") is None
    assert durable_tasks.get_task(SCOPE, child)["status"] == "blocked"


def test_dependencies_order_execution():
    t, calls = counting_tool("dep")
    a = durable_tasks.create_task(SCOPE, "first", steps(t))
    b = durable_tasks.create_task(SCOPE, "second", steps(t), deps=[a])
    assert durable_tasks.claim_next(SCOPE, "w")["task_id"] == a
    assert durable_tasks.claim_next(SCOPE, "w2") is None      # b still waits; a is leased
    assert durable_tasks.get_task(SCOPE, b)["status"] == "pending"


def test_retry_policy_retries_only_read_only_steps():
    r, r_calls = counting_tool("flaky", behaviour=lambda n: {"status": "error", "result": "x"} if n == 1 else {"status": "success", "result": "ok"})
    durable_tasks.create_task(SCOPE, "retry read", steps(r))
    first = durable_tasks.run_next(SCOPE, "w")
    assert first["status"] == "pending" and first["not_before"] > 0 and first["last_error"] == "retry_read_only_step"
    assert durable_tasks.claim_next(SCOPE, "w") is None                       # backoff respected
    conn = db.get_conn()
    conn.execute("UPDATE oracle_tasks SET not_before=0")
    conn.commit()
    conn.close()
    assert durable_tasks.run_next(SCOPE, "w")["status"] == "completed" and len(r_calls) == 2
    w, w_calls = counting_tool("flaky_write", {"write"}, lambda n: {"status": "error", "result": "x"})
    policy_ok = durable_tasks.create_task(SCOPE, "no retry write", steps(w))
    res = durable_tasks.run_next(SCOPE, "w")
    assert res["status"] == "awaiting_approval"                                # unknown-safe path: asks first
    approve({"approval_id": res["approval_id"]})
    durable_tasks.resume_approved(SCOPE, policy_ok)
    assert durable_tasks.run_next(SCOPE, "w")["status"] == "failed" and len(w_calls) == 1   # mutating error: not repeated


def test_unverified_desktop_step_stops_task_and_is_not_trusted_memory(tmp_path):
    policy(tmp_path)
    mw = Fake("macwork")
    mw.mutate_state = False
    router(mw).execute("observe", {"app": "Notes"})
    agent = agent_system.create_agent(SCOPE, "u", "executor", "x", ["desktop.*"])
    tid = agent_system.assign_task(SCOPE, agent, "Click save", [{"tool_id": "desktop.act", "input": {"verb": "click", "target": "e1", "app": "Notes"}}])
    out = durable_tasks.run_next(SCOPE, "w")
    assert out["status"] == "unverified" and out["memory_refs"] == []
    assert oracle_memory.recall(SCOPE, "Click save") == []
    assert tid == out["task_id"]


def test_two_workers_cannot_claim_the_same_task():
    t, _ = counting_tool("race")
    durable_tasks.create_task(SCOPE, "one task", steps(t))
    wins = []

    def grab(name):
        got = durable_tasks.claim_next(SCOPE, name)
        if got:
            wins.append(name)
    threads = [threading.Thread(target=grab, args=(f"w{i}",)) for i in range(6)]
    [x.start() for x in threads]
    [x.join() for x in threads]
    assert len(wins) == 1


def test_task_inputs_are_encrypted_not_plain_columns():
    secret = "very-private-argument-text"
    t, _ = counting_tool("enc")
    durable_tasks.create_task(SCOPE, "enc", [{"tool_id": t, "input": {"note": secret}}])
    conn = db.get_conn()
    raw = " ".join(str(tuple(r)) for r in conn.execute("SELECT * FROM oracle_tasks").fetchall())
    raw += " ".join(str(tuple(r)) for r in conn.execute("SELECT * FROM oracle_workflow_checkpoints").fetchall())
    conn.close()
    assert secret not in raw


# ========================================================================================= memory
def test_updates_supersede_instead_of_duplicating_and_history_is_kept():
    first = oracle_memory.remember(SCOPE, "The project uses PostgreSQL", subject="db engine", memory_type="decision")
    second = oracle_memory.remember(SCOPE, "The project uses SQLite", subject="db engine", memory_type="decision")
    assert second["action"] == "updated" and second["id"] != first["id"]
    hits = oracle_memory.recall(SCOPE, "which database engine")
    assert [h["content"] for h in hits] == ["The project uses SQLite"]
    conn = db.get_conn()
    assert conn.execute("SELECT status FROM memories WHERE id=?", (first["id"],)).fetchone()["status"] == "superseded"
    conn.close()
    assert oracle_memory.remember(SCOPE, "The project uses SQLite", subject="db engine", memory_type="decision")["action"] == "refreshed"


def test_confirmed_facts_are_never_overwritten_and_conflicts_need_the_owner():
    c = oracle_memory.remember(SCOPE, "Deploy target is Fly.io", subject="deploy target", certainty="confirmed")
    weak = oracle_memory.remember(SCOPE, "Deploy target is Heroku", subject="deploy target", certainty="assumed")
    assert weak["conflict"] is True and weak["action"] == "conflicted"
    flagged = oracle_memory.recall(SCOPE, "deploy target")
    assert {h["certainty"] for h in flagged} >= {"confirmed"}
    assert oracle_memory.context_block(SCOPE, "deploy target").count("CONFLICTING") >= 1
    assert [x["id"] for x in oracle_memory.list_conflicts(SCOPE)] == [weak["id"]]
    oracle_memory.resolve_conflict(SCOPE, weak["id"])         # owner chooses the new value
    assert [h["content"] for h in oracle_memory.recall(SCOPE, "deploy target")] == ["Deploy target is Heroku"]


def test_agent_claims_are_assumptions_and_cannot_self_confirm_but_verified_tasks_can_promote():
    agent = agent_system.create_agent(SCOPE, "m", "executor", "x", ["memory.*", "fs.read"])
    with pytest.raises(oracle_memory.MemoryRecordError):
        oracle_memory.remember(SCOPE, "I fixed the bug", certainty="confirmed", agent_id=agent)
    claim = oracle_memory.record_agent_claim(SCOPE, agent, "The build now passes")
    row = oracle_memory.recall(SCOPE, "build passes")[0]
    assert row["certainty"] == "assumed" and row["provenance"]["agent_id"] == agent
    via_tool = gw.invoke(req("memory.remember", {"content": "Tests are green", "certainty": "confirmed"}, actor="agent", agent_id=agent))
    assert json.loads(via_tool["result"])["id"] and oracle_memory.recall(SCOPE, "tests green")[0]["certainty"] == "assumed"
    assert oracle_memory.promote(SCOPE, claim["id"], evidence_task_id="0" * 32) is False
    t, _ = counting_tool("ev")
    task_id = agent_system.assign_task(SCOPE, agent, "Evidence", steps(t)) if False else durable_tasks.create_task(SCOPE, "Evidence", steps(t))
    pending_promote = oracle_memory.promote(SCOPE, claim["id"], evidence_task_id=task_id)
    assert pending_promote is False                                       # task not completed yet
    durable_tasks.run_next(SCOPE, "w")
    assert oracle_memory.promote(SCOPE, claim["id"], evidence_task_id=task_id) is True
    assert oracle_memory.recall(SCOPE, "build passes")[0]["certainty"] == "confirmed"


def test_hybrid_recall_is_relevant_budgeted_and_uses_the_knowledge_graph():
    for text in ["Oracle desktop runtime routes through MacWork and Peekaboo",
                 "The cat prefers salmon over chicken", "Quarterly tax filing is due in April",
                 "Peekaboo needs Screen Recording permission on the Mac"]:
        oracle_memory.remember(SCOPE, text)
    top = oracle_memory.recall(SCOPE, "how do desktop automation permissions work", limit=2)
    assert top and all("cat" not in t["content"] for t in top)
    typo = oracle_memory.recall(SCOPE, "peekabo screen recoding")            # character n-gram channel tolerates typos
    assert typo and "Peekaboo" in typo[0]["content"]
    oracle_memory.remember(SCOPE, "Owner favours background interaction", entities=[("Oracle", "project")])
    oracle_memory.relate(SCOPE, ("Oracle", "project"), "uses", ("MacWork", "tool"))
    assert any("background" in h["content"] for h in oracle_memory.recall(SCOPE, "Oracle MacWork"))
    assert len(oracle_memory.recall(SCOPE, "Oracle Peekaboo MacWork", token_budget=1)) == 1
    assert oracle_memory.recall(SCOPE, "zzzz qqqq") == []


def test_private_memory_never_reaches_external_context_without_authorization():
    oracle_memory.remember(SCOPE, "Owner private salary details", sensitivity="private")
    oracle_memory.remember(SCOPE, "Public release name is Orion", sensitivity="shareable")
    assert oracle_memory.recall(SCOPE, "salary release Orion", external=True) == []
    ext = oracle_memory.recall(SCOPE, "salary release Orion", external=True, external_authorized=True)
    assert [m["content"] for m in ext] == ["Public release name is Orion"]
    with pytest.raises(Exception):
        oracle_memory.remember(SCOPE, "api_key: sk-abcdefgh12345678")


def test_consolidation_is_non_destructive():
    for v in ("alpha", "beta", "gamma", "delta"):
        oracle_memory.remember(SCOPE, f"Editor choice is {v}", subject="editor")
    oracle_memory.remember(SCOPE, "Remember to water the plants every morning please")
    oracle_memory.remember(SCOPE, "Remember to water the plants every morning please!")
    out = oracle_memory.consolidate(SCOPE)
    assert out["histories_summarized"] == 1 and out["duplicates_merged"] >= 1
    conn = db.get_conn()
    assert conn.execute("SELECT COUNT(*) c FROM memories WHERE subject_key='editor'").fetchone()["c"] == 4   # nothing deleted
    conn.close()
    assert "Editor choice is delta" in [m["content"] for m in oracle_memory.recall(SCOPE, "editor choice")]


def test_migration_preserves_legacy_rows_and_is_idempotent(tmp_path, monkeypatch):
    legacy = tmp_path / "legacy.db"
    conn = sqlite3.connect(legacy)
    conn.executescript("""CREATE TABLE memories (id INTEGER PRIMARY KEY AUTOINCREMENT, content TEXT NOT NULL,
        normalized_content TEXT NOT NULL, memory_type TEXT NOT NULL, scope TEXT NOT NULL, source TEXT NOT NULL,
        created_at TEXT NOT NULL, UNIQUE(normalized_content, memory_type, scope));
        INSERT INTO memories(content,normalized_content,memory_type,scope,source,created_at)
        VALUES('old pref: dark mode','old pref: dark mode','preference','s1','user','2025-01-01T00:00:00');""")
    conn.commit()
    conn.close()
    monkeypatch.setattr(db, "DB_PATH", str(legacy))
    init_database()
    init_database()
    import memory
    rows = memory.list_memories("s1")
    assert [r.content for r in rows] == ["old pref: dark mode"]
    assert oracle_memory.recall("s1", "dark mode")[0]["certainty"] == "unverified"
    conn = db.get_conn()
    cols = {r[1] for r in conn.execute("PRAGMA table_info(memories)")}
    conn.close()
    assert {"status", "certainty", "provenance_json", "subject_key"} <= cols


# ========================================================================================= agents
def test_child_ceiling_cannot_exceed_parent_and_widening_needs_owner():
    parent = agent_system.create_agent(SCOPE, "lead", "planner", "coordinate", ["fs.read", "memory.*"])
    with pytest.raises(agent_system.AgentError):
        agent_system.create_agent(SCOPE, "greedy", "executor", "x", ["fs.write"], parent_agent_id=parent)
    child = agent_system.create_agent(SCOPE, "ok", "executor", "x", ["fs.read"], parent_agent_id=parent)
    with pytest.raises(agent_system.AgentError):
        agent_system.widen_capabilities(SCOPE, child, ["memory.read"], owner_authorized=False)
    agent_system.widen_capabilities(SCOPE, child, ["memory.read"], owner_authorized=True)
    with pytest.raises(agent_system.AgentError):
        agent_system.widen_capabilities(SCOPE, child, ["fs.write"], owner_authorized=True)
    agent_system.narrow_capabilities(SCOPE, child, ["memory.read"])
    assert gw.authorize(req("local.list_directory", {"path": "."}, actor="agent", agent_id=child)).reason == "agent_lacks_capability"
    changes = [c["change_type"] for c in gw.list_policy_changes(SCOPE)]
    assert {"agent_ceiling_widened", "agent_ceiling_narrowed"} <= set(changes)


def test_delegation_stop_pause_resume_history_and_coordination(tmp_path):
    lead = agent_system.create_agent(SCOPE, "lead", "planner", "plan", ["fs.read", "agent.manage", "memory.read"])
    result = gw.invoke(req("agent.delegate", {"name": "scout", "role": "researcher", "objective": "list the folder",
                                               "capabilities": ["fs.read"],
                                               "steps": [{"tool_id": "local.list_directory", "input": {"path": str(tmp_path)}}]},
                          actor="agent", agent_id=lead))
    info = json.loads(result["result"])
    child_agent, child_task = info["agent_id"], info["task_id"]
    assert agent_system.get_agent(SCOPE, child_agent)["parent_agent_id"] == lead
    # the child cannot be given more than the lead holds
    over = gw.invoke(req("agent.delegate", {"name": "x", "role": "coder", "objective": "write", "capabilities": ["fs.write"],
                                             "steps": [{"tool_id": "local.read_file", "input": {"path": "x"}}]}, actor="agent", agent_id=lead))
    assert over["status"] == "error"
    agent_system.set_state(SCOPE, child_agent, "paused")
    paused = durable_tasks.run_next(SCOPE, "w")
    assert paused["status"] == "pending" and paused["last_error"] == "agent_paused"
    agent_system.set_state(SCOPE, child_agent, "running")
    conn = db.get_conn()
    conn.execute("UPDATE oracle_tasks SET not_before=0")
    conn.commit()
    conn.close()
    assert durable_tasks.run_next(SCOPE, "w")["status"] == "completed"
    assert agent_system.coordinate(SCOPE, [child_task])["all_verified"] is True
    agent_system.set_state(SCOPE, lead, "stopped")
    assert agent_system.get_agent(SCOPE, child_agent)["state"] == "stopped"
    assert agent_system.set_state(SCOPE, lead, "running") is False            # stopped is terminal
    assert [e["event"] for e in agent_system.history(SCOPE, child_agent)][0] == "state:stopped"


def test_stopping_an_agent_cancels_its_pending_tasks():
    agent = agent_system.create_agent(SCOPE, "s", "executor", "x", ["memory.read"])
    tid = agent_system.assign_task(SCOPE, agent, "never runs", steps("memory.recall", payload={"query": "q"}))
    agent_system.set_state(SCOPE, agent, "stopped")
    assert durable_tasks.get_task(SCOPE, tid)["status"] == "cancelled"
    assert durable_tasks.claim_next(SCOPE, "w") is None


def test_skill_discovery_loading_identity_and_safety(tmp_path):
    names = {s["name"] for s in agent_system.discover_skills()}
    assert {"verify-before-claiming", "safe-desktop-interaction"} <= names
    owner = tmp_path / "owner-skills" / "triage"
    owner.mkdir(parents=True)
    (owner / "SKILL.md").write_text("---\nname: triage\ndescription: sort things\ncapabilities:\n  - memory.read\n---\nbody v1\n")
    first = agent_system.load_skill("triage")
    (owner / "SKILL.md").write_text("---\nname: triage\ndescription: sort things\ncapabilities:\n  - memory.read\n---\nbody v2\n")
    second = agent_system.load_skill("triage")
    assert first["skill_id"] != second["skill_id"] and "grants no capability" in second["note"]
    for bad in ("../etc", "a/b", "Bad Name", ""):
        with pytest.raises(agent_system.AgentError):
            agent_system.load_skill(bad)
    (tmp_path / "owner-skills" / "evil").symlink_to(tmp_path)
    assert "evil" not in {s["name"] for s in agent_system.discover_skills()}
    assert not any("body v2" in json.dumps(s) for s in agent_system.discover_skills())      # bodies are lazy


def test_skill_without_declared_capabilities_cannot_call_tools(tmp_path):
    d = tmp_path / "owner-skills" / "notes-only"
    d.mkdir(parents=True)
    (d / "SKILL.md").write_text("---\nname: notes-only\ndescription: text\n---\nJust guidance.\n")
    agent = agent_system.create_agent(SCOPE, "sk", "executor", "x", ["fs.*", "memory.*"])
    tid = agent_system.assign_task(SCOPE, agent, "skilled", steps("local.list_directory", payload={"path": str(tmp_path)}), skill="notes-only")
    out = durable_tasks.run_next(SCOPE, "w")
    assert out["status"] == "failed" and out["last_error"] == "denied_by_gateway" and out["task_id"] == tid
    ok_agent_task = agent_system.assign_task(SCOPE, agent, "skilled ok", steps("local.list_directory", payload={"path": str(tmp_path)}), skill="verify-before-claiming")
    assert durable_tasks.run_next(SCOPE, "w")["status"] == "completed" and ok_agent_task


def test_end_to_end_agent_desktop_task_ledger_audit_memory_and_lessons(tmp_path):
    policy(tmp_path)
    mw = Fake("macwork")
    r = router(mw)
    r.execute("observe", {"app": "Notes"})
    agent = agent_system.create_agent(SCOPE, "ui", "executor", "save the note", ["desktop.*", "memory.read"])
    tid = agent_system.assign_task(SCOPE, agent, "Save the Notes document",
                                   [{"tool_id": "desktop.act", "input": {"verb": "click", "target": "e1", "app": "Notes"}}],
                                   skill="safe-desktop-interaction")
    done = durable_tasks.run_next(SCOPE, "worker")
    assert done["status"] == "completed" and done["agent_id"] == agent and done["skill_id"].startswith("safe-desktop-interaction@")
    assert mw.executed and done["memory_refs"]
    conn = db.get_conn()
    audit = conn.execute("SELECT * FROM oracle_gateway_audit WHERE task_id=?", (tid,)).fetchall()
    conn.close()
    assert audit and audit[0]["agent_id"] == agent and audit[0]["skill_id"] == done["skill_id"] and audit[0]["decision"] == gw.ALLOW
    assert audit[0]["outcome"] == "success" and audit[0]["invocation_id"] == done["results"][-1]["invocation_id"]
    mem = oracle_memory.recall(SCOPE, "Save the Notes document")[0]
    assert mem["certainty"] == "confirmed" and mem["provenance"]["task_id"] == tid and mem["provenance"]["workflow_id"] == done["workflow_id"]
    assert agent_system.lessons(SCOPE, "save Notes document")
    assert gw.verify_audit()[0] is True


def test_background_worker_recovers_resumes_approved_work_and_stops(tmp_path):
    victim = tmp_path / "w.txt"
    victim.write_text("x")
    t, calls = counting_tool("bg")
    first = durable_tasks.create_task(SCOPE, "bg read", steps(t))
    gated = durable_tasks.create_task(SCOPE, "bg delete", steps("local.delete_path", payload={"path": str(victim)}))
    stop = threading.Event()
    worker = threading.Thread(target=durable_tasks.run_worker, args=(SCOPE, "bgw", stop), kwargs={"poll_seconds": 0.05})
    worker.start()
    import time
    deadline = time.time() + 10
    while time.time() < deadline and durable_tasks.get_task(SCOPE, gated)["status"] != "awaiting_approval":
        time.sleep(0.05)
    waiting = durable_tasks.get_task(SCOPE, gated)
    assert waiting["status"] == "awaiting_approval" and victim.exists()
    approve({"approval_id": waiting["approval_id"]})
    while time.time() < deadline and durable_tasks.get_task(SCOPE, gated)["status"] != "completed":
        time.sleep(0.05)
    stop.set()
    worker.join(5)
    assert not worker.is_alive()
    assert durable_tasks.get_task(SCOPE, first)["status"] == "completed" and len(calls) == 1
    assert durable_tasks.get_task(SCOPE, gated)["status"] == "completed" and not victim.exists()
