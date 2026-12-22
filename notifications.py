"""The one notification authority: what to tell the owner, when, and what happened when we tried.

Detection stays where it belongs (proactive, execution_policy, channel_layer, durable_tasks, promises). This module keeps
one row per subject in ``oracle_notifications`` and delivers it to the Mac.

    pending -> sending -> sent | failed (retried, at most MAX_ATTEMPTS) | uncertain (never retried by itself)
    pending -> cancelled (its subject is no longer open)     any -> dismissed (owner)     any -> pending (owner snooze)

"sent" means macOS accepted the request. Whether it was shown depends on Focus and the system's notification settings.
Delivery is off until the owner enables it. Notification text never contains message content unless ``show_details``.
"""
from __future__ import annotations

import json
import logging
import re
import subprocess
import sys
import threading
import time
from datetime import datetime, timedelta
from typing import Any, Callable

import channel_layer
import database
import db
import durable_tasks
import execution_policy
import proactive

log = logging.getLogger("oracle.notifications")
MAX_ATTEMPTS = 3
RETRY_SECONDS = 300
STALE_SENDING_SECONDS = 120
TICK_SECONDS = 60
_PREF_KEY = "notification_preferences"
DEFAULTS: dict[str, Any] = {"enabled": False, "quiet_hours": "23:00-08:00", "daily_briefing": "09:00",
                            "weekly_briefing_day": 6, "daily_cap": 8, "show_details": False, "language": "en"}
_CLOCK = r"([01]\d|2[0-3]):([0-5]\d)"
TEXT = {
    "en": {"unanswered": "A message is waiting for your reply", "commitment_candidate": "A possible commitment needs your confirmation",
           "overdue_promise": "A commitment is overdue", "unresolved_send": "A send has an unknown outcome",
           "promise_due": "A commitment is due today", "approval": "An action is waiting for your approval",
           "send": "A reply draft is waiting for approval", "task_uncertain": "A task needs you to check what happened",
           "task_failed": "A task failed", "daily": "Daily briefing", "weekly": "Weekly briefing",
           "counts": "{replies} replies to approve, {attention} to check, {promises} commitments, {approvals} approvals"},
    "ar": {"unanswered": "في رسالة مستنية ردك", "commitment_candidate": "التزام محتمل محتاج تأكيدك",
           "overdue_promise": "في التزام متأخر", "unresolved_send": "رسالة نتيجة إرسالها غير معروفة",
           "promise_due": "التزام ميعاده النهارده", "approval": "في إجراء مستني موافقتك",
           "send": "مسودة رد مستنية موافقتك", "task_uncertain": "مهمة محتاجة تتأكد إيه اللي حصل",
           "task_failed": "مهمة فشلت", "daily": "ملخص اليوم", "weekly": "ملخص الأسبوع",
           "counts": "ردود للموافقة: {replies}، محتاج مراجعة: {attention}، التزامات: {promises}، موافقات: {approvals}"},
}


def _conn():
    db.init_db()
    database.init_database()
    return database.get_conn()


# ------------------------------------------------------------------------------------------------ preferences
def preferences() -> dict[str, Any]:
    db.init_db()
    try:
        saved = json.loads(db.get_setting(_PREF_KEY) or "{}")
        return {**DEFAULTS, **_validate(saved)}
    except (ValueError, TypeError):
        return dict(DEFAULTS)          # unreadable settings fall back to the defaults, which deliver nothing


