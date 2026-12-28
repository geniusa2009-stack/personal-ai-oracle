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
| 9 Mac intelligence | Extended | Displays and services read on the real Mac; changes tested with stand-ins; one real test notification | Resolution change and service control never run for real; no access to other apps' notifications |
| 10 Specialist teams | Goal handling added | `test_local_models.py`, real runs with a local model | One tool per round; review is advisory; limits checked between steps |
| 11 End to end | 8 scenarios pass | `test_e2e_qualification.py` | Stand-ins only |
| 12 Production | Started | Recovery drill on a temporary database; pinned versions and a vulnerability scan in CI | No drill on real data; most real services unchecked |

## Mac control audit (read from the code)

| Asked for | State |
|---|---|
| Applications, windows, menus, UI elements, keyboard and mouse | Verbs in `desktop_router.py` |
| Spaces, Dock, dialogs | Through Peekaboo |
| Clipboard | Read and write verbs, gated |
| Files, developer commands, processes, system information | `local.*` tools with approvals |
| Stale-target detection, before/after check, uncertain outcomes | In `desktop_router.py` |
| Displays, background services, posting notifications | `mac_system.py`, every change needs approval |
| Reading or clearing other apps' notifications | **Not possible through any macOS API** |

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

## Privacy and permissions

See [privacy.md](privacy.md). The default is now `redacted`: private memory no longer reaches an outside model.

## Real integrations checked

| Real thing | What was checked |
|---|---|
| whisper.cpp, VoiceTut | Transcription and synthesis on computer voices |
| Firebase CLI's MCP server, signed out | Handshake; 19 tools discovered, all blocked |
| Official MCP registry, DuckDuckGo search | One generic query each |
| CoreGraphics, launchctl, macOS notifications | Read displays and services; posted one notification |

Since then: `qwen2.5:3b` through Ollama for answers, memory, planning, tool calls and team goals
([local-models.md](local-models.md)).

Not checked: any outside language model, WhatsApp or Meta, Peekaboo and MacWork control,
the cloud control plane, any signed-in MCP tool call.
