"""The graph separates facts from guesses; identity is only what the owner states or accepts."""
import pytest
from fastapi.testclient import TestClient

import control_center
import database
import db
import identity
import knowledge_graph as graph
import oracle_memory
import voice_engine

SCOPE = "test:knowledge"
AUTH = {"Authorization": "Bearer " + "t" * 40}


@pytest.fixture(autouse=True)
def fresh():
    db.init_db()
    database.init_database()
    database.panic_wipe(["knowledge_relations", "knowledge_entities", "memories", "oracle_identity",
                         "oracle_voice_samples", "oracle_voice_profiles"])


def make(name, kind="concept"):
    return graph.add_entity(SCOPE, name, kind).id


def test_suggested_links_stay_guesses_until_the_owner_decides():
    make("Mona", "person"), make("Falcon", "project")
    oracle_memory.remember(SCOPE, "Mona reviews the Falcon budget", certainty="confirmed")
    assert graph.discover(SCOPE) == 1
    link = graph.list_relations(SCOPE)[0]
    assert link["status"] == "hypothesis" and link["evidence"].startswith("memory:")
    assert "unconfirmed" in graph.retrieve_context(SCOPE, "Mona")
    graph.decide(SCOPE, link["id"], "rejected")
    assert "Falcon" not in graph.retrieve_context(SCOPE, "Mona") and graph.discover(SCOPE) == 0


def test_two_current_answers_are_a_conflict_until_one_ends():
    me, a, b = make("Sara", "person"), make("Acme", "organization"), make("Globex", "organization")
    graph.link_entities(SCOPE, me, a, "works_at", valid_from="2025-01-01")
    graph.link_entities(SCOPE, me, b, "works_at")
    assert [o["target"] for o in graph.conflicts(SCOPE)[0]["options"]] == ["Globex", "Acme"]
    old = next(r for r in graph.list_relations(SCOPE) if r["target_name"] == "Acme")
    graph.end_relation(SCOPE, old["id"])
    assert graph.conflicts(SCOPE) == [] and "Acme" not in graph.retrieve_context(SCOPE, "Sara")
    assert len(graph.export(SCOPE)["relations"]) == 2                 # history is kept
    assert graph.forget_stale(SCOPE, 0) == 1
    with pytest.raises(graph.KnowledgeGraphError):
        graph.link_entities(SCOPE, me, a, "works_at", valid_from="last year")


def test_identity_is_explicit_and_only_shareable_items_can_leave():
    identity.add("goal", "Ship Oracle", owner_authorized=True)
    identity.add("language", "Egyptian Arabic and English", visibility="shareable", owner_authorized=True)
    assert "Ship Oracle" in identity.context(external=False)
    assert "Ship Oracle" not in identity.context(external=True) and "Egyptian" in identity.context(external=True)
    with pytest.raises(identity.IdentityError):
        identity.add("goal", "x", owner_authorized=False)
    with pytest.raises(identity.IdentityError, match="secrets"):
        identity.add("technical", "my password is hunter2", owner_authorized=True)


def test_suggestions_are_off_until_accepted_and_stay_dismissed():
    for i in range(3):
        voice_engine.add_sample("owner_manual", f"تمام خلاص ماشي يا باشا {i}")
    voice_engine.build_profile("general")
    assert identity.suggest() == 3 and identity.context(external=False) == "" and identity.suggest() == 0
    first = identity.attributes()[0]
    assert first["source"].startswith("measured:") and first["confidence"] < 1
    identity.change(first["id"], enabled=True, owner_authorized=True)
    assert first["value"] in identity.context(external=False)


def test_routes_need_the_owner():
    client = TestClient(control_center.create_app("t" * 40), base_url=f"http://127.0.0.1:{control_center.PORT}")
    assert client.get("/api/graph").status_code == 401 and client.get("/api/identity").status_code == 401
    for name in ("Mona", "Falcon"):
        assert client.post("/api/graph/entity", headers=AUTH, json={"name": name, "type": "person"}).status_code == 200
    ids = [e["id"] for e in client.get("/api/graph", headers=AUTH).json()["entities"]]
    body = {"source": ids[0], "target": ids[1], "relation": "knows"}
    assert client.post("/api/graph/relation", headers=AUTH, json=body).status_code == 200
    assert client.post("/api/graph/action", headers=AUTH, json={"action": "drop_all"}).status_code == 409
    assert client.post("/api/identity/add", headers=AUTH, json={"category": "nope", "value": "x"}).status_code == 409
    assert client.get("/knowledge.js").status_code == 200
