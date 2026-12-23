"""Learning is measured in a throwaway database, and only the owner can change what is active."""
import pytest
from fastapi.testclient import TestClient

import control_center
import database
import db
import evaluation
import voice_engine


@pytest.fixture(autouse=True)
def fresh():
    db.init_db()
    database.init_database()
    database.panic_wipe(["oracle_eval_runs", "oracle_voice_samples", "oracle_voice_profiles"])
    db.set_setting("voice_profile_active:whatsapp_reply", "")


def test_the_synthetic_suites_pass_without_touching_this_database():
    before = database.get_conn().execute("SELECT COUNT(*) FROM memories").fetchone()[0]
    result = evaluation.run()
    assert result["failed"] == [] and set(result["scores"]) == {"routing", "retrieval", "safety"}
    assert database.get_conn().execute("SELECT COUNT(*) FROM memories").fetchone()[0] == before


def test_the_suites_refuse_to_run_outside_a_throwaway_database(monkeypatch):
    monkeypatch.delenv("ORACLE_EVAL_SANDBOX", raising=False)
    with pytest.raises(RuntimeError, match="throwaway"):
        evaluation._suites()


def test_a_case_that_stops_passing_is_a_regression(monkeypatch):
    cases = [{"suite": "routing", "case": "a", "passed": True}]
    monkeypatch.setattr(evaluation, "run_suites", lambda: cases)
    assert evaluation.run()["regressions"] == []
    cases[0]["passed"] = False
    assert evaluation.run()["regressions"] == ["routing/a"]
    assert evaluation.history()[0]["regressions"] == ["routing/a"]


def add(texts):
    for text in texts:
        voice_engine.add_sample("owner_manual", text, content_type="whatsapp_reply")


def test_a_better_profile_is_offered_promoted_by_the_owner_and_reversible():
    add([f"Dear sir, I am writing formally to confirm that the arrangement number {i} is acceptable to us."
         for i in range(3)])
    first = voice_engine.build_profile("whatsapp_reply")["version"]
    add([f"تمام {i} خلاص ماشي" for i in range(14)])         # the way the owner writes now
    found = evaluation.proposal("whatsapp_reply")
    assert found["better"] and found["held_out"] == 5
    assert voice_engine.get_profile("whatsapp_reply")["version"] == first          # nothing changes by itself
    with pytest.raises(voice_engine.VoiceError, match="owner"):
        evaluation.promote("whatsapp_reply", first, owner_authorized=False)
    new = evaluation.promote("whatsapp_reply", first, owner_authorized=True)
    assert voice_engine.get_profile("whatsapp_reply")["version"] == new != first
    voice_engine.activate_profile("whatsapp_reply", first, owner_authorized=True)
    assert voice_engine.get_profile("whatsapp_reply")["version"] == first


def test_the_report_holds_numbers_not_text():
    add([f"private words number {i}" for i in range(8)])
    voice_engine.build_profile("whatsapp_reply")
    client = TestClient(control_center.create_app("t" * 40), base_url=f"http://127.0.0.1:{control_center.PORT}")
    assert client.get("/api/learning").status_code == 401
    reply = client.get("/api/learning", headers={"Authorization": "Bearer " + "t" * 40})
    assert reply.status_code == 200 and "private words" not in reply.text
    assert client.get("/learning.js").status_code == 200
