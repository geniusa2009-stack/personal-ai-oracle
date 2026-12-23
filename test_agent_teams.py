"""Specialist roles, step budgets and two workers running at once. Temporary database only."""
import threading

import pytest

import agent_profiles
import agent_system
import capability_gateway as gw
import database
import db
import durable_tasks
from test_whatsapp_reliability import _isolated  # noqa: F401

SCOPE = "user:teams"
ASKED = {"researcher", "coder", "architect", "writer", "communicator", "planner", "memory", "mac", "security",
         "tester", "evaluator", "manager"}


@pytest.fixture(autouse=True)
def ready():
    db.init_db()
    database.init_database()


def tool(tool_id, handler):
    gw.register_tool(gw.ToolSpec(tool_id, "fs.read", frozenset({"read"}), handler, "teams"), scope=SCOPE)


def ok(payload, scope):
    return {"status": "success", "result": "ok"}


def test_every_requested_specialist_exists_and_reviewing_roles_cannot_write():
    assert ASKED <= set(agent_profiles.ROLE_DEFAULTS)
    for role in agent_profiles.READ_ONLY_ROLES:
        with pytest.raises(agent_system.AgentError, match="read"):
            agent_system.create_agent(SCOPE, "judge", role, "review", ["fs.write"])
        judge = agent_system.create_agent(SCOPE, "judge", role, "review", ["fs.read"])
        with pytest.raises(agent_system.AgentError, match="read"):
            agent_system.widen_capabilities(SCOPE, judge, ["fs.write"], owner_authorized=True)


def test_an_agent_stops_when_its_budget_is_spent_and_delegating_adds_none():
    ran = []
    tool("task.teams_count", lambda p, s: ran.append(1) or ok(p, s))
    step = {"tool_id": "task.teams_count", "input": {}}
    lead = agent_system.create_agent(SCOPE, "lead", "manager", "run it", ["fs.read"], step_budget=3)
    child = agent_system.create_agent(SCOPE, "hand", "tester", "test", ["fs.read"], parent_agent_id=lead,
                                      step_budget=50)
    assert agent_system.get_agent(SCOPE, child)["step_budget"] == 3
    with pytest.raises(agent_system.AgentError, match="budget"):
        agent_system.create_agent(SCOPE, "more", "tester", "test", ["fs.read"], parent_agent_id=lead)
    task_id = agent_system.assign_task(SCOPE, child, "four steps", [step] * 4)
    task = durable_tasks.run_next(SCOPE, "w1")
    assert task["task_id"] == task_id and task["last_error"] == "agent_step_budget_exhausted" and len(ran) == 3


def test_two_workers_run_independent_tasks_at_the_same_time():
    both = threading.Barrier(2, timeout=10)          # only passes if both tools are inside at once
    tool("task.teams_meet", lambda p, s: both.wait() is not None and ok(p, s))
    ids = [durable_tasks.create_task(SCOPE, f"part {n}", [{"tool_id": "task.teams_meet", "input": {"n": n}}])
           for n in (1, 2)]
    workers = [threading.Thread(target=durable_tasks.run_next, args=(SCOPE, f"w{n}")) for n in (1, 2)]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join(30)
    assert [durable_tasks.get_task(SCOPE, i)["status"] for i in ids] == ["completed", "completed"]
