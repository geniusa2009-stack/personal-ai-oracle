"""Deterministic detection for common destructive command forms.

This is a conservative application-level guard, not an OS-wide sandbox.
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any

_DELETE_EXECUTABLES = {"rm", "rmdir", "unlink", "srm", "shred", "trash"}
_SCRIPT_EXECUTABLES = {"sh", "bash", "zsh", "osascript", "python", "python3", "node", "ruby", "perl"}
_DELETE_PATTERNS = (
    re.compile(r"\b(?:os\.(?:remove|unlink|rmdir)|shutil\.rmtree)\s*\("),
    re.compile(r"\b(?:Path|pathlib\.Path)\([^)]*\)\.(?:unlink|rmdir)\s*\("),
    re.compile(r"\b(?:rm|rmdir|unlink|srm|shred|trash)\s+-"),
    re.compile(r"\bfind\b.*\s-delete\b"),
)


def command_may_delete(command: Any) -> bool:
    if not isinstance(command, list) or not command or any(not isinstance(part, str) for part in command):
        return False
    executable = Path(command[0]).name.casefold()
    args = command[1:]
    if executable in _DELETE_EXECUTABLES:
        return True
    if executable == "git" and args and (
        args[0] == "clean" or (args[0] == "reset" and "--hard" in args)
    ):
        return True
    if executable in {"npm", "pnpm", "yarn", "pip", "pip3", "brew"} and args:
        if args[0] in {"uninstall", "remove", "un"}:
            return True
    if executable in _SCRIPT_EXECUTABLES:
        text = " ".join(args)
        if any(pattern.search(text) for pattern in _DELETE_PATTERNS):
            return True
    return False
