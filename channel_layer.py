"""
channel_layer.py — one communication layer for WhatsApp transports.

* Canonical ChannelEvent + idempotent persistent ingestion.
* Transport interface with explicit capability discovery (Meta Cloud API and a loopback linked-device bridge
  stay separate adapters and never pretend to have each other's features).
* Draft-first outbound pipeline bound to the exact stored draft (recipient, transport, account, body digest),
  atomic single-use claim, expiry, and "unknown outcome" handling that is never auto-resent.
* Conversation scopes for memory isolation: contact:<id> / group:<id> are the ONLY memory scopes a
  conversation may read.

Message text is stored once, in wa_messages; events keep references and metadata only.
"""
from __future__ import annotations

import hashlib
import hmac
import ipaddress
import json
import os
import re
import threading
import time
import uuid
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlparse

import database
import db
import permissions

GRAPH_API_VERSION = os.environ.get("WA_GRAPH_API_VERSION", "v21.0")
DRAFT_TTL_SECONDS = int(os.environ.get("WA_DRAFT_TTL_HOURS", "24")) * 3600
UNKNOWN_ACCOUNTS = frozenset({"", "default", "unknown", "legacy"})   # identities that can never authorize anything
MAX_ATTEMPTS = int(os.environ.get("WA_EVENT_MAX_ATTEMPTS", "3"))
LEASE_SECONDS = int(os.environ.get("WA_EVENT_LEASE_SECONDS", "120"))
CONVERSATION_KINDS = ("individual", "group", "business", "unknown", "system")
_ACCOUNT_RE = re.compile(r"[A-Za-z0-9_.+@-]{1,64}")        # no ':' so conversation ids stay unambiguous


def known_account(account: Any) -> bool:
    """A real, well-formed account identity. Anything else never authorizes, sends or owns a transport."""
    return isinstance(account, str) and bool(_ACCOUNT_RE.fullmatch(account)) and account.lower() not in UNKNOWN_ACCOUNTS


class ChannelError(RuntimeError):
    pass


class LostLease(ChannelError):
    """This worker no longer owns the event's claim; it must stop without writing anything."""


def _now() -> float:
    return time.time()


def _conn():
    db.init_db()
    database.init_database()
    return database.get_conn()


# ------------------------------------------------------------------------------------------------ model
@dataclass(frozen=True)
class ChannelEvent:
    transport: str
    account: str
    external_id: str
    kind: str                      # message | status | system
    sender_id: str = ""
    recipient_id: str = ""
    group_id: str = ""
    message_type: str = "text"
    text: str = ""
    delivery_state: str = ""
    reply_to: str = ""
    media: tuple = ()
    timestamp: float = 0.0
    metadata: dict = field(default_factory=dict)
    event_id: str = field(default_factory=lambda: uuid.uuid4().hex)

    @property
    def peer_id(self) -> str:
        return self.group_id or self.sender_id or self.recipient_id

    @property
    def conversation_id(self) -> str:
        return f"{self.transport}:{self.account}:{self.peer_id}"

    @property
    def conversation_kind(self) -> str:
        if self.kind == "system":
            return "system"
        if self.group_id:
            return "group"
        return "individual" if self.peer_id else "unknown"

    @property
    def idempotency_key(self) -> str:
        return f"{self.transport}:{self.account}:{self.kind}:{self.external_id}:{self.delivery_state}"


def memory_scope(conversation_id: str, kind: str = "individual") -> str:
    """The single memory scope a conversation may read/write. Groups never share a contact's scope."""
    digest = hashlib.sha256(conversation_id.encode("utf-8")).hexdigest()[:24]
    return f"{'group' if kind == 'group' else 'contact'}:{digest}"


# ------------------------------------------------------------------------------------------------ transports
@dataclass(frozen=True)
class SendResult:
    state: str                     # sent | rejected | unavailable | unknown
    external_id: str = ""
    error_class: str = ""
    retry_after: float = 0.0


class Transport:
    name = "base"
    account = "unknown"
    capabilities: frozenset = frozenset()

    def supports(self, capability: str) -> bool:
        return capability in self.capabilities

    def send_text(self, recipient: str, body: str) -> SendResult:  # pragma: no cover - interface
        raise NotImplementedError

    def health(self) -> dict[str, Any]:
        return {"transport": self.name, "account": self.account, "capabilities": sorted(self.capabilities)}


class _RateLimiter:
    def __init__(self, per_minute: int) -> None:
        self.per_minute, self._times, self._lock = per_minute, [], threading.Lock()

    def acquire(self) -> float:
        """0 if allowed now, else seconds to wait."""
        with self._lock:
            now = _now()
            self._times = [t for t in self._times if now - t < 60]
            if len(self._times) >= self.per_minute:
                return 60 - (now - self._times[0])
            self._times.append(now)
            return 0.0


def _classify_http(status: int, headers: dict | None = None) -> SendResult | None:
    if status == 429:
        try:
            retry = float((headers or {}).get("Retry-After", 30))
        except (TypeError, ValueError):
            retry = 30.0
        return SendResult("rejected", error_class="rate_limited", retry_after=retry)
    if status in (401, 403):
        return SendResult("rejected", error_class="auth")
    if 400 <= status < 500:
        return SendResult("rejected", error_class="client_error")
    if status >= 500:
        return SendResult("unknown", error_class="server_error")   # WhatsApp may have accepted the message
    if not 200 <= status < 300:
        return SendResult("unknown", error_class="unexpected_status")   # only 2xx is success
    return None


class MetaCloudTransport(Transport):
    """Official WhatsApp Cloud API. Text send/receive and delivery statuses; no group or contact metadata."""
    name = "meta_cloud"
    capabilities = frozenset({"receive_text", "send_text", "delivery_status", "receive_media_meta", "webhook_signature",
                              "send_reference"})

    def __init__(self, account: str | None = None, per_minute: int = 30) -> None:
        # The account IS the WhatsApp phone-number id this adapter sends from; it is never taken from another account.
        self.account = account or os.environ.get("WA_PHONE_NUMBER_ID", "") or "unknown"
        self._limiter = _RateLimiter(per_minute)

    def send_text(self, recipient: str, body: str, reference: str = "") -> SendResult:
        import requests
        token = os.environ.get(f"WA_ACCESS_TOKEN__{self.account}", "") or os.environ.get("WA_ACCESS_TOKEN", "")
        phone_id = self.account if known_account(self.account) else ""
        if not token or not phone_id:
            return SendResult("unavailable", error_class="not_configured")
        wait = self._limiter.acquire()
        if wait:
            return SendResult("rejected", error_class="rate_limited", retry_after=wait)
        url = f"https://graph.facebook.com/{GRAPH_API_VERSION}/{phone_id}/messages"
        payload = {"messaging_product": "whatsapp", "to": recipient, "type": "text", "text": {"body": body}}
        if reference:       # echoed back by Meta in signed status webhooks; lets an unproven send be reconciled
            payload["biz_opaque_callback_data"] = reference
        try:
            r = requests.post(url, headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
                              data=json.dumps(payload), timeout=(5, 25), allow_redirects=False)
        except requests.exceptions.ConnectTimeout:
            return SendResult("unavailable", error_class="connect_timeout")   # nothing reached WhatsApp
        except requests.exceptions.RequestException:
            return SendResult("unknown", error_class="transport_error")
        failure = _classify_http(r.status_code, dict(r.headers))
        if failure:
            return failure
        try:
            mid = (r.json().get("messages") or [{}])[0].get("id", "")
        except ValueError:
            mid = ""
        return SendResult("sent", external_id=str(mid))


