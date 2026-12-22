"""Peekaboo MCP stdio adapter for Personal AI Oracle.

Peekaboo (https://github.com/openclaw/Peekaboo, tested release v4.9.12, MIT) is
only the native desktop *execution provider*.  Oracle stays the authority for
tool availability, owner policy, workflow state, audit and recovery:

* Oracle exposes a fixed set of logical ``desktop.*`` tools (``LOGICAL_TOOLS``).
  The model can never name an arbitrary MCP tool.
* Every request is classified and authorised by ``mac_intelligence`` *before*
  Peekaboo receives it.
* A mutation is journaled as ``started`` before dispatch.  If the outcome is
  unknown (timeout, crash, malformed reply) it is recorded as ``uncertain``,
  never replayed, and further mutations are refused until the owner resolves it.

Tool names and input schemas were taken from the v4.9.12 source
(``Core/PeekabooCore/Sources/PeekabooAgentRuntime/MCP``).  At runtime every
call is additionally validated against the ``inputSchema`` advertised by the
real server, because that schema depends on the server's execution authority.

No shell is ever used.  The child gets a minimal environment (no API keys).
"""
from __future__ import annotations

import collections
import contextlib
import contextvars
import hashlib
import itertools
import json
import os
import re
import shlex
import signal
import subprocess
import tempfile
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterator

TESTED_PEEKABOO_VERSION = "4.9.12"
EXPECTED_SERVER_NAME = "peekaboo-mcp"
SUPPORTED_PROTOCOL_VERSIONS = ("2025-06-18", "2025-03-26", "2024-11-05")
SERVER_ARGV_SUFFIX = ("mcp", "serve", "--transport", "stdio")
FOREGROUND_FLAG = "--allow-foreground"

DEFAULT_REQUEST_TIMEOUT = 30.0
DEFAULT_STARTUP_TIMEOUT = 20.0
MAX_MESSAGE_BYTES = 4 * 1024 * 1024
MAX_OUTPUT_BYTES = 256 * 1024
MAX_STDERR_BYTES = 64 * 1024
MAX_STARTS = 3
MAX_LIST_PAGES = 20


# --------------------------------------------------------------------------- errors
class PeekabooError(Exception):
    """Base class for every adapter failure."""


class PeekabooConfigurationError(PeekabooError):
    """Executable or settings are unusable."""


class PeekabooProtocolError(PeekabooError):
    """Malformed or unexpected JSON-RPC / MCP data."""


class PeekabooProcessError(PeekabooError):
    """The child process could not start or terminated unexpectedly."""


class PeekabooNotSentError(PeekabooProcessError):
    """The request never left this process, so nothing can have executed."""


class PeekabooRestartLimitError(PeekabooProcessError):
    """The bounded number of process starts has been used up."""


class PeekabooTimeoutError(PeekabooError):
    """A bounded request did not complete."""


class PeekabooToolNotAllowed(PeekabooError):
    """The tool is not on Oracle's reviewed allowlist (or not offered by the server)."""


class PeekabooValidationError(PeekabooError):
    """Arguments do not satisfy the allowlist or the server's JSON schema."""


class PeekabooOutputTooLarge(PeekabooProtocolError):
    """A single protocol message exceeded the configured limit."""


