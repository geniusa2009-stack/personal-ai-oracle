"""Displays, notifications and background services of this Mac.

Reading is free; every change is an "unknown effect" to the gateway, so it waits for the owner's approval of that
exact request. Displays are reached through CoreGraphics with ctypes, so nothing extra has to be installed. A
resolution change lasts until logout. macOS offers no way to read or clear other apps' notifications, so Oracle only
posts its own. Services are limited to the owner's own launchd jobs that the owner has listed here.
"""
from __future__ import annotations

import ctypes
import json
import os
import re
import subprocess
import sys

import capability_gateway as gateway
import db
import notifications

_LABEL = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{2,127}$")
SERVICE_ACTIONS = ("start", "restart", "stop")


class MacError(RuntimeError):
    pass


# ----------------------------------------------------------------------------------------------- displays
class CoreGraphics:
    def __init__(self) -> None:
        if sys.platform != "darwin":
            raise MacError("displays can only be reached on a Mac")
        root = "/System/Library/Frameworks/"
        cg = ctypes.CDLL(root + "CoreGraphics.framework/CoreGraphics")
        cf = ctypes.CDLL(root + "CoreFoundation.framework/CoreFoundation")
        u32, ptr, size = ctypes.c_uint32, ctypes.c_void_p, ctypes.c_size_t
        for name, result, args in (
            ("CGGetActiveDisplayList", ctypes.c_int32, [u32, ctypes.POINTER(u32), ctypes.POINTER(u32)]),
            ("CGMainDisplayID", u32, []), ("CGDisplayIsBuiltin", u32, [u32]),
            ("CGDisplayCopyDisplayMode", ptr, [u32]), ("CGDisplayCopyAllDisplayModes", ptr, [u32, ptr]),
            ("CGDisplayModeGetWidth", size, [ptr]), ("CGDisplayModeGetHeight", size, [ptr]),
            ("CGDisplayModeGetPixelWidth", size, [ptr]),
            ("CGDisplayModeGetRefreshRate", ctypes.c_double, [ptr]), ("CGDisplayModeRelease", None, [ptr]),
            ("CGBeginDisplayConfiguration", ctypes.c_int32, [ctypes.POINTER(ptr)]),
            ("CGConfigureDisplayWithDisplayMode", ctypes.c_int32, [ptr, u32, ptr, ptr]),
            ("CGCompleteDisplayConfiguration", ctypes.c_int32, [ptr, u32]),
            ("CGCancelDisplayConfiguration", ctypes.c_int32, [ptr])):
            function = getattr(cg, name)
            function.restype, function.argtypes = result, args
        cf.CFArrayGetCount.restype, cf.CFArrayGetCount.argtypes = ctypes.c_long, [ptr]
        cf.CFArrayGetValueAtIndex.restype, cf.CFArrayGetValueAtIndex.argtypes = ptr, [ptr, ctypes.c_long]
        cf.CFRelease.argtypes = [ptr]
        cf.CFDictionaryCreate.restype = ptr
        cf.CFDictionaryCreate.argtypes = [ptr, ctypes.POINTER(ptr), ctypes.POINTER(ptr), ctypes.c_long, ptr, ptr]
        self.cg, self.cf = cg, cf
        # macOS leaves the scaled ("Retina") resolutions out of the list unless they are asked for
        key = ptr.in_dll(cg, "kCGDisplayShowDuplicateLowResolutionModes")
        yes = ptr.in_dll(cf, "kCFBooleanTrue")
        self.scaled = cf.CFDictionaryCreate(None, ctypes.byref(key), ctypes.byref(yes), 1, None, None)

    def _size(self, mode) -> tuple[int, int, int]:
        return (self.cg.CGDisplayModeGetWidth(mode), self.cg.CGDisplayModeGetHeight(mode),
                round(self.cg.CGDisplayModeGetRefreshRate(mode)))

    def ids(self) -> list[int]:
        found, count = (ctypes.c_uint32 * 16)(), ctypes.c_uint32()
        if self.cg.CGGetActiveDisplayList(16, found, ctypes.byref(count)):
            raise MacError("macOS did not list the displays")
        return list(found[:count.value])

    def describe(self, display: int) -> dict:
        current = self.cg.CGDisplayCopyDisplayMode(display)
        if not current:
            raise MacError("no such display")
        now = self._size(current)
        self.cg.CGDisplayModeRelease(current)
        every = self.cg.CGDisplayCopyAllDisplayModes(display, self.scaled)
        modes = []
        if every:
            modes = sorted({self._size(self.cf.CFArrayGetValueAtIndex(every, i))
                            for i in range(self.cf.CFArrayGetCount(every))}, reverse=True)
            self.cf.CFRelease(every)
        return {"id": display, "main": display == self.cg.CGMainDisplayID(),
                "builtin": bool(self.cg.CGDisplayIsBuiltin(display)), "width": now[0], "height": now[1],
                "hz": now[2], "modes": [{"width": w, "height": h, "hz": r} for w, h, r in modes]}

    def set_mode(self, display: int, width: int, height: int, hz: int) -> None:
        every = self.cg.CGDisplayCopyAllDisplayModes(display, self.scaled)
        if not every:
            raise MacError("no such display")
        try:
            listed = (self.cf.CFArrayGetValueAtIndex(every, i) for i in range(self.cf.CFArrayGetCount(every)))
            matches = [m for m in listed if self._size(m) == (width, height, hz)]
            if not matches:
                raise MacError("the display does not offer that resolution")
            mode = max(matches, key=self.cg.CGDisplayModeGetPixelWidth)          # the sharpest of that size
            config = ctypes.c_void_p()
            if self.cg.CGBeginDisplayConfiguration(ctypes.byref(config)):
                raise MacError("macOS refused to start a display change")
            if self.cg.CGConfigureDisplayWithDisplayMode(config, display, mode, None):
                self.cg.CGCancelDisplayConfiguration(config)
                raise MacError("macOS refused that resolution")
            if self.cg.CGCompleteDisplayConfiguration(config, 1):           # 1: until logout
                raise MacError("the display change did not complete")
        finally:
            self.cf.CFRelease(every)


