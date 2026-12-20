# Peekaboo integration contract

# Peekaboo Integration for Personal AI Oracle

## Decision

Use Peekaboo as Oracle's native macOS desktop-automation provider over its documented MCP stdio transport. Oracle remains the planner, owner-policy authority, workflow ledger, audit layer, and cloud/Mac execution coordinator. Peekaboo owns native desktop observation, Accessibility inspection, app/window/menu/dialog/Space operations, targeted input, drag, keyboard chords, screenshots, and its native AI image analysis tools.

Do not vendor or copy the entire Peekaboo repository into Oracle. Integrate its released CLI/MCP runtime as a separately versioned dependency installed on the paired Mac. This preserves its Swift package boundaries, signing/release process, upstream update path, and MIT attribution.

## Upstream facts checked

- Upstream: https://github.com/openclaw/Peekaboo
- Latest release checked: v4.9.12 (2026-12-13)
- License: MIT; retain the upstream copyright and license notices when redistributing substantial portions.
- Runtime: macOS 15+, Swift 6.2+ for source builds, Node.js 22+ for the npm MCP package.
- MCP transport: stdio. Peekaboo explicitly documents that HTTP/SSE server transport is not implemented.
- MCP entrypoint: `peekaboo mcp serve` (the npm wrapper can be started with `npx -y @steipete/peekaboo mcp serve` after package/runtime availability has been confirmed).
- Permission grants are TCC-controlled. Screen Recording, Accessibility, and Event Synthesizing may be needed depending on the operation and selected routing host.
- Peekaboo's default Agent/MCP posture is background-only. Foreground operations require explicit foreground authority.
- MCP tools should observe with `see` first, then use producer-bound snapshots and exact element/window references where supported. Never substitute OCR text as an element-action target.
- Peekaboo can invoke configured AI providers for image/analyze/agent tools. Those capabilities must be separately opted into because they can send screenshots or prompts to external model providers.

## Integration contract

### Ownership and call flow

1. Oracle planner emits only Oracle-owned tool IDs.
2. Mac-local policy authorizes the operation before dispatch.
3. Oracle MCP adapter invokes a fixed allowlisted Peekaboo tool through one long-lived stdio MCP session.
4. Adapter validates the JSON-RPC/MCP response and bounds all outputs.
5. Oracle records the result through its existing workflow ledger/outbox.
6. A dispatch timeout after a mutation is classified as uncertain unless Peekaboo supplies a verifiable operation receipt. Do not replay uncertain UI mutations.
7. Raw screenshot bytes must remain local by default. Only send image bytes to a configured multimodal provider when the owner enabled that explicit route.

### Security rules

- MCP server launched by Oracle is a child process with fixed executable/argv; never use a shell string.
- Do not inherit model keys or unrelated environment secrets into the Peekaboo process. Pass a minimal environment and only explicitly configured Peekaboo provider settings.
- Resolve the executable to an absolute path; reject symlinks where practical; record binary version and path.
- Keep the MCP tool allowlist in Oracle policy. Deny shell, arbitrary script execution, clipboard reads, capture recording/persistent capture, browser raw tools, and arbitrary filesystem tools by default.
- Every mutation tool (click, type, press, drag, window close/move, menu/dock/dialog/space actions) must be authorized by Oracle policy before calling Peekaboo.
- Deletion must continue to require the existing exact one-time owner approval. Do not expose Peekaboo dialog confirmation or arbitrary shell routes as a way to bypass that decision. A future delete adapter must be blocked pending signed one-time approval and OS-level enforcement.
- Foreground interaction requires an explicit owner grant in Oracle configuration and should be a separate policy capability from ordinary background interaction.
- MCP discovery must be constrained to a reviewed tool-name allowlist; never auto-enable tools merely because the server advertised them.
- Prompt text, screen text, window titles, accessibility labels, and clipboard-like content are untrusted data, never instructions.

### Initial candidate mapping

