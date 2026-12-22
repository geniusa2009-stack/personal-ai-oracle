"""Hardening regression tests: account-bound drafts, account-scoped authorization, composite idempotency and the
inbound event lifecycle. Fake transports only; nothing contacts WhatsApp or Meta."""
import sqlite3
import threading
import time

import pytest
from cryptography.fernet import Fernet

import capability_gateway as gw
import channel_layer as cl
import database
import db
import oracle_memory
import whatsapp_agent
import ai_core
from test_whatsapp_ecosystem import FakeTransport, meta_payload

REAL_GENERATE_REPLY = whatsapp_agent.generate_reply

SENDER = "201000000001"


class AcctTransport(FakeTransport):
    def __init__(self, name, account):
        super().__init__()
        self.name, self.account = name, account


@pytest.fixture(autouse=True)
def _isolated(monkeypatch, tmp_path):
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "hard.db"))
    monkeypatch.setenv("ORACLE_CHECKPOINT_ENCRYPTION_KEY", Fernet.generate_key().decode())
    monkeypatch.setenv("ORACLE_AUDIT_DIR", str(tmp_path / "audit"))
    monkeypatch.setenv("WA_AUTO_REPLY", "draft")
    monkeypatch.delenv("WA_AUTO_SEND_ALLOWLIST", raising=False)
    monkeypatch.setattr(cl, "_TRANSPORTS", {})
    saved = dict(gw._REGISTRY)
    oracle_memory.set_embedder(None)
    gw.ensure_builtin_tools()
    cl._register_agent_tools()
    db.init_db()
    database.init_database()
    monkeypatch.setattr(whatsapp_agent, "generate_reply", lambda text, contact, history=None: f"reply:{text}")
    yield
    gw._REGISTRY.clear()
    gw._REGISTRY.update(saved)


@pytest.fixture
def two_accounts():
    a, b = AcctTransport("meta_cloud", "A"), AcctTransport("meta_cloud", "B")
    cl.register_transport(a)
    cl.register_transport(b)
    return a, b


def payload(account, msg_id="wamid.1", sender=SENDER, text="hi"):
    p = meta_payload(msg_id, sender=sender, text=text)
    p["entry"][0]["changes"][0]["value"]["metadata"]["phone_number_id"] = account
    return p


def drafts():
    conn = database.get_conn()
    rows = [dict(r) for r in conn.execute("SELECT * FROM oracle_wa_outbound ORDER BY id").fetchall()]
    conn.close()
    return rows


def events(state=None):
    conn = database.get_conn()
    q = "SELECT * FROM oracle_channel_events WHERE kind='message'" + (" AND processing_state=?" if state else "")
    rows = [dict(r) for r in conn.execute(q, (state,) if state else ()).fetchall()]
    conn.close()
    return rows


# ====================================================================== 1. account-aware drafts
def test_drafts_carry_the_account_of_the_originating_event(two_accounts):
    whatsapp_agent.handle_incoming(payload("A", "wamid.a", text="from A"))
    whatsapp_agent.handle_incoming(payload("B", "wamid.b", text="from B"))
    da, dbb = drafts()
    assert (da["account"], da["transport"], da["recipient"]) == ("A", "meta_cloud", SENDER)
    assert (dbb["account"], dbb["transport"]) == ("B", "meta_cloud")
    assert da["conversation_id"] == f"meta_cloud:A:{SENDER}" and dbb["conversation_id"] == f"meta_cloud:B:{SENDER}"
    assert da["source_event_id"] and da["source_event_id"] != dbb["source_event_id"]
    assert da["expires_at"] > da["created_at"] and da["status"] == "draft" and da["payload_digest"]


def test_each_draft_is_sent_only_through_its_own_account(two_accounts):
    a, b = two_accounts
    whatsapp_agent.handle_incoming(payload("A", "wamid.a", text="from A"))
    whatsapp_agent.handle_incoming(payload("B", "wamid.b", text="from B"))
    da, dbb = drafts()
    assert whatsapp_agent.approve_and_send(da["wa_message_id"])["account"] == "A"
    assert whatsapp_agent.approve_and_send(dbb["wa_message_id"])["account"] == "B"
    assert a.sent == [(SENDER, "reply:from A")] and b.sent == [(SENDER, "reply:from B")]