_screens = None


def screens():
    global _screens
    if _screens is None:
        _screens = CoreGraphics()
    return _screens


def displays() -> list[dict]:
    backend = screens()
    return [backend.describe(i) for i in backend.ids()]


# ----------------------------------------------------------------------------------------------- services
def _launchctl(*args: str) -> str:
    if sys.platform != "darwin":
        raise MacError("background services are only handled on a Mac")
    try:
        done = subprocess.run(["/bin/launchctl", *args], capture_output=True, text=True, timeout=20)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise MacError("launchctl did not answer") from exc
    if done.returncode:
        raise MacError(f"launchctl refused ({done.returncode})")
    return done.stdout


def allowed_services() -> list[str]:
    try:
        stored = json.loads(db.get_setting("mac_services", "[]"))
    except Exception:
        return []
    return [s for s in stored if isinstance(s, str)]


def allow_service(label: str, allowed: bool, *, owner_authorized: bool) -> None:
    if owner_authorized is not True:
        raise MacError("only the owner lists services")
    if not _LABEL.match(label) or label.startswith("com.apple."):
        raise MacError("that service cannot be listed")
    names = set(allowed_services())
    names.add(label) if allowed else names.discard(label)
    db.init_db()
    db.set_setting("mac_services", json.dumps(sorted(names)))
    gateway.record_policy_change("user:oracle-owner", "mac_service", label, {"allowed": allowed}, actor="owner")


def services() -> list[dict]:
    """The owner's launchd jobs other than Apple's. State comes from launchctl, control from the owner's list."""
    listed, out = set(allowed_services()), []
    for line in _launchctl("list").splitlines()[1:]:
        parts = line.split("\t")
        if len(parts) == 3 and not parts[2].startswith("com.apple."):
            out.append({"label": parts[2], "running": parts[0] != "-", "last_exit": parts[1],
                        "allowed": parts[2] in listed})
    return sorted(out, key=lambda s: s["label"])


def control_service(label: str, action: str) -> dict:
    if label not in allowed_services():
        raise MacError("the owner has not listed that service")
    if action not in SERVICE_ACTIONS:
        raise MacError("the action must be start, restart or stop")
    target = f"gui/{os.getuid()}/{label}"
    if action == "stop":
        _launchctl("kill", "SIGTERM", target)
    else:
        _launchctl("kickstart", *(["-k"] if action == "restart" else []), target)
    state = next((s for s in services() if s["label"] == label), None)
    return {"label": label, "action": action, "running_after": bool(state and state["running"])}


# -------------------------------------------------------------------------------------------- gateway tools
def _run(name: str, work) -> dict:
    try:
        return {"name": name, "status": "success", "result": json.dumps(work(), ensure_ascii=False)}
    except (MacError, ValueError, TypeError, KeyError) as exc:
        return {"name": name, "status": "error", "result": str(exc)[:300]}


def _set_display(payload: dict) -> dict:
    target = (int(payload["display"]), int(payload["width"]), int(payload["height"]), int(payload["hz"]))
    screens().set_mode(*target)
    after = screens().describe(target[0])
    if (after["width"], after["height"]) != target[1:3]:
        raise MacError("the display did not change")
    return {"width": after["width"], "height": after["height"]}


def _notify(payload: dict) -> dict:
    title, body = str(payload["title"])[:100], str(payload.get("body", ""))[:400]
    outcome = notifications.deliver_macos(title, body)
    if outcome != "sent":
        raise MacError("macOS did not take the notification: " + outcome)
    return {"posted": True}


for _tool, _cap, _effects, _handler in (
    ("mac.displays", "mac.read", {"read"}, lambda p: displays()),
    ("mac.services", "mac.read", {"read"}, lambda p: services()),
    ("mac.set_display_mode", "mac.display", {"unknown"}, _set_display),
    ("mac.service_control", "mac.service", {"unknown"},
     lambda p: control_service(str(p["label"]), str(p["action"]))),
    ("mac.notify", "mac.notify", {"write"}, _notify),
):
    gateway.register_tool(gateway.ToolSpec(
        _tool, _cap, frozenset(_effects),
        lambda payload, scope, _n=_tool, _h=_handler: _run(_n, lambda: _h(payload)), "mac_system"))
