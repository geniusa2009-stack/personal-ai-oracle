# Unified intelligence platform

One authority (Oracle) over four concerns. This document records what was built, what each upstream project
contributed, and what is **not** verified.

## Upstream inventory (what was actually inspected)

| Project | Inspected | Taken as design input |
|---|---|---|
| CapFence (MIT, `capfencelabs/capfence`) | `core/policy.py`, `approvals.py`, `audit.py`, `chain.py`, `capabilities.py` | capability strings with hierarchy, pre-execution allow/deny/require-approval, hash-chained audit, approval bound to the call |
| Cayu (`cayu-dev/cayu`) | README, `tasks/`, `approvals/`, `runtime/`, `workflows/` layout | durable tasks, leases, resumable steps, approval waits, recovery that treats lost work explicitly |
| PersonalClaw (`PersonalClaw/PersonalClaw`) | `agents/`, `skills/` module layout, bundled `SKILL.md` format | agent lifecycle, SKILL.md format and lazy loading |
| MemoryDB (`iamfuntime/memorydb`) | **Not found.** GitHub reports the repository does not exist (or is private). Nothing was inspected or copied. | The memory design below is Oracle's own, built from the requirements list. |

No upstream code is vendored; none of the four projects is a dependency. Everything is a Python-stdlib re-implementation
inside Oracle's existing modules and tables.

## Components

* `capability_gateway.py` - the only authorization decision point. `authorize(Request) -> ALLOW | DENY | AWAITING_APPROVAL`
  with an explanation; `invoke()` authorizes then executes. Approval is `execution_policy` (one-time, expiring, bound to
  tool + exact payload digest + scope); there is no second approval engine.
* `durable_tasks.py` - leased, resumable multi-step tasks on top of `workflow_ledger`; inputs live in the existing
  encrypted checkpoint store.
* `oracle_memory.py` - additive layer over `memories` + `knowledge_graph`.
* `agent_system.py` - capability-bounded agents and SKILL.md skills. No planner: Oracle supplies the steps.
* `skills/` - two shipped example skills; the owner can add more via `ORACLE_SKILLS_DIR`.

## Authorization flow

```
caller (orchestrator | cloud job | durable task | agent | skill) -> Request(actor, agent_id, skill_id, task_id, tool, payload)
  1 classify tool -> capability + effects (unknown tool = DENY)
  2 agent ceiling (agent must be `running`), then skill ceiling (can only narrow)
  3 cloud actor: Mac-local policy (mac_intelligence.authorize_remote_action) again
  4 effects: delete -> gateway.destructive approval (always); unknown MCP effects -> gateway.mutation approval;
            local.* -> execution_policy as before; desktop.* -> desktop_router gate + lease + provider policy
  5 audit row (hash chained) before anything runs; outcome appended after
```

* Wildcards (`*`, `fs.*`) never imply a `.delete`/`.destructive` capability; `owner_full_access` never removes a deletion approval.
* Detection of deletion is not keyword-only: declared tool effects (MCP/skill registry), `command_safety` argv parsing,
  and the desktop gate's target/dialog/chord/script analysis. A tool *declared* read-only whose name or arguments say
  delete is still treated as deleting (a declaration can only tighten).
* Policy changes (tool registration, agent ceilings, MCP declarations, owner policy-file digest changes) go to a separate
  hash-chained `oracle_gateway_policy_log`.
* `local_tools.execute` and `web_browser.execute` refuse to run inside `gateway.agent_runtime(...)` unless the call came
  through the gateway. This stops Oracle's agent paths from taking a shortcut. It is **not** an OS sandbox: arbitrary
  in-process Python can import a module directly.

## Durable execution

States: `pending, running, awaiting_approval, completed, unverified, uncertain, failed, cancelled, blocked`.

* A step is persisted as in flight *before* dispatch. After a crash, an in-flight **read-only** step is requeued; an
  in-flight **mutating** step becomes `uncertain` and is never replayed. The owner reconciles it
  (`verified_applied` advances, `verified_not_applied` allows a rerun, `abandoned` cancels).
* Retries only for read-only steps, with backoff and `max_attempts`.
* Desktop `awaiting_approval`, `uncertain` and `unverified` results map directly to task states; `unverified` stops the
  task and is never promoted to memory.
* Dependencies: a task runs only when every dependency is `completed`; a failed/uncertain dependency blocks it.
* The task limit is 30 steps (the existing ledger limit); the checkpoint TTL is 168 h and is refreshed as work progresses.

## Memory

New columns on `memories` (additive, idempotent migration; legacy rows keep working and are served as `unverified`):
`status, certainty, subject_key, sensitivity, provenance_json, task_id, supersedes_id, updated_at`.

* Retrieval: BM25 + character-trigram cosine, reciprocal-rank fusion, knowledge-graph boost, token budget.
  The "semantic" channel is lexical n-gram similarity, **not** a neural embedding; `set_embedder()` accepts one.
* Same-subject update supersedes; a confirmed value is never silently overwritten (becomes `conflicted` until resolved).
* Agent claims are `assumed`; `promote()` needs a *completed, fully verified* durable task as evidence.
* Private by default. Nothing is returned for external use unless the caller asserts authorization and the memory is `shareable`.
* Consolidation keeps all originals (status changes only). Agent-initiated deletion (`memory.forget`) needs a one-time approval.
* Contradiction detection is subject-key based; free-text contradictions are not detected.

## Not verified / limitations

* All tests use isolated temp databases and fake providers/handlers. No real MacWork, Peekaboo, Open Computer Use,
  MCP server or macOS permission was exercised.
* No HTTP/UI endpoints were added for tasks, agents, memory or reconciliation; they are Python APIs.
* The audit `outcome` column is updated after the decision and is outside the hash chain.
* The orchestrator keeps its own ledger flow; durable tasks are used by agents/skills/workers and are not yet the
  orchestrator's default executor.
