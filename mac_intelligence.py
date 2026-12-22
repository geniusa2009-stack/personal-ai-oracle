"""Policy and capability boundary for Oracle's dedicated Mac execution environment.

Trusted workspaces are explicit owner configuration, not model-selected paths.
This module never elevates privileges or bypasses macOS privacy controls.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

MAX_POLICY_BYTES = 64 * 1024
READ_ONLY_TOOLS = frozenset({
    "local.list_directory", "local.read_file", "local.find_files",
    "local.get_system_info", "local.list_processes", "local.list_applications",
    "local.get_mac_intelligence_status",
    "web.search", "web.navigate", "web.extract", "web.links", "web.open_browser",
})
REMOTE_DESKTOP_TOOLS = frozenset({"desktop.status", "desktop.observe", "desktop.act"})
REMOTE_MUTATION_TOOLS = frozenset({
    "local.write_file", "local.move_path", "local.run_command", "local.open_app",
    "screen.inspect", "screen.status",
    "screen.click", "screen.type_text", "screen.scroll",
})
ALLOWED_POLICY_KEYS = frozenset({
    "version", "owner_full_access", "trusted_workspaces", "auto_allow_tools",
    "auto_run_commands", "allowed_applications",
    "allow_screen_capture", "allow_admin_operations",
    "peekaboo_enabled", "peekaboo_executable", "peekaboo_request_timeout_seconds",
    "allow_background_interaction", "allow_foreground_interaction",
    "allow_external_ai_image_analysis", "allow_app_window_mutation",
    "allow_dialog_actions", "allow_destructive_operations",
    "macwork_enabled", "macwork_helper_executable",
    "open_computer_use_enabled", "open_computer_use_executable",
    "allow_clipboard_access", "allow_script_execution",
})
# Peekaboo permissions are separate, explicit owner grants. None is implied by owner_full_access
# except screen observation (matching the existing screen.* behaviour).
PEEKABOO_BOOLEAN_KEYS = (
    "peekaboo_enabled", "allow_background_interaction", "allow_foreground_interaction",
    "allow_external_ai_image_analysis", "allow_app_window_mutation", "allow_dialog_actions",
    "allow_destructive_operations",
    "macwork_enabled", "open_computer_use_enabled", "allow_clipboard_access", "allow_script_execution",
)
PROVIDER_KEYS = {"peekaboo": "peekaboo_enabled", "macwork": "macwork_enabled",
                 "open_computer_use": "open_computer_use_enabled"}
PROVIDER_EXECUTABLE_KEYS = {"peekaboo": "peekaboo_executable", "macwork": "macwork_helper_executable",
                            "open_computer_use": "open_computer_use_executable"}


class PolicyConfigurationError(ValueError):
    """Raised when the local Mac Intelligence policy is malformed."""


def policy_file_path() -> Path:
    configured = os.environ.get("ORACLE_MAC_INTELLIGENCE_POLICY_FILE", "").strip()
    return Path(configured).expanduser() if configured else (
        Path.home() / ".personal_ai_oracle" / "mac_intelligence.json"
    )


def _load_policy() -> dict[str, Any]:
    path = policy_file_path()
    if not path.exists():
        return {
            "version": 1,
            "owner_full_access": False,
            "trusted_workspaces": [],
            "auto_allow_tools": [],
            "auto_run_commands": [],
            "allowed_applications": [],
            "allow_screen_capture": False,
            "allow_admin_operations": False,
            **{key: False for key in PEEKABOO_BOOLEAN_KEYS},
            "peekaboo_executable": "",
            "macwork_helper_executable": "",
            "open_computer_use_executable": "",
            "peekaboo_request_timeout_seconds": 30,
        }
    try:
        if path.stat().st_size > MAX_POLICY_BYTES:
            raise PolicyConfigurationError("Mac Intelligence policy exceeds the size limit.")
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise PolicyConfigurationError("Mac Intelligence policy cannot be read.") from exc
    if not isinstance(data, dict) or data.get("version") != 1:
        raise PolicyConfigurationError("Mac Intelligence policy must be a version 1 JSON object.")
    unknown = set(data) - ALLOWED_POLICY_KEYS
    if unknown:
        raise PolicyConfigurationError("Mac Intelligence policy contains unsupported keys.")
    for key in ("trusted_workspaces", "auto_allow_tools", "auto_run_commands", "allowed_applications"):
        if key not in data:
            data[key] = []
        if not isinstance(data[key], list):
            raise PolicyConfigurationError(f"{key} must be a JSON array.")
    if "owner_full_access" not in data:
        data["owner_full_access"] = False
    if not isinstance(data["owner_full_access"], bool):
        raise PolicyConfigurationError("owner_full_access must be true or false.")
    for key in ("allow_screen_capture", "allow_admin_operations"):
        if key not in data:
            data[key] = False
        if not isinstance(data[key], bool):
            raise PolicyConfigurationError(f"{key} must be true or false.")
    for key in PEEKABOO_BOOLEAN_KEYS:
        if key not in data:
            data[key] = False
        if not isinstance(data[key], bool):
            raise PolicyConfigurationError(f"{key} must be true or false.")
    for key in PROVIDER_EXECUTABLE_KEYS.values():
        data.setdefault(key, "")
        if not isinstance(data[key], str):
            raise PolicyConfigurationError(f"{key} must be an absolute path string.")
    timeout = data.setdefault("peekaboo_request_timeout_seconds", 30)
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not 1 <= timeout <= 120:
        raise PolicyConfigurationError("peekaboo_request_timeout_seconds must be between 1 and 120.")
    if any(not isinstance(item, str) or not item.strip() for item in data["trusted_workspaces"]):
        raise PolicyConfigurationError("trusted_workspaces must contain non-empty path strings.")
    if any(not isinstance(item, str) for item in data["auto_allow_tools"]):
        raise PolicyConfigurationError("auto_allow_tools must contain tool ID strings.")
    if any(
        not isinstance(command, list) or not command
        or any(not isinstance(part, str) or not part for part in command)
        for command in data["auto_run_commands"]
    ):
        raise PolicyConfigurationError("auto_run_commands must contain non-empty argv arrays.")
    if any(not isinstance(item, str) or not item.strip() for item in data["allowed_applications"]):
        raise PolicyConfigurationError("allowed_applications must contain application names.")
    return data


def _configured_roots(policy: dict[str, Any]) -> list[Path]:
    values = list(policy["trusted_workspaces"])
    environment = os.environ.get("ORACLE_TRUSTED_WORKSPACES", "").strip()
    if environment:
        values.extend(item for item in environment.split(os.pathsep) if item)
    roots: list[Path] = []
    for value in values:
        candidate = Path(value).expanduser()
        if not candidate.is_absolute():
            continue
        try:
            resolved = candidate.resolve(strict=True)
        except OSError:
            continue
        if resolved.is_dir() and resolved not in roots:
            roots.append(resolved)
    return roots


def trusted_workspace_for(path_value: Any) -> Path | None:
    if not isinstance(path_value, str) or not path_value.strip():
        return None
    candidate = Path(path_value).expanduser()
    if not candidate.is_absolute():
        return None
    try:
        resolved = candidate.resolve(strict=False)
        for root in _configured_roots(_load_policy()):
            if resolved == root or root in resolved.parents:
                return root
    except (OSError, PolicyConfigurationError, RuntimeError):
        return None
    return None


def _matches_command(command: Any, configured: list[list[str]]) -> bool:
    if not isinstance(command, list) or not command or any(not isinstance(part, str) for part in command):
        return False
    return any(
        len(command) >= len(prefix) and command[:len(prefix)] == prefix
        for prefix in configured
    )


def authorize_workspace_action(tool_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    """Authorize only an explicitly configured action inside a configured workspace."""
    try:
        policy = _load_policy()
        # Deletion always requires an exact one-time owner approval.
        if tool_id == "local.delete_path":
            return {"allowed": False, "reason": "explicit_approval_required"}
        if tool_id == "local.run_command":
            import command_safety
            if command_safety.command_may_delete(payload.get("command")):
                return {"allowed": False, "reason": "explicit_approval_required"}
        if tool_id.startswith("desktop."):
            return {"allowed": False, "reason": "use_authorize_desktop_action"}
        if tool_id in {"screen.inspect", "screen.status", "screen.click", "screen.type_text", "screen.scroll"}:
            if not (policy.get("allow_screen_capture", False) or policy.get("owner_full_access", False)):
                return {"allowed": False, "reason": "screen_access_disabled_in_local_policy"}
            return {"allowed": True, "reason": "owner_enabled_screen_control"}
        if policy.get("owner_full_access", False) and tool_id in {"local.write_file", "local.move_path", "local.run_command", "local.open_app"}:
            return {"allowed": True, "reason": "owner_full_access"}

        auto_tools = set(policy["auto_allow_tools"])
        if tool_id not in auto_tools:
            return {"allowed": False, "reason": "manual_approval_required"}

        paths: list[str] = []
        if tool_id == "local.write_file":
            paths = [payload.get("path")]
        elif tool_id == "local.move_path":
            paths = [payload.get("source"), payload.get("destination")]
        elif tool_id == "local.delete_path":
            if payload.get("recursive", False) is not False:
                return {"allowed": False, "reason": "recursive_delete_never_auto_allowed"}
            paths = [payload.get("path")]
        elif tool_id == "local.run_command":
            command = payload.get("command")
            if not _matches_command(command, policy["auto_run_commands"]):
                return {"allowed": False, "reason": "command_not_in_local_policy"}
            cwd = payload.get("cwd") or os.environ.get("ORACLE_WORKSPACE", "")
            paths = [cwd]
        elif tool_id == "local.open_app":
            application = payload.get("application")
            allowed = policy["allowed_applications"]
            if isinstance(application, str) and application in allowed:
                return {"allowed": True, "reason": "application_allowlist"}
            return {"allowed": False, "reason": "application_not_in_local_policy"}
        else:
            return {"allowed": False, "reason": "tool_not_auto_allowlisted"}

        if not paths or any(trusted_workspace_for(path) is None for path in paths):
            return {"allowed": False, "reason": "path_outside_trusted_workspace"}
        return {"allowed": True, "reason": "trusted_workspace"}
    except PolicyConfigurationError:
        return {"allowed": False, "reason": "invalid_local_policy"}


def authorize_remote_action(tool_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    """Enforce the Mac's local policy again, even for authenticated cloud jobs."""
    if tool_id in READ_ONLY_TOOLS and tool_id not in {"screen.inspect", "screen.status"}:
        return {"allowed": True, "reason": "read_only"}
    if tool_id in REMOTE_DESKTOP_TOOLS:
        # Allowed to reach the Mac; desktop_router still enforces the deletion gate, provider
        # enablement and every owner grant locally before anything is dispatched.
        return {"allowed": True, "reason": "local_desktop_router_enforces"}
    if tool_id not in REMOTE_MUTATION_TOOLS:
        return {"allowed": False, "reason": "remote_tool_not_enabled"}
    decision = authorize_workspace_action(tool_id, payload)
    if not decision.get("allowed"):
        return decision
    return {"allowed": True, "reason": decision["reason"]}


