# Qualification status, 2026-12-23

**Not production ready.** Everything below was verified on isolated databases with stand-ins unless it says otherwise.

| Phase | State | Verified how | Main gaps |
|---|---|---|---|
| 0-3 Integration, contracts, Control Center, proactive | Built earlier | Tests | See their documents |
| 4 Voice | Built | Real whisper.cpp on computer voices | Owner's microphone and voice untested |
| 4.5 Personal voice | Built | Real VoiceTut on a computer voice | Owner's voice never recorded; likeness unjudged |
| 5 MCP | Built | Stand-in server | No real third-party server; no remote transport or sandbox |
| 6 Learning | First slice | Small synthetic suites | No response-quality or hallucination evaluation |
| 7 Knowledge graph | First slice | Synthetic data | No semantic retrieval or extraction from conversations |
| 8 Identity | First slice | Synthetic data | Voice path and agents do not read it |
| 9 Mac intelligence | Exists from earlier work | Fake providers; code audit below | No display, notification or background-service control; live control not re-verified |
| 10 Specialist teams | First slice | Scenario 4, `test_agent_teams.py` | No screen or chat to create a team; no automatic specialist choice or evidence-based result review; no time or memory budgets |
| 11 End to end | 8 scenarios pass | `test_e2e_qualification.py` | Stand-ins only |
| 12 Production | Started | Backup copy tested | [Setup and recovery](../setup-and-recovery.md) and [inventory](dependency-inventory.md) written; restore never drilled; nothing checked against real services; no dependency pins or security scan |

## Mac control audit (read from the code)

| Asked for | State |
|---|---|
| Applications, windows, menus, UI elements, keyboard and mouse | Verbs in `desktop_router.py` |
| Spaces, Dock, dialogs | Through Peekaboo |
| Clipboard | Read and write verbs, gated |
| Files, developer commands, processes, system information | `local.*` tools with approvals |
| Stale-target detection, before/after check, uncertain outcomes | In `desktop_router.py` |
| Displays, notifications, background services | **Missing** |

## Specialist teams

Twelve requested roles exist as model profiles; they are not different programs. Security and evaluation agents can
only hold read access. Each agent has a tool-call budget (100, or 20 when delegated, taken from the parent). Two
workers can run independent tasks at once, but Oracle does not start a worker pool by itself.

## What the scenarios found

- A running task could not be cancelled. It can now; a step already sent is recorded, not claimed as undone.
- Sentences ending in "status" were answered as a status request, silently dropping the command.
- An MCP tool marked "read" and "write" ran without the approval a "write" tool needs.

Scenario limits: 2 uses a scripted planner and no audio; 6 covers a missing server and recognition model only; 8
simulates a crash inside one process.

## Open decision for the owner

`ai_core.py` adds matching private memories to prompts for the configured model, which may be an outside service.