def _validate(values: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(values, dict) or set(values) - set(DEFAULTS):
        raise ValueError("unknown notification preference")
    for key, value in values.items():
        ok = {"enabled": lambda v: isinstance(v, bool), "show_details": lambda v: isinstance(v, bool),
              "quiet_hours": lambda v: v == "" or (isinstance(v, str) and re.fullmatch(f"{_CLOCK}-{_CLOCK}", v)),
              "daily_briefing": lambda v: v == "" or (isinstance(v, str) and re.fullmatch(_CLOCK, v)),
              "weekly_briefing_day": lambda v: type(v) is int and -1 <= v <= 6,      # Monday=0, -1 = off
              "daily_cap": lambda v: type(v) is int and 1 <= v <= 50,
              "language": lambda v: v in TEXT}[key](value)
        if not ok:
            raise ValueError(f"invalid value for {key}")
    return values


def set_preferences(changes: dict[str, Any], *, owner_authorized: bool = False) -> dict[str, Any]:
    if not owner_authorized:
        raise ValueError("changing notification preferences requires the owner")
    merged = {**preferences(), **_validate(changes)}
    db.set_setting(_PREF_KEY, json.dumps(merged))
    return merged


def quiet(now: float, window: str) -> bool:
    """``HH:MM-HH:MM`` local, half-open, may wrap midnight; empty or malformed means no quiet hours."""
    m = re.fullmatch(f"{_CLOCK}-{_CLOCK}", window.strip())
    if not m:
        return False
    start, end = int(m[1]) * 60 + int(m[2]), int(m[3]) * 60 + int(m[4])
    t = datetime.fromtimestamp(now)
    cur = t.hour * 60 + t.minute
    return start <= cur < end if start <= end else (cur >= start or cur < end)


# ------------------------------------------------------------------------------------------------ collection
def _subjects(now: float, prefs: dict[str, Any], scope: str) -> list[tuple[str, str, int, str]]:
    """Everything currently worth telling the owner: (key, kind, priority, private detail)."""
    proactive.scan(now)
    items = proactive.open_items(200)
    out = [(f"item:{i['id']}", i["kind"], i["priority"], i.get("excerpt") or "") for i in items]
    today = datetime.fromtimestamp(now).date()
    promises = [p for p in database.list_promises(500) if p["status"] == "open"]
    out += [(f"promise_due:{p['id']}:{today}", "promise_due", 1, p["promise"] or "")
            for p in promises if str(p["due"] or "")[:10] == today.isoformat()]
    approvals = execution_policy.list_approvals(scope, include_decided=False, limit=100)
    out += [(f"approval:{a['approval_id']}", "approval", 1, a["tool_id"]) for a in approvals]
    sends = [s for s in channel_layer.owner_outbound(200) if s["status"] == "draft"]
    out += [(f"send:{s['draft_id']}", "send", 2, s["body"]) for s in sends]
    for status in ("uncertain", "failed"):
        out += [(f"task:{t['task_id']}:{status}", f"task_{status}", 1 if status == "uncertain" else 2, t["title"])
                for t in durable_tasks.list_tasks(scope, status=status, limit=50) if t["updated_at"] > now - 7 * 86400]
    words = TEXT[prefs["language"]]
    counts = words["counts"].format(replies=len(sends), attention=len(items), promises=len(promises), approvals=len(approvals))
    clock = datetime.fromtimestamp(now).strftime("%H:%M")
    if prefs["daily_briefing"] and clock >= prefs["daily_briefing"]:
        out.append((f"daily:{today}", "daily", 0, counts))
        if prefs["weekly_briefing_day"] == today.weekday():
            out.append((f"weekly:{today.isocalendar()[0]}-{today.isocalendar()[1]}", "weekly", 0, counts))
    return out


def collect(now: float | None = None, *, scope: str) -> None:
    """Bring the notification rows in line with what is open now. Repeating it changes nothing."""
    now = time.time() if now is None else now
    prefs = preferences()
    subjects = _subjects(now, prefs, scope)     # read everything before taking the write lock
    words = TEXT[prefs["language"]]
    conn = _conn()
    try:
        conn.execute("BEGIN IMMEDIATE")
        for key, kind, priority, detail in subjects:
            title = words[kind]
            # A briefing holds only counts, so it is always shown; other details are private unless the owner opts in.
            body = detail if kind in ("daily", "weekly") or prefs["show_details"] else ""
            body = " ".join(body.split())[:120]
            conn.execute("INSERT OR IGNORE INTO oracle_notifications(dedup_key,kind,title,body,priority,status,not_before,"
                         "created_at,updated_at) VALUES(?,?,?,?,?,'pending',0,?,?)", (key, kind, title, body, priority, now, now))
            conn.execute("UPDATE oracle_notifications SET title=?, body=?, updated_at=?, "
                         "status=CASE status WHEN 'cancelled' THEN 'pending' ELSE status END "
                         "WHERE dedup_key=? AND status IN ('pending','cancelled')", (title, body, now, key))
        keys = [s[0] for s in subjects]
        conn.execute("UPDATE oracle_notifications SET status='cancelled', updated_at=? WHERE status IN ('pending','failed') "
                     f"AND dedup_key NOT IN ({','.join('?' * len(keys))})", (now, *keys))     # SQLite: NOT IN () matches all

        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


# ------------------------------------------------------------------------------------------------ delivery
def deliver_macos(title: str, body: str) -> str:
    """'sent' | 'failed' | 'uncertain'. The text is passed as arguments, never as script source, and no shell is used."""
    if sys.platform != "darwin":
        return "failed"
    try:
        done = subprocess.run(["/usr/bin/osascript", "-e", "on run argv", "-e",
                               "display notification (item 2 of argv) with title (item 1 of argv)", "-e", "end run",
                               f"Oracle · {title}", body], capture_output=True, timeout=15)
    except subprocess.TimeoutExpired:
        return "uncertain"
    except OSError:
        return "failed"
    return "sent" if done.returncode == 0 else "failed"


def _claim(now: float, prefs: dict[str, Any]) -> dict[str, Any] | None:
    conn = _conn()
    try:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("UPDATE oracle_notifications SET status='uncertain', updated_at=? WHERE status='sending' AND updated_at<?",
                     (now, now - STALE_SENDING_SECONDS))
        used = conn.execute("SELECT COUNT(*) FROM oracle_notifications WHERE attempted_at>? "
                            "AND status IN ('sending','sent','uncertain')", (now - 86400,)).fetchone()[0]
        row = None
        if used < prefs["daily_cap"]:
            row = conn.execute("SELECT * FROM oracle_notifications WHERE not_before<=? AND (status='pending' OR "
                               "(status='failed' AND attempts<?)) ORDER BY priority, created_at, id LIMIT 1",
                               (now, MAX_ATTEMPTS)).fetchone()
        if row is not None:
            conn.execute("UPDATE oracle_notifications SET status='sending', attempts=attempts+1, attempted_at=?, updated_at=? "
                         "WHERE id=?", (now, now, row["id"]))
        conn.commit()
        return dict(row) if row is not None else None
    finally:
        conn.close()


def tick(now: float | None = None, *, scope: str, deliver: Callable[[str, str], str] = deliver_macos) -> dict[str, int]:
    """One pass: refresh the rows, then deliver what is due. Safe to run from several processes at once."""
    now = time.time() if now is None else now
    collect(now, scope=scope)
    out = {"sent": 0, "failed": 0, "uncertain": 0}
    prefs = preferences()
    if not prefs["enabled"] or quiet(now, prefs["quiet_hours"]):
        return out                                    # deferred, not dropped
    while (row := _claim(now, prefs)) is not None:
        try:
            result = deliver(row["title"], row["body"])
        except Exception:                             # we cannot know whether it was shown
            result = "uncertain"
        result = result if result in out else "uncertain"
        conn = _conn()
        try:
            conn.execute("UPDATE oracle_notifications SET status=?, not_before=?, updated_at=? WHERE id=? AND status='sending'",
                         (result, now + RETRY_SECONDS if result == "failed" else 0, now, row["id"]))
            conn.commit()
        finally:
            conn.close()
        out[result] += 1
    return out


def run_loop(stop: threading.Event, *, scope: str, interval: float = TICK_SECONDS) -> None:
    while not stop.is_set():
        try:
            tick(scope=scope)
        except Exception as exc:                      # never log content
            log.warning("notification pass failed: %s", type(exc).__name__)
        stop.wait(interval)


def start_thread(*, scope: str) -> threading.Event:
    stop = threading.Event()
    threading.Thread(target=run_loop, args=(stop,), kwargs={"scope": scope}, daemon=True, name="oracle-notifications").start()
    return stop


# ------------------------------------------------------------------------------------------------ owner actions
def listing(limit: int = 50, now: float | None = None) -> list[dict[str, Any]]:
    conn = _conn()
    try:
        return [dict(r) for r in conn.execute(
            "SELECT * FROM oracle_notifications WHERE status NOT IN ('dismissed','cancelled') "
            "ORDER BY CASE status WHEN 'pending' THEN 0 ELSE 1 END, priority, updated_at DESC LIMIT ?", (limit,))]
    finally:
        conn.close()


def snooze_until(choice: str, now: float | None = None) -> float:
    now = time.time() if now is None else now
    if choice == "hour":
        return now + 3600
    if choice == "tomorrow":
        day = datetime.fromtimestamp(now) + timedelta(days=1)
        return day.replace(hour=9, minute=0, second=0, microsecond=0).timestamp()
    raise ValueError("snooze is 'hour' or 'tomorrow'")


def act(notification_id: int, action: str, *, owner_authorized: bool = False, now: float | None = None) -> None:
    """'dismiss', 'snooze_hour' or 'snooze_tomorrow'. It changes the reminder only, never the thing it is about."""
    if not owner_authorized:
        raise ValueError("only the owner can change a reminder")
    now = time.time() if now is None else now
    if action == "dismiss":
        sql, args = "status='dismissed'", ()
    elif action.startswith("snooze_"):
        sql, args = "status='pending', attempts=0, not_before=?", (snooze_until(action[7:], now),)
    else:
        raise ValueError("unknown action")
    conn = _conn()
    try:
        done = conn.execute(f"UPDATE oracle_notifications SET {sql}, updated_at=? WHERE id=? AND status "
                            "NOT IN ('dismissed','cancelled','sending')", (*args, now, notification_id)).rowcount
        conn.commit()
    finally:
        conn.close()
    if done != 1:
        raise ValueError("no matching reminder")
