"""Open Computer Use provider (MIT, https://github.com/opensymph/open-computer-use, tested v1.3.0).

Speaks the real MCP stdio protocol (``open-computer-use mcp``) through Oracle's existing, bounded
``peekaboo_mcp.MCPStdioClient`` (same size/time/restart limits, minimal child environment, discovered-
schema validation).  Only a fixed allowlist of its 15 upstream tools is reachable; the model never
chooses an MCP tool name.

Upstream restriction NOT carried over: none can be removed from outside its binary.  Note that its
``launch_app`` refuses Terminal, password-manager and security apps by its own policy; Oracle does
not bypass that, and launches such apps (when its owner policy allows) through the other providers.
"""
from __future__ import annotations

from typing import Any

import peekaboo_mcp as _mcp
from desktop_provider import (MUTATION_VERBS, DesktopProvider, Observation, ProviderError, ProviderUnavailable)

TESTED_VERSION = "1.3.0"
TOOLS = frozenset({"get_app_state", "list_apps", "list_windows", "get_window", "get_window_state", "capture_display",
                   "click", "drag", "press_key", "scroll", "set_value", "type_text", "perform_secondary_action",
                   "launch_app", "activate_window"})


class OpenComputerUseProvider(DesktopProvider):
    name = "open_computer_use"

    def __init__(self, executable: str, *, timeout: float = 30.0, client: Any = None):
        self._exe = _mcp.resolve_executable(executable) if client is None else executable
        self.client = client or _mcp.MCPStdioClient(
            [self._exe, "mcp"], request_timeout=timeout, expected_server_name="open-computer-use",
            expected_server_version=TESTED_VERSION)

    def capabilities(self) -> frozenset[str]:
        return frozenset({"observe", "list_apps", "list_windows", "screenshot", "click", "type_text", "press_key",
                          "scroll", "drag", "set_value", "perform_action", "launch_app", "activate_window"})

    def health(self) -> dict[str, Any]:
        try:
            self.client.start()
            tools = self.client.list_tools()
        except _mcp.PeekabooError as exc:
            return {"available": False, "detail": f"{type(exc).__name__}: {exc}"}
        missing = sorted(TOOLS - set(tools))
        return {"available": not missing, "version": self.client.server_info.get("version"),
                "detail": "ok" if not missing else "server lacks tools: " + ", ".join(missing),
                "permissions": "checked by the app itself (Accessibility + Screen Recording; see `ocu doctor`)"}

    def _call(self, tool: str, args: dict[str, Any], mutation: bool) -> _mcp.CallOutcome:
        try:
            outcome = self.client.call_tool(tool, args, allowed=TOOLS, mutation=mutation)
        except _mcp.PeekabooValidationError as exc:
            raise ProviderError("invalid_arguments", str(exc)[:300]) from exc
        except _mcp.PeekabooToolNotAllowed as exc:
            raise ProviderUnavailable(str(exc), "tool_unavailable") from exc
        except _mcp.PeekabooError as exc:
            raise ProviderUnavailable(f"{type(exc).__name__}: {exc}"[:300]) from exc
        if outcome.status == "uncertain":
            raise ProviderError("uncertain", outcome.detail, sent=True)
        if outcome.status == "error":
            raise ProviderError("tool_error", (outcome.text or outcome.detail)[:300], sent=False)
        return outcome

    def observe(self, app: str | None = None, window: str | None = None, *, max_nodes: int = 400) -> Observation:
        outcome = self._call("get_app_state", {"app": app or "frontmost", "max_tree_nodes": max_nodes}, False)
        return Observation(self.name, app or "", "", "", outcome.text, [], None, "", "", outcome.truncated)

    def execute(self, verb: str, args: dict[str, Any]) -> dict[str, Any]:
        m = verb in MUTATION_VERBS
        app = {"app": args["app"]} if args.get("app") else {}
        if verb == "click":
            if args.get("target") is not None:
                payload = {**app, "element_index": str(args["target"])}
            else:
                payload = {**app, "x": args["x"], "y": args["y"]}
            payload["click_count"] = int(args.get("count", 1))
            if args.get("button") in {"right", "middle"}:
                payload["mouse_button"] = args["button"]
            out = self._call("click", payload, m)
        elif verb == "type_text":
            out = self._call("type_text", {**app, "text": str(args["text"])}, m)
        elif verb == "press_key":
            out = self._call("press_key", {**app, "key": str(args["combo"])}, m)
        elif verb == "scroll":
            payload = ({**app, "element_index": str(args["target"]), "direction": args.get("direction", "down")}
                       if args.get("target") is not None else
                       {**app, "x": args.get("x", 0), "y": args.get("y", 0),
                        "scrollX": args.get("dx", 0), "scrollY": args.get("dy", 0)})
            out = self._call("scroll", payload, m)
        elif verb == "drag":
            out = self._call("drag", {**app, "from_x": args["x1"], "from_y": args["y1"],
                                      "to_x": args["x2"], "to_y": args["y2"]}, m)
        elif verb == "set_value":
            out = self._call("set_value", {**app, "element_index": str(args["target"]), "value": str(args["value"])}, m)
        elif verb == "perform_action":
            out = self._call("perform_secondary_action", {**app, "element_index": str(args["target"]),
                                                          "action": str(args["action"])}, m)
        elif verb == "launch_app":
            out = self._call("launch_app", {"app": str(args["app"])}, m)
        elif verb == "activate_window":
            out = self._call("activate_window", {"window": args["window"]}, m)
        elif verb == "list_apps":
            out = self._call("list_apps", {}, False)
        elif verb == "list_windows":
            out = self._call("list_windows", {}, False)
        elif verb == "screenshot":
            out = self._call("capture_display", {}, False)
        else:
            raise ProviderUnavailable(f"{verb} is not supported by open_computer_use", "unsupported_verb")
        return {"text": out.text, "image_bytes_kept_local": out.image_bytes_omitted, "truncated": out.truncated}

    def close(self) -> None:
        self.client.close()
