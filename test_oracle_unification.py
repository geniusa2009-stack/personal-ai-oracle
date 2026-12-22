"""End-to-end and isolation tests for the capabilities added by the six-project study. Temporary database only."""
import json
import os
import time

import pytest

import capability_gateway as gw
import channel_layer as cl
import channel_worker
import database
import db
import integrations
import proactive
import voice_engine
import whatsapp_agent
from test_whatsapp_reliability import (ACCT, SENDER, ScriptedTransport, SimulatedCrash, _isolated, auto_send,  # noqa: F401
                                       ob, payload, sql, tr)

HOUR = 3600


class RefTransport(ScriptedTransport):
    capabilities = frozenset({"send_text", "send_reference"})

    def send_text(self, recipient, body, reference=""):
        self.reference = reference
        return super().send_text(recipient, body)


@pytest.fixture
def rt():
    t = RefTransport()
    cl.register_transport(t)
    return t


def receipt(ref, state="delivered", account=ACCT, recipient=SENDER, mid="wamid.r1"):
    return {"entry": [{"changes": [{"value": {"metadata": {"phone_number_id": account}, "statuses": [
        {"id": mid, "status": state, "recipient_id": recipient, "biz_opaque_callback_data": ref}]}}]}]}


def draft(text="hi", msg="wamid.u1"):
    whatsapp_agent.handle_incoming(payload(msg, text=text))
    return ob()[-1]["wa_message_id"]


def age_events(hours):
    sql("UPDATE oracle_channel_events SET created_at=created_at-?", hours * HOUR)


# ---------------------------------------------------------------- the full journey
def test_journey_inbound_to_learned_reply_to_commitment_to_proactive_item(rt):
    mid = draft("امتى هتبعت الملف؟")
    cl.revise_draft(mid, "هبعتلك الملف بكرة إن شاء الله", owner_authorized=True)
    assert rt.calls == 0
    assert cl.approve_and_send(mid)["ok"] and rt.accepted == [(SENDER, "هبعتلك الملف بكرة إن شاء الله")]
    whatsapp_agent.handle_incoming(receipt(rt.reference, mid=ob()[0]["external_id"]))
    assert ob()[0]["delivery_state"] == "delivered"
    sample = sql("SELECT * FROM oracle_voice_samples")
    assert [s["source"] for s in sample] == ["owner_approved_sent"] and json.loads(sample[0]["provenance_json"])["account"] == ACCT
    assert proactive.scan()["created"] == 1 and proactive.scan()["created"] == 0
    item = proactive.open_items()[0]
    assert item["kind"] == "commitment_candidate" and item["confidence"] == 0.7 and item["due_at"] > time.time()
    assert "Possible commitments (not confirmed)" in proactive.daily_briefing()
    pid = proactive.resolve_item(item["id"], "confirm", owner_authorized=True)
    assert [p["id"] for p in database.list_promises()] == [pid] and proactive.open_items() == []


# ---------------------------------------------------------------- learning
def test_only_owner_rewritten_and_sent_text_is_learned(rt, monkeypatch):
    cl.approve_and_send(draft(msg="wamid.l1"))                              # approved unchanged: machine text
    rt.script = ["reject"]
    mid = draft(msg="wamid.l2")
    cl.revise_draft(mid, "my own words that never arrive", owner_authorized=True)
    cl.approve_and_send(mid)                                                # rejected: not learned
    assert sql("SELECT * FROM oracle_voice_samples") == []
    with pytest.raises(cl.ChannelError):
        cl.revise_draft(mid, "x", owner_authorized=True)                    # no longer pending
    with pytest.raises(cl.ChannelError):
        cl.revise_draft(draft(msg="wamid.l3"), "x")                         # not the owner


def test_revised_draft_is_bound_to_the_new_text(rt):
    mid = draft()
    old = sql("SELECT body FROM wa_messages WHERE id=?", mid)[0]["body"]
    cl.revise_draft(mid, "new text", owner_authorized=True)
    assert whatsapp_agent.approve_and_send(mid, SENDER, old)["error"] == "content_mismatch" and rt.calls == 0
    assert whatsapp_agent.approve_and_send(mid, SENDER, "new text")["ok"]


