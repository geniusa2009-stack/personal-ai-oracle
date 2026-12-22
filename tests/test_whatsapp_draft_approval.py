"""Regression tests for exact, single-attempt WhatsApp draft approval."""

import db
import whatsapp_agent


def _isolated_db(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "oracle-test.db"))
    db.init_db()


def test_draft_claim_requires_exact_pending_draft_and_is_single_use(tmp_path, monkeypatch):
    _isolated_db(tmp_path, monkeypatch)
    draft_id = db.log_wa_message("201000000001", "draft", "الرد المعتمد", "draft")

    assert not db.claim_draft_for_send(draft_id, "201000000002", "الرد المعتمد")
    assert not db.claim_draft_for_send(draft_id, "201000000001", "نص مختلف")
    assert db.claim_draft_for_send(draft_id, "201000000001", "الرد المعتمد")
    assert not db.claim_draft_for_send(draft_id, "201000000001", "الرد المعتمد")

    row = db.list_wa_messages(wa_id="201000000001", limit=1)[0]
    assert row["status"] == "sending"


def test_approve_and_send_rejects_substitution_before_network_call(tmp_path, monkeypatch):
    _isolated_db(tmp_path, monkeypatch)
    draft_id = db.log_wa_message("201000000001", "draft", "النص الأصلي", "draft")
    calls = []
    monkeypatch.setattr(
        whatsapp_agent, "send_whatsapp_message",
        lambda recipient, body: calls.append((recipient, body)) or {"ok": True},
    )

    rejected = whatsapp_agent.approve_and_send(draft_id, "201000000002", "نص مستبدل")
    assert rejected == {"ok": False, "error": "draft_mismatch_or_not_pending"}
    assert calls == []
    assert db.list_wa_messages(wa_id="201000000001", limit=1)[0]["status"] == "draft"

    accepted = whatsapp_agent.approve_and_send(draft_id, "201000000001", "النص الأصلي")
    assert accepted["ok"] is True
    assert calls == [("201000000001", "النص الأصلي")]
    assert db.list_wa_messages(wa_id="201000000001", limit=1)[0]["status"] == "sent"

    repeated = whatsapp_agent.approve_and_send(draft_id, "201000000001", "النص الأصلي")
    assert repeated == {"ok": False, "error": "draft_mismatch_or_not_pending"}
    assert len(calls) == 1
