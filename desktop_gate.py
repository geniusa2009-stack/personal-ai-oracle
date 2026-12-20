"""Central deletion gate for every desktop operation, whatever provider executes it.

The gate runs at the execution boundary, after the target has been resolved from the provider's
before-state, and before anything is dispatched.  It does not trust caller-supplied labels alone: it
inspects the *resolved* element (role, label, identifier, help, AX action), the surrounding modal
dialog text, the app (Finder, terminals), the key chord, the script source and the typed shell text.

A destructive operation is allowed only through ``execution_policy`` one-time approval, bound to the
exact operation descriptor (verb, app, target identity, stable argument digest, reasons).  A different
target or argument produces a different digest, so an approval can never be reused for another action.

Limits (documented, not hidden): this is an application-level guard.  An action whose deletion effect
is not visible in the resolved target, dialog text, chord, script or typed text (for example an
unlabeled control in an app that hides its semantics) cannot be recognised here.  Nothing in Oracle
claims OS-wide deletion protection.
"""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from typing import Any

TERMINAL_MARKERS = ("terminal", "iterm", "warp", "kitty", "alacritty", "ghostty", "wezterm", "hyper", "tabby")
FINDER_MARKERS = ("com.apple.finder", "finder")
VOLATILE_ARGS = frozenset({"snapshot", "snapshot_id", "screenshotId", "epoch", "provider", "timeout", "wait_for",
                           "expect_text", "expect", "correlation_id"})

_DELETE_LABEL = re.compile(
    r"\b(delete|deleting|trash|erase|remove|rm|rmdir|unlink|shred|wipe|uninstall|discard|"
    r"empty\s+(the\s+)?(trash|bin)|move\s+to\s+(the\s+)?(trash|bin)|don.?t\s+save|permanently|clear\s+all)\b"
    r"|حذف|مسح|إزالة|ازالة|سلة\s*المهملات|تفريغ",
    re.IGNORECASE)
_DIALOG_DELETE = re.compile(
    r"delete|trash|permanently|cannot be undone|can.?t be undone|remove|erase|discard|حذف|لا يمكن التراجع",
    re.IGNORECASE)
_NEGATIVE_BUTTON = re.compile(r"^\s*(cancel|no|keep|close|dismiss|don.?t (delete|remove|erase)|إلغاء|لا)\s*$",
                              re.IGNORECASE)
_DELETE_CHORD = re.compile(r"(cmd|command|⌘)\+.*(delete|backspace|forwarddelete|del)$", re.IGNORECASE)
_PLAIN_DELETE_KEYS = {"delete", "backspace", "forwarddelete", "del"}


@dataclass
class Assessment:
    destructive: bool
    reasons: list[str] = field(default_factory=list)
    descriptor: dict[str, Any] = field(default_factory=dict)


def is_terminal(app: str, bundle: str = "") -> bool:
    text = f"{app} {bundle}".casefold()
    return any(marker in text for marker in TERMINAL_MARKERS)


def is_finder(app: str, bundle: str = "") -> bool:
    return (bundle or app).casefold() in FINDER_MARKERS or app.casefold() == "finder"


def shell_text_may_delete(text: str) -> bool:
    """Deletion forms in text that a shell or script interpreter might execute (fails closed)."""
    try:
        import command_safety
        import shlex
    except ImportError:
        return True
    for line in str(text).splitlines() or [str(text)]:
        try:
            tokens = shlex.split(line)
        except ValueError:
            tokens = line.split()
        if tokens and (command_safety.command_may_delete(tokens)
                       or command_safety.command_may_delete(["sh", "-c", line])):
            return True
        if re.search(r"(^|[;&|`(]|\s)(rm|rmdir|unlink|srm|shred|trash)\s", line):
            return True
    return False


def script_may_delete(source: str) -> bool:
    """AppleScript/JXA source: deletion verbs, or a shell command that is not provably non-deleting."""
    if _DELETE_LABEL.search(source) or re.search(r"\b(delete|trash)\b", source, re.IGNORECASE):
        return True
    if re.search(r"do\s+shell\s+script", source, re.IGNORECASE):
        literals = re.findall(r'"((?:[^"\\]|\\.)*)"', source)
        return not literals or any(shell_text_may_delete(item) for item in literals)
    return False


