"""Native macOS screen inspection and input for Oracle.

Requires Screen Recording and Accessibility permission granted by the Mac owner.
This module does not bypass TCC or attempt to grant itself permissions.
"""
from __future__ import annotations

import json
import time
from typing import Any


class ScreenPermissionError(PermissionError):
    pass


def _apis():
    if __import__("sys").platform != "darwin":
        raise RuntimeError("Mac Visual Intelligence is available only on macOS.")
    try:
        import Quartz
        import Vision
        import ApplicationServices
        from Foundation import NSURL
    except ImportError as exc:
        raise RuntimeError(
            "Install the macOS PyObjC frameworks: Quartz, Vision and ApplicationServices."
        ) from exc
    return Quartz, Vision, NSURL, ApplicationServices


def _screen_image():
    Quartz, Vision, NSURL, _ApplicationServices = _apis()
    if hasattr(Quartz, "CGPreflightScreenCaptureAccess"):
        if not Quartz.CGPreflightScreenCaptureAccess():
            raise ScreenPermissionError(
                "macOS Screen Recording permission is missing. Enable Oracle in "
                "System Settings > Privacy & Security > Screen & System Audio Recording."
            )
    display = Quartz.CGMainDisplayID()
    bounds = Quartz.CGDisplayBounds(display)
    image = Quartz.CGWindowListCreateImage(
        Quartz.CGRectInfinite,
        Quartz.kCGWindowListOptionOnScreenOnly,
        Quartz.kCGNullWindowID,
        Quartz.kCGWindowImageDefault,
    )
    if image is None:
        raise ScreenPermissionError("macOS did not provide a screen image.")
    return Quartz, Vision, NSURL, image, int(bounds.size.width), int(bounds.size.height)


def inspect_screen(*, max_text_blocks: int = 100) -> dict[str, Any]:
    """Capture the current display and OCR it with Apple's on-device Vision framework."""
    if isinstance(max_text_blocks, bool) or not isinstance(max_text_blocks, int) or not 1 <= max_text_blocks <= 250:
        raise ValueError("max_text_blocks must be between 1 and 250.")
    Quartz, Vision, _NSURL, image, width, height = _screen_image()
    request = Vision.VNRecognizeTextRequest.alloc().init()
    request.setRecognitionLevel_(Vision.VNRecognizeTextRequestRecognitionLevelAccurate)
    request.setUsesLanguageCorrection_(True)
    handler = Vision.VNImageRequestHandler.alloc().initWithCGImage_options_(image, {})
    ok, error = handler.performRequests_error_([request], None)
    if not ok:
        raise RuntimeError("On-device screen text recognition failed.")
    blocks = []
    for item in (request.results() or [])[:max_text_blocks]:
        candidate = item.topCandidates_(1)
        if not candidate:
            continue
        box = item.boundingBox()
        blocks.append({
            "text": str(candidate[0].string()),
            "confidence": round(float(candidate[0].confidence()), 3),
            "bounds": {
                "x": round(float(box.origin.x) * width),
                "y": round((1.0 - float(box.origin.y) - float(box.size.height)) * height),
                "width": round(float(box.size.width) * width),
                "height": round(float(box.size.height) * height),
            },
        })
    return {
        "status": "success",
        "captured_at": time.time(),
        "display": {"width": width, "height": height},
        "text_blocks": blocks,
        "note": "OCR is on-device. Coordinates are physical display pixels.",
    }


def _accessibility_trusted(_Quartz) -> bool:
    try:
        import ApplicationServices
        return bool(ApplicationServices.AXIsProcessTrusted())
    except Exception:
        return False


def _post_mouse(x: int, y: int, event_type: int, button: int = 0) -> None:
    Quartz, _Vision, _NSURL, _ApplicationServices = _apis()
    if not _accessibility_trusted(Quartz):
        raise ScreenPermissionError(
            "macOS Accessibility permission is missing. Enable Oracle in "
            "System Settings > Privacy & Security > Accessibility."
        )
    display = Quartz.CGMainDisplayID()
    bounds = Quartz.CGDisplayBounds(display)
    if not (0 <= x < int(bounds.size.width) and 0 <= y < int(bounds.size.height)):
        raise ValueError("Screen coordinates are outside the main display.")
    point = (x, y)
    event = Quartz.CGEventCreateMouseEvent(None, event_type, point, button)
    Quartz.CGEventPost(Quartz.kCGHIDEventTap, event)