def test_private_diary_and_sent_replies_are_never_quoted_to_contacts():
    db.save_entry("DIARY-SECRET about my health and money", [])
    voice_engine.add_sample("owner_approved_sent", "REPLY-SECRET for Sara only, see you", content_type="whatsapp_reply")
    voice_engine.add_sample("owner_manual", "PUBLIC-EXAMPLE تمام يا باشا", content_type="whatsapp_reply")
    voice_engine.add_sample("owner_manual", "PUBLIC-EXAMPLE-2 ماشي", content_type="whatsapp_reply")
    block = voice_engine.style_context("whatsapp_reply")
    assert "PUBLIC-EXAMPLE" in block and "DIARY-SECRET" not in block and "REPLY-SECRET" not in block


# ---------------------------------------------------------------- receipt reconciliation
def test_signed_receipt_settles_an_unknown_send_without_resending(rt):
    rt.script = ["timeout_after"]
    mid = draft()
    cl.approve_and_send(mid)
    assert ob()[0]["status"] == "unknown"
    whatsapp_agent.handle_incoming(receipt(rt.reference))
    row = ob()[0]
    assert (row["status"], row["resolution"], row["external_id"], rt.calls) == ("sent", "provider_receipt", "wamid.r1", 1)


@pytest.mark.parametrize("bad", [dict(ref="forged"), dict(account="other"), dict(recipient="999"), dict(ref="")])
def test_receipt_with_any_mismatch_changes_nothing(rt, bad):
    rt.script = ["timeout_after"]
    cl.approve_and_send(draft())
    whatsapp_agent.handle_incoming(receipt(bad.pop("ref", rt.reference), **bad))
    assert ob()[0]["status"] == "unknown"


def test_failed_receipt_marks_failed(rt):
    rt.script = ["timeout_after"]
    cl.approve_and_send(draft())
    whatsapp_agent.handle_incoming(receipt(rt.reference, "failed"))
    assert ob()[0]["status"] == "failed" and rt.calls == 1


def test_receipt_before_a_process_death_turns_the_stale_row_into_sent(rt, monkeypatch):
    auto_send(monkeypatch)
    rt.script = ["crash_after_accept"]
    with pytest.raises(SimulatedCrash):
        whatsapp_agent.handle_incoming(payload("wamid.c1"))
    whatsapp_agent.handle_incoming(receipt(rt.reference))
    assert ob()[0]["status"] == "sending"                                    # a fresh attempt belongs to its sender
    cl.recover_outbound(stale_after=0)
    assert ob()[0]["status"] == "sent" and rt.calls == 1


def test_meta_transport_puts_the_reference_in_the_request(monkeypatch):
    import requests
    seen = {}

    class R:
        status_code, headers = 200, {}

        def json(self):
            return {"messages": [{"id": "x"}]}
    monkeypatch.setattr(requests, "post", lambda *a, **k: seen.update(k) or R())
    monkeypatch.setenv("WA_ACCESS_TOKEN", "t")
    cl.MetaCloudTransport("acct").send_text("1", "b", reference="abc")
    assert json.loads(seen["data"])["biz_opaque_callback_data"] == "abc"


# ---------------------------------------------------------------- recall through the gateway
def test_history_search_is_scoped_to_one_account_and_requires_the_capability(rt):
    import agent_system
    whatsapp_agent.handle_incoming(payload("wamid.s1", text="invoice alpha 100%"))
    whatsapp_agent.handle_incoming(payload("wamid.s2", account="acct2", text="invoice beta"))
    conv = f"meta_cloud:{ACCT}:{SENDER}"
    assert [r["text"] for r in cl.search_history(conv, "invoice")] == ["invoice alpha 100%"]
    assert cl.search_history(conv, "%") and cl.search_history(conv, "_nomatch_") == [] and cl.search_history(conv, "") == []
    scope = "user:oracle-owner"
    ok = agent_system.create_agent(scope, "reader", "researcher", "x", ["channel.read", "channel.account.meta_cloud." + ACCT])
    no = agent_system.create_agent(scope, "stranger", "researcher", "x", ["channel.read"])
    run = lambda a: json.dumps(gw.invoke(gw.Request("channel.search", {"conversation_id": conv, "query": "invoice"}, scope,
                                                    actor="agent", agent_id=a)), ensure_ascii=False)
    assert "alpha" in run(ok) and "beta" not in run(ok) and "agent_access_denied" in run(no) and "alpha" not in run(no)