class PeekabooPolicyDenied(PeekabooError):
    """Oracle's local owner policy refused the request before dispatch."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


# ------------------------------------------------------------------ JSON schema subset
_TYPE_CHECKS = {
    "string": lambda v: isinstance(v, str),
    "integer": lambda v: isinstance(v, int) and not isinstance(v, bool),
    "number": lambda v: isinstance(v, (int, float)) and not isinstance(v, bool),
    "boolean": lambda v: isinstance(v, bool),
    "array": lambda v: isinstance(v, list),
    "object": lambda v: isinstance(v, dict),
    "null": lambda v: v is None,
}


def validate_json_schema(value: Any, schema: Any, path: str = "$") -> None:
    """Validate ``value`` against the JSON-Schema subset Peekaboo advertises.

    Objects are closed: properties the server did not advertise are rejected.
    Raises ``PeekabooValidationError``.
    """
    if not isinstance(schema, dict):
        return
    if "oneOf" in schema:
        matches = 0
        for option in schema["oneOf"]:
            try:
                validate_json_schema(value, option, path)
                matches += 1
            except PeekabooValidationError:
                continue
        if matches != 1:
            raise PeekabooValidationError(f"{path}: must match exactly one allowed shape")
        return
    expected = schema.get("type")
    if expected is not None:
        types = expected if isinstance(expected, list) else [expected]
        if not any(_TYPE_CHECKS.get(t, lambda _v: False)(value) for t in types):
            raise PeekabooValidationError(f"{path}: expected {expected}")
    if "enum" in schema and value not in schema["enum"]:
        raise PeekabooValidationError(f"{path}: not one of the allowed values")
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if "minimum" in schema and value < schema["minimum"]:
            raise PeekabooValidationError(f"{path}: below minimum")
        if "maximum" in schema and value > schema["maximum"]:
            raise PeekabooValidationError(f"{path}: above maximum")
    if isinstance(value, str) and len(value) < int(schema.get("minLength", 0)):
        raise PeekabooValidationError(f"{path}: too short")
    if isinstance(value, list):
        if len(value) < int(schema.get("minItems", 0)):
            raise PeekabooValidationError(f"{path}: too few items")
        if "maxItems" in schema and len(value) > int(schema["maxItems"]):
            raise PeekabooValidationError(f"{path}: too many items")
        for index, item in enumerate(value):
            validate_json_schema(item, schema.get("items"), f"{path}[{index}]")
    if isinstance(value, dict):
        properties = schema.get("properties", {})
        for name in schema.get("required", []):
            if name not in value:
                raise PeekabooValidationError(f"{path}.{name}: required")
        for name, item in value.items():
            if name not in properties:
                raise PeekabooValidationError(f"{path}.{name}: unknown property")
            validate_json_schema(item, properties[name], f"{path}.{name}")


# ----------------------------------------------------------------------- stdio client
def build_minimal_env(extra: dict[str, str] | None = None) -> dict[str, str]:
    """Environment for the child: no inherited secrets, only what a GUI tool needs."""
    env = {
        "PATH": "/usr/bin:/bin:/usr/sbin:/sbin:/opt/homebrew/bin:/usr/local/bin",
        "HOME": str(Path.home()),
        "TMPDIR": os.environ.get("TMPDIR", "/tmp"),
        "LANG": os.environ.get("LANG", "en_US.UTF-8"),
    }
    for key, value in (extra or {}).items():
        if re.search(r"KEY|TOKEN|SECRET|PASSWORD|CREDENTIAL", key, re.IGNORECASE):
            raise PeekabooConfigurationError(f"refusing to pass secret-like variable {key} to Peekaboo")
        if not key.startswith("PEEKABOO_") or not isinstance(value, str):
            raise PeekabooConfigurationError(f"environment variable {key} is not an allowed Peekaboo setting")
        env[key] = value
    return env


def resolve_executable(path_value: Any) -> str:
    """Return a vetted absolute executable path (no PATH search, no shell)."""
    if not isinstance(path_value, str) or not path_value.strip():
        raise PeekabooConfigurationError("peekaboo_executable is not configured")
    candidate = Path(path_value).expanduser()
    if not candidate.is_absolute():
        raise PeekabooConfigurationError("peekaboo_executable must be an absolute path")
    try:
        resolved = candidate.resolve(strict=True)
        info = resolved.stat()
    except OSError as exc:
        raise PeekabooConfigurationError("peekaboo_executable does not exist") from exc
    if not resolved.is_file() or not os.access(resolved, os.X_OK):
        raise PeekabooConfigurationError("peekaboo_executable is not an executable file")
    if info.st_mode & 0o022 or resolved.parent.stat().st_mode & 0o002:
        raise PeekabooConfigurationError("peekaboo_executable or its directory is writable by others")
    return str(resolved)


@dataclass
class _Pending:
    event: threading.Event = field(default_factory=threading.Event)
    response: dict[str, Any] | None = None
    error: Exception | None = None


@dataclass(frozen=True)
class ToolInfo:
    name: str
    input_schema: dict[str, Any]
    description: str = ""


@dataclass
class CallOutcome:
    """Result of one ``tools/call``.  ``status`` is success | error | uncertain."""

    status: str
    text: str = ""
    structured: Any = None
    image_bytes_omitted: int = 0
    truncated: bool = False
    detail: str = ""
    sent: bool = True


class MCPStdioClient:
    """Long-lived MCP client over a child process's stdio (newline-delimited JSON-RPC)."""

    def __init__(
        self,
        argv: list[str],
        *,
        env: dict[str, str] | None = None,
        request_timeout: float = DEFAULT_REQUEST_TIMEOUT,
        startup_timeout: float = DEFAULT_STARTUP_TIMEOUT,
        max_message_bytes: int = MAX_MESSAGE_BYTES,
        max_output_bytes: int = MAX_OUTPUT_BYTES,
        max_starts: int = MAX_STARTS,
        expected_server_name: str | None = EXPECTED_SERVER_NAME,
        expected_server_version: str | None = TESTED_PEEKABOO_VERSION,
    ) -> None:
        if not isinstance(argv, list) or not argv or any(not isinstance(a, str) for a in argv):
            raise PeekabooConfigurationError("argv must be a non-empty list of strings")
        self._argv = list(argv)
        self._env = dict(env) if env is not None else build_minimal_env()
        self.request_timeout = float(request_timeout)
        self.startup_timeout = float(startup_timeout)
        self.max_message_bytes = int(max_message_bytes)
        self.max_output_bytes = int(max_output_bytes)
        self.max_starts = int(max_starts)
        self._expected_name = expected_server_name
        self._expected_version = expected_server_version
        self._lock = threading.RLock()        # serialises requests
        self._pending: dict[int, _Pending] = {}
        self._pending_lock = threading.Lock()
        self._ids = itertools.count(1)
        self._proc: subprocess.Popen | None = None
        self._stderr = collections.deque()
        self._stderr_size = 0
        self._starts = 0
        self._tools: dict[str, ToolInfo] = {}
        self.protocol_version = ""
        self.server_info: dict[str, Any] = {}
        self._broken: Exception | None = None

    # ---- lifecycle
    @property
    def running(self) -> bool:
        return self._proc is not None and self._proc.poll() is None and self._broken is None

    @property
    def starts(self) -> int:
        return self._starts

    def stderr_tail(self) -> str:
        return b"".join(self._stderr).decode("utf-8", "replace")

    def start(self) -> None:
        with self._lock:
            if self.running:
                return
            self._terminate()
            if self._starts >= self.max_starts:
                raise PeekabooRestartLimitError("Peekaboo restart limit reached; owner intervention required")
            self._starts += 1
            self._broken = None
            self._stderr.clear()
            self._stderr_size = 0
            try:
                self._proc = subprocess.Popen(
                    self._argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                    env=self._env, shell=False, close_fds=True, start_new_session=True,
                )
            except OSError as exc:
                raise PeekabooProcessError(f"cannot start Peekaboo: {type(exc).__name__}") from exc
            proc = self._proc
            threading.Thread(target=self._read_stdout, args=(proc,), daemon=True).start()
            threading.Thread(target=self._read_stderr, args=(proc,), daemon=True).start()
            try:
                self._initialize()
            except Exception:
                self._terminate()
                raise

    def close(self) -> None:
        """Deterministic shutdown: close stdin, wait briefly, then terminate, then kill."""
        with self._lock:
            self._terminate()

    def _terminate(self) -> None:
        proc, self._proc = self._proc, None
        # Everything negotiated belongs to the connection being torn down; a new process must negotiate again.
        self.protocol_version, self.server_info, self._tools = "", {}, {}
        self._fail_pending(PeekabooProcessError("Peekaboo connection closed"))
        if proc is None:
            return
        with contextlib.suppress(OSError, ValueError):
            proc.stdin.close()
        try:
            proc.wait(timeout=2)
        except subprocess.TimeoutExpired:
            for sig, wait in ((signal.SIGTERM, 3), (signal.SIGKILL, 3)):
                with contextlib.suppress(OSError):
                    os.killpg(proc.pid, sig)
                try:
                    proc.wait(timeout=wait)
                    break
                except subprocess.TimeoutExpired:
                    continue
        for stream in (proc.stdout, proc.stderr):
            with contextlib.suppress(OSError, ValueError):
                stream.close()

    # ---- reader threads
    def _read_stdout(self, proc: subprocess.Popen) -> None:
        try:
            while True:
                line = proc.stdout.readline(self.max_message_bytes + 1)
                if not line:
                    raise PeekabooProcessError("Peekaboo closed its output (process exited)")
                if len(line) > self.max_message_bytes:
                    raise PeekabooOutputTooLarge("protocol message exceeds the size limit")
                if not line.strip():
                    continue
                self._dispatch(proc, line)
        except Exception as exc:  # noqa: BLE001 - every failure poisons the connection
            self._fail_pending(exc, proc)
            if isinstance(exc, (PeekabooOutputTooLarge, PeekabooProtocolError)):
                with contextlib.suppress(OSError):
                    os.killpg(proc.pid, signal.SIGKILL)

    def _read_stderr(self, proc: subprocess.Popen) -> None:
        """stderr is diagnostics only; it is never parsed as protocol."""
        with contextlib.suppress(OSError, ValueError):
            for chunk in iter(lambda: proc.stderr.read1(4096) if hasattr(proc.stderr, "read1") else proc.stderr.read(4096), b""):
                self._stderr.append(chunk)
                self._stderr_size += len(chunk)
                while self._stderr_size > MAX_STDERR_BYTES and self._stderr:
                    self._stderr_size -= len(self._stderr.popleft())

    def _dispatch(self, proc: subprocess.Popen, line: bytes) -> None:
        try:
            message = json.loads(line)
        except (ValueError, UnicodeDecodeError) as exc:
            raise PeekabooProtocolError("malformed JSON from Peekaboo") from exc
        if not isinstance(message, dict) or message.get("jsonrpc") != "2.0":
            raise PeekabooProtocolError("message is not a JSON-RPC 2.0 object")
        has_id = "id" in message
        if "method" in message:
            if not isinstance(message["method"], str):
                raise PeekabooProtocolError("method must be a string")
            if has_id:  # server-to-client request: we support only ping
                reply = {"jsonrpc": "2.0", "id": message["id"]}
                if message["method"] == "ping":
                    reply["result"] = {}
                else:
                    reply["error"] = {"code": -32601, "message": "method not supported"}
                self._write(proc, reply)
            return  # notifications are ignored
        if not has_id or ("result" in message) == ("error" in message):
            raise PeekabooProtocolError("response must carry an id and exactly one of result/error")
        if message.get("error") is not None:
            err = message["error"]
            if not isinstance(err, dict) or not isinstance(err.get("code"), int) or not isinstance(err.get("message"), str):
                raise PeekabooProtocolError("malformed JSON-RPC error object")
        with self._pending_lock:
            pending = self._pending.pop(message["id"], None) if isinstance(message["id"], int) else None
        if pending is not None:  # late/unknown ids (e.g. after a timeout) are dropped
            pending.response = message
            pending.event.set()

    def _fail_pending(self, exc: Exception, proc: subprocess.Popen | None = None) -> None:
        """Fail every waiting request. A reader passes its ``proc``: if that process is no longer the current one (it was
        closed or replaced), its end of stream says nothing about the new connection and is ignored."""
        with self._pending_lock:
            if proc is not None:
                if self._proc is not proc:
                    return
                self._broken = exc          # set under the same lock request() uses to register
            items, self._pending = list(self._pending.values()), {}
        for pending in items:
            pending.error = exc
            pending.event.set()

    def _write(self, proc: subprocess.Popen, message: dict[str, Any]) -> None:
        data = (json.dumps(message, separators=(",", ":"), ensure_ascii=False) + "\n").encode("utf-8")
        try:
            proc.stdin.write(data)
            proc.stdin.flush()
        except (OSError, ValueError) as exc:
            raise PeekabooNotSentError("cannot write to Peekaboo (process exited)") from exc

    # ---- requests
    def request(self, method: str, params: dict[str, Any] | None = None, *, timeout: float | None = None) -> Any:
        """Send one request; returns the ``result``.  Exposes whether the request left the process."""
        proc = self._proc
        if proc is None or self._broken is not None:
            raise PeekabooNotSentError("Peekaboo is not running")
        request_id = next(self._ids)
        pending = _Pending()
        with self._pending_lock:
            self._pending[request_id] = pending
            if self._broken is not None:          # the reader failed before this request could be failed with it
                self._pending.pop(request_id, None)
                raise PeekabooNotSentError("Peekaboo is not running")
        message: dict[str, Any] = {"jsonrpc": "2.0", "id": request_id, "method": method}
        if params is not None:
            message["params"] = params
        try:
            self._write(proc, message)
        except PeekabooNotSentError:
            with self._pending_lock:
                self._pending.pop(request_id, None)
            raise
        if not pending.event.wait(timeout if timeout is not None else self.request_timeout):
            with self._pending_lock:
                self._pending.pop(request_id, None)
            raise PeekabooTimeoutError(f"{method} timed out")
        if pending.error is not None:
            raise pending.error
        response = pending.response or {}
        if response.get("error") is not None:
            err = response["error"]
            raise _JsonRpcRemoteError(err["code"], err["message"])
        if "result" not in response:
            raise PeekabooProtocolError("response has no result")
        return response["result"]

    def _initialize(self) -> None:
        result = self.request("initialize", {
            "protocolVersion": SUPPORTED_PROTOCOL_VERSIONS[0],
            "capabilities": {},
            "clientInfo": {"name": "personal-ai-oracle", "version": "1"},
        }, timeout=self.startup_timeout)
        if not isinstance(result, dict):
            raise PeekabooProtocolError("initialize result must be an object")
        version = result.get("protocolVersion")
        if version not in SUPPORTED_PROTOCOL_VERSIONS:
            raise PeekabooProtocolError(f"unsupported MCP protocol version: {version!r}")
        info = result.get("serverInfo")
        if not isinstance(result.get("capabilities"), dict) or not isinstance(info, dict) \
                or not isinstance(info.get("name"), str) or not isinstance(info.get("version"), str):
            raise PeekabooProtocolError("initialize result lacks capabilities/serverInfo")
        if self._expected_name and info["name"] != self._expected_name:
            raise PeekabooProtocolError("unexpected MCP server identity")
        if self._expected_version and info["version"] != self._expected_version:
            raise PeekabooProtocolError(
                f"untested Peekaboo version {info['version']} (tested: {self._expected_version})")
        self.protocol_version, self.server_info = version, info
        proc = self._proc
        self._write(proc, {"jsonrpc": "2.0", "method": "notifications/initialized"})

    def list_tools(self) -> dict[str, ToolInfo]:
        with self._lock:
            self.start()
            tools: dict[str, ToolInfo] = {}
            cursor = None
            for _ in range(MAX_LIST_PAGES):
                result = self.request("tools/list", {"cursor": cursor} if cursor else {})
                if not isinstance(result, dict) or not isinstance(result.get("tools"), list):
                    raise PeekabooProtocolError("tools/list result malformed")
                for item in result["tools"]:
                    if not isinstance(item, dict) or not isinstance(item.get("name"), str) \
                            or not isinstance(item.get("inputSchema"), dict):
                        raise PeekabooProtocolError("tools/list entry malformed")
                    tools[item["name"]] = ToolInfo(item["name"], item["inputSchema"], str(item.get("description") or ""))
                cursor = result.get("nextCursor")
                if not cursor:
                    self._tools = tools
                    return dict(tools)
            raise PeekabooProtocolError("tools/list pagination did not terminate")

    def call_tool(self, name: str, arguments: dict[str, Any], *, allowed: frozenset[str],
                  mutation: bool, timeout: float | None = None,
                  on_dispatch: Any = None) -> CallOutcome:
        """Validate, then call.  Mutation outcomes that cannot be proven become ``uncertain``."""
        if name not in allowed:
            raise PeekabooToolNotAllowed(f"tool {name!r} is not on Oracle's allowlist")
        with self._lock:
            self.start()
            if not self._tools:
                self.list_tools()
            info = self._tools.get(name)
            if info is None:
                raise PeekabooToolNotAllowed(f"tool {name!r} is not offered by this Peekaboo server")
            if not isinstance(arguments, dict):
                raise PeekabooValidationError("arguments must be an object")
            validate_json_schema(arguments, info.input_schema)
            if on_dispatch is not None:
                on_dispatch()  # caller journals 'started' here, strictly before the bytes are sent
            try:
                result = self.request("tools/call", {"name": name, "arguments": arguments}, timeout=timeout)
            except _JsonRpcRemoteError as exc:
                return CallOutcome("error", detail=f"rpc_error {exc.code}: {exc.message[:300]}")
            except PeekabooNotSentError as exc:
                return CallOutcome("error", detail=f"{type(exc).__name__}: {exc}", sent=False)
            except PeekabooProcessError as exc:
                return self._unproven(mutation, exc, sent=True)
            except (PeekabooTimeoutError, PeekabooProtocolError) as exc:
                if isinstance(exc, PeekabooTimeoutError):
                    self._terminate()  # a hung server is not trusted with the next request
                return self._unproven(mutation, exc, sent=True)
            return self._parse_result(result)

    @staticmethod
    def _unproven(mutation: bool, exc: Exception, *, sent: bool) -> CallOutcome:
        if mutation and sent:
            return CallOutcome("uncertain", detail=f"{type(exc).__name__}: outcome unknown; do not replay")
        return CallOutcome("error", detail=f"{type(exc).__name__}: {exc}")

    def _parse_result(self, result: Any) -> CallOutcome:
        if not isinstance(result, dict) or not isinstance(result.get("content"), list):
            return CallOutcome("uncertain", detail="malformed tools/call result")
        if "isError" in result and not isinstance(result["isError"], bool):
            return CallOutcome("uncertain", detail="malformed isError flag")
        texts: list[str] = []
        omitted = 0
        for item in result["content"]:
            if not isinstance(item, dict) or not isinstance(item.get("type"), str):
                return CallOutcome("uncertain", detail="malformed content item")
            if item["type"] == "text" and isinstance(item.get("text"), str):
                texts.append(item["text"])
            elif item["type"] in {"image", "audio"}:
                data = item.get("data")  # raw pixels never leave the Mac through Oracle
                omitted += len(data) if isinstance(data, str) else 0
        text = "\n".join(texts)
        encoded = text.encode("utf-8")
        truncated = len(encoded) > self.max_output_bytes
        if truncated:
            text = encoded[: self.max_output_bytes].decode("utf-8", "ignore") + "\n[output truncated]"
        return CallOutcome("error" if result.get("isError") else "success", text=text,
                           structured=result.get("structuredContent"),
                           image_bytes_omitted=omitted, truncated=truncated)


