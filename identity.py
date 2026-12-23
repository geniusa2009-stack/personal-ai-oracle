"""Who the owner says they are: explicit, inspectable attributes with provenance and a visibility rule.

The owner's own statements are the source of truth. Oracle may suggest an attribute from measured evidence; a suggestion
is disabled until the owner accepts it. Nothing here interprets personality.
"""
from __future__ import annotations

import time
from typing import Any

import database
import voice_engine

CATEGORIES = ("writing_style", "communication", "language", "goal", "project", "working_habit", "technical",
              "decision", "notification", "boundary")
VISIBILITY = ("local", "shareable")           # "local" never goes to an outside AI service


class IdentityError(ValueError):
    pass


def _conn():
    database.init_database()
    return database.get_conn()


def _check(category: str, value: str, visibility: str) -> str:
    value = " ".join(str(value).split())
    if category not in CATEGORIES or visibility not in VISIBILITY:
        raise IdentityError("unknown category or visibility")
    if not 1 <= len(value) <= 500:
        raise IdentityError("write between 1 and 500 characters")
    import knowledge_graph
    if knowledge_graph._contains_secret(value):
        raise IdentityError("credentials and secrets do not belong here")
    return value


def add(category: str, value: str, *, visibility: str = "local", owner_authorized: bool) -> None:
    if not owner_authorized:
        raise IdentityError("only the owner can state who they are")
    value = _check(category, value, visibility)
    conn = _conn()
    try:
        conn.execute("INSERT OR REPLACE INTO oracle_identity(category,value,source,confidence,visibility,enabled,updated_at) "
                     "VALUES(?,?,?,?,?,1,?)", (category, value, "owner", 1.0, visibility, time.time()))
        conn.commit()
    finally:
        conn.close()


def suggest() -> int:
    """Propose attributes from what was measured. They stay off, and a dismissed one stays dismissed."""
    profile = voice_engine.get_profile("general") or voice_engine.get_profile("whatsapp_reply")
    if not profile:
        return 0
    m = profile["metrics"]
    found = [("writing_style", f"Usually writes {m['formality']} text"),
             ("writing_style", f"Sentences average about {round(m['avg_sentence_words'])} words"),
             ("language", "Writes mostly in Arabic" if m["arabic_ratio"] > 0.6 else
              "Writes mostly in English" if m["arabic_ratio"] < 0.4 else "Mixes Arabic and English")]
    conn = _conn()
    try:
        added = 0
        for category, value in found:
            added += conn.execute(
                "INSERT OR IGNORE INTO oracle_identity(category,value,source,confidence,visibility,enabled,updated_at) "
                "VALUES(?,?,?,?,?,0,?)", (category, value, f"measured:writing_profile_v{profile['version']}",
                                          min(0.9, len(profile["sample_ids"]) / 40), "local", time.time())).rowcount
        conn.commit()
        return added
    finally:
        conn.close()


def attributes() -> list[dict[str, Any]]:
    conn = _conn()
    try:
        return [dict(r) for r in conn.execute("SELECT * FROM oracle_identity ORDER BY category, id").fetchall()]
    finally:
        conn.close()


def change(attribute_id: int, *, value: str | None = None, visibility: str | None = None, enabled: bool | None = None,
           owner_authorized: bool) -> None:
    if not owner_authorized:
        raise IdentityError("only the owner can change this")
    conn = _conn()
    try:
        row = conn.execute("SELECT * FROM oracle_identity WHERE id=?", (attribute_id,)).fetchone()
        if row is None:
            raise IdentityError("no such attribute")
        new = _check(row["category"], row["value"] if value is None else value, visibility or row["visibility"])
        corrected = new != row["value"]
        conn.execute("UPDATE oracle_identity SET value=?, visibility=?, enabled=?, source=?, confidence=?, updated_at=? "
                     "WHERE id=?",
                     (new, visibility or row["visibility"], int(row["enabled"] if enabled is None else enabled),
                      "owner" if corrected or enabled else row["source"],
                      1.0 if corrected or enabled else row["confidence"], time.time(), attribute_id))
        conn.commit()
    finally:
        conn.close()


def delete(attribute_id: int) -> None:
    conn = _conn()
    try:
        conn.execute("DELETE FROM oracle_identity WHERE id=?", (attribute_id,))
        conn.commit()
    finally:
        conn.close()


def context(*, external: bool) -> str:
    """The enabled attributes for a prompt. For an outside service, only those the owner marked shareable."""
    lines = [f"- {a['category']}: {a['value']}" for a in attributes()
             if a["enabled"] and (not external or a["visibility"] == "shareable")]
    return "\n".join(lines)[:2000]
