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

## Recovery worker (explicit, not automatic)
`channel_worker.py` is **not** started by the Flask app (it has no background-task framework and a hidden thread in a web process would be surprising).
Run it yourself:
```bash
.venv/bin/python channel_worker.py --once     # one bounded pass (cron/launchd)
.venv/bin/python channel_worker.py --loop     # long-running
```
or `RecoveryWorker().start()/stop()` from your own process (one worker per process; one active worker across processes via a DB lease).
A pass: reprocesses retryable/expired-lease inbound events, escalates stuck `sending` operations to `needs_owner_resolution`, continues owner-approved
drafts that never reached `sending`. It never retries `unknown`/`needs_owner_resolution`. `RecoveryWorker().status()` and `channel_layer.outbound_status()` /
`list_events()` show counts and states without message content. Until a worker runs, nothing recovers by itself, except that Meta's redelivery after a 503
re-claims retryable events.
* Owner must act on `unknown` / `needs_owner_resolution`: check the phone, then `channel_layer.resolve_unknown(id, "sent"|"not_sent", transport=..., account=..., recipient=..., owner_authorized=True)`
  (all four identifiers must match; `outbound_status()` shows transport and account, the stored draft shows the recipient).
* Agents need `channel.account.<transport>.<account>` in their capabilities to draft/recall for that account (wildcards do not grant it).
* Test sessions are redirected to a temporary database by `conftest.py` and fail if the real `~/.personal_ai_oracle/oracle.db` changes.
* A worker renews its lease before every item and stops if it lost it; SIGTERM finishes the current item and releases the lease.
  Bridge transports are registered in the app process, so the standalone worker cannot send approved bridge drafts (they stay `approved` until expiry).
* Contact notes/relationship used in prompts are per account: `channel_layer.set_contact_profile(transport, account, peer, owner_authorized=True, ...)`.
  The older sender-keyed `contacts` row (edited in the app UI) applies **only** to the Meta account in `WA_PHONE_NUMBER_ID`.
* Events that die on their last attempt are dead-lettered by the next worker pass; unreadable stored events are dead-lettered as `corrupt_event`.
