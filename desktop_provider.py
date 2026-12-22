"""Provider-neutral types for Oracle's unified desktop runtime.

Providers are execution engines only (MacWork helper, Peekaboo, Open Computer Use).  Oracle's router
owns authorization, deletion gating, leasing, state epochs, journaling and verification.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass, field
from typing import Any

# Provider-neutral verbs.  "read" verbs never mutate; the rest are mutations.
READ_VERBS = frozenset({"observe", "list_apps", "list_windows", "screenshot", "read_clipboard"})
MUTATION_VERBS = frozenset({
    "click", "type_text", "press_key", "scroll", "drag", "set_value", "perform_action",
    "launch_app", "activate_app", "quit_app", "activate_window", "menu_click", "window_op", "dialog_op",
    "dock_op", "space_op", "write_clipboard", "run_applescript", "trash_path",
})
ALL_VERBS = READ_VERBS | MUTATION_VERBS


class ProviderError(Exception):
    """A provider failure.  ``sent`` is True when the request may already have reached the desktop."""

    def __init__(self, code: str, message: str = "", *, sent: bool = False):
        super().__init__(f"{code}: {message}" if message else code)
        self.code, self.message, self.sent = code, message, sent


class ProviderUnavailable(ProviderError):
    """Provider is disabled, missing, unhealthy or lacks the permission (never sent)."""

    def __init__(self, message: str = "", code: str = "provider_unavailable"):
        super().__init__(code, message, sent=False)


@dataclass
class Observation:
    provider: str
    app: str = ""
    bundle: str = ""
    window: str = ""
    text: str = ""                      # bounded readable text (AX or OCR), untrusted data
    elements: list[dict[str, Any]] = field(default_factory=list)   # {ref, role, label, ident, enabled, ...}
    focused: dict[str, Any] | None = None
    modal_text: str = ""                # text of a frontmost sheet/dialog, if any
    generation: str = ""                # provider-native state generation (e.g. MacWork ax gen)
    truncated: bool = False

    @property
    def digest(self) -> str:
        basis = [self.app, self.window, self.text,
                 [[e.get("role"), e.get("label"), e.get("ident"), e.get("value"), e.get("enabled"), e.get("focused")]
                  for e in self.elements]]
        return hashlib.sha256(json.dumps(basis, sort_keys=True, default=str).encode()).hexdigest()[:32]

    def summary(self) -> dict[str, Any]:
        """Compact, bounded evidence (digest + counts), not the raw screen."""
        return {"provider": self.provider, "app": self.app, "window": self.window, "digest": self.digest,
                "elements": len(self.elements), "text_chars": len(self.text), "truncated": self.truncated}


class DesktopProvider:
    """Interface every provider adapter implements."""

    name = ""

    def capabilities(self) -> frozenset[str]:
        return frozenset()

    def health(self) -> dict[str, Any]:
        """{'available': bool, 'permissions': {...}, 'detail': str}; must not mutate the desktop."""
        return {"available": False, "detail": "not implemented"}

    def observe(self, app: str | None = None, window: str | None = None, *, max_nodes: int = 400) -> Observation:
        raise ProviderUnavailable("observe is not supported")

    def execute(self, verb: str, args: dict[str, Any]) -> dict[str, Any]:
        """Perform one verb. Return provider data or raise ProviderError."""
        raise ProviderUnavailable(f"{verb} is not supported")

    def resolve_target(self, app: str | None, target: str) -> dict[str, Any] | None:
        """Structural identity (role/label/ident/help/...) of a native element id from the latest observation."""
        return None

    def focused_text(self, app: str | None) -> str | None:
        """Current text of the focused input (e.g. a terminal's command line); None when unreadable."""
        return None

    def element_at(self, x: float, y: float) -> dict[str, Any] | None:
        return None

    def close(self) -> None:
        return None


@dataclass
class DesktopResult:
    """Unified, structured evidence for one desktop operation."""

    provider: str
    operation: str
    status: str                                   # success | unverified | error | blocked | awaiting_approval | uncertain
    operation_id: str = ""
    correlation_id: str = ""
    app: str = ""
    window: str = ""
    target: dict[str, Any] | None = None
    expected: str = ""
    before: dict[str, Any] | None = None
    after: dict[str, Any] | None = None
    verified: bool | None = None
    duration_seconds: float = 0.0
    error: str = ""
    uncertain: bool = False
    reason: str = ""
    fallback_from: str = ""
    data: Any = None
    extra: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        out = {k: v for k, v in asdict(self).items() if k not in {"extra"}}
        out.update(self.extra)
        return out