class _JsonRpcRemoteError(PeekabooError):
    def __init__(self, code: int, message: str):
        super().__init__(f"{code}: {message}")
        self.code, self.message = code, message


# ------------------------------------------------------------ reviewed allowlist (Oracle)
@dataclass(frozen=True)
class LogicalTool:
    tool_id: str
    upstream: str
    description: str
    args: frozenset[str]
    mutating_actions: frozenset[str] | None = None   # None -> every call mutates / reads (see ``kind``)
    kind: str = "read"                               # read | mutation | action
    action_values: frozenset[str] | None = None      # Oracle's reviewed subset of upstream actions
    foreground_actions: frozenset[str] = frozenset()
    external_ai: bool = False


def _f(*names: str) -> frozenset[str]:
    return frozenset(names)


_LOCATION = ("snapshot", "coords", "coordinate_space", "coordinate_reference")
LOGICAL_TOOLS: dict[str, LogicalTool] = {t.tool_id: t for t in [
    LogicalTool("desktop.inspect_screen", "see", "Observe screen/app windows with Accessibility map (local OCR optional).",
                _f("app_target", "window_id", "snapshot", "capture_engine", "annotate", "ocr", "roi", "fresh",
                   "max_depth", "max_elements", "max_children")),
    LogicalTool("desktop.inspect_ui", "inspect_ui", "Accessibility-only inspection of an app/window.",
                _f("app_target", "window_id", "snapshot", "fresh", "max_depth", "max_elements", "max_children")),
    LogicalTool("desktop.capture_screenshot", "image", "Capture a screenshot saved locally (no image bytes are returned).",
                _f("app_target", "window_id", "format", "capture_focus", "scale", "retina", "max_dimension")),
    LogicalTool("desktop.analyze_image", "analyze", "Ask an AI model about a local image (may send it to an external provider).",
                _f("image_path", "question"), external_ai=True),
    LogicalTool("desktop.verify_state", "verify_state", "Poll structured predicates against a window/app (snapshot-based verification).",
                _f("app", "pid", "window_id", "window_title", "window_index", "predicates", "timeout_ms", "stable_samples")),
    LogicalTool("desktop.permissions_status", "permissions", "Report macOS TCC permission status.", _f()),
    LogicalTool("desktop.click", "click", "Click an element or point.",
                _f("query", "on", "wait_for", "double", "right", "middle", "triple", "foreground", "pid", "modifiers", *_LOCATION),
                kind="mutation"),
    LogicalTool("desktop.type_text", "type", "Type text into a target.",
                _f("text", "on", "delay", "profile", "wpm", "clear", "foreground", "app", "pid", "window_id",
                   "window_title", "window_index", *_LOCATION), kind="mutation"),
    LogicalTool("desktop.press", "press", "Press keys / chords.",
                _f("keys", "key", "modifiers", "count", "delay", "hold", "snapshot", "app", "pid", "window_id",
                   "window_title", "window_index", "foreground"), kind="mutation"),
    LogicalTool("desktop.scroll", "scroll", "Scroll an element or point.",
                _f("direction", "on", "amount", "delay", "smooth", "foreground", *_LOCATION), kind="mutation"),
    LogicalTool("desktop.drag", "drag", "Drag between elements or points.",
                _f("from", "from_coords", "to", "to_coords", "to_app", "snapshot", "duration", "steps", "profile",
                   "modifiers", "button", "foreground"), kind="mutation"),
    LogicalTool("desktop.app", "app", "List, launch, hide or quit applications.",
                _f("action", "name", "bundleId", "force", "waitUntilReady", "waitForWindow"), kind="action",
                action_values=_f("list", "launch", "quit", "hide", "unhide", "focus", "switch", "relaunch"),
                mutating_actions=_f("launch", "quit", "hide", "unhide", "focus", "switch", "relaunch"),
                foreground_actions=_f("unhide", "focus", "switch", "relaunch")),
    LogicalTool("desktop.window", "window", "List and manage windows.",
                _f("action", "app", "title", "index", "window_id", "x", "y", "width", "height"), kind="action",
                action_values=_f("list", "close", "minimize", "restore", "maximize", "move", "resize", "set-bounds", "focus"),
                mutating_actions=_f("close", "minimize", "restore", "maximize", "move", "resize", "set-bounds", "focus"),
                foreground_actions=_f("focus")),
    LogicalTool("desktop.menu", "menu", "Inspect or click application menus.",
                _f("action", "app", "path", "item"), kind="action",
                action_values=_f("list", "click"), mutating_actions=_f("click")),
    LogicalTool("desktop.dialog", "dialog", "Inspect or act on dialogs.",
                _f("action", "app", "pid", "window_id", "window_title", "window_index", "button", "text", "field",
                   "field_index", "clear"), kind="action",
                action_values=_f("list", "click", "input", "dismiss"), mutating_actions=_f("click", "input", "dismiss")),
    LogicalTool("desktop.dock", "dock", "Inspect or use the Dock.",
                _f("action", "include_all", "app", "select", "foreground"), kind="action",
                action_values=_f("list", "launch", "right-click", "hide", "show"),
                mutating_actions=_f("launch", "right-click", "hide", "show"),
                foreground_actions=_f("launch", "right-click", "hide", "show")),
    LogicalTool("desktop.space", "space", "Inspect macOS Spaces or move windows between them.",
                _f("action", "to", "app", "window_id", "window_title", "window_index", "to_current", "detailed"),
                kind="action", action_values=_f("list", "switch", "move-window"),
                mutating_actions=_f("switch", "move-window"), foreground_actions=_f("switch")),
]}
# Extra upstream tools reachable only through desktop_router (policy-gated, owner_full_access verbs).
ROUTER_ONLY_UPSTREAM = frozenset({"set_value", "action"})
UPSTREAM_ALLOWLIST = frozenset(t.upstream for t in LOGICAL_TOOLS.values()) | ROUTER_ONLY_UPSTREAM
# Deliberately never exposed: shell, clipboard, paste, set_value, select_text, action, move, browser,
# agent, capture (recording), sleep, and app action "open" (arbitrary file/URL open).