# ---------------------------------------------------------------- proactive engine
def test_unanswered_appears_after_the_threshold_and_closes_after_a_reply(rt):
    mid = draft("are you there?")
    assert proactive.scan()["created"] == 0                                   # too recent
    age_events(5)
    assert proactive.scan()["created"] == 1 and proactive.open_items()[0]["excerpt"] == "are you there?"
    assert rt.calls == 0                                                      # the engine never sends
    cl.approve_and_send(mid)
    proactive.scan()
    assert [i for i in proactive.open_items() if i["kind"] == "unanswered"] == []


def test_items_keep_accounts_apart_and_copy_no_message_text():
    whatsapp_agent.handle_incoming(payload("wamid.p1", text="TEXT-ONE"))
    whatsapp_agent.handle_incoming(payload("wamid.p2", account="acct2", text="TEXT-TWO"))
    age_events(5)
    proactive.scan()
    assert [i["excerpt"] for i in proactive.open_items(account="acct2")] == ["TEXT-TWO"]
    assert "TEXT-" not in json.dumps(sql("SELECT * FROM oracle_proactive_items"))


def test_unresolved_sends_and_overdue_promises_are_raised_and_cleared(rt):
    rt.script = ["timeout_after"]
    cl.approve_and_send(draft())
    database.add_promise("Sam", "send the contract", "2000-01-01")
    database.add_promise("Sam", "someday", "soon")
    proactive.scan()
    assert sorted(i["kind"] for i in proactive.open_items() if i["priority"] == 1) == ["overdue_promise", "unresolved_send"]
    cl.resolve_unknown(ob()[0]["wa_message_id"], "not_sent", transport="meta_cloud", account=ACCT, recipient=SENDER,
                       owner_authorized=True)
    proactive.scan()
    assert [i["kind"] for i in proactive.open_items() if i["priority"] == 1] == ["overdue_promise"]


def test_quiet_hours_daily_cap_and_once_only(monkeypatch):
    for n in range(4):
        database.add_promise("p", f"promise {n}", "2000-01-01")
    noon = time.mktime((2030, 1, 1, 12, 0, 0, 0, 0, -1))
    proactive.scan(noon)
    monkeypatch.setenv("ORACLE_QUIET_HOURS", "22:00-08:00")
    monkeypatch.setattr(proactive, "DAILY_NOTIFY_CAP", 3)
    assert proactive.take_notifications(noon + 11 * HOUR) == []               # 23:00
    assert len(proactive.take_notifications(noon)) == 3 and proactive.take_notifications(noon) == []
    assert len(proactive.take_notifications(noon + 25 * HOUR)) == 1           # the cap is per 24h


def test_owner_is_required_to_resolve_and_only_commitments_confirm():
    database.add_promise("p", "old", "2000-01-01")
    proactive.scan()
    item = proactive.open_items()[0]["id"]
    for args, kw in ((("done",), {}), (("confirm",), {"owner_authorized": True}), (("nonsense",), {"owner_authorized": True})):
        with pytest.raises(ValueError):
            proactive.resolve_item(item, *args, **kw)
    proactive.resolve_item(item, "dismissed", owner_authorized=True)
    proactive.scan()
    assert proactive.open_items() == []                                        # dismissed stays dismissed


@pytest.mark.parametrize("text,expected", [("I'll send it tomorrow", 0.7), ("هكلمك النهارده", 0.7), ("هشوف وأقولك", 0.45),
                                           ("thanks, see the file", None), ("ذهبت امبارح", None)])
def test_commitment_heuristic(text, expected):
    found = proactive.commitment_in(text, time.time())
    assert (found[0] if found else None) == expected


def test_worker_pass_runs_the_scan_and_new_tables_are_wipeable():
    database.add_promise("p", "old", "2000-01-01")
    assert channel_worker.RecoveryWorker(owner="w").tick()["proactive_new"] == 1
    assert {"oracle_proactive_items", "oracle_writing_corrections"} <= set(database.SENSITIVE_TABLES)
    database.panic_wipe(["oracle_proactive_items", "oracle_writing_corrections"])
    assert proactive.open_items() == []


# ---------------------------------------------------------------- registry
def test_registry_claims_match_the_code():
    for row, cap in zip(integrations.health(), integrations.CAPABILITIES):
        assert row["health"] == ("loadable" if cap.entry else "absent"), cap.name
        assert cap.status in ("implemented", "unverified_externally", "partial", "not_implemented")
        assert bool(cap.entry) != (cap.status == "not_implemented")
        if cap.gateway_tool:
            assert cap.gateway_tool in gw._REGISTRY
    assert not os.path.isdir(os.path.join(os.path.dirname(__file__), "third_party"))