def click(x: int, y: int, *, button: str = "left", click_count: int = 1) -> dict[str, Any]:
    Quartz, _Vision, _NSURL, _ApplicationServices = _apis()
    if button not in {"left", "right"}:
        raise ValueError("button must be left or right.")
    if isinstance(click_count, bool) or not isinstance(click_count, int) or not 1 <= click_count <= 2:
        raise ValueError("click_count must be 1 or 2.")
    down = Quartz.kCGEventLeftMouseDown if button == "left" else Quartz.kCGEventRightMouseDown
    up = Quartz.kCGEventLeftMouseUp if button == "left" else Quartz.kCGEventRightMouseUp
    mouse_button = Quartz.kCGMouseButtonLeft if button == "left" else Quartz.kCGMouseButtonRight
    for _ in range(click_count):
        _post_mouse(x, y, down, mouse_button)
        _post_mouse(x, y, up, mouse_button)
        time.sleep(0.04)
    return {"status": "success", "action": "click", "x": x, "y": y, "button": button, "click_count": click_count}


def type_text(text: str) -> dict[str, Any]:
    Quartz, _Vision, _NSURL, _ApplicationServices = _apis()
    if not _accessibility_trusted(Quartz):
        raise ScreenPermissionError(
            "macOS Accessibility permission is missing. Enable Oracle in "
            "System Settings > Privacy & Security > Accessibility."
        )
    if not isinstance(text, str) or len(text) > 10000:
        raise ValueError("text must be a string of at most 10000 characters.")
    source = Quartz.CGEventSourceCreate(Quartz.kCGEventSourceStateHIDSystemState)
    down = Quartz.CGEventCreateKeyboardEvent(source, 0, True)
    up = Quartz.CGEventCreateKeyboardEvent(source, 0, False)
    Quartz.CGEventKeyboardSetUnicodeString(down, len(text), text)
    Quartz.CGEventKeyboardSetUnicodeString(up, 0, "")
    Quartz.CGEventPost(Quartz.kCGHIDEventTap, down)
    Quartz.CGEventPost(Quartz.kCGHIDEventTap, up)
    return {"status": "success", "action": "type_text", "characters": len(text)}


def scroll(x: int, y: int, *, delta_y: int = -3, delta_x: int = 0) -> dict[str, Any]:
    Quartz, _Vision, _NSURL, _ApplicationServices = _apis()
    if not _accessibility_trusted(Quartz):
        raise ScreenPermissionError(
            "macOS Accessibility permission is missing. Enable Oracle in "
            "System Settings > Privacy & Security > Accessibility."
        )
    if any(isinstance(v, bool) or not isinstance(v, int) or abs(v) > 100 for v in (delta_x, delta_y)):
        raise ValueError("Scroll deltas must be integers between -100 and 100.")
    display = Quartz.CGMainDisplayID()
    bounds = Quartz.CGDisplayBounds(display)
    if not (0 <= x < int(bounds.size.width) and 0 <= y < int(bounds.size.height)):
        raise ValueError("Screen coordinates are outside the main display.")
    event = Quartz.CGEventCreateScrollWheelEvent(
        None, Quartz.kCGScrollEventUnitLine, 2, delta_y, delta_x
    )
    Quartz.CGEventSetLocation(event, (x, y))
    Quartz.CGEventPost(Quartz.kCGHIDEventTap, event)
    return {"status": "success", "action": "scroll", "x": x, "y": y, "delta_x": delta_x, "delta_y": delta_y}


def status() -> dict[str, Any]:
    Quartz, _Vision, _NSURL, _ApplicationServices = _apis()
    screen = bool(Quartz.CGPreflightScreenCaptureAccess()) if hasattr(Quartz, "CGPreflightScreenCaptureAccess") else None
    accessibility = _accessibility_trusted(Quartz)
    return {
        "platform": "macOS",
        "screen_recording_permission": screen,
        "accessibility_permission": accessibility,
        "ready": screen is True and accessibility,
    }
