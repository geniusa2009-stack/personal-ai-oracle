# WhatsApp operations

## Configure Meta Cloud API (unchanged variables)
`WA_ACCESS_TOKEN`, `WA_PHONE_NUMBER_ID`, `WA_VERIFY_TOKEN`, `WA_APP_SECRET`; optional `WA_GRAPH_API_VERSION` (default v21.0).
Run `python whatsapp_agent.py` (port `PORT`, default 8080). Keep all of these in the environment or a secret store, never in the repo.

## Configure the loopback bridge (optional, independent)
Not verified against a real bridge. Register in code at startup:
`channel_layer.register_transport(channel_layer.BridgeTransport("http://127.0.0.1:PORT", secret, account="dev1"))`.
The bridge must POST events to `/bridge/webhook` with `X-Oracle-Bridge-Signature: hex(HMAC-SHA256(secret, raw_body))` and accept `POST /send`.

## Policy variables
| Variable | Default | Meaning |
|---|---|---|
| `WA_AUTO_REPLY` | `draft` | `send` only has effect for allowlisted senders |
| `WA_AUTO_SEND_ALLOWLIST` | empty | comma-separated exact `transport:account:sender` entries (e.g. `meta_cloud:1234567890:2010...`); a bare sender id grants nothing; unknown accounts never auto-send |
| `WA_ACCESS_TOKEN__<account>` | unset | per-account Meta token; falls back to `WA_ACCESS_TOKEN` |
| `WA_EVENT_MAX_ATTEMPTS` / `WA_EVENT_LEASE_SECONDS` | 3 / 120 | inbound retry bound and claim lease |
| `WA_DRAFT_TTL_HOURS` | 24 | draft expiry |
| `WA_MEDIA_RETENTION_DAYS` | 7 | media expiry (deletion still needs owner approval) |
| `ORACLE_MEDIA_DIR` | `<db dir>/wa_media` | 0700 directory, files 0600 |

## Owner procedures
* Approve: `whatsapp_agent.approve_and_send(draft_id)`.
* A reply came back `send_unknown`: check the phone, then `channel_layer.resolve_unknown(draft_id, "sent"|"not_sent", owner_authorized=True)`.
* Let drafts go to someone who never wrote to this account: `channel_layer.authorize_recipient(transport, account, recipient, owner_authorized=True)` (the global `WA_ALLOW_NEW_RECIPIENTS` switch was removed).
* A draft with no/unknown account (legacy): `channel_layer.adopt_legacy_draft(id, transport, account, owner_authorized=True)`; it is refused for sending until then.
* Inspect/recover inbound events: `channel_layer.list_events(state)`; run `whatsapp_agent.retry_pending_events()` from a worker to reprocess retryable events and events whose claim lease expired. The webhook answers HTTP 503 when an event needs retry so Meta redelivers.
* Open an agent to a group: `channel_layer.set_agent_access(conversation_id, True, owner_authorized=True)`.
* Voice: `voice_engine.add_sample("owner_manual", text, content_type=...)`, then `voice_engine.build_profile(type)` for a new version.
* Health: `channel_layer.health()` lists configured transports and capabilities (no secrets).

## Tests
`.venv/bin/python -m pytest -q test_whatsapp_ecosystem.py` (isolated temp DB, fake transports, no network).
## Migration
`database.init_database()` adds seven `oracle_*` tables with `CREATE TABLE IF NOT EXISTS`; no existing table is altered or dropped.
Rollback = ignore/drop the new tables; no old data depends on them.