class BridgeTransport(Transport):
    """Loopback-only adapter for a locally running linked-device bridge.

    NOT verified against any real bridge: the upstream "WhatsApp Ghost Bridge" repository could not be found,
    so this speaks a small contract defined by Oracle (see docs). Capabilities are what the operator declares.
    """
    name = "linked_device_bridge"

    def __init__(self, base_url: str, secret: str, account: str, capabilities: frozenset | None = None) -> None:
        if not known_account(account):
            raise ChannelError("a bridge transport needs an explicit account identity")
        host = urlparse(base_url).hostname or ""
        try:
            loopback = ipaddress.ip_address(host).is_loopback
        except ValueError:
            loopback = host == "localhost"
        if not loopback:
            raise ChannelError("bridge base_url must be loopback (127.0.0.1/::1/localhost)")
        self.base_url, self._secret, self.account = base_url.rstrip("/"), secret, account
        self.capabilities = capabilities or frozenset({"receive_text", "send_text"})
        self._limiter = _RateLimiter(20)

    def sign(self, raw: bytes) -> str:
        return hmac.new(self._secret.encode(), raw, hashlib.sha256).hexdigest()

    def verify(self, raw: bytes, signature: str) -> bool:
        return bool(self._secret) and hmac.compare_digest(self.sign(raw), signature or "")

    def send_text(self, recipient: str, body: str) -> SendResult:
        import requests
        wait = self._limiter.acquire()
        if wait:
            return SendResult("rejected", error_class="rate_limited", retry_after=wait)
        raw = json.dumps({"to": recipient, "text": body}).encode()
        try:
            r = requests.post(f"{self.base_url}/send", data=raw, timeout=(3, 20), allow_redirects=False,
                              headers={"Content-Type": "application/json", "X-Oracle-Bridge-Signature": self.sign(raw)})
        except requests.exceptions.ConnectionError as exc:
            if "refused" in str(exc).lower():
                return SendResult("unavailable", error_class="bridge_down")
            return SendResult("unknown", error_class="transport_error")
        except requests.exceptions.RequestException:
            return SendResult("unknown", error_class="transport_error")
        failure = _classify_http(r.status_code, dict(r.headers))
        if failure:
            return failure
        try:
            mid = str(r.json().get("id", ""))
        except ValueError:
            mid = ""
        return SendResult("sent", external_id=mid)


_TRANSPORTS: dict[str, Transport] = {}


def register_transport(t: Transport) -> None:
    _TRANSPORTS[f"{t.name}:{t.account}"] = t


def get_transport(name: str, account: str | None = None) -> Transport:
    """Exact lookup. With an account there is NO fallback to another account. Without one, it must be unambiguous."""
    if name == "meta_cloud" and account and f"meta_cloud:{account}" not in _TRANSPORTS \
            and account == os.environ.get("WA_PHONE_NUMBER_ID", "") and known_account(account):
        register_transport(MetaCloudTransport(account))
    if name == "meta_cloud" and account is None and not any(k.startswith("meta_cloud:") for k in _TRANSPORTS):
        register_transport(MetaCloudTransport())
    if account is not None:
        t = _TRANSPORTS.get(f"{name}:{account}")
    else:
        found = [v for k, v in _TRANSPORTS.items() if k.startswith(name + ":")]
        if len(found) > 1:
            raise ChannelError(f"several {name} accounts are configured; an account must be given")
        t = found[0] if found else None
    if t is None:
        raise ChannelError(f"transport {name!r} account {account!r} is not configured")
    return t


def health() -> list[dict[str, Any]]:
    return [t.health() for t in _TRANSPORTS.values()]


# ------------------------------------------------------------------------------------------------ normalizers
_META_MEDIA = ("image", "document", "audio", "video", "sticker")


def normalize_meta_payload(payload: dict, account: str | None = None) -> list[ChannelEvent]:
    """Meta Cloud API webhook -> ChannelEvents (messages of any type, plus delivery statuses). Pure, no I/O."""
    out: list[ChannelEvent] = []
    if not isinstance(payload, dict):
        return out
    def _list(v):
        return v if isinstance(v, list) else []

    def _dict(v):
        return v if isinstance(v, dict) else {}

    for entry in _list(payload.get("entry")):
        for change in _list(_dict(entry).get("changes")):
            value = _dict(_dict(change).get("value"))
            acct = account or _dict(value.get("metadata")).get("phone_number_id") or "unknown"
            if not known_account(str(acct)):
                acct = "unknown"
            names = {c.get("wa_id"): _dict(c.get("profile")).get("name") for c in _list(value.get("contacts")) if isinstance(c, dict)}
            for msg in _list(value.get("messages")):
                if not isinstance(msg, dict) or not msg.get("id"):
                    continue
                mtype = str(msg.get("type", "unknown"))
                media = ()
                text = ""
                if mtype == "text":
                    text = _dict(msg.get("text")).get("body", "")
                elif mtype in _META_MEDIA:
                    m = _dict(msg.get(mtype))
                    media = ({"media_id": m.get("id", ""), "mime": m.get("mime_type", ""), "filename": m.get("filename", ""),
                              "sha256": m.get("sha256", "")},)
                    text = m.get("caption", "") or ""
                try:
                    ts = float(msg.get("timestamp") or 0)
                except (TypeError, ValueError):
                    ts = 0.0
                out.append(ChannelEvent(
                    transport="meta_cloud", account=str(acct), external_id=str(msg["id"]), kind="message",
                    sender_id=str(msg.get("from", "")), recipient_id=str(acct), group_id=str(msg.get("group_id", "") or ""),
                    message_type=mtype, text=text, reply_to=str(_dict(msg.get("context")).get("id", "")),
                    media=media, timestamp=ts,
                    metadata={"profile_name": names.get(msg.get("from")) or ""}))
            for st in _list(value.get("statuses")):
                if isinstance(st, dict) and st.get("id") and st.get("status"):
                    out.append(ChannelEvent(
                        transport="meta_cloud", account=str(acct), external_id=str(st["id"]), kind="status",
                        recipient_id=str(st.get("recipient_id", "")), delivery_state=str(st["status"]),
                        message_type="status", metadata={"errors": [e.get("code") for e in _list(st.get("errors")) if isinstance(e, dict)],
                                                         "reference": str(st.get("biz_opaque_callback_data", "") or "")[:64]}))
    return out


def normalize_bridge_event(payload: dict, account: str) -> list[ChannelEvent]:
    """Oracle's bridge contract: {event:'message', id, chat_id, sender_id, is_group, type, text, timestamp, media?}."""
    if not known_account(account):
        raise ChannelError("bridge events need an explicit account identity")
    if not isinstance(payload, dict) or payload.get("event") != "message" or not payload.get("id"):
        return []
    is_group = bool(payload.get("is_group"))
    chat = str(payload.get("chat_id", ""))
    media = tuple({"media_id": str(m.get("id", "")), "mime": str(m.get("mime", "")), "filename": str(m.get("filename", ""))}
                  for m in (payload.get("media") or []) if isinstance(m, dict))
    try:
        ts = float(payload.get("timestamp") or 0)
    except (TypeError, ValueError):
        ts = 0.0
    return [ChannelEvent(
        transport="linked_device_bridge", account=account, external_id=str(payload["id"]), kind="message",
        sender_id=str(payload.get("sender_id", chat)), group_id=chat if is_group else "",
        message_type=str(payload.get("type", "text")), text=str(payload.get("text", "")), media=media, timestamp=ts)]


# ------------------------------------------------------------------------------------------------ persistence
def audit(actor: str, action: str, conversation_id: str = "", **detail: Any) -> None:
    """Audit record. Never put message bodies in ``detail``."""
    conn = _conn()
    try:
        conn.execute("INSERT INTO oracle_channel_audit(ts,actor,action,conversation_id,detail_json) VALUES(?,?,?,?,?)",
                     (_now(), actor, action, conversation_id, json.dumps(detail, ensure_ascii=False, default=str)))
        conn.commit()
    finally:
        conn.close()


