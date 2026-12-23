# Unified baseline, contracts and Control Center

> Phase 4 (voice) is recorded in [voice-intelligence.md](voice-intelligence.md).

Branch `integration/oracle-unified-baseline`, started from PR #31's head (`8bc07be`).

## Phase 0: integration baseline

| Source | How it entered |
|---|---|
| PRs #29, #30, #31 | already in the starting commit |
| PRs #25, #26, #27 (MCP lifecycle fix) | merge of `feat/oracle-unified-intelligence-platform` (`2cb3d2a`) |
| PR #28 | merge of `integration/whatsapp-writing-unification` (`f12a2f1`) |

One overlap, in `whatsapp_agent.py`. PR #28 added a claim-before-send guard on the old send path; `channel_layer` had
already replaced that path. Kept one authority: the guard is gone, its properties are tested against `channel_layer`
(`tests/test_whatsapp_draft_approval.py`), and the unused `send_whatsapp_message` helper, which could send outside the
state machine, is removed. Fixed while merging: editing a draft in the Streamlit screen and approving it always failed.

Upgrade check (run by hand, not in CI): a database created and seeded by `main`'s code, opened by this branch, kept every
row and column of its 27 tables, gained new tables, and a second initialization changed nothing. Drafts created by `main`
have no account binding and cannot be sent until the owner adopts them (`channel_layer.adopt_legacy_draft`).

The PR branches themselves were not changed by this work.

## Phase 1: contracts (partial)

`oracle_contracts.py` gives interfaces one `Item` shape over the modules that own the state. It stores nothing.

| Item | Authority |
|---|---|
| send | `channel_layer` |
| approval | `execution_policy` |
| item (inferred) | `proactive` |
| promise (confirmed) | `database.promises` |
| task | `durable_tasks` |
| audit | `capability_gateway`, `channel_layer` |

Not yet covered by contracts: users and identity, conversations, memories, agents, artifacts, projects, events.

## Phase 2: Control Center (partial)

    python3 control_center.py      # http://127.0.0.1:8765, token in ~/.personal_ai_oracle/control_center.token

Loopback only; bearer token on every `/api` route; Host allow-list; `default-src 'self'`; server text is inserted as
text, never markup. Arabic (RTL) and English, light and dark. Refreshes every 5 seconds and does not overwrite a reply
being edited. No build step and no third-party browser code.

The directive names shadcn/ui, TanStack Query and Cytoscape.js. None is used: the first two need a Node build and React
for six list views. Revisit when a workspace needs them (Cytoscape for the knowledge graph).

## Phase 3: proactive notifications (partial)

`notifications.py` is the one notification authority. Detection stays with `proactive`, `execution_policy`,
`channel_layer`, `durable_tasks` and promises; it keeps one `oracle_notifications` row per subject.

- States: pending, sending, sent, failed (up to 3 attempts), uncertain (never retried by itself), cancelled, dismissed.
- "sent" means macOS accepted the request. Focus or system settings can still hide it.
- Off until the owner enables it in the Control Center under Reminders. Also set there: quiet hours (deferred, not
  dropped), daily and weekly briefing times, a rolling 24-hour cap, language, and whether message text may appear.
- Delivered by `worker.py` (the process `local_runtime.py` supervises) and by `control_center.py` while either runs.
  Running both is safe. If neither runs, nothing is delivered.
- Snooze and dismiss change the reminder only, never the thing it is about.

It replaces `proactive.take_notifications`, which marked items and delivered nothing. APScheduler was not needed: one
60-second loop and stored due times cover this. Mobile delivery (for example ntfy) is not built: it needs a server and
credentials the owner has to choose. No automated test shows a notification; delivery was checked once by hand, where
`osascript` accepted it.

## Capability matrix

Status words: **tested** = automated tests with fakes; **browser** = also exercised by hand in a browser with a fake
transport. Nothing here is externally verified or production qualified. Versions are this repository's unless stated.

| Capability | Implementation | External project | Backend | Frontend | Security | Tests | Known limits / acceptance still open |
|---|---|---|---|---|---|---|---|
| Approve and send replies | `channel_layer` | Yeoman idea (MIT), reimplemented | working | Control Center, Streamlit | at-most-once, account-bound | tested, browser | never tried against Meta |
| Tool approvals | `execution_policy` | none | working | Control Center | one-time, scoped, expiring | tested | the preview is shown raw |
| Commitments and follow-ups | `proactive` | Memo, Sentient ideas | working | Control Center | inferred is never confirmed | tested, browser | phrase heuristic |
| Tasks: list, cancel | `durable_tasks` | none | working | Control Center | owner scope | tested | a running task cannot be cancelled |
| Audit view | `capability_gateway`, `channel_layer` | none | working | Control Center | hash chain checked | tested, browser | channel audit is not hash-chained |
| Mac notifications, briefings, snooze, quiet hours | `notifications` | none added; APScheduler, ntfy not used | working | Control Center | off by default, no message text by default, no shell | tested, browser; Mac delivery once by hand | no mobile push; no click-through from a notification; needs a running process |
| Commitment and deadline discovery from incoming messages | none | | missing | none | | | only replies the owner sent are scanned |
| Voice (speech in and out) | none | not evaluated | missing | none | | | all of Phase 4 |
| MCP manager | `peekaboo_mcp` only, one fixed server | MCP SDK not evaluated | missing | none | | | all of Phase 5 |
| Learning and evaluation | owner-edit samples only | not evaluated | partial | none | | | all of Phase 6 |
| Knowledge graph | `knowledge_graph`, `oracle_memory.relate` (pre-existing) | Graphiti, Mem0 not evaluated | partial | none | | | all of Phase 7 |
| Identity engine | writing profile only | none | missing | none | | | all of Phase 8 |
| Mac intelligence | pre-existing runtime | Peekaboo, MacWork, Open Computer Use | unchanged | none | unchanged | existing | Phase 9 not started |
| Specialist teams | `agent_system` (pre-existing) | CowAgent, LangGraph not evaluated | unchanged | none | unchanged | existing | Phase 10 not started |
| Unified search, command palette, chat, calendar, devices, settings | none | | missing | none | | | not built |

External evaluation: of the projects listed in the directive, none was evaluated for this phase. The earlier six-project
study is in `license-and-dependency-audit.md`. No dependency was added.

## Scenarios from the directive

1 (message to confirmed commitment to reminder): covered by tests in two parts, with fake delivery. 8 (restart without duplicate actions): covered for
tasks and sends by existing tests, not end to end. 2 to 7: not met.