def provider_settings(provider: str) -> dict[str, Any]:
    """Enablement and executable for one desktop provider, from the owner's local policy only."""
    policy = _load_policy()
    return {"enabled": bool(policy[PROVIDER_KEYS[provider]]),
            "executable": policy[PROVIDER_EXECUTABLE_KEYS[provider]],
            "timeout": float(policy["peekaboo_request_timeout_seconds"]),
            "foreground_granted": bool(policy["allow_foreground_interaction"] or policy["owner_full_access"])}


def peekaboo_settings() -> dict[str, Any]:
    """Launch settings for the Peekaboo child process, from the owner's local policy only."""
    policy = _load_policy()
    return {
        "executable": policy["peekaboo_executable"],
        "foreground_granted": bool(policy["allow_foreground_interaction"] or policy["owner_full_access"]),
        "timeout": float(policy["peekaboo_request_timeout_seconds"]),
    }


def authorize_desktop_action(classification: Any, *, deletion_approved: bool = False) -> dict[str, Any]:
    """Local owner policy for every desktop operation (any provider). Called before any dispatch.

    ``classification`` needs these boolean attributes (missing ones count as False): mutation, foreground,
    captures_screen, external_ai, app_window_mutation, dialog_action, destructive, clipboard, script,
    deletion_suspected, plus ``provider``.  ``owner_full_access`` grants every capability below EXCEPT
    external AI image analysis, which always needs its own explicit key.  Deletion is never granted by
    any flag: it needs the one-time approval bound to the exact operation (``deletion_approved`` is set
    only by ``desktop_gate`` after it consumed that approval).
    """
    try:
        policy = _load_policy()
    except PolicyConfigurationError:
        return {"allowed": False, "reason": "invalid_local_policy"}
    c = classification
    flag = lambda name: bool(getattr(c, name, False))  # noqa: E731
    full = policy["owner_full_access"]
    if flag("deletion_suspected") and not deletion_approved:
        return {"allowed": False, "reason": "explicit_approval_required"}
    provider = getattr(c, "provider", "peekaboo")
    if not policy[PROVIDER_KEYS.get(provider, "peekaboo_enabled")]:
        return {"allowed": False, "reason": f"{provider}_disabled_in_local_policy"}
    if flag("external_ai"):
        if not policy["allow_external_ai_image_analysis"]:
            return {"allowed": False, "reason": "external_ai_image_analysis_disabled"}
        return {"allowed": True, "reason": "owner_enabled_external_ai_image_analysis"}
    if flag("foreground") and not (policy["allow_foreground_interaction"] or full):
        return {"allowed": False, "reason": "foreground_interaction_not_granted"}
    if flag("captures_screen") and not (policy["allow_screen_capture"] or full):
        return {"allowed": False, "reason": "screen_access_disabled_in_local_policy"}
    if flag("mutation"):
        if not (policy["allow_background_interaction"] or full):
            return {"allowed": False, "reason": "background_interaction_not_granted"}
        if flag("app_window_mutation") and not (policy["allow_app_window_mutation"] or full):
            return {"allowed": False, "reason": "app_window_mutation_not_granted"}
        if flag("dialog_action") and not (policy["allow_dialog_actions"] or full):
            return {"allowed": False, "reason": "dialog_actions_not_granted"}
    if flag("clipboard") and not (policy["allow_clipboard_access"] or full):
        return {"allowed": False, "reason": "clipboard_access_not_granted"}
    if flag("script") and not (policy["allow_script_execution"] or full):
        return {"allowed": False, "reason": "script_execution_not_granted"}
    if flag("destructive") and not (policy["allow_destructive_operations"] or full):
        return {"allowed": False, "reason": "destructive_operations_not_granted"}
    return {"allowed": True, "reason": "owner_full_access" if full else "owner_enabled_desktop_control"}