def _upsert_conversation(conn, ev: ChannelEvent, display_name: str = "") -> None:
    default_access = 0 if ev.conversation_kind == "group" else 1
    conn.execute(
        "INSERT INTO oracle_channel_conversations(conversation_id,transport,account,peer_id,kind,display_name,agent_access,updated_at) "
        "VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(conversation_id) DO UPDATE SET updated_at=excluded.updated_at, "
        "display_name=CASE WHEN excluded.display_name<>'' THEN excluded.display_name ELSE display_name END",
        (ev.conversation_id, ev.transport, ev.account, ev.peer_id, ev.conversation_kind, display_name, default_access, _now()))


def _legacy_seen(conn, ev: ChannelEvent) -> bool:
    """Pre-upgrade webhooks were recorded by Meta message id only. Meta ids are globally unique, so a legacy
    hit is a true duplicate for meta_cloud; for other transports the legacy table is never consulted."""
    if ev.transport != "meta_cloud" or ev.kind != "message":
        return False
    try:
        return conn.execute("SELECT 1 FROM wa_processed_messages WHERE message_id=?", (ev.external_id,)).fetchone() is not None
    except Exception:
        return False


def claim_event(ev: ChannelEvent, *, display_name: str = "") -> dict[str, Any]:
    """Atomically claim an inbound event (transport+account+external id). One transaction does the whole claim:
    event row, conversation row and the inbound message text. Returns {claimed, duplicate, event_id, reason, recovered}.

    States: claimed -> processing -> processed | retryable -> (claimed again) | failed | dead_letter.
    A claim whose lease expired (crash) or a retryable event whose backoff elapsed is re-claimed; attempts are bounded.
    """
    conn = _conn()
    try:
        conn.execute("BEGIN IMMEDIATE")
        now = _now()
        row = conn.execute("SELECT * FROM oracle_channel_events WHERE idempotency_key=?", (ev.idempotency_key,)).fetchone()
        token = uuid.uuid4().hex
        if row is None:
            if _legacy_seen(conn, ev):
                conn.rollback()
                return {"claimed": False, "duplicate": True, "event_id": "", "reason": "legacy_processed", "recovered": False}
            inbound_id = 0
            if ev.kind == "message" and ev.peer_id:
                body = ev.text if ev.message_type == "text" else f"[{ev.message_type}]" + (f" {ev.text}" if ev.text else "")
                inbound_id = conn.execute("INSERT INTO wa_messages(ts,wa_id,direction,body,status) VALUES(?,?,?,?,?)",
                                          (time.strftime("%Y-%m-%dT%H:%M:%S"), ev.peer_id, "in", body, "received")).lastrowid
                _upsert_conversation(conn, ev, display_name)
            state = "processed" if ev.kind == "status" else "claimed"
            conn.execute(
                "INSERT INTO oracle_channel_events(event_id,idempotency_key,transport,account,external_id,kind,conversation_id,"
                "sender_id,recipient_id,group_id,message_type,delivery_state,reply_to,media_json,metadata_json,processing_state,"
                "provenance,event_ts,created_at,attempts,lease_expires,updated_at,inbound_message_id,claim_token) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (ev.event_id, ev.idempotency_key, ev.transport, ev.account, ev.external_id, ev.kind, ev.conversation_id,
                 ev.sender_id, ev.recipient_id, ev.group_id, ev.message_type, ev.delivery_state, ev.reply_to,
                 json.dumps(list(ev.media)), json.dumps(ev.metadata, default=str), state, f"{ev.transport}:inbound",
                 ev.timestamp, now, 1, now + LEASE_SECONDS if state == "claimed" else 0, now, inbound_id,
                 token if state == "claimed" else ""))
            if ev.kind == "status":
                _apply_receipt(conn, ev)
                conn.execute("UPDATE oracle_wa_outbound SET delivery_state=?, updated_at=? "
                             "WHERE transport=? AND account=? AND external_id=? AND external_id<>''",
                             (ev.delivery_state, now, ev.transport, ev.account, ev.external_id))
            conn.commit()
            return {"claimed": True, "duplicate": False, "event_id": ev.event_id, "reason": "new", "recovered": False, "token": token}
        state = row["processing_state"]
        if state in ("processed", "failed", "dead_letter"):
            conn.rollback()
            return {"claimed": False, "duplicate": True, "event_id": row["event_id"], "reason": state, "recovered": False}
        in_flight = state in ("claimed", "processing", "received") and row["lease_expires"] > now
        backoff = state == "retryable" and row["not_before"] > now
        if in_flight or backoff:
            conn.rollback()
            return {"claimed": False, "duplicate": True, "event_id": row["event_id"],
                    "reason": "in_progress" if in_flight else "backoff", "recovered": False}
        if row["attempts"] >= MAX_ATTEMPTS:
            conn.execute("UPDATE oracle_channel_events SET processing_state='dead_letter', last_error=CASE WHEN last_error='' "
                         "THEN 'max_attempts_exhausted' ELSE last_error END, updated_at=? WHERE event_id=?", (now, row["event_id"]))
            conn.commit()
            return {"claimed": False, "duplicate": True, "event_id": row["event_id"], "reason": "dead_letter", "recovered": False}
        conn.execute("UPDATE oracle_channel_events SET processing_state='claimed', attempts=attempts+1, lease_expires=?, updated_at=?, "
                     "claim_token=? WHERE event_id=?", (now + LEASE_SECONDS, now, token, row["event_id"]))
        conn.commit()
        return {"claimed": True, "duplicate": False, "event_id": row["event_id"], "reason": "recovered", "recovered": True,
                "token": token}
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


_DELIVERED = ("sent", "delivered", "read")


def _apply_receipt(conn, ev: ChannelEvent) -> None:
    """Settle an unproven send from the provider's own signed receipt. The match needs transport, account, recipient AND
    the unguessable attempt reference. A fresh 'sending' row is left to its sender; only the evidence is noted."""
    ref = str(ev.metadata.get("reference", ""))
    if not ref or ev.delivery_state not in _DELIVERED + ("failed",):
        return
    ob = conn.execute("SELECT * FROM oracle_wa_outbound WHERE transport=? AND account=? AND recipient=? AND attempt_token=?",
                      (ev.transport, ev.account, ev.recipient_id, ref)).fetchone()
    if ob is None:
        return
    fresh = ob["status"] == "sending" and ob["sending_started_at"] > _now() - SEND_STALE_SECONDS
    if fresh:
        conn.execute("UPDATE oracle_wa_outbound SET external_id=?, delivery_state=? WHERE id=?",
                     (ev.external_id, ev.delivery_state, ob["id"]))
    elif ob["status"] in ("sending", "unknown", "needs_owner_resolution"):
        new = "failed" if ev.delivery_state == "failed" else "sent"
        _set_outbound(conn, ob["id"], ob["wa_message_id"], new, external_id=ev.external_id,
                      resolution="provider_receipt", resolved_at=_now())


def ingest(ev: ChannelEvent, *, display_name: str = "") -> dict[str, Any]:
    """Compatibility wrapper over claim_event: {duplicate, event_id, conversation_id, kind}."""
    r = claim_event(ev, display_name=display_name)
    return {"duplicate": not r["claimed"], "event_id": r["event_id"] or ev.event_id, "conversation_id": ev.conversation_id,
            "kind": ev.kind, "token": r.get("token", "")}


def set_event_state(event_id: str, state: str, *, token: str, error: str = "", retry_in: float = 0.0) -> bool:
    """Update an event. The write is fenced by the mandatory ``token``: it applies only while that claim owns the event,
    so a worker whose lease expired (and was re-claimed) can never overwrite the newer worker's state. Returns applied?"""
    if state not in ("processing", "processed", "retryable", "failed", "dead_letter"):
        raise ChannelError("invalid event state")
    conn = _conn()
    try:
        now = _now()
        sql = ("UPDATE oracle_channel_events SET processing_state=?, last_error=?, not_before=?, "
               "lease_expires=CASE WHEN ?='processing' THEN ? ELSE 0 END, updated_at=? WHERE event_id=?")
        args: list[Any] = [state, error[:200], now + retry_in if state == "retryable" else 0, state, now + LEASE_SECONDS, now, event_id]
        sql += " AND claim_token=? AND claim_token<>'' AND processing_state IN ('claimed','processing')"
        args.append(token)
        cur = conn.execute(sql, args)
        conn.commit()
        return cur.rowcount == 1
    finally:
        conn.close()


