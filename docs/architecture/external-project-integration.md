# What each external project contributed

`integrations.py` is the machine-readable form of this table; a test fails if an entry names code that does not load.

| Capability | Studied in | Oracle baseline | What was done | Tests | Status |
|---|---|---|---|---|---|
| Durable outbound | Yeoman | state machine (PR #30) | unchanged, stays authoritative | reliability suite | implemented and tested |
| Delivery reconciliation | Yeoman | unknown sends needed the owner | Meta `biz_opaque_callback_data` carries the attempt token; a signed status settles it | forged / mismatched / failed / pre-crash receipts | **implemented, not verified against Meta** |
| Writing from corrections | Memo | voice engine, no edit loop | `revise_draft`; learn only owner-rewritten text after a successful send | learn / not-learn cases | implemented and tested |
| Follow-ups, commitments, briefing | Memo, Sentient | manual `promises` table | `proactive.py` (heuristic, no model) | dedupe, close, accounts, confirm | implemented and tested; no push, no UI |
| Quiet hours and caps | MIRA | none | `take_notifications` | quiet, cap, once | implemented and tested |
| Conversation recall | goto-assistant | per-conversation memory | `search_history`, gateway tool `channel.search` | scope and capability | implemented and tested |
| Channel adapters | MIRA, goto | Meta + loopback bridge | none | existing | partial |
| MCP broker | goto, Sentient | owner tool declaration | none | existing | partial: no discovery client |
| Specialist agents / SOPs | AETHON | `agent_system`, `durable_tasks` | none | existing | partial |
| Voice (STT/TTS/commands) | MIRA, Sentient | text style only | none | none | **not implemented** |
| Control center | AETHON | Streamlit app | none | none | **not implemented** |
| Identity engine (confidence, expiry, contradiction) | Sentient | `oracle_memory` provenance and conflicts, per-account contact profiles | none new | existing | partial |

## Contracts
* **Inbound event:** `channel_layer.ChannelEvent` (transport, account, external id) claimed by `claim_event`; fenced by claim token.
* **Outbound:** only `create_draft` → `approve_and_send`. A transport implements `send_text(recipient, body)`; declaring `send_reference` adds `reference=`.
* **Agent access:** only `capability_gateway` tools `channel.draft`, `channel.recall`, `channel.search`, each needing `channel.account.<transport>.<account>`.
* **Proactive item:** `oracle_proactive_items` (unique `dedupe_key`; holds references, never message text).
