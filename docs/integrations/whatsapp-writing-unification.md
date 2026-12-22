# WhatsApp and writing integration audit

> **Superseded (integration baseline).** This audit came from PR #28. Its claim-before-send guard was replaced by the
> account-bound outbound state machine in `channel_layer.py`, which is the only send path. Its security properties are
> tested in `tests/test_whatsapp_draft_approval.py`. The text below is kept as the historical record.

## Verified baseline

This audit was performed against `feat/oracle-unified-intelligence-platform` at
`4f6ccc07fb36cd0c805872a0e178952280d7f05c`.

- `ai_core.py` is already the shared multi-provider model router.
- `whatsapp_agent.py` calls `ai_core.chat(..., task_type="fast")` and uses a
  relationship-specific prompt plus per-sender recent chat history.
- `content_factory.py` calls the same `ai_core` with the writer role and uses
  recent `entries` rows as style samples.
- `db.py` and `database.py` share the same SQLite connection/path, but expose
  separate feature-oriented APIs. `database.py` owns `whatsapp_chats` and
  generated content; `db.py` owns contacts, message drafts and the base tables.
- `oracle_memory.py` and `agent_system.py` exist on the unified branch, but
  the WhatsApp and content paths do not yet use them as a common channel runtime.
- The unified-platform design document explicitly states that durable tasks are
  not yet the orchestrator's default executor and that there are no HTTP/UI
  endpoints for tasks, agents, memory or reconciliation.

## Confirmed gap fixed in this branch

Previously, `approve_and_send(message_id, wa_id, body)` sent caller-provided
recipient/body values before checking the stored draft. It could therefore send
a different message or send to a different recipient than the draft the user
reviewed.

The implementation now atomically claims a pending draft only when all of these
match the stored row: message id, recipient, body, direction=`draft`, and
status=`draft`. The row transitions to `sending` before the network call, so
a repeated or concurrent approval cannot dispatch the same draft a second time.
A mismatch is rejected before network I/O.

## Integration boundaries

- Meta Cloud API remains the official WhatsApp transport already used by
  `whatsapp_agent.py`.
- The Ghost Bridge is a separate personal-device transport and is not silently
  substituted for Meta Cloud API. It needs its own adapter and explicit runtime
  policy before it can share the channel interface.
- Model routing remains in `ai_core.py`; channel adapters must not create
  competing provider clients.
- Contact conversation history must remain scoped to its sender. Personal voice
  samples must come only from owner-authorized sources and must not include
  other people's incoming messages as examples of the owner's style.
- Sending remains approval-gated by default. Any automatic-send mode is a
  separately configured policy, not an incidental consequence of agent access.

## Next implementation sequence

1. Introduce a shared personal-voice service with explicit source selection,
   bounded samples, profile versioning and tests. Route Content Factory through it.
2. Add WhatsApp channel context through the same service while keeping sender
   history separate from owner style samples.
3. Add a transport adapter contract, then implement Meta Cloud API and Ghost
   Bridge adapters without duplicating AI, memory or approval logic.
4. Connect channel conversations and generated content to Oracle memory/tasks
   through the capability gateway; add scoped retrieval and approval records.
5. Add integration tests for sender isolation, duplicate webhooks, approval
   replay, model failure, transport failure and uncertain send outcomes.

## Verification status

The regression tests added in this branch cover exact-draft matching and
single-use claiming. They have been authored but have not been executed in this
GitHub-only session. No live WhatsApp request was sent. No production behavior
is claimed from the presence of these tests.