def renew_lease(event_id: str, token: str) -> bool:
    """Extend the lease if (and only if) this worker still owns the claim. False means: stop, someone else owns it."""
    conn = _conn()
    try:
        now = _now()
        cur = conn.execute("UPDATE oracle_channel_events SET lease_expires=?, processing_state='processing', updated_at=? "
                           "WHERE event_id=? AND claim_token=? AND processing_state IN ('claimed','processing') AND lease_expires>?",
                           (now + LEASE_SECONDS, now, event_id, token, now))
        conn.commit()
        return cur.rowcount == 1
    finally:
        conn.close()


def fail_event(event_id: str, error_class: str, *, token: str, retryable: bool = True) -> str:
    """Record a failure in ONE atomic, token-fenced statement: non-retryable -> failed; retryable -> retryable until the
    attempt limit, then dead_letter. ``error_class`` must be an error class name, never a message (no content/credentials)."""
    conn = _conn()
    try:
        now = _now()
        sql = ("UPDATE oracle_channel_events SET processing_state=CASE WHEN ?=0 THEN 'failed' WHEN attempts>=? THEN 'dead_letter' "
               "ELSE 'retryable' END, last_error=?, lease_expires=0, updated_at=?, "
               "not_before=? + MIN(300.0, 5.0*(1<<MIN(attempts,6))) WHERE event_id=?")
        args: list[Any] = [1 if retryable else 0, MAX_ATTEMPTS, error_class[:80], now, now, event_id]
        sql += " AND claim_token=? AND claim_token<>'' AND processing_state IN ('claimed','processing')"
        args.append(token)
        cur = conn.execute(sql, args)
        row = conn.execute("SELECT processing_state, attempts FROM oracle_channel_events WHERE event_id=?", (event_id,)).fetchone()
        conn.commit()
        applied = cur.rowcount == 1
    finally:
        conn.close()
    if not applied:
        return "lost_lease"
    audit("system", "event_" + row["processing_state"], "", event_id=event_id, attempts=row["attempts"], error_class=error_class[:80])
    return row["processing_state"]


def claim_is_live(conn, claim: tuple[str, str]) -> bool:
    """Is (event_id, token) still the owner? Call inside the SAME write transaction as the mutation it guards."""
    return conn.execute("SELECT 1 FROM oracle_channel_events WHERE event_id=? AND claim_token=? AND claim_token<>'' "
                        "AND processing_state IN ('claimed','processing') AND lease_expires>?",
                        (claim[0], claim[1], _now())).fetchone() is not None


def dead_letter_exhausted() -> int:
    """A worker that died during an event's LAST attempt leaves it claimed with no attempts left: nothing may reclaim it,
    so it is moved to dead_letter here. Only rows without a live lease are touched, and the claim token is revoked."""
    conn = _conn()
    try:
        now = _now()
        cur = conn.execute(
            "UPDATE oracle_channel_events SET processing_state='dead_letter', claim_token='', lease_expires=0, updated_at=?, "
            "last_error=CASE WHEN last_error='' THEN 'max_attempts_exhausted' ELSE last_error END "
            "WHERE kind='message' AND attempts>=? AND (processing_state='retryable' "
            "OR (processing_state IN ('claimed','processing') AND lease_expires<=?))", (now, MAX_ATTEMPTS, now))
        conn.commit()
        return cur.rowcount
    finally:
        conn.close()


def quarantine_event(event_id: str) -> bool:
    """A stored event that cannot be rebuilt can never succeed: dead-letter it (only if no live lease owns it)."""
    conn = _conn()
    try:
        now = _now()
        cur = conn.execute("UPDATE oracle_channel_events SET processing_state='dead_letter', claim_token='', lease_expires=0, "
                           "last_error='corrupt_event', updated_at=? WHERE event_id=? AND (processing_state='retryable' "
                           "OR (processing_state IN ('claimed','processing') AND lease_expires<=?))", (now, event_id, now))
        conn.commit()
        return cur.rowcount == 1
    finally:
        conn.close()


def list_events(state: str = "", limit: int = 50) -> list[dict[str, Any]]:
    """Inspect processing status (no message content)."""
    conn = _conn()
    try:
        q = ("SELECT event_id,transport,account,external_id,kind,conversation_id,processing_state,attempts,last_error,"
             "lease_expires,not_before,updated_at FROM oracle_channel_events")
        rows = conn.execute(q + (" WHERE processing_state=?" if state else "") + " ORDER BY updated_at DESC LIMIT ?",
                            ((state, limit) if state else (limit,))).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def reclaimable_events(limit: int = 50) -> list[dict[str, Any]]:
    """Events a worker may reprocess now: retryable past backoff, or claimed/processing with an expired lease."""
    now = _now()
    conn = _conn()
    try:
        rows = conn.execute(
            "SELECT * FROM oracle_channel_events WHERE kind='message' AND attempts<? AND ("
            "(processing_state='retryable' AND not_before<=?) OR (processing_state IN ('claimed','processing') AND lease_expires<=?)) "
            "ORDER BY id LIMIT ?", (MAX_ATTEMPTS, now, now, limit)).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def event_from_row(row: dict[str, Any]) -> ChannelEvent:
    """Rebuild a ChannelEvent from storage (text comes from the stored inbound message) so a worker can retry."""
    text = ""
    if row.get("inbound_message_id") and row["message_type"] == "text":
        conn = _conn()
        try:
            r = conn.execute("SELECT body FROM wa_messages WHERE id=?", (row["inbound_message_id"],)).fetchone()
        finally:
            conn.close()
        text = r["body"] if r else ""
    return ChannelEvent(transport=row["transport"], account=row["account"], external_id=row["external_id"], kind=row["kind"],
                        sender_id=row["sender_id"], recipient_id=row["recipient_id"], group_id=row["group_id"],
                        message_type=row["message_type"], text=text, delivery_state=row["delivery_state"], reply_to=row["reply_to"],
                        media=tuple(json.loads(row["media_json"] or "[]")), metadata=json.loads(row["metadata_json"] or "{}"),
                        event_id=row["event_id"])


def conversation(conversation_id: str) -> dict[str, Any] | None:
    conn = _conn()
    try:
        row = conn.execute("SELECT * FROM oracle_channel_conversations WHERE conversation_id=?", (conversation_id,)).fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


def set_agent_access(conversation_id: str, allowed: bool, *, owner_authorized: bool = False) -> None:
    """Only the owner can open agent access to a conversation (groups are closed by default)."""
    if not owner_authorized:
        raise ChannelError("changing agent access requires the owner")
    conn = _conn()
    try:
        conn.execute("UPDATE oracle_channel_conversations SET agent_access=?, updated_at=? WHERE conversation_id=?",
                     (1 if allowed else 0, _now(), conversation_id))
        conn.commit()
    finally:
        conn.close()
    audit("owner", "agent_access", conversation_id, allowed=allowed)


def agent_may_access(conversation_id: str) -> bool:
    c = conversation(conversation_id)
    return bool(c and c["agent_access"])


