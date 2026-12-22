"""MacWork native-helper provider (Accessibility + native input), driven by Oracle.

Uses ONLY MacWork's ``macwork-helper`` (Apache-2.0, https://github.com/gklab/MacWork): a signed Swift
process that "decides nothing" and exposes primitives over newline-delimited JSON-RPC
(``{"id","method","params"}`` -> ``{"id","result"}`` | ``{"id","error":{"code","message"}}``).
MacWork's own planner/decider/engine (mac_do, mac_act, ...) is NOT used: Oracle plans and authorizes.

Replaced restriction: the helper's ``clipboard.read`` returns only the clipboard's *shape* unless
``preview_chars`` is given; Oracle passes it only when its own policy allows clipboard access.
The helper is started in ``--stdio`` mode and inherits the spawning process's macOS permissions
(Accessibility / Screen Recording); Oracle never grants or fakes them and reports ``ping`` truthfully.
"""
from __future__ import annotations

import contextlib
import json
import os
import signal
import subprocess
import threading
import time
from typing import Any

import peekaboo_mcp as _mcp  # reuse vetted executable resolution and the minimal child environment
from desktop_provider import DesktopProvider, Observation, ProviderError, ProviderUnavailable

MAX_LINE = 8 * 1024 * 1024
MAX_TEXT = 20_000
MODAL_SUBROLES = {"AXDialog", "AXSystemDialog", "AXSheet", "AXFloatingWindow"}


class HelperRPC:
    """Long-lived, bounded newline-JSON RPC connection to ``macwork-helper --stdio``."""

    def __init__(self, executable: str, *, timeout: float = 20.0, max_starts: int = 3, argv_extra: tuple = ()):
        self._argv = [executable, "--stdio", *argv_extra]
        self.timeout, self.max_starts, self._starts = float(timeout), int(max_starts), 0
        self._lock = threading.RLock()
        self._proc: subprocess.Popen | None = None
        self._pending: dict[int, list] = {}
        self._ids = 0
        self._broken: Exception | None = None
        self.methods: set[str] = set()

    @property
    def running(self) -> bool:
        return self._proc is not None and self._proc.poll() is None and self._broken is None

    def start(self) -> None:
        with self._lock:
            if self.running:
                return
            self.close()
            if self._starts >= self.max_starts:
                raise ProviderUnavailable("helper restart limit reached", "restart_limit")
            self._starts += 1
            self._broken = None
            try:
                self._proc = subprocess.Popen(
                    self._argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                    env=_mcp.build_minimal_env(), shell=False, close_fds=True, start_new_session=True)
            except OSError as exc:
                raise ProviderUnavailable(f"cannot start helper: {type(exc).__name__}") from exc
            threading.Thread(target=self._read, args=(self._proc,), daemon=True).start()
            try:
                self.methods = set((self.call("ping", {}) or {}).get("methods") or [])
            except Exception:
                self.close()
                raise

    def _read(self, proc: subprocess.Popen) -> None:
        try:
            while True:
                line = proc.stdout.readline(MAX_LINE + 1)
                if not line:
                    raise ProviderError("helper_exited", "helper closed its output", sent=True)
                if len(line) > MAX_LINE:
                    raise ProviderError("oversize", "helper message exceeds limit", sent=True)
                try:
                    msg = json.loads(line)
                except ValueError as exc:
                    raise ProviderError("malformed", "helper sent invalid JSON", sent=True) from exc
                if not isinstance(msg, dict) or ("result" in msg) == ("error" in msg):
                    raise ProviderError("malformed", "helper reply has no unique result/error", sent=True)
                slot = self._pending.pop(msg.get("id"), None) if isinstance(msg.get("id"), int) else None
                if slot is not None:
                    slot[1] = msg
                    slot[0].set()
        except Exception as exc:  # noqa: BLE001
            if self._proc is proc:
                self._broken = exc
            for slot in list(self._pending.values()):
                slot[2] = exc
                slot[0].set()
            self._pending.clear()
            if isinstance(exc, ProviderError) and exc.code in {"oversize", "malformed"}:
                with contextlib.suppress(OSError):
                    os.killpg(proc.pid, signal.SIGKILL)

    def call(self, method: str, params: dict[str, Any] | None = None, *, timeout: float | None = None) -> Any:
        with self._lock:
            if not self.running and method != "ping":
                self.start()
            proc = self._proc
            if proc is None or self._broken is not None:
                raise ProviderUnavailable("helper is not running")
            self._ids += 1
            request_id, slot = self._ids, [threading.Event(), None, None]
            self._pending[request_id] = slot
            data = json.dumps({"id": request_id, "method": method, "params": params or {}}, separators=(",", ":")) + "\n"
            try:
                proc.stdin.write(data.encode())
                proc.stdin.flush()
            except (OSError, ValueError) as exc:
                self._pending.pop(request_id, None)
                raise ProviderUnavailable("cannot write to helper") from exc
            if not slot[0].wait(timeout or self.timeout):
                self._pending.pop(request_id, None)
                self.close()  # a silent helper is not trusted with the next request
                raise ProviderError("timeout", f"{method} timed out", sent=True)
            if slot[2] is not None:
                raise slot[2] if isinstance(slot[2], ProviderError) else ProviderError("helper_error", str(slot[2]), sent=True)
            msg = slot[1]
            if "error" in msg:
                err = msg["error"] if isinstance(msg["error"], dict) else {}
                # the helper answered definitively: it rejected the request
                raise ProviderError(str(err.get("code", "rpc_error")), str(err.get("message", ""))[:300], sent=False)
            return msg["result"]

    def close(self) -> None:
        proc, self._proc = self._proc, None
        for slot in list(self._pending.values()):
            slot[2] = ProviderError("helper_closed", "helper closed", sent=True)
            slot[0].set()
        self._pending.clear()
        if proc is None:
            return
        with contextlib.suppress(OSError, ValueError):
            proc.stdin.close()
        try:
            proc.wait(timeout=2)
        except subprocess.TimeoutExpired:
            for sig in (signal.SIGTERM, signal.SIGKILL):
                with contextlib.suppress(OSError):
                    os.killpg(proc.pid, sig)
                try:
                    proc.wait(timeout=3)
                    break
                except subprocess.TimeoutExpired:
                    continue
        with contextlib.suppress(OSError, ValueError):
            proc.stdout.close()


