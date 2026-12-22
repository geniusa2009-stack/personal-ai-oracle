"""
proactive.py — what needs the owner's attention, derived from Oracle's own records.

Independent implementation (no third-party code). It NEVER sends anything and calls no model: it reads stored state,
writes deduplicated items, and composes a local briefing. Commitment detection is a heuristic over replies that were
actually sent, so every commitment is a *candidate* until the owner confirms it (which records a normal promise).

    python proactive.py scan
    python proactive.py brief
"""
from __future__ import annotations

import os
import re
import sys
import time
from datetime import datetime, timedelta
from typing import Any

import database
import db

UNANSWERED_HOURS = float(os.environ.get("ORACLE_UNANSWERED_HOURS", "4"))
LOOKBACK_DAYS = 14
DAILY_NOTIFY_CAP = int(os.environ.get("ORACLE_NOTIFY_PER_DAY", "10"))

_COMMIT = re.compile(r"\b(i['’]?ll|i will|i['’]m going to|will send|let me get back)\b|"
                     r"(?<![\u0621-\u064A])(هبعت|هبعتلك|هبعتهولك|هكلمك|هرد عليك|هجيلك|هعمل|هخلص|هشوف|هأكد|هاكد|سأرسل|سوف)", re.I)
_TOMORROW = re.compile(r"\btomorrow\b|بكرة|بكره|غدا|غدًا", re.I)
_TODAY = re.compile(r"\btoday\b|\btonight\b|النهارده|النهاردة|الليلة", re.I)


def _conn():
    db.init_db()
    database.init_database()
    return database.get_conn()


def commitment_in(text: str, sent_at: float) -> tuple[float, float] | None:
    """(confidence, due_at) if the text reads like a promise, else None. due_at 0 means no stated time."""
    if not text or not _COMMIT.search(text):
        return None
    day = datetime.fromtimestamp(sent_at).replace(hour=23, minute=59, second=0, microsecond=0)
    if _TOMORROW.search(text):
        return 0.7, (day + timedelta(days=1)).timestamp()
    if _TODAY.search(text):
        return 0.7, day.timestamp()
    return 0.45, 0.0


def _add(conn, key: str, kind: str, *, now: float, priority: int, confidence: float = 1.0, transport: str = "",
         account: str = "", conversation_id: str = "", message_id: int = 0, due_at: float = 0.0) -> int:
    return conn.execute(
        "INSERT OR IGNORE INTO oracle_proactive_items(dedupe_key,kind,transport,account,conversation_id,source_message_id,"
        "confidence,priority,due_at,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
        (key, kind, transport, account, conversation_id, message_id, confidence, priority, due_at, now, now)).rowcount


def _close(conn, key: str, now: float) -> None:
    conn.execute("UPDATE oracle_proactive_items SET status='done', updated_at=? WHERE dedupe_key=? AND status='open'", (now, key))


def scan(now: float | None = None) -> dict[str, int]:
    """Idempotent: running it again creates nothing new and closes items whose cause disappeared."""
    now = time.time() if now is None else now
    since = now - LOOKBACK_DAYS * 86400
    created = 0
    conn = _conn()
    try:
        conn.execute("BEGIN IMMEDIATE")
        # 1) sends whose outcome only the owner can settle
        for r in conn.execute("SELECT * FROM oracle_wa_outbound"):
            key = f"unresolved:{r['id']}"
            if r["status"] in ("unknown", "needs_owner_resolution"):
                created += _add(conn, key, "unresolved_send", now=now, priority=1, transport=r["transport"],
                                account=r["account"], conversation_id=r["conversation_id"], message_id=r["wa_message_id"])
            else:
                _close(conn, key, now)
        # 2) individual conversations whose latest inbound message has no later sent reply
        for c in conn.execute("SELECT * FROM oracle_channel_conversations WHERE kind='individual'").fetchall():
            last = conn.execute("SELECT * FROM oracle_channel_events WHERE conversation_id=? AND kind='message' "
                                "ORDER BY id DESC LIMIT 1", (c["conversation_id"],)).fetchone()
            if last is None or last["created_at"] < since:
                continue
            key = f"unanswered:{c['conversation_id']}:{last['event_id']}"
            replied = conn.execute("SELECT 1 FROM oracle_wa_outbound WHERE transport=? AND account=? AND recipient=? "
                                   "AND status='sent' AND updated_at>=?",
                                   (c["transport"], c["account"], c["peer_id"], last["created_at"])).fetchone()
            conn.execute("UPDATE oracle_proactive_items SET status='done', updated_at=? WHERE kind='unanswered' "
                         "AND status='open' AND conversation_id=? AND dedupe_key<>?", (now, c["conversation_id"], key))
            if replied:
                _close(conn, key, now)
            elif now - last["created_at"] >= UNANSWERED_HOURS * 3600:
                created += _add(conn, key, "unanswered", now=now, priority=2, transport=c["transport"], account=c["account"],
                                conversation_id=c["conversation_id"], message_id=last["inbound_message_id"])
        # 3) promise-like sentences in replies that were actually sent
        for r in conn.execute("SELECT o.*, m.body AS body FROM oracle_wa_outbound o JOIN wa_messages m ON m.id=o.wa_message_id "
                              "WHERE o.status='sent' AND o.updated_at>=?", (since,)).fetchall():
            found = commitment_in(r["body"], r["updated_at"])
            if found:
                created += _add(conn, f"commitment:{r['id']}", "commitment_candidate", now=now, priority=2,
                                confidence=found[0], due_at=found[1], transport=r["transport"], account=r["account"],
                                conversation_id=r["conversation_id"], message_id=r["wa_message_id"])
        # 4) the owner's own promises (existing table) that are past due
        today = datetime.fromtimestamp(now).date().isoformat()
        for p in conn.execute("SELECT * FROM promises").fetchall():
            key = f"overdue:{p['id']}"
            due = str(p["due"] or "")[:10]
            if p["status"] == "open" and re.fullmatch(r"\d{4}-\d{2}-\d{2}", due) and due < today:
                created += _add(conn, key, "overdue_promise", now=now, priority=1, message_id=p["id"])
            else:
                _close(conn, key, now)
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
    return {"created": created}


