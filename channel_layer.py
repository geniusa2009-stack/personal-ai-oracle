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
import threading
import time
import uuid
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlparse

import database
import db

GRAPH_API_VERSION = os.environ.get("WA_GRAPH_API_VERSION", "v21.0")
DRAFT_TTL_SECONDS = int(os.environ.get("WA_DRAFT_TTL_HOURS", "24")) * 3600
CONVERSATION_KINDS = ("individual", "group", "business", "unknown", "system")


class ChannelError(RuntimeError):
    pass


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
    account = "default"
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
    return None


class MetaCloudTransport(Transport):
    """Official WhatsApp Cloud API. Text send/receive and delivery statuses; no group or contact metadata."""
    name = "meta_cloud"
    capabilities = frozenset({"receive_text", "send_text", "delivery_status", "receive_media_meta", "webhook_signature"})

    def __init__(self, account: str | None = None, per_minute: int = 30) -> None:
        self.account = account or os.environ.get("WA_PHONE_NUMBER_ID", "") or "default"
        self._limiter = _RateLimiter(per_minute)

    def send_text(self, recipient: str, body: str) -> SendResult:
        import requests
        token = os.environ.get("WA_ACCESS_TOKEN", "")
        phone_id = os.environ.get("WA_PHONE_NUMBER_ID", "")
        if not token or not phone_id:
            return SendResult("unavailable", error_class="not_configured")
        wait = self._limiter.acquire()
        if wait:
            return SendResult("rejected", error_class="rate_limited", retry_after=wait)
        url = f"https://graph.facebook.com/{GRAPH_API_VERSION}/{phone_id}/messages"
        payload = {"messaging_product": "whatsapp", "to": recipient, "type": "text", "text": {"body": body}}
        try:
            r = requests.post(url, headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
                              data=json.dumps(payload), timeout=(5, 25))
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

    def __init__(self, base_url: str, secret: str, account: str = "default", capabilities: frozenset | None = None) -> None:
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
            r = requests.post(f"{self.base_url}/send", data=raw, timeout=(3, 20),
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
    if name == "meta_cloud" and not any(k.startswith("meta_cloud:") for k in _TRANSPORTS):
        register_transport(MetaCloudTransport())
    if account:
        t = _TRANSPORTS.get(f"{name}:{account}")
    else:
        t = next((v for k, v in _TRANSPORTS.items() if k.startswith(name + ":")), None)
    if t is None:
        raise ChannelError(f"transport {name!r} is not configured")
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
            acct = account or _dict(value.get("metadata")).get("phone_number_id") or "default"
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
                        message_type="status", metadata={"errors": [e.get("code") for e in _list(st.get("errors")) if isinstance(e, dict)]}))
    return out


def normalize_bridge_event(payload: dict, account: str = "default") -> list[ChannelEvent]:
    """Oracle's bridge contract: {event:'message', id, chat_id, sender_id, is_group, type, text, timestamp, media?}."""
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


def ingest(ev: ChannelEvent, *, display_name: str = "") -> dict[str, Any]:
    """Persist an event once. Returns {duplicate, event_id, conversation_id, kind}. Safe under webhook retries."""
    conn = _conn()
    try:
        cur = conn.execute(
            "INSERT OR IGNORE INTO oracle_channel_events(event_id,idempotency_key,transport,account,external_id,kind,"
            "conversation_id,sender_id,recipient_id,group_id,message_type,delivery_state,reply_to,media_json,metadata_json,"
            "processing_state,provenance,event_ts,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (ev.event_id, ev.idempotency_key, ev.transport, ev.account, ev.external_id, ev.kind, ev.conversation_id,
             ev.sender_id, ev.recipient_id, ev.group_id, ev.message_type, ev.delivery_state, ev.reply_to,
             json.dumps(list(ev.media)), json.dumps(ev.metadata, default=str), "received", f"{ev.transport}:inbound",
             ev.timestamp, _now()))
        fresh = cur.rowcount == 1
        if fresh and ev.kind == "message":
            _upsert_conversation(conn, ev, display_name)
        if fresh and ev.kind == "status":
            conn.execute("UPDATE oracle_wa_outbound SET delivery_state=?, updated_at=? WHERE external_id=? AND external_id<>''",
                         (ev.delivery_state, _now(), ev.external_id))
        conn.commit()
        return {"duplicate": not fresh, "event_id": ev.event_id, "conversation_id": ev.conversation_id, "kind": ev.kind}
    finally:
        conn.close()


def mark_event(event_id: str, state: str) -> None:
    conn = _conn()
    try:
        conn.execute("UPDATE oracle_channel_events SET processing_state=? WHERE event_id=?", (state, event_id))
        conn.commit()
    finally:
        conn.close()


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


