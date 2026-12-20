"""Peekaboo provider for the unified desktop router (visual inspection, visual interaction, windows,
menus, dialogs, Dock, Spaces).  Reuses the single long-lived ``peekaboo_mcp`` client; no second runtime."""
from __future__ import annotations

import re
from typing import Any

import peekaboo_mcp as _mcp
from desktop_provider import (MUTATION_VERBS, DesktopProvider, Observation, ProviderError, ProviderUnavailable)


class PeekabooProvider(DesktopProvider):
    name = "peekaboo"

    def __init__(self, executable: str, *, foreground_granted: bool = False, timeout: float = 30.0):
        self._exe, self._fg, self._timeout = executable, bool(foreground_granted), float(timeout)
        self._snapshot = ""

    @property
    def client(self) -> _mcp.MCPStdioClient:
        return _mcp.RUNTIME.client(_mcp.resolve_executable(self._exe), self._fg, self._timeout)

    def capabilities(self) -> frozenset[str]:
        return frozenset({"observe", "list_apps", "list_windows", "screenshot", "click", "type_text", "press_key",
                          "scroll", "drag", "set_value", "perform_action", "launch_app", "activate_app", "quit_app",
                          "menu_click", "window_op", "dialog_op", "dock_op", "space_op"})

    def health(self) -> dict[str, Any]:
        try:
            tools = self.client.list_tools()
            perms = self.client.call_tool("permissions", {}, allowed=_mcp.UPSTREAM_ALLOWLIST, mutation=False)
        except _mcp.PeekabooError as exc:
            return {"available": False, "detail": f"{type(exc).__name__}: {exc}"}
        return {"available": "see" in tools, "version": self.client.server_info.get("version"),
                "permissions": perms.text[:500], "foreground_authority": self._fg,
                "detail": "ok" if "see" in tools else "server lacks 'see'"}

    def _call(self, tool: str, args: dict[str, Any], mutation: bool) -> _mcp.CallOutcome:
        try:
            outcome = self.client.call_tool(tool, args, allowed=_mcp.UPSTREAM_ALLOWLIST, mutation=mutation)
        except _mcp.PeekabooValidationError as exc:
            raise ProviderError("invalid_arguments", str(exc)[:300]) from exc
        except _mcp.PeekabooToolNotAllowed as exc:
            raise ProviderUnavailable(str(exc), "tool_unavailable") from exc
        except _mcp.PeekabooError as exc:
            raise ProviderUnavailable(f"{type(exc).__name__}: {exc}"[:300]) from exc
        if outcome.status == "uncertain":
            raise ProviderError("uncertain", outcome.detail, sent=True)
        if outcome.status == "error":
            raise ProviderError("tool_error", (outcome.text or outcome.detail)[:300])
        return outcome

    def observe(self, app: str | None = None, window: str | None = None, *, max_nodes: int = 400) -> Observation:
        outcome = self._call("see", {"app_target": app or "frontmost", "max_elements": max_nodes}, False)
        snap = ""
        if isinstance(outcome.structured, dict):
            snap = str(outcome.structured.get("snapshot_id") or "")
        if not snap:
            found = re.search(r"snapshot[ _]?id\W+([A-Za-z0-9_-]+)", outcome.text, re.IGNORECASE)
            snap = found.group(1) if found else ""
        self._snapshot = snap
        return Observation(self.name, app or "", "", "", outcome.text, [], None, "", snap, outcome.truncated)

    def execute(self, verb: str, args: dict[str, Any]) -> dict[str, Any]:
        m = verb in MUTATION_VERBS
        snap = {"snapshot": self._snapshot} if self._snapshot else {}
        fg = {"foreground": True} if args.get("foreground") else {}
        tgt = args.get("target")
        if verb == "click":
            p: dict[str, Any] = {**snap, **fg}
            p.update({"on": str(tgt)} if tgt is not None else {"coords": f"{args['x']},{args['y']}"})
            if args.get("button") == "right":
                p["right"] = True
            if int(args.get("count", 1)) == 2:
                p["double"] = True
            out = self._call("click", p, m)
        elif verb == "type_text":
            out = self._call("type", {"text": str(args["text"]), **snap, **fg, **({"on": str(tgt)} if tgt is not None else {})}, m)
        elif verb == "press_key":
            out = self._call("press", {"keys": [str(args["combo"])], **snap, **fg}, m)
        elif verb == "scroll":
            dx, dy = int(args.get("dx", 0)), int(args.get("dy", 0))
            direction = args.get("direction") or ("down" if dy < 0 else "up" if dy > 0 else "right" if dx > 0 else "left")
            p = {"direction": direction, "amount": max(1, abs(dy) or abs(dx) or 3), **snap, **fg}
            p.update({"on": str(tgt)} if tgt is not None else {"coords": f"{args.get('x', 0)},{args.get('y', 0)}"})
            out = self._call("scroll", p, m)
        elif verb == "drag":
            out = self._call("drag", {"from_coords": f"{args['x1']},{args['y1']}", "to_coords": f"{args['x2']},{args['y2']}",
                                      **snap, **fg}, m)
        elif verb == "set_value":
            out = self._call("set_value", {"on": str(tgt), "value": str(args["value"]), **snap}, m)
        elif verb == "perform_action":
            out = self._call("action", {"on": str(tgt), "action": str(args["action"]), **snap}, m)
        elif verb == "launch_app":
            out = self._call("app", {"action": "launch", "name": str(args["app"])}, m)
        elif verb == "activate_app":
            out = self._call("app", {"action": "focus", "name": str(args["app"])}, m)
        elif verb == "quit_app":
            out = self._call("app", {"action": "quit", "name": str(args["app"]), "force": bool(args.get("force"))}, m)
        elif verb == "list_apps":
            out = self._call("app", {"action": "list"}, False)
        elif verb == "list_windows":
            out = self._call("window", {"action": "list"}, False)
        elif verb == "screenshot":
            out = self._call("image", {"format": "png", **({"app_target": args["app"]} if args.get("app") else {})}, False)
        elif verb in {"menu_click", "window_op", "dialog_op", "dock_op", "space_op"}:
            tool = {"menu_click": "menu", "window_op": "window", "dialog_op": "dialog", "dock_op": "dock", "space_op": "space"}[verb]
            payload = dict(args)
            if verb == "menu_click":
                payload.setdefault("action", "click")
            out = self._call(tool, payload, m)
        else:
            raise ProviderUnavailable(f"{verb} is not supported by peekaboo", "unsupported_verb")
        return {"text": out.text, "image_bytes_kept_local": out.image_bytes_omitted, "truncated": out.truncated}

    def close(self) -> None:
        _mcp.shutdown()