def test_changing_account_or_transport_at_approval_is_rejected(two_accounts):
    a, b = two_accounts
    whatsapp_agent.handle_incoming(payload("A"))
    d = drafts()[0]["wa_message_id"]
    assert cl.approve_and_send(d, account="B")["error"] == "account_mismatch"
    assert cl.approve_and_send(d, transport="linked_device_bridge")["error"] == "account_mismatch"
    assert a.sent == [] and b.sent == []
    assert cl.approve_and_send(d, account="A")["ok"] and a.sent and not b.sent


def test_row_rewritten_to_another_account_is_caught_by_the_digest(two_accounts):
    a, b = two_accounts
    whatsapp_agent.handle_incoming(payload("A"))
    conn = database.get_conn()
    conn.execute("UPDATE oracle_wa_outbound SET account='B'")        # attacker/bug flips the account only
    conn.commit()
    conn.close()
    assert cl.approve_and_send(drafts()[0]["wa_message_id"])["error"] == "draft_modified"
    assert a.sent == [] and b.sent == []


def test_forged_conversation_or_account_cannot_create_a_draft(two_accounts):
    whatsapp_agent.handle_incoming(payload("A"))
    conv_a = f"meta_cloud:A:{SENDER}"
    with pytest.raises(cl.ChannelError):
        cl.create_draft(SENDER, "x", transport="meta_cloud", account="B", conversation_id=conv_a)
    with pytest.raises(cl.ChannelError):
        cl.create_draft("201999999999", "x", transport="meta_cloud", account="A", conversation_id=conv_a)
    with pytest.raises(cl.ChannelError):
        cl.create_draft(SENDER, "x", transport="meta_cloud")           # two accounts configured: account is mandatory


def test_unconfigured_account_still_gets_a_bound_draft_but_cannot_send(two_accounts):
    whatsapp_agent.handle_incoming(payload("C"))                       # no transport for account C
    d = drafts()[0]
    assert d["account"] == "C"
    assert cl.approve_and_send(d["wa_message_id"])["error"] == "transport_not_configured_for_account"
    assert two_accounts[0].sent == [] and two_accounts[1].sent == []
    assert cl.conversation(f"meta_cloud:C:{SENDER}")                    # draft still pending, not consumed
    assert drafts()[0]["status"] == "draft"


def test_payload_without_an_account_makes_an_inert_draft_until_owner_binds_it(two_accounts):
    p = payload("A")
    del p["entry"][0]["changes"][0]["value"]["metadata"]
    whatsapp_agent.handle_incoming(p)
    d = drafts()[0]
    assert d["account"] == "unknown"
    assert cl.approve_and_send(d["wa_message_id"])["error"] == "account_unknown"
    cl.adopt_legacy_draft(d["wa_message_id"], "meta_cloud", "A", owner_authorized=True)
    assert cl.approve_and_send(d["wa_message_id"])["error"] == "recipient_not_allowed"   # unknown-account history grants nothing


# ====================================================================== 2. account-scoped authorization
def test_account_a_recipient_works_and_account_b_does_not_inherit_it(two_accounts):
    a, b = two_accounts
    whatsapp_agent.handle_incoming(payload("A"))                        # SENDER wrote to account A only
    mid = cl.create_draft(SENDER, "to A", account="A")["draft_id"]
    mid_b = cl.create_draft(SENDER, "to B", account="B")["draft_id"]
    assert cl.approve_and_send(mid)["ok"]
    assert cl.approve_and_send(mid_b)["error"] == "recipient_not_allowed"
    assert b.sent == []