def create_draft(recipient: str, body: str, *, transport: str = "meta_cloud", account: str | None = None,
                 created_by: str = "oracle") -> dict[str, Any]:
    """Store a pending draft. Nothing is transmitted."""
    if not isinstance(recipient, str) or not recipient.strip() or not isinstance(body, str) or not body.strip():
        raise ChannelError("recipient and body are required")
    t = get_transport(transport, account)
    if not t.supports("send_text"):
        raise ChannelError(f"transport {transport} does not support send_text")
    mid = db.log_wa_message(recipient.strip(), "draft", body, "draft")
    conn = _conn()
    try:
        now = _now()
        conn.execute(
            "INSERT INTO oracle_wa_outbound(wa_message_id,transport,account,recipient,payload_digest,status,created_by,"
            "created_at,expires_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
            (mid, t.name, t.account, recipient.strip(), payload_digest(t.name, t.account, recipient.strip(), body),
             "draft", created_by, now, now + DRAFT_TTL_SECONDS, now))
        conn.commit()
    finally:
        conn.close()
    audit(created_by, "draft_created", f"{t.name}:{t.account}:{recipient.strip()}", draft_id=mid)
    return {"draft_id": mid, "transport": t.name, "account": t.account}


def _recipient_allowed(conn, transport: str, account: str, recipient: str) -> bool:
    """Replies only: the recipient must have contacted us on this transport/account, unless the owner opened it."""
    if os.environ.get("WA_ALLOW_NEW_RECIPIENTS", "") == "1":
        return True
    row = conn.execute("SELECT 1 FROM oracle_channel_conversations WHERE transport=? AND peer_id=?",
                       (transport, recipient)).fetchone()
    if row:
        return True
    legacy = conn.execute("SELECT 1 FROM wa_messages WHERE wa_id=? AND direction='in' LIMIT 1", (recipient,)).fetchone()
    return bool(legacy)


def approve_and_send(message_id: int, wa_id: str | None = None, body: str | None = None, *,
                     approved_by: str = "owner") -> dict[str, Any]:
    """Send the stored draft ``message_id``.

    The recipient and text ALWAYS come from the stored row. ``wa_id``/``body`` are accepted only for backward
    compatibility and rejected if they differ from the stored draft. The draft is claimed atomically exactly once.
    """
    conn = _conn()
    try:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT * FROM wa_messages WHERE id=?", (message_id,)).fetchone()
        if row is None or row["direction"] != "draft" or row["status"] != "draft":
            conn.rollback()
            return {"ok": False, "error": "draft_not_pending"}
        if (wa_id is not None and wa_id != row["wa_id"]) or (body is not None and body != row["body"]):
            conn.rollback()
            audit("system", "approval_rejected", row["wa_id"], draft_id=message_id, reason="content_mismatch")
            return {"ok": False, "error": "content_mismatch"}
        ob = conn.execute("SELECT * FROM oracle_wa_outbound WHERE wa_message_id=?", (message_id,)).fetchone()
        now = _now()
        if ob is None:                       # legacy draft created before bindings existed: bind to the stored row now
            t = get_transport("meta_cloud")
            conn.execute(
                "INSERT INTO oracle_wa_outbound(wa_message_id,transport,account,recipient,payload_digest,status,created_by,"
                "created_at,expires_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
                (message_id, t.name, t.account, row["wa_id"], payload_digest(t.name, t.account, row["wa_id"], row["body"]),
                 "draft", "legacy", now, now + DRAFT_TTL_SECONDS, now))
            ob = conn.execute("SELECT * FROM oracle_wa_outbound WHERE wa_message_id=?", (message_id,)).fetchone()
        if ob["status"] != "draft":
            conn.rollback()
            return {"ok": False, "error": "draft_not_pending"}
        if now > ob["expires_at"]:
            conn.execute("UPDATE oracle_wa_outbound SET status='expired', updated_at=? WHERE id=?", (now, ob["id"]))
            conn.execute("UPDATE wa_messages SET status='expired' WHERE id=?", (message_id,))
            conn.commit()
            return {"ok": False, "error": "draft_expired"}
        if payload_digest(ob["transport"], ob["account"], row["wa_id"], row["body"]) != ob["payload_digest"]:
            conn.rollback()
            audit("system", "approval_rejected", row["wa_id"], draft_id=message_id, reason="digest_mismatch")
            return {"ok": False, "error": "draft_modified"}
        if not _recipient_allowed(conn, ob["transport"], ob["account"], row["wa_id"]):
            conn.rollback()
            audit("system", "approval_rejected", row["wa_id"], draft_id=message_id, reason="recipient_not_allowed")
            return {"ok": False, "error": "recipient_not_allowed"}
        conn.execute("UPDATE oracle_wa_outbound SET status='sending', approved_by=?, approved_at=?, attempts=attempts+1, updated_at=? "
                     "WHERE id=?", (approved_by, now, now, ob["id"]))
        conn.execute("UPDATE wa_messages SET status='sending' WHERE id=?", (message_id,))
        conn.commit()
        transport_name, account, recipient, text = ob["transport"], ob["account"], row["wa_id"], row["body"]
        ob_id = ob["id"]
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()

    try:
        result = get_transport(transport_name, account).send_text(recipient, text)
    except Exception:                       # the call may have reached the network: outcome is unknown
        result = SendResult("unknown", error_class="exception")

    final = {"sent": ("sent", "sent"), "rejected": ("failed", "failed"), "unavailable": ("failed", "failed"),
             "unknown": ("send_unknown", "send_unknown")}[result.state]
    conn = _conn()
    try:
        conn.execute("UPDATE oracle_wa_outbound SET status=?, external_id=?, error_class=?, updated_at=? WHERE id=?",
                     (final[0], result.external_id, result.error_class, _now(), ob_id))
        conn.execute("UPDATE wa_messages SET status=?, direction=CASE WHEN ?='sent' THEN 'out' ELSE direction END WHERE id=?",
                     (final[1], final[0], message_id))
        conn.commit()
    finally:
        conn.close()
    audit(approved_by, f"send_{result.state}", f"{transport_name}:{account}:{recipient}", draft_id=message_id,
          error_class=result.error_class)
    ok = result.state == "sent"
    out: dict[str, Any] = {"ok": ok, "state": result.state, "external_id": result.external_id}
    if not ok:
        out["error"] = result.error_class or result.state
        if result.state == "unknown":
            out["needs_owner_review"] = True   # never auto-resend; see resolve_unknown
        if result.retry_after:
            out["retry_after"] = result.retry_after
    return out