@dataclass(frozen=True)
class Classification:
    tool_id: str
    upstream: str
    arguments: dict[str, Any]
    mutation: bool
    foreground: bool
    captures_screen: bool
    external_ai: bool
    app_window_mutation: bool
    dialog_action: bool
    destructive: bool
    deletion_suspected: bool


_DELETE_WORDS = re.compile(
    r"\b(delete|trash|erase|remove|rm|rmdir|unlink|shred|uninstall|empty\s+bin|move\s+to\s+bin)\b|حذف|مسح|إزالة|ازالة",
    re.IGNORECASE)
_DELETE_CHORD = re.compile(r"(cmd|command)\+.*(delete|backspace|forwarddelete)", re.IGNORECASE)


def _strings(value: Any) -> Iterator[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, list):
        for item in value:
            yield from _strings(item)


def _typed_text_may_delete(text: str) -> bool:
    import desktop_gate  # single implementation of shell-deletion detection
    return desktop_gate.shell_text_may_delete(text)


def classify(tool_id: str, arguments: Any) -> Classification:
    """Validate the logical request shape and describe its risk. Raises PeekabooValidationError."""
    tool = LOGICAL_TOOLS.get(tool_id)
    if tool is None:
        raise PeekabooToolNotAllowed(f"unknown desktop tool: {tool_id}")
    if not isinstance(arguments, dict):
        raise PeekabooValidationError("arguments must be a JSON object")
    unknown = set(arguments) - tool.args
    if unknown:
        raise PeekabooValidationError("arguments not permitted by Oracle: " + ", ".join(sorted(unknown)))
    action = arguments.get("action")
    if tool.kind == "action":
        if action not in tool.action_values:
            raise PeekabooValidationError("action must be one of: " + ", ".join(sorted(tool.action_values)))
        mutation = action in tool.mutating_actions
    else:
        mutation = tool.kind == "mutation"
    foreground = (
        arguments.get("foreground") is True
        or arguments.get("capture_focus") in {"foreground", "auto"}
        or (tool.kind == "action" and action in tool.foreground_actions)
        or bool(arguments.get("modifiers") and tool.upstream == "click")
        or arguments.get("smooth") is True
    )
    if tool.upstream == "image":
        if arguments.get("format", "png") not in {"png", "jpg"}:
            raise PeekabooValidationError("format must be png or jpg (inline image data is never returned)")
    if tool.upstream == "analyze":
        image_path = arguments.get("image_path")
        if not isinstance(image_path, str) or not image_path:
            raise PeekabooValidationError("image_path is required")
        _check_image_path(image_path)
    destructive = (tool.upstream == "app" and action in {"quit", "relaunch"}) or \
        (tool.upstream == "window" and action == "close") or arguments.get("force") is True
    suspected = False
    for key in ("query", "button", "item", "path", "select", "name", "title", "field"):
        suspected = suspected or any(_DELETE_WORDS.search(s) for s in _strings(arguments.get(key)))
    if tool.upstream == "press":
        chords = list(_strings(arguments.get("keys")))
        if arguments.get("key"):
            chords.append("+".join([*map(str, arguments.get("modifiers") or []), str(arguments["key"])]))
        suspected = suspected or any(_DELETE_CHORD.search(c) for c in chords)
    if tool.upstream in {"type", "dialog"} and isinstance(arguments.get("text"), str):
        suspected = suspected or _typed_text_may_delete(arguments["text"])
    return Classification(
        tool_id=tool_id, upstream=tool.upstream, arguments=dict(arguments), mutation=mutation,
        foreground=bool(foreground), captures_screen=tool.upstream != "permissions" and not tool.external_ai,
        external_ai=tool.external_ai,
        app_window_mutation=mutation and tool.upstream in {"app", "window", "dock", "space"},
        dialog_action=mutation and tool.upstream == "dialog",
        destructive=bool(destructive),
        deletion_suspected=bool(suspected),
    )