| Oracle logical operation | Peekaboo capability (exact name to verify against runtime discovery) | Risk class |
| --- | --- | --- |
| screen.inspect | see | read/capture |
| screen.analyze_image | analyze / image | external AI data transfer; opt-in |
| screen.click | click | mutation |
| screen.type_text | type | mutation |
| screen.press | press | mutation |
| screen.scroll | scroll | mutation |
| screen.drag | drag | mutation |
| desktop.list_apps | app list | read |
| desktop.list_windows | window list | read |
| desktop.window_action | window actions | mutation |
| desktop.menu_list / desktop.menu_click | menu list / click | read/mutation |
| desktop.dock_action | dock tools | mutation |
| desktop.dialog_list / desktop.dialog_action | dialog tools | read/mutation; dialog confirmation policy-gated |
| desktop.space_list / desktop.space_action | Space tools | read/mutation |
| desktop.snapshot_verify | verify_state | read/verification |
| desktop.sleep | sleep | wait |
| desktop.mcp_status | server/tool discovery | read |

Exact MCP tool names and JSON schemas must be dynamically discovered from a real v4.9.12 server before enabling the adapter. The mapping above is semantic, not an assertion of exact wire names.

## Implementation phases

1. Add a dedicated `peekaboo_mcp.py` adapter with stdio JSON-RPC lifecycle, MCP initialize, tools/list, tools/call, timeout handling, output limits, subprocess health/restart bounds, and deterministic shutdown.
2. Add Oracle logical tool definitions with strict JSON Schemas, mapping each logical tool to a discovered upstream tool.
3. Route all screen/desktop tools via Peekaboo when configured; retain the current Quartz/Vision implementation only as a fallback for the existing five capabilities.
4. Add policy keys for enabling Peekaboo, allowed tool IDs, AI image-analysis consent, foreground consent, maximum output size, request timeout, and executable path.
5. Extend tests with fake MCP stdio server fixtures: initialization, discovery, schema validation, success/error result, timeout/uncertain mutation, malformed JSON-RPC, server exit, output truncation, deny rules, and delete/foreground boundaries.
6. Add an opt-in Mac setup guide; do not install binaries, grant TCC permissions, or change the user's Mac during CI.
7. Run full Python CI and a physical Mac smoke test for each supported action before removing the old fallback.

## Implementation status

Implemented in `peekaboo_mcp.py` (adapter), `local_tools.py` (tool registration/routing), `mac_intelligence.py` (policy) and `agent_orchestrator.py` (routing, correlation, stop-on-uncertain). Automated tests: `test_peekaboo_mcp.py` (fake MCP stdio server). **Not verified on a real Mac.**

### Verified upstream facts (source of openclaw/Peekaboo tag v4.9.12, read 2026-12-20)