def _excerpt(conn, item: dict) -> str:
    if item["kind"] == "overdue_promise":
        r = conn.execute("SELECT person, promise, due FROM promises WHERE id=?", (item["source_message_id"],)).fetchone()
        return f"{r['person']}: {r['promise']} ({r['due']})"[:160] if r else ""
    r = conn.execute("SELECT body FROM wa_messages WHERE id=?", (item["source_message_id"],)).fetchone()
    return " ".join(r["body"].split())[:160] if r else ""


def open_items(limit: int = 50, *, account: str | None = None) -> list[dict[str, Any]]:
    """Owner view. Message excerpts are read at view time; items never copy message text."""
    conn = _conn()
    try:
        q, args = "SELECT * FROM oracle_proactive_items WHERE status='open'", []
        if account is not None:
            q, args = q + " AND account=?", [account]
        rows = [dict(r) for r in conn.execute(q + " ORDER BY priority, created_at DESC LIMIT ?", (*args, limit))]
        for r in rows:
            r["excerpt"] = _excerpt(conn, r)
        return rows
    finally:
        conn.close()


def _quiet(now: float, window: str) -> bool:
    """``HH:MM-HH:MM`` local, half-open, may wrap midnight; malformed means no quiet hours."""
    m = re.fullmatch(r"([01]\d|2[0-3]):([0-5]\d)-([01]\d|2[0-3]):([0-5]\d)", window.strip())
    if not m:
        return False
    start, end = int(m[1]) * 60 + int(m[2]), int(m[3]) * 60 + int(m[4])
    t = datetime.fromtimestamp(now)
    cur = t.hour * 60 + t.minute
    return start <= cur < end if start <= end else (cur >= start or cur < end)


def take_notifications(now: float | None = None) -> list[dict[str, Any]]:
    """Items to announce now: none in quiet hours (ORACLE_QUIET_HOURS), at most DAILY_NOTIFY_CAP per 24h, each once.
    This only selects and marks them; Oracle has no push channel here, the caller displays them."""
    now = time.time() if now is None else now
    if _quiet(now, os.environ.get("ORACLE_QUIET_HOURS", "23:00-08:00")):
        return []
    conn = _conn()
    try:
        conn.execute("BEGIN IMMEDIATE")
        used = conn.execute("SELECT COUNT(*) FROM oracle_proactive_items WHERE notified_at>?", (now - 86400,)).fetchone()[0]
        rows = [dict(r) for r in conn.execute(
            "SELECT * FROM oracle_proactive_items WHERE status='open' AND notified_at=0 ORDER BY priority, created_at LIMIT ?",
            (max(0, DAILY_NOTIFY_CAP - used),))]
        conn.executemany("UPDATE oracle_proactive_items SET notified_at=? WHERE id=?", [(now, r["id"]) for r in rows])
        conn.commit()
        return rows
    finally:
        conn.close()


def resolve_item(item_id: int, action: str, *, owner_authorized: bool = False) -> int | None:
    """Owner closes an item: 'done', 'dismissed', or 'confirm' (commitment -> a normal promise; returns its id)."""
    if not owner_authorized or action not in ("done", "dismissed", "confirm"):
        raise ValueError("only the owner can resolve an item with done, dismissed or confirm")
    conn = _conn()
    try:
        conn.execute("BEGIN IMMEDIATE")
        item = conn.execute("SELECT * FROM oracle_proactive_items WHERE id=? AND status='open'", (item_id,)).fetchone()
        if item is None or (action == "confirm" and item["kind"] != "commitment_candidate"):
            conn.rollback()
            raise ValueError("no matching open item")
        conn.execute("UPDATE oracle_proactive_items SET status=?, updated_at=? WHERE id=?",
                     ("dismissed" if action == "dismissed" else "done", time.time(), item_id))
        text = _excerpt(conn, dict(item))
        conn.commit()
    finally:
        conn.close()
    if action != "confirm":
        return None
    due = datetime.fromtimestamp(item["due_at"]).date().isoformat() if item["due_at"] else ""
    return database.add_promise(item["conversation_id"], text, due)


_TITLES = {"unresolved_send": "Sends waiting for your decision", "overdue_promise": "Overdue promises",
           "unanswered": "Unanswered messages", "commitment_candidate": "Possible commitments (not confirmed)"}


def daily_briefing(now: float | None = None) -> str:
    now = time.time() if now is None else now
    scan(now)
    items = open_items(200)
    conn = _conn()
    try:
        drafts = conn.execute("SELECT COUNT(*) FROM oracle_wa_outbound WHERE status='draft' AND expires_at>?", (now,)).fetchone()[0]
    finally:
        conn.close()
    lines = [f"Briefing {datetime.fromtimestamp(now):%Y-%m-%d %H:%M}", f"Drafts waiting for approval: {drafts}"]
    for kind, title in _TITLES.items():
        group = [i for i in items if i["kind"] == kind]
        if group:
            lines.append(f"\n{title} ({len(group)})")
            lines += [f"  #{i['id']} [{i['account'] or '-'}] {i['excerpt']}" for i in group[:5]]
    return "\n".join(lines)


if __name__ == "__main__":
    command = sys.argv[1] if len(sys.argv) > 1 else "brief"
    print(scan() if command == "scan" else daily_briefing())