def _check_image_path(image_path: str) -> None:
    path = Path(image_path)
    if not path.is_absolute() or path.suffix.lower() not in {".png", ".jpg", ".jpeg", ".webp"}:
        raise PeekabooValidationError("image_path must be an absolute .png/.jpg/.webp path")
    roots = {Path(tempfile.gettempdir()).resolve(), Path("/private/var/folders").resolve()}
    try:
        resolved = path.resolve()
    except OSError as exc:
        raise PeekabooValidationError("image_path cannot be resolved") from exc
    if not any(root == resolved or root in resolved.parents for root in roots):
        raise PeekabooValidationError("image_path must be a Peekaboo capture in the temporary directory")


# ------------------------------------------------------------- operation journal / recovery
_CORRELATION: contextvars.ContextVar[str] = contextvars.ContextVar("peekaboo_correlation", default="")
_SCOPE: contextvars.ContextVar[str] = contextvars.ContextVar("peekaboo_scope", default="")


def current_correlation() -> str:
    return _CORRELATION.get() or "no-workflow:-"


def current_scope() -> str:
    return _SCOPE.get()


@contextlib.contextmanager
def correlation_context(workflow_id: str | None, step_index: int | None, scope: str | None = None) -> Iterator[None]:
    """Tie journal entries to the workflow ledger run/step (and approval scope) that caused them."""
    token = _CORRELATION.set(f"{workflow_id or 'no-workflow'}:{step_index if step_index is not None else '-'}")
    scope_token = _SCOPE.set(scope or "")
    try:
        yield
    finally:
        _CORRELATION.reset(token)
        _SCOPE.reset(scope_token)