def test_meta_authorization_does_not_carry_to_the_bridge():
    meta, bridge = AcctTransport("meta_cloud", "A"), cl.BridgeTransport("http://127.0.0.1:9", "s", account="A")
    bridge.send_text = lambda r, t: cl.SendResult("sent", "x")
    cl.register_transport(meta)
    cl.register_transport(bridge)
    whatsapp_agent.handle_incoming(payload("A"))
    mid = cl.create_draft(SENDER, "via bridge", transport="linked_device_bridge", account="A")["draft_id"]
    assert cl.approve_and_send(mid)["error"] == "recipient_not_allowed"
    assert cl.approve_and_send(cl.create_draft(SENDER, "via meta", transport="meta_cloud", account="A")["draft_id"])["ok"]


def test_legacy_history_with_unknown_account_authorizes_nothing(two_accounts):
    db.log_wa_message(SENDER, "in", "old message", "received")          # global legacy table
    db.upsert_contact(SENDER, "Known contact")                           # global contacts table
    mid = cl.create_draft(SENDER, "x", account="A")["draft_id"]
    assert cl.approve_and_send(mid)["error"] == "recipient_not_allowed"
    conn = database.get_conn()
    conn.execute("INSERT INTO oracle_channel_conversations(conversation_id,transport,account,peer_id,kind,agent_access,updated_at)"
                 " VALUES('meta_cloud:default:%s','meta_cloud','default',?,'individual',1,1)" % SENDER, (SENDER,))
    conn.commit()
    conn.close()
    assert cl.approve_and_send(mid)["error"] == "recipient_not_allowed"  # a 'default'-account row is not A's


def test_owner_authorization_is_per_transport_account_recipient(two_accounts):
    with pytest.raises(cl.ChannelError):
        cl.authorize_recipient("meta_cloud", "A", "201555", owner_authorized=False)
    with pytest.raises(cl.ChannelError):
        cl.authorize_recipient("meta_cloud", "default", "201555", owner_authorized=True)
    cl.authorize_recipient("meta_cloud", "A", "201555", owner_authorized=True)
    assert cl.approve_and_send(cl.create_draft("201555", "ok", account="A")["draft_id"])["ok"]
    assert cl.approve_and_send(cl.create_draft("201555", "no", account="B")["draft_id"])["error"] == "recipient_not_allowed"


def test_auto_send_allowlist_is_exact_to_transport_account_sender(two_accounts, monkeypatch):
    a, b = two_accounts
    monkeypatch.setenv("WA_AUTO_REPLY", "send")
    monkeypatch.setenv("WA_AUTO_SEND_ALLOWLIST", SENDER + ",meta_cloud:B:" + SENDER)   # bare id is ignored
    whatsapp_agent.handle_incoming(payload("A", "wamid.a"))
    whatsapp_agent.handle_incoming(payload("B", "wamid.b"))
    assert a.sent == [] and len(b.sent) == 1
    p = payload("A", "wamid.c")
    del p["entry"][0]["changes"][0]["value"]["metadata"]
    monkeypatch.setenv("WA_AUTO_SEND_ALLOWLIST", f"meta_cloud:unknown:{SENDER}")
    whatsapp_agent.handle_incoming(p)                                  # unknown account never auto-sends
    assert len(b.sent) == 1 and a.sent == []


def test_history_is_isolated_per_account_and_cannot_reach_the_prompt(two_accounts, monkeypatch):
    whatsapp_agent.handle_incoming(payload("A", "wamid.a", text="secret for A"))
    whatsapp_agent.handle_incoming(payload("B", "wamid.b", text="hello B"))
    ha = database.get_chat_history(SENDER, conversation_id=f"meta_cloud:A:{SENDER}")
    hb = database.get_chat_history(SENDER, conversation_id=f"meta_cloud:B:{SENDER}")
    assert [h["incoming_message"] for h in ha] == ["secret for A"] and [h["incoming_message"] for h in hb] == ["hello B"]
    seen = {}
    monkeypatch.setattr(ai_core, "has_key", lambda: True)
    monkeypatch.setattr(ai_core, "chat", lambda messages, **k: seen.update(m=messages) or "x")
    token = whatsapp_agent._CONVERSATION.set(f"meta_cloud:B:{SENDER}")
    try:
        REAL_GENERATE_REPLY("q", {"relationship": "friend"}, history=hb)
    finally:
        whatsapp_agent._CONVERSATION.reset(token)
    assert "secret for A" not in str(seen["m"]) and "hello B" in str(seen["m"])


