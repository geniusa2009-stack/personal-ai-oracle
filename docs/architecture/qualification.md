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
| 9 Mac intelligence | Exists from earlier work | Earlier tests | Not revisited: Spaces, menus, clipboard and notification control not audited |
| 10 Specialist teams | Partial, earlier work | Scenario 4 | 7 roles of the 12 asked; no parallel execution; no resource budgets |
| 11 End to end | 8 scenarios pass | `test_e2e_qualification.py` | Stand-ins only |
| 12 Production | **Not started** | - | Needs real services, recovery drills, dependency and licence inventory, setup guide |

## What the scenarios found

- A running task could not be cancelled. It can now; a step already sent is recorded, not claimed as undone.
- Sentences ending in "status" were answered as a status request, silently dropping the command.
- An MCP tool marked "read" and "write" ran without the approval a "write" tool needs.

Scenario limits: 2 uses a scripted planner and no audio; 6 covers a missing server and recognition model only; 8
simulates a crash inside one process.

## Open decision for the owner

`ai_core.py` adds matching private memories to prompts for the configured model, which may be an outside service.