def journal_path() -> Path:
    base = os.environ.get("ORACLE_PEEKABOO_JOURNAL_DIR", "").strip()
    root = Path(base).expanduser() if base else Path.home() / ".personal_ai_oracle"
    return root / "peekaboo-operations.jsonl"


class OperationJournal:
    """Append-only, content-free record of every Peekaboo operation (digests only)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()

    def _append(self, entry: dict[str, Any]) -> None:
        path = journal_path()
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        entry = {"ts": time.time(), **entry}
        with self._lock, path.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(entry, ensure_ascii=False, separators=(",", ":")) + "\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(path, 0o600)

    def begin(self, op_id: str, correlation_id: str, c: Any, approval_id: str = "") -> None:
        digest = hashlib.sha256(json.dumps(c.arguments, sort_keys=True, default=str).encode()).hexdigest()
        self._append({"op_id": op_id, "correlation_id": correlation_id, "state": "started",
                      "tool_id": c.tool_id, "upstream": c.upstream, "mutation": c.mutation, "args_sha256": digest,
                      "approval_id": approval_id})

    def finish(self, op_id: str, state: str, detail: str = "") -> None:
        self._append({"op_id": op_id, "state": state, "detail": detail[:200]})

    def _fold(self) -> dict[str, dict[str, Any]]:
        path = journal_path()
        ops: dict[str, dict[str, Any]] = {}
        if not path.exists():
            return ops
        for raw in path.read_text(encoding="utf-8").splitlines():
            try:
                row = json.loads(raw)
            except ValueError:
                continue
            if isinstance(row, dict) and isinstance(row.get("op_id"), str):
                ops.setdefault(row["op_id"], {}).update(row)
        return ops

    def unresolved(self) -> list[dict[str, Any]]:
        """Mutations with an unknown outcome: explicit ``uncertain`` or ``started`` that never finished."""
        return [o for o in self._fold().values()
                if o.get("mutation") and o.get("state") in {"started", "uncertain"}]

    def resolve(self, op_id: str, resolution: str, note: str = "") -> None:
        """Owner recovery: record the verified truth. Never re-executes anything."""
        if resolution not in {"verified_applied", "verified_not_applied", "abandoned"}:
            raise PeekabooValidationError("resolution must be verified_applied, verified_not_applied or abandoned")
        if not any(o["op_id"] == op_id for o in self.unresolved()):
            raise PeekabooValidationError("no unresolved uncertain operation with that id")
        self.finish(op_id, "resolved", f"{resolution}: {note}")


JOURNAL = OperationJournal()


def list_uncertain_operations() -> list[dict[str, Any]]:
    return JOURNAL.unresolved()


def resolve_uncertain_operation(op_id: str, resolution: str, note: str = "") -> None:
    """Explicit owner recovery entry point (not exposed to the model)."""
    JOURNAL.resolve(op_id, resolution, note)


# --------------------------------------------------------------------- runtime / dispatch
class PeekabooRuntime:
    """Process-wide holder of the single long-lived client, keyed by its launch configuration."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._key: tuple | None = None
        self._client: MCPStdioClient | None = None

    def client(self, executable: str, foreground_granted: bool, timeout: float) -> MCPStdioClient:
        key = (executable, bool(foreground_granted), float(timeout))
        with self._lock:
            if self._client is not None and self._key == key:
                return self._client
            if self._client is not None:  # grant or executable changed: new authority, new process
                self._client.close()
            argv = [executable, *SERVER_ARGV_SUFFIX] + ([FOREGROUND_FLAG] if foreground_granted else [])
            self._client = MCPStdioClient(argv, request_timeout=timeout)
            self._key = key
            return self._client

    def shutdown(self) -> None:
        with self._lock:
            if self._client is not None:
                self._client.close()
            self._client, self._key = None, None