def _identity(target: dict[str, Any] | None) -> dict[str, str] | None:
    if not target:
        return None
    return {key: str(target.get(key) or "")[:120] for key in ("role", "label", "ident")}


def _texts(target: dict[str, Any] | None) -> list[str]:
    if not target:
        return []
    return [str(target.get(key)) for key in ("label", "title", "desc", "ident", "help", "rdesc", "path", "action")
            if target.get(key)]


def stable_args_digest(args: dict[str, Any]) -> str:
    stable = {k: v for k, v in args.items() if k not in VOLATILE_ARGS}
    return hashlib.sha256(json.dumps(stable, sort_keys=True, default=str).encode()).hexdigest()


def assess(verb: str, args: dict[str, Any], *, app: str = "", bundle: str = "",
           target: dict[str, Any] | None = None, modal_text: str = "",
           focused_text: str | None = None, destination: dict[str, Any] | None = None) -> Assessment:
    """Decide from the resolved operation whether it can delete or discard data."""
    reasons: list[str] = []
    if verb in {"trash_path", "delete_path"}:
        reasons.append("verb_deletes")
    if verb == "run_applescript" and script_may_delete(str(args.get("source", ""))):
        reasons.append("script_deletes")
    if verb == "type_text":
        text = str(args.get("text", ""))
        if (is_terminal(app, bundle) or "\n" in text) and shell_text_may_delete(text):
            reasons.append("typed_shell_deletes")
        if is_finder(app, bundle) and re.search(r"\b(trash|delete)\b", text, re.IGNORECASE):
            reasons.append("typed_delete_in_finder")
    if verb == "press_key":
        combo = str(args.get("combo", "")).casefold().replace(" ", "")
        key = combo.split("+")[-1]
        if _DELETE_CHORD.search(combo):
            reasons.append("chord_deletes")
        elif key in _PLAIN_DELETE_KEYS and is_finder(app, bundle):
            reasons.append("finder_delete_key")
        if key in {"return", "enter"} and is_terminal(app, bundle):
            if focused_text is None:
                reasons.append("terminal_return_unverifiable")
            elif shell_text_may_delete(focused_text):
                reasons.append("terminal_command_deletes")
    if verb in {"click", "perform_action", "menu_click", "dialog_op", "set_value", "dock_op", "window_op"}:
        labels = _texts(target) + [str(args.get(k)) for k in ("query", "button", "item", "path", "select", "action")
                                   if args.get(k)]
        if any(_DELETE_LABEL.search(label) for label in labels):
            reasons.append("target_label_deletes")
        button_label = str((target or {}).get("label") or (target or {}).get("title") or args.get("button") or
                           args.get("query") or "")
        is_button = (target or {}).get("role") in {"AXButton", "button", None}
        if modal_text and _DIALOG_DELETE.search(modal_text) and is_button and verb in {"click", "dialog_op", "perform_action"} \
                and button_label and not _NEGATIVE_BUTTON.match(button_label):
            reasons.append("dialog_confirms_deletion")
        if verb == "window_op" and str(args.get("action")) == "close" and modal_text and _DIALOG_DELETE.search(modal_text):
            reasons.append("dialog_confirms_deletion")
    if verb == "drag":
        dest_texts = _texts(destination) + [str(args.get("to") or ""), str(args.get("to_app") or "")]
        if any(re.search(r"\b(trash|bin)\b|سلة", text, re.IGNORECASE) for text in dest_texts):
            reasons.append("drag_to_trash")
        elif is_finder(app, bundle) and destination is None:
            reasons.append("finder_drag_destination_unresolved")
    reasons = sorted(set(reasons))
    descriptor = {
        "verb": verb, "app": bundle or app, "target": _identity(target),
        "args_sha256": stable_args_digest(args), "reasons": reasons,
    }
    return Assessment(bool(reasons), reasons, descriptor)


def request_approval(descriptor: dict[str, Any], *, scope: str) -> dict[str, Any]:
    """Consume a matching one-time approval or open a pending request (never dispatches anything)."""
    import execution_policy
    decision = execution_policy.authorize_action("desktop.destructive", descriptor, scope=scope)
    if decision.get("allowed"):
        return {"approved": True, "approval_id": decision.get("approval_id", "")}
    return {"approved": False, "approval_id": decision.get("approval_id", ""),
            "action_digest": decision.get("action_digest", ""), "preview": decision.get("preview", {})}