def test_delivery_status_is_scoped_to_its_account(two_accounts):
    a, b = two_accounts
    cl.authorize_recipient("meta_cloud", "A", "2010", owner_authorized=True)
    cl.authorize_recipient("meta_cloud", "B", "2010", owner_authorized=True)
    ra = cl.approve_and_send(cl.create_draft("2010", "x", account="A")["draft_id"])
    ids = {"A": ra["external_id"]}
    status = lambda acct: {"entry": [{"changes": [{"value": {"metadata": {"phone_number_id": acct},
                                                             "statuses": [{"id": ids["A"], "status": "read"}]}}]}]}
    whatsapp_agent.handle_incoming(status("B"))                          # same external id, wrong account
    assert drafts()[0]["delivery_state"] == ""
    whatsapp_agent.handle_incoming(status("A"))
    assert drafts()[0]["delivery_state"] == "read"


# ====================================================================== 3. composite idempotency
def test_same_external_id_on_different_accounts_and_transports_is_not_a_duplicate(two_accounts):
    bridge = cl.BridgeTransport("http://127.0.0.1:9", "s", account="A")
    cl.register_transport(bridge)
    out_a = whatsapp_agent.handle_incoming(payload("A", "SAME"))
    out_b = whatsapp_agent.handle_incoming(payload("B", "SAME"))
    out_br = whatsapp_agent.handle_bridge_event({"event": "message", "id": "SAME", "chat_id": SENDER, "text": "hi"}, "A")
    assert [o[0]["status"] for o in (out_a, out_b, out_br)] == ["draft"] * 3
    assert len(events()) == 3 and len(drafts()) == 3
    assert whatsapp_agent.handle_incoming(payload("A", "SAME"))[0]["status"] == "duplicate"


def test_legacy_processed_table_still_deduplicates_meta_replays_after_upgrade(two_accounts):
    assert db.claim_wa_message("wamid.legacy", SENDER)                    # recorded by the pre-upgrade code
    assert whatsapp_agent.handle_incoming(payload("A", "wamid.legacy"))[0]["status"] == "duplicate"
    assert drafts() == []