RUNTIME = PeekabooRuntime()


def shutdown() -> None:
    RUNTIME.shutdown()


def _result(tool_id: str, status: str, text: str, started: float, **extra: Any) -> dict[str, Any]:
    out = {"name": tool_id, "status": status, "result": text, "duration_seconds": round(time.monotonic() - started, 3)}
    out.update(extra)
    return out


def run_logical_tool(tool_id: str, arguments: Any, started: float | None = None) -> dict[str, Any]:
    """Authorise with Oracle policy, journal, dispatch to Peekaboo, and shape the result."""
    started = time.monotonic() if started is None else started
    import mac_intelligence
    try:
        if tool_id == "desktop.mcp_status":
            return _result(tool_id, "success", json.dumps(mac_intelligence.get_peekaboo_status(), ensure_ascii=False), started)
        classification = classify(tool_id, arguments)
    except (PeekabooValidationError, PeekabooToolNotAllowed) as exc:
        return _result(tool_id, "error", f"invalid request: {exc}", started)

    approved = False
    if classification.deletion_suspected:
        # Central deletion gate: one-time owner approval bound to this exact request (never a flag).
        import desktop_gate
        descriptor = {"verb": tool_id, "app": str(arguments.get("app") or arguments.get("app_target") or ""),
                      "target": None, "args_sha256": desktop_gate.stable_args_digest(classification.arguments),
                      "reasons": ["peekaboo_direct_request_looks_destructive"]}
        approval = desktop_gate.request_approval(descriptor, scope=current_scope() or os.environ.get(
            "ORACLE_MEMORY_SCOPE") or os.environ.get("ORACLE_WORKFLOW_SCOPE") or "user:oracle-owner")
        if not approval["approved"]:
            return _result(tool_id, "awaiting_approval",
                           "Deletion or data loss requires the owner's explicit approval of this exact operation.",
                           started, reason="explicit_approval_required", approval_id=approval["approval_id"],
                           action_digest=approval.get("action_digest", ""), preview=approval.get("preview", {}))
        approved = True
    decision = mac_intelligence.authorize_desktop_action(classification, deletion_approved=approved)
    if not decision.get("allowed"):  # policy denial happens BEFORE any process is started or contacted
        return _result(tool_id, "blocked", "Blocked by Oracle's local policy: " + str(decision.get("reason")), started,
                       reason=str(decision.get("reason")))

    settings = mac_intelligence.peekaboo_settings()
    op_id, correlation = uuid.uuid4().hex, _CORRELATION.get() or "no-workflow:-"
    if classification.mutation and JOURNAL.unresolved():
        return _result(tool_id, "blocked",
                       "An earlier desktop action has an unknown outcome. Verify the screen, then resolve it "
                       "explicitly (resolve_uncertain_operation) before any further desktop mutation.",
                       started, reason="uncertain_operation_requires_recovery",
                       uncertain_operations=[o["op_id"] for o in JOURNAL.unresolved()])
    try:
        executable = resolve_executable(settings["executable"])
        client = RUNTIME.client(executable, bool(settings["foreground_granted"]), settings["timeout"])
        # Journal 'started' immediately before dispatch for every call; reads are safe to retry, mutations never are.
        outcome = client.call_tool(
            classification.upstream, classification.arguments, allowed=UPSTREAM_ALLOWLIST,
            mutation=classification.mutation,
            on_dispatch=lambda: JOURNAL.begin(op_id, correlation, classification))
    except PeekabooError as exc:
        # Raised before dispatch (config, start, validation): nothing was sent, so this is a definite failure.
        return _result(tool_id, "error", f"{type(exc).__name__}: {exc}", started, operation_id=op_id)
    except OSError:
        # The journal could not be written, so nothing was dispatched (journal-before-dispatch).
        return _result(tool_id, "error", "Operation journal is not writable; refusing to dispatch.", started)

    state = "completed" if outcome.status == "success" else ("failed_not_sent" if not outcome.sent else outcome.status)
    try:
        JOURNAL.finish(op_id, state, outcome.detail)
    except OSError:
        if outcome.status != "success":
            outcome.status = "uncertain" if classification.mutation else outcome.status
    extra: dict[str, Any] = {"operation_id": op_id, "correlation_id": correlation}
    if outcome.status == "uncertain":
        extra["recovery_required"] = True
        return _result(tool_id, "uncertain",
                       "The desktop action may or may not have executed; it was NOT retried. Observe the screen and "
                       "resolve the operation explicitly before any further mutation. " + outcome.detail, started, **extra)
    if classification.mutation and outcome.status == "error":
        extra["verify_state_before_retry"] = True  # upstream may report partial/indeterminate delivery
    if outcome.image_bytes_omitted:
        extra["image_bytes_kept_local"] = outcome.image_bytes_omitted
    if outcome.truncated:
        extra["truncated"] = True
    text = outcome.text or outcome.detail
    return _result(tool_id, outcome.status, text, started, **extra)