class MacWorkProvider(DesktopProvider):
    name = "macwork"

    def __init__(self, executable: str, *, timeout: float = 20.0, clipboard_preview_chars: int = 0):
        self.rpc = HelperRPC(_mcp.resolve_executable(executable), timeout=timeout)
        self.clipboard_preview_chars = clipboard_preview_chars
        self._nodes: dict[str, dict[str, Any]] = {}
        self._allow_clipboard_text = False

    def capabilities(self) -> frozenset[str]:
        return frozenset({"observe", "list_apps", "list_windows", "screenshot", "read_clipboard", "click", "type_text",
                          "press_key", "scroll", "drag", "set_value", "perform_action", "activate_app", "quit_app",
                          "write_clipboard", "run_applescript", "trash_path"})

    def health(self) -> dict[str, Any]:
        try:
            self.rpc.start()
            info = self.rpc.call("ping", {}) or {}
        except ProviderError as exc:
            return {"available": False, "detail": str(exc)}
        perms = {"accessibility": bool(info.get("ax_trusted")), "screen_recording": bool(info.get("screen_capture"))}
        detail = "ok"
        if info.get("screen_locked"):
            detail = "screen is locked; nothing can be operated"
        elif not perms["accessibility"]:
            detail = "Accessibility permission missing: owner must grant it to the process that runs the helper"
        return {"available": bool(perms["accessibility"] and not info.get("screen_locked")), "permissions": perms,
                "secure_input": bool(info.get("secure_input")), "version": info.get("version"), "detail": detail}

    # --- helpers
    def _apps(self) -> list[dict[str, Any]]:
        return self.rpc.call("apps.running", {}) or []

    def _pid(self, app: str | None) -> tuple[int, dict[str, Any]]:
        if not app or app.casefold() == "frontmost":
            front = (self.rpc.call("apps.frontmost", {}) or {}).get("app")
            if not front:
                raise ProviderError("no_frontmost_app", "no frontmost application")
            return int(front["pid"]), front
        key = app.casefold()
        for item in self._apps():
            if key in {str(item.get("name", "")).casefold(), str(item.get("bundle_id", "")).casefold()}:
                return int(item["pid"]), item
        raise ProviderError("app_not_running", f"{app} is not running")

    def observe(self, app: str | None = None, window: str | None = None, *, max_nodes: int = 400) -> Observation:
        pid, info = self._pid(app)
        snap = self.rpc.call("ax.snapshot", {"pid": pid, "max_nodes": max_nodes, "scope": "focused_window"}) or {}
        nodes = [n for n in snap.get("nodes", []) if isinstance(n, dict)]
        elements, parts, focused, modal = [], [], None, []
        self._nodes = {}
        for node in nodes:
            label = node.get("title") or node.get("desc") or node.get("value") or node.get("placeholder") or ""
            element = {"ref": node.get("ref"), "role": node.get("role"), "subrole": node.get("subrole"),
                       "label": str(label)[:200], "ident": node.get("ident"), "help": node.get("help"),
                       "value": node.get("value"), "enabled": node.get("enabled", True),
                       "focused": bool(node.get("focused")), "frame": node.get("frame"), "actions": node.get("actions")}
            elements.append(element)
            if node.get("ref"):
                self._nodes[str(node["ref"])] = {**element, "title": node.get("title"), "desc": node.get("desc")}
            if label:
                parts.append(str(label))
            if element["focused"] and focused is None:
                focused = element
            if node.get("subrole") in MODAL_SUBROLES or node.get("role") == "AXSheet":
                modal.append("modal")
        text = "\n".join(parts)[:MAX_TEXT]
        return Observation(self.name, str(info.get("name", "")), str(info.get("bundle_id", "")), str(info.get("window", "")),
                           text, elements, focused, text if modal else "", str(snap.get("gen", "")),
                           bool(snap.get("truncated")))

    def resolve_target(self, app: str | None, target: str) -> dict[str, Any] | None:
        return self._nodes.get(str(target))

    def focused_text(self, app: str | None) -> str | None:
        pid, _ = self._pid(app)
        try:
            node = (self.rpc.call("ax.focused", {"pid": pid, "max_text": 4000}) or {}).get("node")
        except ProviderError:
            return None
        if isinstance(node, dict) and isinstance(node.get("value"), str):
            return node["value"]
        return None

    def execute(self, verb: str, args: dict[str, Any]) -> dict[str, Any]:
        c = self.rpc.call
        if verb == "click":
            if args.get("target"):
                return c("ax.perform", {"ref": str(args["target"]), "action": args.get("action", "AXPress")}) or {}
            return c("input.click", {"x": args["x"], "y": args["y"], "button": args.get("button", "left"),
                                     "count": int(args.get("count", 1))}) or {}
        if verb == "type_text":
            if args.get("target"):
                c("ax.set", {"ref": str(args["target"]), "attribute": "AXFocused", "value": True})
            return c("input.type", {"text": str(args["text"])}) or {}
        if verb == "press_key":
            return c("input.key", {"combo": str(args["combo"])}) or {}
        if verb == "scroll":
            return c("input.scroll", {"x": args.get("x", 0), "y": args.get("y", 0), "dx": int(args.get("dx", 0)),
                                      "dy": int(args.get("dy", 0))}) or {}
        if verb == "drag":
            return c("input.drag", {k: args[k] for k in ("x1", "y1", "x2", "y2")}) or {}
        if verb == "set_value":
            return c("ax.set", {"ref": str(args["target"]), "value": args["value"]}) or {}
        if verb == "perform_action":
            return c("ax.perform", {"ref": str(args["target"]), "action": str(args["action"])}) or {}
        if verb == "activate_app":
            return c("apps.activate", {"pid": self._pid(args["app"])[0]}) or {}
        if verb == "quit_app":
            return c("apps.quit", {"pid": self._pid(args["app"])[0], "force": bool(args.get("force"))}) or {}
        if verb == "list_apps":
            return {"apps": self._apps()}
        if verb == "list_windows":
            return {"windows": c("screen.windows", {}) or []}
        if verb == "screenshot":
            result = c("screen.capture", {}) or {}
            return {k: v for k, v in result.items() if not (isinstance(v, str) and len(v) > 4096)}  # pixels stay local
        if verb == "read_clipboard":
            return c("clipboard.read", {"preview_chars": int(self.clipboard_preview_chars)} if self.clipboard_preview_chars else {}) or {}
        if verb == "write_clipboard":
            return c("clipboard.write", {"text": str(args["text"])}) or {}
        if verb == "run_applescript":
            return c("script.applescript", {"source": str(args["source"])}) or {}
        if verb == "trash_path":
            return c("file.trash", {"path": str(args["path"])}) or {}
        raise ProviderUnavailable(f"{verb} is not supported by macwork", "unsupported_verb")

    def close(self) -> None:
        self.rpc.close()
