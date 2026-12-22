# License and dependency audit: six external assistants

Checked 2026-12-22 against each repository's LICENSE file at the commit shown (shallow clone). **This is an engineering reading, not legal advice.**

**Oracle's own position:** the repository is public and has **no LICENSE file**. Until the owner chooses one, no one else has a right to reuse Oracle,
and importing copyleft or noncommercial code would force terms onto it. Decision: **no code was copied from any of the six projects**, and no
dependency was added. Capabilities were written independently from their documented behaviour.

| Project | Commit (date) | License (file) | Reuse class | Decision |
|---|---|---|---|---|
| [Sentient](https://github.com/existence-master/Sentient) | `e6d599c` (2026-11-08) | AGPL-3.0 (`LICENSE.txt`, `pyproject` says AGPL-3.0-only); GitHub reports NOASSERTION because of a commercial-distribution preamble; CLA lets the author relicense | clean-room | ideas only |
| [Memo](https://github.com/BugraAkdemir/memo) | `2f26eb1` (2026-12-05) | AGPL-3.0 | clean-room | ideas only |
| [Yeoman](https://github.com/dimitree2k/yeoman) | `4da36ca` (2026-12-21) | MIT (`UPSTREAM.md`: began from HKUDS/nanobot, MIT) | direct reuse permitted with notice | none taken; Oracle's own state machine kept |
| [MIRA](https://github.com/Vexillon-ai/MIRA) | `c3deabc` (2026-12-22) | AGPL-3.0-or-later (`LICENSE`, `NOTICE`, SPDX headers) | clean-room, or separate process after legal review | ideas only |
| [AETHON](https://github.com/mertozbas/aethon) | `4edb300` (2026-06-13) | PolyForm Noncommercial 1.0.0 | requires permission for commercial use | do not reuse |
| [goto-assistant](https://github.com/jolks/goto-assistant) | `7166c9d` (2026-04-10) | MIT | direct reuse permitted with notice | none taken (TypeScript) |

## What was inspected, and what was not
Inspected: license files, repository metadata, source layout, test and CI presence, and the module docstrings or headers of the areas in the table
below. **Not done:** full source review, dependency-tree license scan, open security issue triage, running any of the projects, their tests or CI.
The "strengths" below describe what the code says it does, not verified behaviour.

| Project | Architecture | Strongest capabilities seen | Security notes | Activity |
|---|---|---|---|---|
| Sentient | Python backend + Electron desktop, ESP32 firmware | proactivity pipeline with approve/dismiss feedback, daily brief, user model with evidence/confidence, voice, activity timeline, MCP client | broad surface (email, browser, smart home, MCP OAuth) | 72 open issues |
| Memo | Go app + Flutter UI, bundled binaries | writing twin, commitment follow-ups, briefings, delegated permissions | ships prebuilt binaries; large vendored tree | 5 open |
| Yeoman | Python gateway, overseer, bridge | durable effect gateway with `unknown_nonrepeatable`, receipt reconciliation, policy engine, group reply decisions | pre-dispatch detection by error-text matching | 7 open |
| MIRA | Rust server + web UI | channel identity linking, quiet hours, per-channel rate limit, policy engine, STT/TTS backends | in-memory rate limit | 0 open |
| AETHON | Python agents + web UI, codex proxy | specialists, approval/memory-guard hooks, session record and replay | proxy component handles third-party auth | 0 open |
| goto-assistant | Node/TypeScript | MCP servers for messaging and episodic recall, channel registry, cron via MCP | small project | 3 open |

## Third-party notices
None required: no third-party source or new dependency is included. If MIT code is copied later, add its copyright line and license text here and in the file.
