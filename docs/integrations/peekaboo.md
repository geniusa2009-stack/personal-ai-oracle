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

## Not included / explicit blockers

- This metadata/design file is not a completed adapter and must not be represented as a working Peekaboo integration.
- The current GitHub editing connector can write text files but cannot execute local tests or install/build binaries on the owner's Mac.
- No physical Mac is reachable in this session. TCC prompts, Swift runtime, app automation, and native action receipts cannot be verified here.
- Keep PR in Draft until adapter implementation, CI, install verification, and the physical Mac smoke test pass.