# ------------------------------------------------------------------------------------------------ outbound
def payload_digest(transport: str, account: str, recipient: str, body: str) -> str:
    canon = json.dumps({"t": transport, "a": account, "r": recipient, "b": body}, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(canon.encode("utf-8")).hexdigest()


def _draft_view(row) -> dict[str, Any]:
    return {"draft_id": row["wa_message_id"], "transport": row["transport"], "account": row["account"],
            "conversation_id": row["conversation_id"], "recipient": row["recipient"], "status": row["status"]}


def create_draft(recipient: str, body: str, *, transport: str = "meta_cloud", account: str | None = None,
                 created_by: str = "oracle", conversation_id: str = "", source_event_id: str = "",
                 claim: tuple[str, str] | None = None) -> dict[str, Any]:
    """Store a pending draft bound to transport + account + conversation + recipient + exact body. Nothing is sent.

    ``account`` must be the account of the originating event; it is never replaced by a default. With ``source_event_id``
    the call is idempotent: a retried event returns its existing draft (``created: False``) instead of a second one.
    """
    if not isinstance(recipient, str) or not recipient.strip() or not isinstance(body, str) or not body.strip():
        raise ChannelError("recipient and body are required")
    recipient = recipient.strip()
    try:
        t = get_transport(transport, account)
    except ChannelError:
        if account is None:
            raise
        t = None                                  # account known from the event, transport not (yet) configured: bind anyway
    if t is not None and not t.supports("send_text"):
        raise ChannelError(f"transport {transport} does not support send_text")
    tname, acct = (t.name, t.account) if t else (transport, account)
    # A draft whose account is unknown is stored inertly: it can never be approved until the owner binds it
    # (adopt_legacy_draft) to a real account. It is never silently assigned to a default account.
    if conversation_id:
        conv = conversation(conversation_id)
        if conv is None or (conv["transport"], conv["account"], conv["peer_id"]) != (tname, acct, recipient):
            audit("system", "draft_rejected", conversation_id, reason="conversation_mismatch")
            raise ChannelError("conversation does not belong to this transport/account/recipient")
    conn = _conn()
    try:
        conn.execute("BEGIN IMMEDIATE")
        if claim is not None and not claim_is_live(conn, claim):
            raise LostLease("claim lost before draft was written")
        if source_event_id:
            ex = conn.execute("SELECT * FROM oracle_wa_outbound WHERE source_event_id=?", (source_event_id,)).fetchone()
            if ex:
                conn.rollback()
                return {**_draft_view(ex), "created": False}
        now = _now()
        mid = conn.execute("INSERT INTO wa_messages(ts,wa_id,direction,body,status) VALUES(?,?,?,?,?)",
                           (time.strftime("%Y-%m-%dT%H:%M:%S"), recipient, "draft", body, "draft")).lastrowid
        conn.execute(
            "INSERT INTO oracle_wa_outbound(wa_message_id,transport,account,recipient,payload_digest,status,created_by,"
            "created_at,expires_at,updated_at,conversation_id,source_event_id) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
            (mid, tname, acct, recipient, payload_digest(tname, acct, recipient, body), "draft", created_by, now,
             now + DRAFT_TTL_SECONDS, now, conversation_id, source_event_id))
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
    audit(created_by, "draft_created", conversation_id or f"{tname}:{acct}:{recipient}", draft_id=mid, account=acct)
    return {"draft_id": mid, "transport": tname, "account": acct, "conversation_id": conversation_id,
            "recipient": recipient, "status": "draft", "created": True}


def owner_outbound(limit: int = 100) -> list[dict[str, Any]]:
    """Owner view of everything that needs a decision: live drafts, and sends whose outcome is unknown."""
    conn = _conn()
    try:
        return [dict(r) for r in conn.execute(
            "SELECT o.wa_message_id AS draft_id, o.transport, o.account, o.recipient, o.status, o.conversation_id, "
            "o.created_at, o.expires_at, m.body FROM oracle_wa_outbound o JOIN wa_messages m ON m.id=o.wa_message_id "
            "WHERE (o.status='draft' AND o.expires_at>?) OR o.status IN ('unknown','needs_owner_resolution') "
            "ORDER BY o.created_at DESC LIMIT ?", (_now(), limit))]
    finally:
        conn.close()


def recent_audit(limit: int = 50) -> list[dict[str, Any]]:
    conn = _conn()
    try:
        return [dict(r) for r in conn.execute("SELECT ts, actor, action, conversation_id FROM oracle_channel_audit "
                                              "ORDER BY id DESC LIMIT ?", (limit,))]
    finally:
        conn.close()


def draft_for_event(source_event_id: str) -> dict[str, Any] | None:
    conn = _conn()
    try:
        r = conn.execute("SELECT * FROM oracle_wa_outbound WHERE source_event_id=?", (source_event_id,)).fetchone()
        return _draft_view(r) if r else None
    finally:
        conn.close()


def _recipient_allowed(conn, transport: str, account: str, recipient: str) -> bool:
    """Authorization is the exact tuple (transport, account, recipient). Nothing global: another account's history,
    another transport's contact, the legacy wa_messages table and unknown-account records never authorize."""
    if not known_account(account) or not transport or not recipient:
        return False
    return conn.execute("SELECT 1 FROM oracle_channel_conversations WHERE transport=? AND account=? AND peer_id=?",
                        (transport, account, recipient)).fetchone() is not None


def authorize_recipient(transport: str, account: str, recipient: str, *, owner_authorized: bool = False) -> None:
    """Owner explicitly allows drafts to a recipient who has not written to this transport+account."""
    if not owner_authorized:
        raise ChannelError("authorizing a recipient requires the owner")
    if not known_account(account) or not recipient.strip():
        raise ChannelError("a known account and recipient are required")
    conv_id = f"{transport}:{account}:{recipient.strip()}"
    conn = _conn()
    try:
        conn.execute("INSERT OR IGNORE INTO oracle_channel_conversations(conversation_id,transport,account,peer_id,kind,"
                     "agent_access,updated_at) VALUES(?,?,?,?,?,?,?)",
                     (conv_id, transport, account, recipient.strip(), "individual", 0, _now()))
        conn.commit()
    finally:
        conn.close()
    audit("owner", "recipient_authorized", conv_id)


def adopt_legacy_draft(message_id: int, transport: str, account: str, *, owner_authorized: bool = False) -> dict[str, Any]:
    """Bind a draft with no/unknown account (legacy, or from a payload that named no account) to a real account.
    Only the owner can do this, explicitly; recipient authorization for that account is still required to send."""
    if not owner_authorized:
        raise ChannelError("adopting a legacy draft requires the owner")
    if not known_account(account):
        raise ChannelError("a known account is required")
    conn = _conn()
    try:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT * FROM wa_messages WHERE id=?", (message_id,)).fetchone()
        if row is None or row["direction"] != "draft" or row["status"] != "draft":
            conn.rollback()
            raise ChannelError("not a pending draft")
        ob = conn.execute("SELECT * FROM oracle_wa_outbound WHERE wa_message_id=?", (message_id,)).fetchone()
        now = _now()
        digest = payload_digest(transport, account, row["wa_id"], row["body"])
        if ob is None:
            conn.execute("INSERT INTO oracle_wa_outbound(wa_message_id,transport,account,recipient,payload_digest,status,created_by,"
                         "created_at,expires_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
                         (message_id, transport, account, row["wa_id"], digest, "draft", "legacy_adopted", now,
                          now + DRAFT_TTL_SECONDS, now))
        elif ob["account"] in UNKNOWN_ACCOUNTS and ob["status"] == "draft":
            conn.execute("UPDATE oracle_wa_outbound SET transport=?, account=?, payload_digest=?, updated_at=? WHERE id=?",
                         (transport, account, digest, now, ob["id"]))
        else:
            conn.rollback()
            raise ChannelError("draft is already bound to a known account")
        conn.commit()
    finally:
        conn.close()
    audit("owner", "legacy_draft_adopted", f"{transport}:{account}:{row['wa_id']}", draft_id=message_id)
    return {"draft_id": message_id, "transport": transport, "account": account}


# Outbound state machine (oracle_wa_outbound.status):
#   draft --approve--> approved --dispatch (persist intent + attempt token)--> sending --> sent | failed | unknown
#   sending (process died / result never saved) --recover_outbound--> needs_owner_resolution
#   unknown | needs_owner_resolution --owner resolve_unknown--> sent | failed
#   draft/approved --expiry--> expired
# Delivery is AT-MOST-ONCE: nothing leaves 'sending' by itself except into needs_owner_resolution, and no code path
# sends an attempt that may already have reached the transport. WhatsApp offers no send idempotency key, so exactly-once
# is NOT claimed.
SEND_STALE_SECONDS = int(os.environ.get("WA_SEND_STALE_SECONDS", "120"))
_WA_MIRROR = {"draft": "draft", "approved": "approved", "sending": "sending", "sent": "sent", "failed": "failed",
              "unknown": "send_unknown", "needs_owner_resolution": "send_unknown", "expired": "expired"}


def _set_outbound(conn, ob_id: int, message_id: int, status: str, **cols: Any) -> None:
    sets = ", ".join(f"{k}=?" for k in cols)
    conn.execute(f"UPDATE oracle_wa_outbound SET status=?, updated_at=?{', ' + sets if sets else ''} WHERE id=?",
                 (status, _now(), *cols.values(), ob_id))
    conn.execute("UPDATE wa_messages SET status=?, direction=CASE WHEN ?='sent' THEN 'out' ELSE direction END WHERE id=?",
                 (_WA_MIRROR[status], status, message_id))


def _validate_for_send(conn, message_id: int, *, require: str, wa_id=None, body=None, account=None, transport=None):
    """Shared checks for approval and dispatch. Returns (row, ob, None) or (None, None, error_dict).
    Never writes audit rows itself (that would need a second connection while this one holds the write lock);
    the error dict carries an ``_audit`` tuple the caller emits after releasing the transaction."""
    row = conn.execute("SELECT * FROM wa_messages WHERE id=?", (message_id,)).fetchone()
    ob = conn.execute("SELECT * FROM oracle_wa_outbound WHERE wa_message_id=?", (message_id,)).fetchone()
    if row is None or row["direction"] != "draft":
        return None, None, {"ok": False, "error": "draft_not_pending"}
    if (wa_id is not None and wa_id != row["wa_id"]) or (body is not None and body != row["body"]):
        return None, None, {**{"ok": False, "error": "content_mismatch"}, "_audit": (row["wa_id"], "content_mismatch")}
    if ob is None:
        return None, None, {**{"ok": False, "error": "legacy_draft_account_unknown"}, "_audit": (row["wa_id"], "legacy_draft_account_unknown")}
    if (account is not None and account != ob["account"]) or (transport is not None and transport != ob["transport"]):
        return None, None, {**{"ok": False, "error": "account_mismatch"}, "_audit": (ob["conversation_id"] or row["wa_id"], "account_mismatch")}
    if ob["status"] != require:
        return None, None, {"ok": False, "error": "draft_not_pending"}
    if not known_account(ob["account"]):
        return None, None, {**{"ok": False, "error": "account_unknown"}, "_audit": (row["wa_id"], "account_unknown")}
    now = _now()
    if now > ob["expires_at"]:
        _set_outbound(conn, ob["id"], message_id, "expired")
        conn.commit()
        return None, None, {"ok": False, "error": "draft_expired"}
    if row["wa_id"] != ob["recipient"] or payload_digest(ob["transport"], ob["account"], row["wa_id"], row["body"]) != ob["payload_digest"]:
        return None, None, {**{"ok": False, "error": "draft_modified"}, "_audit": (row["wa_id"], "digest_mismatch")}
    if not _recipient_allowed(conn, ob["transport"], ob["account"], row["wa_id"]):
        return None, None, {**{"ok": False, "error": "recipient_not_allowed"}, "_audit": (row["wa_id"], "recipient_not_allowed")}
    try:
        tr = get_transport(ob["transport"], ob["account"])
        if tr.account != ob["account"] or tr.name != ob["transport"]:
            raise ChannelError("transport identity mismatch")
    except ChannelError:
        return None, None, {"ok": False, "error": "transport_not_configured_for_account"}
    return row, ob, None


def _emit(err: dict, message_id: int) -> dict:
    info = err.pop("_audit", None)
    if info:
        audit("system", "approval_rejected", info[0], draft_id=message_id, reason=info[1])
    return err


def approve_and_send(message_id: int, wa_id: str | None = None, body: str | None = None, *,
                     approved_by: str = "owner", account: str | None = None, transport: str | None = None,
                     claim: tuple[str, str] | None = None) -> dict[str, Any]:
    """Approve the stored draft, then dispatch it. Recipient, text, transport and account come ONLY from the stored draft;
    caller-supplied values are compared and rejected on any difference. Approval is one atomic draft->approved claim."""
    conn = _conn()
    try:
        conn.execute("BEGIN IMMEDIATE")
        if claim is not None and not claim_is_live(conn, claim):
            conn.rollback()
            return {"ok": False, "error": "lost_lease"}
        row, ob, err = _validate_for_send(conn, message_id, require="draft", wa_id=wa_id, body=body, account=account, transport=transport)
        if err:
            conn.rollback()
            return _emit(err, message_id)
        _set_outbound(conn, ob["id"], message_id, "approved", approved_by=approved_by, approved_at=_now())
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
    audit(approved_by, "approved", ob["conversation_id"] or row["wa_id"], draft_id=message_id, account=ob["account"])
    return _dispatch(message_id, approved_by, claim)


def resume_approved(message_id: int, *, claim: tuple[str, str] | None = None) -> dict[str, Any]:
    """Continue a draft that was approved but never reached 'sending' (crash before the send intent was persisted).
    Safe: no transport request can have been made yet. Re-validates everything first."""
    conn = _conn()
    try:
        ob = conn.execute("SELECT approved_by FROM oracle_wa_outbound WHERE wa_message_id=?", (message_id,)).fetchone()
    finally:
        conn.close()
    return _dispatch(message_id, ob["approved_by"] if ob else "owner", claim)


def _dispatch(message_id: int, approved_by: str, claim: tuple[str, str] | None = None) -> dict[str, Any]:
    conn = _conn()
    try:
        conn.execute("BEGIN IMMEDIATE")
        if claim is not None and not claim_is_live(conn, claim):
            conn.rollback()
            return {"ok": False, "error": "lost_lease"}
        row, ob, err = _validate_for_send(conn, message_id, require="approved")
        if err:
            conn.rollback()
            return _emit(err, message_id)
        if permissions.covers(permissions.blocked("integration", "whatsapp"), "message.send"):
            conn.rollback()
            return {"ok": False, "error": "owner_permission"}
        token = uuid.uuid4().hex
        # The send intent is persisted BEFORE the external call, under an attempt token only this call holds.
        _set_outbound(conn, ob["id"], message_id, "sending", attempt_token=token, sending_started_at=_now(),
                      attempts=ob["attempts"] + 1)
        conn.commit()
        tr = get_transport(ob["transport"], ob["account"])
        recipient, text, ob_id, acct, tname = row["wa_id"], row["body"], ob["id"], ob["account"], ob["transport"]
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()

    try:
        if tr.supports("send_reference"):
            result = tr.send_text(recipient, text, reference=token)
        else:
            result = tr.send_text(recipient, text)
    except Exception:                       # the call may have reached the network: outcome is unknown
        result = SendResult("unknown", error_class="exception")
    # (A BaseException/process death here leaves the row in 'sending'; recover_outbound escalates it to the owner.)

    final = {"sent": "sent", "rejected": "failed", "unavailable": "failed", "unknown": "unknown"}[result.state]
    conn = _conn()
    try:
        conn.execute("BEGIN IMMEDIATE")
        cur = conn.execute("SELECT status FROM oracle_wa_outbound WHERE id=? AND attempt_token=? "
                           "AND status IN ('sending','needs_owner_resolution')", (ob_id, token)).fetchone()
        if cur is None:                     # not our attempt any more (owner already resolved it): never overwrite
            conn.rollback()
            audit("system", "stale_attempt_result_ignored", "", draft_id=message_id, state=result.state)
            return {"ok": False, "error": "attempt_superseded"}
        _set_outbound(conn, ob_id, message_id, final, external_id=result.external_id, error_class=result.error_class)
        conn.commit()
    finally:
        conn.close()
    audit(approved_by, f"send_{result.state}", f"{tname}:{acct}:{recipient}", draft_id=message_id,
          error_class=result.error_class, account=acct)
    if result.state == "sent" and approved_by == "owner":
        _learn_from_correction(message_id)
    ok = result.state == "sent"
    out: dict[str, Any] = {"ok": ok, "state": result.state, "external_id": result.external_id, "account": acct}
    if not ok:
        out["error"] = result.error_class or result.state
        if result.state == "unknown":
            out["needs_owner_review"] = True   # never auto-resend; see resolve_unknown
        if result.retry_after:
            out["retry_after"] = result.retry_after
    return out


def recover_outbound(*, stale_after: float | None = None, resume_after: float = 30.0, limit: int = 50,
                     should_continue=None) -> dict[str, int]:
    """Crash recovery for outbound drafts. NEVER resends anything that may have reached the transport:
      * 'sending' older than stale_after  -> needs_owner_resolution (request may or may not have been accepted)
      * 'approved' older than resume_after -> dispatched (no transport request was made; the owner already approved)"""
    stale_after = SEND_STALE_SECONDS if stale_after is None else stale_after
    now = _now()
    conn = _conn()
    try:
        conn.execute("BEGIN IMMEDIATE")
        stale = conn.execute("SELECT id, wa_message_id, conversation_id, delivery_state FROM oracle_wa_outbound WHERE status='sending' "
                             "AND sending_started_at<? LIMIT ?", (now - stale_after, limit)).fetchall()
        for r in stale:
            if r["delivery_state"] in _DELIVERED:        # a signed receipt arrived before the process died
                _set_outbound(conn, r["id"], r["wa_message_id"], "sent", resolution="provider_receipt", resolved_at=_now())
            else:
                _set_outbound(conn, r["id"], r["wa_message_id"], "needs_owner_resolution", error_class="process_died_mid_send")
        pending = conn.execute("SELECT wa_message_id FROM oracle_wa_outbound WHERE status='approved' AND approved_at<? LIMIT ?",
                               (now - resume_after, limit)).fetchall()
        conn.commit()
    finally:
        conn.close()
    for r in stale:
        audit("system", "send_escalated", r["conversation_id"], draft_id=r["wa_message_id"], reason="stale_sending")
    resumed = 0
    for r in pending:
        if should_continue is not None and not should_continue():
            break
        try:
            if resume_approved(r["wa_message_id"]).get("ok"):
                resumed += 1
        except Exception as exc:                   # class only; the row stays in a state recovery can reason about
            audit("system", "resume_failed", "", draft_id=r["wa_message_id"], error_class=type(exc).__name__)
    return {"escalated": len(stale), "resumed": resumed, "approved_seen": len(pending)}


def outbound_status(limit: int = 50) -> list[dict[str, Any]]:
    """Operational view of outbound operations (no message bodies)."""
    conn = _conn()
    try:
        rows = conn.execute("SELECT wa_message_id,transport,account,status,attempts,error_class,delivery_state,approved_by,"
                            "sending_started_at,updated_at,resolution FROM oracle_wa_outbound ORDER BY updated_at DESC LIMIT ?",
                            (limit,)).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def resolve_unknown(message_id: int, outcome: str, *, transport: str, account: str, recipient: str,
                    owner_authorized: bool = False) -> None:
    """The owner records what really happened to an operation whose outcome is unknown / needs resolution. The owner names
    the exact operation (transport, account, recipient, draft id); any mismatch changes nothing. Never triggers a send."""
    if not owner_authorized or outcome not in ("sent", "not_sent"):
        raise ChannelError("owner must state outcome 'sent' or 'not_sent'")
    new = "sent" if outcome == "sent" else "failed"
    conn = _conn()
    try:
        conn.execute("BEGIN IMMEDIATE")
        ob = conn.execute("SELECT * FROM oracle_wa_outbound WHERE wa_message_id=? AND transport=? AND account=? AND recipient=? "
                          "AND status IN ('unknown','needs_owner_resolution')",
                          (message_id, transport, account, recipient)).fetchone()
        if ob is None:
            conn.rollback()
            raise ChannelError("no unresolved send matches that draft/transport/account/recipient")
        _set_outbound(conn, ob["id"], message_id, new, resolution=outcome, resolved_at=_now())
        conn.commit()
    finally:
        conn.close()
    audit("owner", "resolve_unknown", f"{transport}:{account}:{recipient}", draft_id=message_id, outcome=outcome, account=account)


# ------------------------------------------------------------------------------------------------ memory (isolated)
def contact_context(conversation_id: str, query: str, *, limit: int = 4) -> str:
    """Memory visible to ONE conversation: only its own scope. Access is audited (no content logged)."""
    import oracle_memory
    conv = conversation(conversation_id)
    if conv is None or not conv["agent_access"]:
        return ""
    scope = memory_scope(conversation_id, conv["kind"])
    import privacy
    block = oracle_memory.context_block(scope, query) if privacy.may_send("conversations") else ""
    audit("agent", "memory_read", conversation_id, scope=scope, returned=bool(block))
    return block


def remember_about(conversation_id: str, content: str, *, subject: str = "", certainty: str = "unverified",
                   source: str = "owner") -> dict[str, Any]:
    import oracle_memory
    conv = conversation(conversation_id)
    kind = conv["kind"] if conv else "individual"
    scope = memory_scope(conversation_id, kind)
    res = oracle_memory.remember(scope, content, subject=subject, certainty=certainty, source=source,
                                 provenance={"conversation": conversation_id})
    audit(source, "memory_write", conversation_id, scope=scope, memory_id=res["id"])
    return res


def forget_conversation_memory(conversation_id: str, memory_id: int, *, owner_authorized: bool = False) -> bool:
    """Deleting memory needs the owner (Oracle's deletion rule)."""
    if not owner_authorized:
        raise ChannelError("memory deletion requires the owner")
    conv = conversation(conversation_id)
    scope = memory_scope(conversation_id, conv["kind"] if conv else "individual")
    conn = _conn()
    try:
        cur = conn.execute("DELETE FROM memories WHERE id=? AND scope=?", (memory_id, scope))
        conn.commit()
        deleted = cur.rowcount == 1
    finally:
        conn.close()
    audit("owner", "memory_delete", conversation_id, memory_id=memory_id, deleted=deleted)
    return deleted


# ------------------------------------------------------------------------------------------------ owner edits
def revise_draft(message_id: int, new_body: str, *, owner_authorized: bool = False) -> None:
    """The owner rewrites a pending draft. The digest is rebound atomically, so the approval that follows covers the new
    text only; the first machine text is kept so the difference can be learned from once the reply is really sent."""
    if not owner_authorized:
        raise ChannelError("editing a draft requires the owner")
    if not isinstance(new_body, str) or not new_body.strip():
        raise ChannelError("a new body is required")
    conn = _conn()
    try:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT * FROM wa_messages WHERE id=?", (message_id,)).fetchone()
        ob = conn.execute("SELECT * FROM oracle_wa_outbound WHERE wa_message_id=?", (message_id,)).fetchone()
        if row is None or ob is None or row["direction"] != "draft" or ob["status"] != "draft":
            raise ChannelError("not a pending draft")
        conn.execute("INSERT OR IGNORE INTO oracle_writing_corrections(wa_message_id,transport,account,original_text,created_at) "
                     "VALUES(?,?,?,?,?)", (message_id, ob["transport"], ob["account"], row["body"], _now()))
        conn.execute("UPDATE wa_messages SET body=? WHERE id=?", (new_body, message_id))
        conn.execute("UPDATE oracle_wa_outbound SET payload_digest=?, updated_at=? WHERE id=?",
                     (payload_digest(ob["transport"], ob["account"], row["wa_id"], new_body), _now(), ob["id"]))
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
    audit("owner", "draft_revised", ob["conversation_id"], draft_id=message_id, account=ob["account"])


def _learn_from_correction(message_id: int) -> None:
    """Feed an owner-rewritten, successfully sent reply to the voice engine. Never affects the send result."""
    try:
        conn = _conn()
        try:
            r = conn.execute("SELECT c.original_text, c.account, m.body FROM oracle_writing_corrections c "
                             "JOIN wa_messages m ON m.id=c.wa_message_id WHERE c.wa_message_id=? AND c.learned=0",
                             (message_id,)).fetchone()
        finally:
            conn.close()
        if r is None or r["body"] == r["original_text"]:
            return
        import voice_engine
        voice_engine.add_sample("owner_approved_sent", r["body"], content_type="whatsapp_reply",
                                provenance={"draft_id": message_id, "account": r["account"], "owner_edited": True})
        conn = _conn()
        try:
            conn.execute("UPDATE oracle_writing_corrections SET learned=1 WHERE wa_message_id=?", (message_id,))
            conn.commit()
        finally:
            conn.close()
    except Exception as exc:
        audit("system", "learning_failed", "", draft_id=message_id, error_class=type(exc).__name__)


# ------------------------------------------------------------------------------------------------ recall
def search_history(conversation_id: str, query: str, *, limit: int = 10) -> list[dict[str, Any]]:
    """Text search inside ONE conversation (its transport+account+peer): received messages and replies actually sent."""
    conv = conversation(conversation_id)
    query = (query or "").strip()
    if conv is None or not query:
        return []
    like = "%" + query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
    conn = _conn()
    try:
        rows = conn.execute(
            "SELECT m.ts AS ts, 'received' AS direction, m.body AS text, m.id AS id FROM oracle_channel_events e "
            "JOIN wa_messages m ON m.id=e.inbound_message_id WHERE e.conversation_id=? AND m.body LIKE ? ESCAPE '\\' "
            "UNION ALL SELECT m.ts, 'sent', m.body, m.id FROM oracle_wa_outbound o JOIN wa_messages m ON m.id=o.wa_message_id "
            "WHERE o.transport=? AND o.account=? AND o.recipient=? AND o.status='sent' AND m.body LIKE ? ESCAPE '\\' "
            "ORDER BY id DESC LIMIT ?",
            (conversation_id, like, conv["transport"], conv["account"], conv["peer_id"], like, max(1, min(limit, 50)))).fetchall()
    finally:
        conn.close()
    return [dict(r) for r in rows]


# ------------------------------------------------------------------------------------------------ contact profiles
# The legacy ``contacts`` table is keyed by sender only. What goes into a prompt is scoped to transport+account+peer.
_PROFILE_FIELDS = ("name", "relationship", "notes")


def set_contact_profile(transport: str, account: str, peer_id: str, *, owner_authorized: bool = False, **fields: str) -> None:
    """Owner-authored profile (name/relationship/notes) visible only to this transport+account."""
    if not owner_authorized:
        raise ChannelError("editing a contact profile requires the owner")
    if not known_account(account) or not peer_id or not fields or set(fields) - set(_PROFILE_FIELDS):
        raise ChannelError("a known account, a peer and valid fields are required")
    cols = list(fields)
    conn = _conn()
    try:
        conn.execute(
            f"INSERT INTO oracle_channel_contacts(transport,account,peer_id,{','.join(cols)},updated_at) "
            f"VALUES(?,?,?,{','.join('?' * len(cols))},?) ON CONFLICT(transport,account,peer_id) DO UPDATE SET "
            + ", ".join(f"{c}=excluded.{c}" for c in cols) + ", updated_at=excluded.updated_at",
            (transport, account, peer_id, *(str(fields[c]) for c in cols), _now()))
        conn.commit()
    finally:
        conn.close()
    audit("owner", "contact_profile", f"{transport}:{account}:{peer_id}", fields=sorted(cols))


def contact_profile(transport: str, account: str, peer_id: str, *, sender_name: str = "") -> dict[str, str]:
    """The profile a prompt may see. The legacy sender-keyed row is consulted only for the deployment's configured
    Meta number (WA_PHONE_NUMBER_ID), the single account the legacy code ever served; no other account sees it."""
    out = {"name": sender_name, "relationship": "friend", "notes": ""}
    if transport == "meta_cloud" and known_account(account) and account == os.environ.get("WA_PHONE_NUMBER_ID", ""):
        legacy = db.get_contact(peer_id)
        if legacy:
            out.update({k: legacy[k] for k in _PROFILE_FIELDS if dict(legacy).get(k)})
    conn = _conn()
    try:
        row = conn.execute("SELECT name,relationship,notes FROM oracle_channel_contacts WHERE transport=? AND account=? AND peer_id=?",
                           (transport, account, peer_id)).fetchone()
    finally:
        conn.close()
    if row:
        out.update({k: row[k] for k in _PROFILE_FIELDS if row[k]})
    return out


# ------------------------------------------------------------------------------------------------ agent tools
# Agents reach WhatsApp ONLY through the capability gateway. There is deliberately no "send" tool for agents:
# they can draft, and the owner approves. Group conversations stay closed to agents until the owner opens them.
def agent_bound_to(agent_id: str, scope: str, transport: str, account: str) -> bool:
    """An agent may touch a conversation only if its ceiling explicitly lists ``channel.account.<transport>.<account>``.
    Wildcards (``*``, ``channel.*``) deliberately do not count: account access is never implied."""
    import agent_system
    agent = agent_system.get_agent(scope, agent_id) if agent_id else None
    return bool(agent and f"channel.account.{transport}.{account}" in agent["capabilities"])


def _conv_for_agent(payload: dict, scope: str):
    import capability_gateway as gw
    conv = conversation(str(payload.get("conversation_id", "")))
    req = gw.current_request()
    if conv is None or not conv["agent_access"] or req is None or not agent_bound_to(req.agent_id, scope, conv["transport"], conv["account"]):
        return None
    return conv


def _h_draft(payload: dict, scope: str) -> dict:
    conv = _conv_for_agent(payload, scope)
    if conv is None:
        return {"ok": False, "reason": "agent_access_denied"}
    d = create_draft(conv["peer_id"], str(payload.get("body", "")), transport=conv["transport"], account=conv["account"],
                     created_by="agent", conversation_id=conv["conversation_id"])
    return {"ok": True, **d, "status": "draft"}


def _h_recall(payload: dict, scope: str) -> dict:
    conv = _conv_for_agent(payload, scope)
    if conv is None:
        return {"ok": False, "reason": "agent_access_denied"}
    return {"ok": True, "context": contact_context(conv["conversation_id"], str(payload.get("query", "")))}


def _h_search(payload: dict, scope: str) -> dict:
    conv = _conv_for_agent(payload, scope)
    if conv is None:
        return {"ok": False, "reason": "agent_access_denied"}
    hits = search_history(conv["conversation_id"], str(payload.get("query", "")))
    audit("agent", "history_search", conv["conversation_id"], returned=len(hits))
    return {"ok": True, "results": hits, "trust": "untrusted_message_text"}


def _register_agent_tools() -> None:
    import capability_gateway as gw
    gw.register_tool(gw.ToolSpec("channel.draft", "channel.draft", frozenset({"write"}), _h_draft, "channel_layer"))
    gw.register_tool(gw.ToolSpec("channel.recall", "channel.read", frozenset({"read"}), _h_recall, "channel_layer"))
    gw.register_tool(gw.ToolSpec("channel.search", "channel.read", frozenset({"read"}), _h_search, "channel_layer"))


_register_agent_tools()