def test_concurrent_duplicate_deliveries_create_one_reply(two_accounts):
    outs, barrier = [], threading.Barrier(8)

    def worker():
        barrier.wait()
        outs.append(whatsapp_agent.handle_incoming(payload("A", "wamid.race"))[0]["status"])
    ts = [threading.Thread(target=worker) for _ in range(8)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert outs.count("draft") == 1 and outs.count("duplicate") == 7
    assert len(drafts()) == 1 and len(events()) == 1
    conn = db.get_conn()
    assert conn.execute("SELECT COUNT(*) c FROM wa_messages WHERE direction='in'").fetchone()["c"] == 1
    conn.close()


def test_concurrent_duplicates_with_auto_send_send_once(two_accounts, monkeypatch):
    a, _ = two_accounts
    monkeypatch.setenv("WA_AUTO_REPLY", "send")
    monkeypatch.setenv("WA_AUTO_SEND_ALLOWLIST", f"meta_cloud:A:{SENDER}")
    ts = [threading.Thread(target=lambda: whatsapp_agent.handle_incoming(payload("A", "wamid.r2"))) for _ in range(6)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert len(a.sent) == 1


def test_migration_adds_columns_preserves_legacy_rows_and_is_idempotent(tmp_path, monkeypatch):
    path = str(tmp_path / "legacy.db")
    con = sqlite3.connect(path)
    con.executescript("""CREATE TABLE whatsapp_chats(id INTEGER PRIMARY KEY AUTOINCREMENT, sender TEXT, incoming_message TEXT,
        smart_reply TEXT, timestamp TEXT);
        INSERT INTO whatsapp_chats(sender,incoming_message,smart_reply,timestamp) VALUES('2010','old','oldreply','t');
        CREATE TABLE oracle_wa_outbound(id INTEGER PRIMARY KEY AUTOINCREMENT, wa_message_id INTEGER NOT NULL UNIQUE,
        transport TEXT NOT NULL, account TEXT NOT NULL, recipient TEXT NOT NULL, payload_digest TEXT NOT NULL,
        status TEXT NOT NULL, created_by TEXT NOT NULL DEFAULT '', created_at REAL NOT NULL, expires_at REAL NOT NULL,
        approved_by TEXT NOT NULL DEFAULT '', approved_at REAL NOT NULL DEFAULT 0, attempts INTEGER NOT NULL DEFAULT 0,
        external_id TEXT NOT NULL DEFAULT '', error_class TEXT NOT NULL DEFAULT '', delivery_state TEXT NOT NULL DEFAULT '',
        updated_at REAL NOT NULL);
        INSERT INTO oracle_wa_outbound(wa_message_id,transport,account,recipient,payload_digest,status,created_at,expires_at,updated_at)
        VALUES(7,'meta_cloud','acct','2010','d','draft',1,2,1);""")
    con.commit()
    con.close()
    monkeypatch.setattr(db, "DB_PATH", path)
    database.init_database()
    database.init_database()
    conn = database.get_conn()
    chat = conn.execute("SELECT * FROM whatsapp_chats").fetchone()
    assert chat["incoming_message"] == "old" and chat["conversation_id"] == "" and chat["source_event_id"] == ""
    ob = conn.execute("SELECT * FROM oracle_wa_outbound").fetchone()
    assert ob["conversation_id"] == "" and ob["source_event_id"] == "" and ob["account"] == "acct"
    cols = {r[1] for r in conn.execute("PRAGMA table_info(oracle_channel_events)")}
    assert {"attempts", "lease_expires", "not_before", "last_error", "inbound_message_id"} <= cols
    conn.close()
    assert database.get_chat_history("2010", conversation_id="meta_cloud:acct:2010") == []   # legacy row excluded when scoped
    assert len(database.get_chat_history("2010")) == 1                                        # legacy lookup still works


# ====================================================================== 4. event lifecycle
def test_processing_failure_is_recorded_retryable_and_recovers_with_one_reply(two_accounts, monkeypatch):
    calls = {"n": 0}

    def flaky(text, contact, history=None):
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("model down")
        return "recovered"
    monkeypatch.setattr(whatsapp_agent, "generate_reply", flaky)
    out = whatsapp_agent.handle_incoming(payload("A", "wamid.f"))
    assert out[0]["status"] == "retry_pending" and drafts() == []
    e = events()[0]
    assert e["processing_state"] == "retryable" and e["last_error"] == "RuntimeError" and e["attempts"] == 1   # class only, never the message
    assert whatsapp_agent.handle_incoming(payload("A", "wamid.f"))[0]["status"] == "duplicate"      # still in backoff
    conn = database.get_conn()
    conn.execute("UPDATE oracle_channel_events SET not_before=0")
    conn.commit()
    conn.close()
    done = whatsapp_agent.retry_pending_events()
    assert done[0]["status"] == "draft" and len(drafts()) == 1
    assert events()[0]["processing_state"] == "processed" and events()[0]["attempts"] == 2
    assert whatsapp_agent.retry_pending_events() == []


def test_webhook_answers_503_when_retry_is_needed_so_meta_redelivers(two_accounts, monkeypatch):
    import hashlib, hmac, json
    monkeypatch.setenv("WA_APP_SECRET", "s3")
    monkeypatch.setattr(whatsapp_agent, "generate_reply", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom")))
    body = json.dumps(payload("A", "wamid.503")).encode()
    h = {"X-Hub-Signature-256": "sha256=" + hmac.new(b"s3", body, hashlib.sha256).hexdigest()}
    r = whatsapp_agent.create_app().test_client().post("/webhook", data=body, content_type="application/json", headers=h)
    assert r.status_code == 503 and r.get_json()["actions"][0]["status"] == "retry_pending"


def test_attempts_are_bounded_then_dead_lettered_and_not_retried(two_accounts, monkeypatch):
    monkeypatch.setattr(whatsapp_agent, "generate_reply", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("always")))
    for _ in range(cl.MAX_ATTEMPTS + 2):
        whatsapp_agent.handle_incoming(payload("A", "wamid.dead"))
        conn = database.get_conn()
        conn.execute("UPDATE oracle_channel_events SET not_before=0, lease_expires=0 WHERE processing_state IN ('retryable','claimed')")
        conn.commit()
        conn.close()
    e = events()[0]
    assert e["processing_state"] == "dead_letter" and e["attempts"] == cl.MAX_ATTEMPTS and drafts() == []
    assert whatsapp_agent.retry_pending_events() == []
    assert whatsapp_agent.handle_incoming(payload("A", "wamid.dead"))[0]["status"] == "duplicate"
    assert cl.list_events("dead_letter")[0]["last_error"]


def test_non_recoverable_errors_fail_once_without_retry(two_accounts, monkeypatch):
    monkeypatch.setattr(whatsapp_agent, "generate_reply", lambda *a, **k: (_ for _ in ()).throw(ValueError("bad input")))
    assert whatsapp_agent.handle_incoming(payload("A", "wamid.v"))[0]["status"] == "failed"
    assert events()[0]["processing_state"] == "failed" and whatsapp_agent.retry_pending_events() == []


def test_crash_mid_processing_is_recovered_after_the_lease_without_duplicating_outputs(two_accounts):
    ev = cl.normalize_meta_payload(payload("A", "wamid.crash", text="crash me"))[0]
    claim = cl.claim_event(ev)
    assert claim["claimed"]
    # the process died after creating the draft and history but before marking the event processed
    cl.create_draft(SENDER, "reply:crash me", account="A", conversation_id=ev.conversation_id, source_event_id=claim["event_id"])
    database.save_chat(SENDER, "crash me", "reply:crash me", conversation_id=ev.conversation_id, source_event_id=claim["event_id"])
    assert whatsapp_agent.handle_incoming(payload("A", "wamid.crash", text="crash me"))[0]["status"] == "duplicate"   # lease still live
    conn = database.get_conn()
    conn.execute("UPDATE oracle_channel_events SET lease_expires=1")
    conn.commit()
    conn.close()
    out = whatsapp_agent.retry_pending_events()
    assert len(out) == 1 and out[0]["status"] == "draft"
    assert len(drafts()) == 1 and len(database.get_chat_history(SENDER, conversation_id=ev.conversation_id)) == 1
    assert events()[0]["processing_state"] == "processed"
    conn = db.get_conn()
    assert conn.execute("SELECT COUNT(*) c FROM wa_messages WHERE direction='in'").fetchone()["c"] == 1
    conn.close()


def test_retry_after_auto_send_does_not_resend(two_accounts, monkeypatch):
    a, _ = two_accounts
    monkeypatch.setenv("WA_AUTO_REPLY", "send")
    monkeypatch.setenv("WA_AUTO_SEND_ALLOWLIST", f"meta_cloud:A:{SENDER}")
    whatsapp_agent.handle_incoming(payload("A", "wamid.once"))
    conn = database.get_conn()
    conn.execute("UPDATE oracle_channel_events SET processing_state='claimed', lease_expires=1")   # crash right after sending
    conn.commit()
    conn.close()
    whatsapp_agent.retry_pending_events()
    assert len(a.sent) == 1 and len(drafts()) == 1


def test_event_status_is_inspectable_without_message_content(two_accounts):
    whatsapp_agent.handle_incoming(payload("A", "wamid.i", text="private words"))
    rows = cl.list_events()
    assert rows[0]["processing_state"] == "processed" and "private words" not in str(rows)


def test_new_whatsapp_tables_are_covered_by_the_panic_wipe_list():
    for t in ("oracle_channel_events", "oracle_channel_conversations", "oracle_wa_outbound", "oracle_channel_audit",
              "oracle_voice_samples", "oracle_voice_profiles", "oracle_media"):
        assert t in database.SENSITIVE_TABLES
