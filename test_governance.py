"""Control Center governance routes, Mac controls with a stand-in backend, and a backup-recovery drill.
Temporary database and folders only; no real display, service or notification is touched."""
import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import agent_system
import backup
import capability_gateway as gw
import control_center
import database
import db
import governance_api
import mac_system
import oracle_contracts as contracts
from test_whatsapp_reliability import _isolated  # noqa: F401

TOKEN = "t" * 40


@pytest.fixture
def web(monkeypatch, tmp_path):
    db.init_db()
    database.init_database()
    database.panic_wipe(["oracle_permissions", "memories"])
    monkeypatch.setattr(governance_api, "BACKUPS", tmp_path / "backups")
    return TestClient(control_center.create_app(TOKEN), base_url=f"http://127.0.0.1:{control_center.PORT}",
                      headers={"Authorization": f"Bearer {TOKEN}"})


class Screens:
    def __init__(self):
        self.mode = (1440, 900, 60)

    def ids(self):
        return [1]

    def describe(self, display):
        w, h, r = self.mode
        return {"id": display, "main": True, "builtin": True, "width": w, "height": h, "hz": r, "modes": []}

    def set_mode(self, display, width, height, hz):
        self.mode = (width, height, hz)


def approve_pending():
    approval = next(a for a in contracts.approvals() if a.status == "pending")
    contracts.act("approval", approval.id, "approve")


def test_every_governance_route_needs_the_owner(web):
    for path in ("team", "privacy", "memory", "mac", "backup"):
        assert web.get(f"/api/{path}", headers={"Authorization": ""}).status_code == 401


def test_team_from_screen_to_finished_task(web):
    made = web.post("/api/team/agent", json={"name": "Rami", "role": "researcher", "objective": "look around",
                                             "capabilities": ["system.read"], "budget": 5})
    agent = made.json()["id"]
    assert made.status_code == 200
    refused = web.post("/api/team/agent", json={"name": "x", "role": "security", "objective": "o",
                                                "capabilities": ["fs.write"]})
    assert refused.status_code == 409
    task = web.post("/api/team/task", json={"agent": agent, "title": "machine facts",
                                            "tool": "local.get_system_info"}).json()["id"]
    stop = threading.Event()
    worker = threading.Thread(target=governance_api.run_tasks, args=(stop, contracts.owner_scope(), 0.05))
    worker.start()
    try:
        for _ in range(200):
            seen = {t["task_id"]: t for t in web.get("/api/team").json()["tasks"]}
            if seen[task]["status"] not in ("pending", "running"):
                break
            time.sleep(0.05)
    finally:
        stop.set()
        worker.join(10)
    assert seen[task]["status"] == "completed", seen[task]
    assert web.post("/api/team/state", json={"id": agent, "state": "stopped"}).status_code == 200
    assert agent_system.get_agent(contracts.owner_scope(), agent)["state"] == "stopped"


def test_privacy_and_memory_are_managed_from_the_screen(web):
    assert web.get("/api/privacy").json()["mode"] in ("local_only", "redacted", "authorized")
    assert web.post("/api/privacy/mode", json={"mode": "everything"}).status_code == 409
    rule = {"kind": "external", "subject": "models", "resource": "fact", "allowed": True, "hours": 1}
    assert web.post("/api/privacy/rule", json=rule).status_code == 200
    assert web.get("/api/privacy").json()["rules"][0]["resource"] == "fact"
    assert web.post("/api/privacy/rule", json={**rule, "remove": True}).status_code == 200
    import oracle_memory
    oracle_memory.remember(contracts.owner_scope(), "the office door code is kept by Nour")
    item = web.get("/api/memory").json()["memories"][0]
    assert item["shareable"] is False
    web.post("/api/memory/change", json={"id": item["id"], "action": "shareable"})
    assert web.get("/api/memory").json()["memories"][0]["shareable"] is True
    web.post("/api/memory/change", json={"id": item["id"], "action": "delete"})
    assert web.get("/api/memory").json()["memories"] == []