def resolve_unknown(message_id: int, outcome: str, *, owner_authorized: bool = False) -> None:
    """Owner records what really happened to a send whose outcome was unknown."""
    if not owner_authorized or outcome not in ("sent", "not_sent"):
        raise ChannelError("owner must state outcome 'sent' or 'not_sent'")
    conn = _conn()
    try:
        cur = conn.execute("UPDATE oracle_wa_outbound SET status=?, updated_at=? WHERE wa_message_id=? AND status='send_unknown'",
                           ("sent" if outcome == "sent" else "failed", _now(), message_id))
        if cur.rowcount != 1:
            raise ChannelError("no unknown-outcome send for that draft")
        conn.execute("UPDATE wa_messages SET status=? WHERE id=?", ("sent" if outcome == "sent" else "failed", message_id))
        conn.commit()
    finally:
        conn.close()
    audit("owner", "resolve_unknown", "", draft_id=message_id, outcome=outcome)


# ------------------------------------------------------------------------------------------------ memory (isolated)
def contact_context(conversation_id: str, query: str, *, limit: int = 4) -> str:
    """Memory visible to ONE conversation: only its own scope. Access is audited (no content logged)."""
    import oracle_memory
    conv = conversation(conversation_id)
    if conv is None or not conv["agent_access"]:
        return ""
    scope = memory_scope(conversation_id, conv["kind"])
    block = oracle_memory.context_block(scope, query)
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


# ------------------------------------------------------------------------------------------------ agent tools
# Agents reach WhatsApp ONLY through the capability gateway. There is deliberately no "send" tool for agents:
# they can draft, and the owner approves. Group conversations stay closed to agents until the owner opens them.
def _h_draft(payload: dict, scope: str) -> dict:
    conv_id = str(payload.get("conversation_id", ""))
    conv = conversation(conv_id)
    if conv is None or not conv["agent_access"]:
        return {"ok": False, "reason": "agent_access_denied"}
    d = create_draft(conv["peer_id"], str(payload.get("body", "")), transport=conv["transport"], created_by="agent")
    return {"ok": True, **d, "status": "draft"}


def _h_recall(payload: dict, scope: str) -> dict:
    conv_id = str(payload.get("conversation_id", ""))
    return {"ok": True, "context": contact_context(conv_id, str(payload.get("query", "")))}


def _register_agent_tools() -> None:
    import capability_gateway as gw
    gw.register_tool(gw.ToolSpec("channel.draft", "channel.draft", frozenset({"write"}), _h_draft, "channel_layer"))
    gw.register_tool(gw.ToolSpec("channel.recall", "channel.read", frozenset({"read"}), _h_recall, "channel_layer"))


_register_agent_tools()