def get_peekaboo_status() -> dict[str, Any]:
    try:
        policy = _load_policy()
    except PolicyConfigurationError:
        return {"status": "invalid_policy"}
    return {
        "status": "enabled" if policy["peekaboo_enabled"] else "disabled",
        "tested_peekaboo_version": "4.9.12",
        "executable_configured": bool(policy["peekaboo_executable"]),
        "foreground_interaction": bool(policy["allow_foreground_interaction"]),
        "external_ai_image_analysis": bool(policy["allow_external_ai_image_analysis"]),
        "deletion": "always_requires_explicit_owner_approval",
    }


def owner_full_access_enabled() -> bool:
    """Return the locally configured owner-authorized full execution mode."""
    try:
        return bool(_load_policy().get("owner_full_access", False))
    except PolicyConfigurationError:
        return False


def get_status() -> dict[str, Any]:
    try:
        policy = _load_policy()
        roots = _configured_roots(policy)
        return {
            "status": "ready",
            "policy_version": 1,
            "owner_full_access": policy.get("owner_full_access", False),
            "trusted_workspaces": [str(root) for root in roots],
            "auto_allow_tools": list(policy["auto_allow_tools"]),
            "auto_run_commands": policy["auto_run_commands"],
            "allowed_applications": list(policy["allowed_applications"]),
            "screen_capture": "enabled_by_owner_policy" if (policy["allow_screen_capture"] or policy.get("owner_full_access", False)) else "disabled",
            "admin_operations": "policy_flag_only_not_implemented" if policy["allow_admin_operations"] else "disabled",
        }
    except PolicyConfigurationError:
        return {
            "status": "invalid_policy",
            "trusted_workspaces": [],
            "auto_allow_tools": [],
            "screen_capture": "disabled",
            "admin_operations": "disabled",
        }
