"""What may leave this machine for an outside AI service.

Three modes, chosen by the owner:
  local_only   nothing is sent to any outside model or search service.
  redacted     (default) outside models get the request with identifiers swapped for placeholders, which are swapped
               back in the answer. Private memory, writing samples and conversation notes are not attached.
  authorized   as redacted, plus the categories the owner released, until each release ends.

Every model request goes through ``llm_provider``, which calls ``guard`` here. A model on this computer is not
limited. Redaction finds e-mail addresses, phone and card numbers, account numbers, keys and saved contact names;
it cannot recognise private facts written as ordinary sentences.
"""
from __future__ import annotations

import json
import os
import re
import sqlite3
import time
from urllib.parse import urlsplit

import permissions
from db import get_conn, get_setting, set_setting

MODES = ("local_only", "redacted", "authorized")
_LOOPBACK = {"localhost", "127.0.0.1", "::1"}
_PATTERNS = (
    ("KEY", re.compile(r"\b(?:sk-[A-Za-z0-9_-]{16,}|gh[pousr]_[A-Za-z0-9]{20,}|AIza[0-9A-Za-z_-]{30,}|"
                       r"xox[baprs]-[A-Za-z0-9-]{10,})|(?<=Bearer )[A-Za-z0-9._~+/=-]{16,}")),
    ("SECRET", re.compile(r"(?i)(?:(?<=password: )|(?<=password=)|(?<=token=)|(?<=secret=)|(?<=api_key=)|"
                          r"(?<=كلمة السر: )|(?<=الباسورد: ))[^\s&\"',;\[]{4,}|(?<=://)[^/\s:@]+:[^/\s@]+(?=@)")),
    ("USER", re.compile(r"(?<=/Users/)[^/\s\"']+|(?<=/home/)[^/\s\"']+")),
    ("IP", re.compile(r"(?<![\w.])(?!127\.|0\.0\.0\.0)(?:\d{1,3}\.){3}\d{1,3}(?![\w.])")),
    ("EMAIL", re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")),
    ("IBAN", re.compile(r"\b[A-Z]{2}\d{2}(?: ?[A-Z0-9]{4}){3,7}(?: ?[A-Z0-9]{1,3})?\b")),
    ("NUMBER", re.compile(r"(?<![\w.])\+?\d(?:[ ()-]?\d){8,18}(?![\w.])")),
)
_DATE = re.compile(r"\d{4}-\d\d-\d\d")


class PrivacyError(RuntimeError):
    pass


def mode() -> str:
    try:
        stored = get_setting("privacy_mode", "redacted")
    except sqlite3.OperationalError as exc:
        if "no such table" not in str(exc):
            return "local_only"             # cannot read the owner's choice: send nothing
        return "redacted"
    return stored if stored in MODES else "local_only"


def set_mode(value: str, *, owner_authorized: bool) -> None:
    if owner_authorized is not True or value not in MODES:
        raise PrivacyError("only the owner sets the privacy mode: " + ", ".join(MODES))
    import db
    db.init_db()
    set_setting("privacy_mode", value)
    import capability_gateway
    capability_gateway.record_policy_change("user:oracle-owner", "privacy_mode", value, {}, actor="owner")


def is_local_url(url: str) -> bool:
    return (urlsplit(url).hostname or "") in _LOOPBACK


def only_local_models(extra: str = "") -> bool:
    """True when every model a request could reach is on this computer (a failed one falls back to the others)."""
    import llm_provider
    names = set(llm_provider.configured_provider_names()) | ({extra.strip().lower()} - {""})
    for name in names:
        try:
            if not is_local_url(llm_provider.build_provider(name).url):
                return False
        except Exception:
            return False
    return True


def may_send(category: str, *, local: bool | None = None) -> bool:
    """May private data of this category be put in a prompt?"""
    if local if local is not None else only_local_models():
        return True
    return mode() == "authorized" and permissions.released(category)


def _names() -> list[str]:
    try:
        conn = get_conn()
        try:
            rows = conn.execute("SELECT name, wa_id FROM contacts").fetchall()
        finally:
            conn.close()
    except sqlite3.Error:
        return []
    full = {r["name"].strip() for r in rows if r["name"] and r["name"] != r["wa_id"] and len(r["name"].strip()) >= 3}
    first = {name.split()[0] for name in full if len(name.split()) > 1 and len(name.split()[0]) >= 4}
    return sorted(full | first, key=len, reverse=True)


class Redaction:
    """One request's placeholders. The same value always gets the same placeholder."""

    def __init__(self) -> None:
        self.values: dict[str, str] = {}          # placeholder -> original
        self._known: dict[str, str] = {}
        self._contacts = _names()

    def _swap(self, kind: str, value: str) -> str:
        if value not in self._known:
            token = f"[{kind}_{len(self.values) + 1}]"
            self._known[value], self.values[token] = token, value
        return self._known[value]

    def hide(self, text: str) -> str:
        for kind, pattern in _PATTERNS:
            text = pattern.sub(lambda m: m.group() if kind == "NUMBER" and _DATE.match(m.group())
                               else self._swap(kind, m.group()), text)
        for name in self._contacts:
            text = re.sub(rf"(?<!\w){re.escape(name)}(?!\w)", lambda m: self._swap("PERSON", m.group()), text)
        return text

    def messages(self, messages) -> list:
        out = []
        for message in messages:
            message = dict(message)
            content = message.get("content")
            if isinstance(content, str):
                message["content"] = self.hide(content)
            elif isinstance(content, list):
                message["content"] = [{**p, "text": self.hide(p["text"])}
                                      if isinstance(p, dict) and isinstance(p.get("text"), str) else p for p in content]
            out.append(message)
        return out

    def restore(self, text: str, *, as_json: bool = False) -> str:
        for token, value in self.values.items():
            text = text.replace(token, json.dumps(value, ensure_ascii=False)[1:-1] if as_json else value)
        return text

    def restore_stream(self, chunks):
        held = ""
        for chunk in chunks:
            held = self.restore(held + chunk)
            cut = held.rfind("[")
            if cut == -1 or "]" in held[cut:] or len(held) - cut > 20:
                cut = len(held)
            if cut:
                yield held[:cut]
            held = held[cut:]
        if held:
            yield held


def guard(url: str, messages) -> tuple[list, Redaction | None]:
    """Called for every model request. Returns what may be sent, or raises PrivacyError."""
    if is_local_url(url):
        return list(messages), None
    host = urlsplit(url).hostname or "unknown"
    if mode() == "local_only":
        _log(host, 0, "refused")
        raise PrivacyError("privacy mode is local only: nothing was sent to an outside model")
    redaction = Redaction()
    safe = redaction.messages(messages)
    _log(host, len(redaction.values), "sent")
    return safe, redaction


def outbound_query(text: str) -> str:
    """A web search leaves the machine too: refused in local-only mode, redacted otherwise."""
    if mode() == "local_only":
        return ""
    return Redaction().hide(text)


def _log(host: str, hidden: int, outcome: str) -> None:
    """What was sent where, never the content."""
    try:
        conn = get_conn()
        try:
            conn.execute("INSERT INTO oracle_privacy_log(at,destination,mode,hidden,outcome) VALUES(?,?,?,?,?)",
                         (time.time(), host, mode(), hidden, outcome))
            conn.commit()
        finally:
            conn.close()
    except sqlite3.Error:
        pass


def recent(limit: int = 30) -> list[dict]:
    try:
        conn = get_conn()
        try:
            return [dict(r) for r in conn.execute("SELECT at,destination,mode,hidden,outcome FROM oracle_privacy_log "
                                                  "ORDER BY id DESC LIMIT ?", (limit,)).fetchall()]
        finally:
            conn.close()
    except sqlite3.Error:
        return []
