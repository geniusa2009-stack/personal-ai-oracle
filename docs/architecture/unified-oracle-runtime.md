# Unified runtime (actual, not aspirational)

```
 Meta webhook (HMAC)      loopback bridge (HMAC)
          \                     /
        channel_layer: ChannelEvent → claim (fenced) → whatsapp_agent
                 |                         |                 |
   contact profile + scoped memory    voice_engine      draft (stored)
                 |                  (owner samples)          |
   capability_gateway ← agents        ▲              owner revise / approve
     channel.draft|recall|search      │ learn          channel_layer outbound state machine
                                      └──── sent ──────────┘            |
                                                        signed status → receipt reconciliation
   channel_worker (started explicitly): event recovery, outbound recovery, proactive.scan
   proactive: items + briefing from stored state; never sends
```
One authority per responsibility: memory `oracle_memory`, agents `agent_system`, tasks `durable_tasks`, permissions `capability_gateway`,
outbound `channel_layer`, one SQLite database. No external assistant runs.

## Database changes (additive, idempotent; rollback = drop the two tables)
| Table | Purpose | Key | Account ownership | Retention |
|---|---|---|---|---|
| `oracle_writing_corrections` | first machine text of an owner-rewritten draft | `wa_message_id` | `transport`,`account` | until panic wipe |
| `oracle_proactive_items` | attention items | `id`, unique `dedupe_key` | `transport`,`account` (empty for owner promises) | until panic wipe |

Both are in `SENSITIVE_TABLES`. No foreign keys, matching the existing schema. Owner-only access; agents have no tool for either.

## Behaviour changes
* A WhatsApp reply prompt quotes **only hand-added** (`owner_manual`) samples. Diary entries and sent replies still shape style metrics.
* Meta sends now include an opaque per-attempt reference.

## Operations
`python proactive.py brief|scan`; `python channel_worker.py --loop` also runs the scan. `ORACLE_QUIET_HOURS` (default `23:00-08:00`),
`ORACLE_UNANSWERED_HOURS` (4), `ORACLE_NOTIFY_PER_DAY` (10).

Measured locally on 2,000 conversations: first scan 0.19 s, repeat 0.34 s, history search 4 ms. The scan is linear and runs every worker pass.
