# WhatsApp unified architecture

Oracle stays the platform. Nothing here adds an AI core, orchestrator or database: `ai_core` still does all model
calls, `capability_gateway` still authorizes agent actions, `oracle_memory` still stores memory, SQLite is still the only DB.

```
Meta webhook ──► whatsapp_agent.handle_incoming ─┐
Bridge webhook ► whatsapp_agent.handle_bridge_event ┤ normalize → ChannelEvent
                                                  ▼
                          channel_layer.ingest  (oracle_channel_events, idempotency_key UNIQUE)
                                                  ▼
          agent_may_access? ─no→ recorded, no reply        (groups closed by default)
                                                  ▼
   ai_core.chat ◄── voice_engine.style_context + channel_layer.contact_context (own scope only)
                                                  ▼
                 channel_layer.create_draft → wa_messages (draft) + oracle_wa_outbound (digest, expiry)
                                                  ▼  owner approves
        channel_layer.approve_and_send → atomic claim → Transport.send_text → sent | failed | send_unknown
```

## Modules
* `channel_layer.py` – `ChannelEvent`, `Transport` (+capabilities), `MetaCloudTransport`, `BridgeTransport`, idempotent ingestion,
  conversations + agent access, draft/approve/send pipeline, conversation-scoped memory, `channel.draft` / `channel.recall` gateway tools.
* `voice_engine.py` – one Personal Voice Engine used by `whatsapp_agent.generate_reply` and `content_factory`.
* `wa_media.py` – validation and safe storage of received media.
* `whatsapp_agent.py` / `content_factory.py` – now thin callers of the above.

## Transports (kept distinct)
| | Meta Cloud API | Loopback bridge |
|---|---|---|
| Status | Official; used by Oracle before this change | **Contract only – not verified against any real bridge** |
| Capabilities | receive_text, send_text, delivery_status, receive_media_meta, webhook_signature | operator-declared; default receive_text, send_text |
| Auth | `X-Hub-Signature-256` (existing) | HMAC-SHA256 `X-Oracle-Bridge-Signature`, loopback `base_url` enforced |
| Groups / group metadata | not delivered by the standard webhook; `group_id` parsed if present (unverified) | `is_group` in Oracle's contract; metadata not implemented |

"WhatsApp Ghost Bridge" could not be found, so the bridge adapter implements an Oracle-defined contract
(`{event:'message', id, chat_id, sender_id, is_group, type, text, timestamp, media?}` in; `POST /send {to,text}` out) that a
real bridge would have to be written or wrapped to speak. Do not read this as "Ghost Bridge integrated".

## Canonical event fields
`event_id, transport, account, external_id, kind(message|status|system), conversation_id, sender_id, recipient_id, group_id,
message_type, delivery_state, reply_to, media refs, metadata, processing_state, provenance, timestamp`. Message text is
stored once (`wa_messages`); events keep references only.

## Outbound rules
Default is draft. A draft binds transport, account, recipient and body in a SHA-256 digest with a 24 h expiry
(`WA_DRAFT_TTL_HOURS`). Approval re-reads the stored row, rejects caller-supplied recipient/body that differ, recomputes the
digest, checks the recipient has contacted us (unless `WA_ALLOW_NEW_RECIPIENTS=1`), and claims the draft in one
`BEGIN IMMEDIATE` transaction. Results: `sent`; `rejected`/`unavailable` → `failed`; anything that may have reached WhatsApp
(5xx, read timeout, exception) → `send_unknown`, never resent automatically, cleared only by `resolve_unknown(owner_authorized=True)`.
Auto-send needs `WA_AUTO_REPLY=send` **and** the sender in `WA_AUTO_SEND_ALLOWLIST`; otherwise it is downgraded to a draft and audited.
Agents get `channel.draft` and `channel.recall` through the gateway; there is no agent send tool.

## Memory isolation
Scopes are `contact:<hash>` / `group:<hash>` derived from `transport:account:peer`. A conversation can only read its own scope;
groups never read contact scopes. Agent access to a conversation is `agent_access` (default 1 individual, 0 group), changed only
by the owner. Reads/writes/deletes are recorded in `oracle_channel_audit` without content.

