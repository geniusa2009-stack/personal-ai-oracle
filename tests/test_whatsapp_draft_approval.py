"""Approval security carried over from PR #28, asserted against the single send authority (channel_layer).

PR #28 added its own claim-before-send guard to the legacy path. channel_layer's state machine replaced that path, so
the same properties are tested here: exact recipient and text, one attempt, nothing sent on a mismatch.
"""
import channel_layer as cl
import database
import db
import whatsapp_agent
from test_whatsapp_reliability import ACCT, SENDER, _isolated, ob, payload, tr  # noqa: F401


def _draft(text="الرد المعتمد"):
    cl.authorize_recipient("meta_cloud", ACCT, SENDER, owner_authorized=True)
    return cl.create_draft(SENDER, text, transport="meta_cloud", account=ACCT, created_by="owner")["draft_id"]


def test_substituted_recipient_or_text_is_rejected_before_any_send(tr):
    mid = _draft()
    for wa_id, body in (("201000000002", "الرد المعتمد"), (SENDER, "نص مستبدل")):
        assert whatsapp_agent.approve_and_send(mid, wa_id, body) == {"ok": False, "error": "content_mismatch"}
    assert tr.calls == 0 and ob()[0]["status"] == "draft"


def test_an_approved_draft_is_sent_once(tr):
    mid = _draft()
    assert whatsapp_agent.approve_and_send(mid, SENDER, "الرد المعتمد")["ok"]
    assert not whatsapp_agent.approve_and_send(mid, SENDER, "الرد المعتمد")["ok"]
    assert tr.accepted == [(SENDER, "الرد المعتمد")] and tr.calls == 1


def test_owner_edit_in_the_approval_screen_sends_the_edited_text(tr):
    mid = _draft("النص الأصلي")
    result = whatsapp_agent.approve_edited_draft(mid, SENDER, "النص الأصلي", "النص بعد التعديل")
    assert result["ok"] and tr.accepted == [(SENDER, "النص بعد التعديل")]


def test_unedited_draft_and_edit_after_sending(tr):
    mid = _draft("زي ما هو")
    assert whatsapp_agent.approve_edited_draft(mid, SENDER, "زي ما هو", "زي ما هو")["ok"]
    assert whatsapp_agent.approve_edited_draft(mid, SENDER, "زي ما هو", "تغيير متأخر") == {"ok": False, "error": "draft_not_editable"}
    assert tr.calls == 1


def test_legacy_draft_without_an_account_cannot_be_edited_or_sent(tr):
    database.init_database()
    mid = db.log_wa_message(SENDER, "draft", "قديم", "draft")
    assert whatsapp_agent.approve_edited_draft(mid, SENDER, "قديم", "معدّل") == {"ok": False, "error": "draft_not_editable"}
    assert whatsapp_agent.approve_edited_draft(mid, SENDER, "قديم", "قديم")["error"] == "legacy_draft_account_unknown"
    assert tr.calls == 0
