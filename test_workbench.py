"""The older screens' actions, run from the Control Center. Temporary database only."""
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import database
import db
import governance_api
import workbench
from test_whatsapp_reliability import _isolated  # noqa: F401


@pytest.fixture
def client():
    db.init_db()
    database.init_database()
    app = FastAPI()
    governance_api.register(app, [])
    return TestClient(app)


def run(client, action_id, **values):
    return client.post("/api/workbench/run", json={"id": action_id, "values": values})


def test_every_action_is_listed_and_trackers_save(client):
    listed = {a["id"] for a in client.get("/api/workbench").json()["actions"]}
    assert listed == set(workbench.ACTIONS) and len(listed) > 40
    assert "rent" in run(client, "life.bill", name="rent", amount="100").json()["text"]
    assert run(client, "life.finance", amount="x").status_code == 409


def test_destructive_and_sending_actions_need_the_confirm_word(client):
    for action_id in ("records.wipe", "radar.clear", "whatsapp.approve", "scholar.clear"):
        assert run(client, action_id).status_code == 409


def test_publishing_waits_for_approval_and_nothing_is_sent(client, monkeypatch):
    import income_hunter
    sent = []
    monkeypatch.setattr(income_hunter, "publish_to_wordpress", lambda *a: sent.append(a))
    reply = run(client, "income.wordpress", title="t", content="c").json()["text"]
    assert "approval" in reply and sent == []


def test_vault_secrets_are_never_returned(client, monkeypatch):
    monkeypatch.setattr(database, "list_vault", lambda reveal=False: [
        {"label": "site", "username": "me", "secret": "hunter2" if reveal else "****", "created_at": "now"}])
    assert "hunter2" not in run(client, "records.vault").json()["text"]


def test_a_fresh_database_survives_many_first_callers_at_once():
    import threading
    errors = []
    db.init_db()

    def first():
        try:
            database.init_database()
        except Exception as exc:
            errors.append(exc)

    threads = [threading.Thread(target=first) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(30)
    assert errors == []