## Relationship to PR #28
PR #28 (`integration/whatsapp-writing-unification`) fixes the same approval gap by editing `whatsapp_agent.py` and `db.py`. It was
not touched or used. This branch rewrites `approve_and_send` differently, so merging both will conflict in `whatsapp_agent.py`;
they are alternatives, not additive. The owner should pick one.

## Not done
Durable tasks are not used for inbound WhatsApp processing (processing is synchronous in the webhook); no OCR/transcription/malware
scan; no outbound media; no memory expiry; no HTTP/UI for conversation access, voice profiles or unknown-send resolution; per-profile
audience adaptation is limited to content type.

## Hardening (account isolation and event lifecycle)
* **Account binding.** A draft stores transport, account, conversation id, recipient, source event id, body digest, expiry. The account always
  comes from the originating event; `get_transport(name, account)` is an exact lookup with no fallback. Approval compares any caller-supplied
  account/transport with the stored ones (`account_mismatch`) and recomputes the digest, which covers the account. A payload that names no account
  yields an inert draft (`account_unknown`) the owner must bind explicitly (`adopt_legacy_draft`).
* **Authorization = (transport, account, recipient)** via `oracle_channel_conversations`; the global `wa_messages`/`contacts` tables and
  `default`/unknown accounts authorize nothing. Chat history for prompts is read by conversation id (legacy sender-only rows are excluded).
* **One idempotency path.** `oracle_channel_events.idempotency_key = kind:transport:account:external_id[:state]` (UNIQUE) is the only live claim.
  `wa_processed_messages` is read-only history, consulted for `meta_cloud` messages only (Meta ids are globally unique), and no longer written.
* **Lifecycle.** `claimed → processing → processed | retryable → claimed | failed | dead_letter` in one `BEGIN IMMEDIATE` claim that also stores the
  inbound text. Expired leases and elapsed backoffs are reclaimable; attempts are bounded (default 3) then dead-lettered. Draft creation
  and history writes are keyed by the source event, so a retry cannot create a second reply or send twice.

## Crash-safe outbound (final hardening)
```
draft ──approve (atomic)──► approved ──dispatch: persist intent + attempt token──► sending ──► sent
  │                            │                                                     ├──► failed   (rejected / provably not accepted)
  └─expiry─► expired           └─expiry─► expired                                    └──► unknown  (timeout/5xx/exception: may have been accepted)
sending, result never saved (process died) ──recover_outbound──► needs_owner_resolution
unknown | needs_owner_resolution ──owner resolve_unknown──► sent | failed          (never triggers a send)
```
* Delivery is **at-most-once**. WhatsApp/Meta offers no send idempotency key, so exactly-once is not claimed and not attempted.
* The send intent is committed (`sending` + `attempt_token` + `sending_started_at`) **before** the transport call. The final write is fenced by that
  token; an owner resolution made in the meantime is never overwritten (`attempt_superseded`), while the late result of the same attempt is
  still recorded if the row was only escalated.
* `approved` rows (no request ever made) are the only ones recovery will send; everything that reached `sending` is only ever escalated.

| Crash point | State left behind | Recovery |
|---|---|---|
| before the send intent is saved | `approved` | `resume_approved` / worker continues; no request was made |
| during the request | `sending` | → `needs_owner_resolution`; never resent |
| after WhatsApp accepted, before result saved | `sending` | same; owner resolves `sent` |
| timeout / 5xx / exception | `unknown` | untouched by recovery; owner resolves |
| after `sent` was saved, before the event was marked processed | `sent` | event retry sees the draft's state and sends nothing |

## Inbound ownership
`claim_event` runs in `BEGIN IMMEDIATE`, increments `attempts` and issues a fresh `claim_token`. Every later write
(`set_event_state`, `renew_lease`, `fail_event`) is `WHERE claim_token=? AND state IN (claimed, processing)`, so a worker whose lease expired and was
re-claimed cannot change the newer worker's state and must stop (`lost_lease`) without creating drafts or sends. `fail_event` is a single atomic
statement: non-retryable → `failed`; retryable → `retryable` until `MAX_ATTEMPTS`, then `dead_letter`. Dead-lettered events are never reclaimed.
The webhook answers 503 only for retryable failures; permanent failures, dead letters, duplicates and lost leases answer 200.
