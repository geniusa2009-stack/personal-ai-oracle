# Unified macOS Intelligence Runtime (MacWork + Peekaboo + Open Computer Use)

Status: **implemented and tested against mocks and fake child processes only. No real Mac, TCC permission,
or upstream binary has been exercised.** Nothing here is installed by this repository.

Oracle stays the planner, permission authority, ledger and execution controller. The three projects are
*execution engines* that Oracle talks to as separately installed programs (no upstream code is vendored):

| Project | Licence | How Oracle uses it | Adapter |
|---|---|---|---|
| MacWork `macwork-helper` | Apache-2.0 | newline-JSON RPC over `--stdio` (AX snapshot/perform/set, native input, apps, screen, clipboard, AppleScript, `file.trash`). MacWork's own planner/decider (`mac_do`, `mac_act`, …) is **not** used. | `macwork_provider.py` |
| Peekaboo v4.9.12 | MIT | existing MCP adapter (`peekaboo_mcp.py`), now also behind the router: visual see/click, menus, dialogs, windows, Dock, Spaces, `set_value`, `action` | `peekaboo_provider.py` |
| Open Computer Use v1.3.0 | MIT | MCP stdio (`open-computer-use mcp`) through the same bounded `MCPStdioClient`; 15 fixed upstream tools | `open_computer_use_provider.py` |

## Architecture

```
Oracle (planner) → desktop.status / desktop.observe / desktop.act
  → desktop_router.DesktopRouter
      validate → block if an uncertain mutation is unreconciled → pick provider (health-checked, policy-filtered)
      → exclusive DesktopLease → before-state + resolved target
      → desktop_gate (deletion) → mac_intelligence.authorize_desktop_action (owner policy)
      → journal "started" → provider.execute → after-state → verification → journal result → epoch++
  → MacWork (native AX) | Peekaboo (visual, menus, dialogs, Dock, Spaces) | Open Computer Use (complement/fallback)
```

* Selection: native AX element work → MacWork; visual/screenshot/menus/dialogs/Dock/Spaces → Peekaboo; Open
  Computer Use is the third choice (and the only `activate_window`). An element id is only ever sent to the
  provider that issued it.
* Fallback is explicit and recorded (`fallback_from`). It happens only for reads, or for mutations that
  provably were not sent (provider unavailable/unhealthy). Never after a possibly-sent request.
* One controller at a time (`DesktopLease`); a second mutation gets `blocked/desktop_busy`.
* Element ids are valid only until the next mutation (router epoch); stale ids → `stale_element_reference`.
* Result evidence (`DesktopResult`): provider, operation, app/window, target identity, before/after state
  digests, expected, verified, duration, error, uncertain, operation_id, correlation_id. `success` means the
  state was verified to change (or expected text appeared); otherwise `unverified`.
* Timeout/crash/malformed reply after dispatch → `uncertain`: never replayed, every later mutation (from any
  provider) is blocked until the owner calls `DesktopRouter.reconcile(op_id, verified_applied |
  verified_not_applied | abandoned)`. Journal (`peekaboo-operations.jsonl`, digests only) and the workflow
  ledger (`uncertain`, `reconciled_*`) persist this across restarts. Reconcile is not model-exposed.
* Ledger: `desktop.*` and `screen.*` steps are now recorded (previously silently dropped).
* Cloud: `desktop.status|observe|act` are in the cloud allowlists. The Mac re-applies its own policy and the
  deletion gate; a gated job returns `blocked` (with the approval id in the result), the owner approves on the
  Mac, and the re-dispatched job consumes the approval. Fixed: `screen.*` jobs previously fell through to the web
  tool.

## Deletion protection (non-negotiable)

`desktop_gate.assess` runs at the execution boundary on the **resolved** operation, not just labels:
trash/delete verbs; AppleScript (delete/trash verbs, `do shell script` unless provably non-deleting); typed shell
text (via `command_safety`); Return in a terminal (reads the focused command line; unreadable → gated);
`cmd+delete` chords and Delete in Finder; target label/identifier/help/menu path (multilingual words, “Don't
Save”, “Discard”); affirmative buttons inside a dialog whose text says delete/permanently/cannot be undone; drags
to the Trash or from Finder with an unresolved destination. A match produces `awaiting_approval`; approval goes
through `execution_policy` (`desktop.destructive`), bound to a digest of verb + app + target identity + stable
args, one-time, expiring, recorded in the approval table and journal. No policy flag (including
`allow_destructive_operations` and `owner_full_access`) grants deletion. **Limit:** an irreversible action whose
effect is invisible in the resolved element, dialog text, chord, script or typed text (e.g. an unlabeled
control, or plain Delete in a non-Finder app) cannot be recognised. This is an application-level guard, not OS-wide.

## owner_full_access

Local file `~/.personal_ai_oracle/mac_intelligence.json` only (the cloud cannot change it). Providers must still be
enabled (`macwork_enabled`, `peekaboo_enabled`, `open_computer_use_enabled` + absolute executables
`macwork_helper_executable`, `peekaboo_executable`, `open_computer_use_executable`). With `owner_full_access`:
UI read/AX tree, click/type/keys/scroll/drag, app/window/menu/dialog/Dock/Space operations, foreground control,
screen capture, clipboard (`allow_clipboard_access`), AppleScript (`allow_script_execution`) and destructive-class
app actions (force quit, window close) are allowed. **Never implied:** deletion (approval), external AI image
analysis (`allow_external_ai_image_analysis`), macOS permissions. Without full access each capability has its own key.

## Internal upstream restrictions

Replaced by Oracle policy: Peekaboo background-only default (Oracle passes `--allow-foreground` only when granted);
MacWork `clipboard.read` content hiding (Oracle requests contents only under its clipboard grant); MacWork's own
safety/confirm layer (unused; Oracle's gate replaces it). Not removable from outside the binary: Open Computer
Use `launch_app` refuses Terminal, password-manager and security apps; Peekaboo `shell` is never exposed; Peekaboo
`agent`, `browser`, `capture` are not integrated (Oracle has its own planner and `web.*`).

## Permissions still needed (owner action)

Accessibility and Screen Recording for the process that actually runs each helper (MacWork helper app, Peekaboo,
Open Computer Use). Oracle only reports them (`desktop.status`); it never grants, installs or fakes them. TCC,
SIP and Gatekeeper are not bypassed.

## Physical Mac checklist (not yet run)

1. Install the three programs yourself; set the policy file; run `desktop.status` → all providers healthy, permissions truthful.
2. Revoke Accessibility → health says missing and mutations fail; re-grant → recovers. Same for Screen Recording.
3. Native app (Notes/TextEdit): observe, click, type, set value, shortcut; verify `verified: true`.
4. Multi-app, menus, dialogs/sheets, window move/resize, launch/quit, activate window.
5. Multi-display and Spaces (list/switch, observe a window on the second display).
6. Visual fallback: app with poor AX (Electron/canvas) via Peekaboo / Open Computer Use.
7. Deletion: attempt Trash via Finder menu, ⌘⌫, a “Delete” dialog, Terminal `rm` in a throwaway folder → each must return `awaiting_approval` and do nothing until approved; approval must not transfer to another target.
8. Uncertain recovery: kill a provider mid-action → `uncertain`, next mutation blocked, reconcile, resume.
9. Cloud: dispatch `desktop.act` from the cloud; confirm local policy and deletion gate still apply.
10. Lease: two simultaneous mutations → second is `desktop_busy`.