def test_mac_changes_wait_for_approval_and_are_verified(web, monkeypatch):
    screen = Screens()
    monkeypatch.setattr(mac_system, "_screens", screen)
    wanted = {"tool": "mac.set_display_mode", "input": json.dumps({"display": 1, "width": 1280, "height": 800, "hz": 60})}
    assert web.post("/api/mac/do", json=wanted).json()["state"] == "awaiting_approval"
    assert screen.mode == (1440, 900, 60)
    approve_pending()
    assert web.post("/api/mac/do", json=wanted).json()["state"] == "done" and screen.mode == (1280, 800, 60)
    assert web.post("/api/mac/do", json=wanted).json()["state"] == "awaiting_approval"    # approval used once


def test_only_listed_services_are_controlled(web, monkeypatch):
    db.set_setting("mac_services", "[]")
    calls = []

    def launchctl(*args):
        calls.append(args)
        return "PID\tStatus\tLabel\n12\t0\tcom.example.sync\n-\t0\tcom.apple.thing\n"

    monkeypatch.setattr(mac_system, "_launchctl", launchctl)
    with pytest.raises(mac_system.MacError, match="not listed"):
        mac_system.control_service("com.example.sync", "stop")
    assert web.post("/api/mac/service", json={"label": "com.apple.thing", "allowed": True}).status_code == 409
    web.post("/api/mac/service", json={"label": "com.example.sync", "allowed": True})
    assert [s["label"] for s in mac_system.services()] == ["com.example.sync"]
    assert mac_system.control_service("com.example.sync", "restart")["running_after"] is True
    assert ("kickstart", "-k", f"gui/{os.getuid()}/com.example.sync") in calls


def test_the_owner_can_switch_mac_control_off(web, monkeypatch):
    monkeypatch.setattr(mac_system, "_screens", Screens())
    request = gw.Request("mac.displays", {}, contracts.owner_scope())
    assert gw.invoke(request)["status"] == "success"
    web.post("/api/privacy/rule", json={"kind": "integration", "subject": "mac_control", "resource": "*"})
    assert gw.invoke(request)["status"] == "blocked"


def test_recovery_drill_restores_into_a_fresh_process(web, tmp_path, monkeypatch):
    import oracle_memory
    scope = contracts.owner_scope()
    oracle_memory.remember(scope, "the recovery drill marker")
    agent = agent_system.create_agent(scope, "keeper", "researcher", "o", ["system.read"])
    agent_system.assign_task(scope, agent, "still to do", [{"tool_id": "local.get_system_info", "input": {}}])
    assert web.post("/api/backup/save", json={"name": "drill"}).status_code == 200
    assert web.get("/api/backup").json()["backups"] == ["drill"]
    restored = tmp_path / "restored"
    assert "oracle.db" in backup.restore(str(tmp_path / "backups" / "drill"), str(restored))
    with pytest.raises(ValueError, match="empty"):
        backup.restore(str(tmp_path / "backups" / "drill"), str(restored))
    probe = ("import json, oracle_memory, durable_tasks, agent_system, sys; s=sys.argv[1]\n"
             "durable_tasks.recover(s)\n"
             "print(json.dumps([len(oracle_memory.recall(s,'recovery drill marker')),"
             "[t['status'] for t in durable_tasks.list_tasks(s) if t['title']=='still to do'],"
             "len(agent_system.list_agents(s))>0]))")
    out = subprocess.run([sys.executable, "-c", probe, scope], capture_output=True, text=True, timeout=60,
                         cwd=Path(__file__).parent, env={**os.environ, "ORACLE_DB_PATH": str(restored / "oracle.db")})
    assert json.loads(out.stdout.strip().splitlines()[-1]) == [1, ["pending"], True], out.stderr[-600:]