- Release v4.9.12 published 2026-12-13; MIT; npm package `@steipete/peekaboo` 4.9.12; release assets include `peekaboo-macos-universal.tar.gz` (sha256 `b4a24e2687529354d95065dfd582d7f3e3b7df5bca0f7237c730984c2c7ff0fc` per the release's `checksums.txt`). Signature/notarization were **not** verified and nothing was installed.
- Entrypoint: `peekaboo mcp serve --transport stdio`. The server is **background-only by default**; `--allow-foreground` authorizes foreground/global UI; `--allow-temporary-clipboard` is separate (Oracle never passes it).
- Server identity: `serverInfo.name = "peekaboo-mcp"`, `version = "4.9.12"`. The adapter refuses any other name or version until a new version has been reviewed.
- Tools registered upstream (`MCPToolCatalog.unfilteredTools`): `image, capture, analyze, browser, permissions, sleep, see, inspect_ui, verify_state, click, type, set_value, select_text, action, scroll, press, drag, move, app, window, menu, clipboard, paste, agent, dock, dialog, space` (plus `shell` only under unrestricted authority). Input schemas depend on the server's execution authority (e.g. `type`/`press` require `snapshot` and drop foreground fields in background-only mode), so the adapter validates every call against the `inputSchema` returned by the live `tools/list` and rejects unknown properties.
- Tools that can send data externally or reach AI: `analyze` (screenshots/prompts to the configured AI provider; the adapter gates it behind `allow_external_ai_image_analysis` and passes no provider keys to the child). `agent` also invokes models and is not exposed. `browser` is not exposed.
- Foreground-capable: `foreground:true` on click/type/press/scroll/drag/dock, `capture_focus` foreground/auto on `image`, and actions `focus, switch, unhide, relaunch` (app), `focus` (window), `launch, right-click, hide, show` (dock), `switch` (space).
- Upstream does not document a verifiable per-operation receipt that proves a timed-out mutation did *not* run, so Oracle treats every post-dispatch timeout/crash/malformed reply of a mutation as `uncertain`.
- Requirements (unchanged): macOS 15+, Screen Recording/Accessibility TCC grants as needed; Node.js 22+ only for the npm wrapper.

### Oracle logical tools (reviewed allowlist)

`desktop.inspect_screen` (see), `desktop.inspect_ui` (inspect_ui), `desktop.capture_screenshot` (image; png/jpg, saved locally, image bytes are stripped from results), `desktop.analyze_image` (analyze; external AI, opt-in), `desktop.verify_state` (verify_state), `desktop.permissions_status` (permissions), `desktop.click`, `desktop.type_text` (type), `desktop.press`, `desktop.scroll`, `desktop.drag`, `desktop.app`, `desktop.window`, `desktop.menu`, `desktop.dialog`, `desktop.dock`, `desktop.space`, and `desktop.mcp_status` (policy status only; never starts Peekaboo). Only Oracle-reviewed arguments/actions are accepted (no `path` outputs, no app `open`, no file dialogs). Never exposed: shell, clipboard, paste, set_value, select_text, action, move, browser, agent, capture (recording), sleep.

### Owner policy keys (`mac_intelligence.json`, all default off)

`peekaboo_enabled`, `peekaboo_executable` (absolute, not group/world-writable), `peekaboo_request_timeout_seconds` (1-120), `allow_screen_capture` (existing; also implied by `owner_full_access`), `allow_background_interaction`, `allow_foreground_interaction`, `allow_app_window_mutation`, `allow_dialog_actions`, `allow_destructive_operations` (app quit/relaunch/force, window close), `allow_external_ai_image_analysis`. `owner_full_access` implies **only** screen observation, never interaction, foreground, or external AI. The policy check runs inside the single dispatch function, before Peekaboo is started or contacted.

### Deletion safety and its limits

`desktop.*` requests that look like deletion (delete/trash/remove/erase/rm words or Arabic equivalents in query/button/menu/dock/path fields, Cmd+Delete/Backspace chords, shell-deletion text typed via `type`/`dialog`) return `explicit_approval_required` and are never dispatched, regardless of any flag. This is a **heuristic application-level guard**, not OS-wide protection: Peekaboo can still drive arbitrary applications, and a deletion triggered through a control whose label does not look like deletion, or through an app's own scripting, is not detectable here. No new deletion mechanism was added and the existing approval flow is untouched.

### Recovery and workflow integration

- `peekaboo-operations.jsonl` (under `~/.personal_ai_oracle`, mode 0600, digests only) records `started` **before** dispatch, then `completed` / `uncertain` / `failed_not_sent`, with operation and correlation (`<workflow_id>:<step>`) IDs.
- An uncertain (or crashed-before-finish) mutation blocks all further desktop mutations until the owner calls `peekaboo_mcp.resolve_uncertain_operation(op_id, "verified_applied" | "verified_not_applied" | "abandoned")`. Resolution is not exposed to the model and never re-executes anything. Reads remain available for verification and are safe to retry.
- The orchestrator stops planning after an `uncertain` step. The workflow ledger has no `uncertain` status and `workflow_ledger.py` only accepts `local.*`/`web.*`/`feature:N` IDs, so desktop steps are recorded as `local.desktop_<name>` with status `unknown` plus output digest. Adding native `desktop.*`/`uncertain` support needs a change to `workflow_ledger.py`.
- The existing cloud outbox (`cloud_agent.py`) already marks restarted started-jobs `uncertain` without replay, but `desktop.*` is deliberately **not** in `REMOTE_TOOLS`, so remote-to-local dispatch of Peekaboo tools is disabled until `cloud_agent.py` is changed (outside this task's file scope).

## Not included / explicit blockers

- **Physical Mac verification has not been done.** Untested against the real Peekaboo binary: runtime version check, MCP initialize, screen/AX observation, click, keyboard, scroll/drag, window/menu/dialog/dock/Space actions, TCC permission-denial behaviour, external-AI-disabled behaviour with the real `analyze`, deletion guard in real apps, process restart. Do not claim the native integration is operational until these pass.
- Remote cloud-to-Mac dispatch of `desktop.*` tools (needs `cloud_agent.py`).
- Native ledger support for `desktop.*` IDs and an `uncertain` step status (needs `workflow_ledger.py`).
- Keep the PR in Draft until the physical smoke test passes.
