"""
voice_engine.py — the one Personal Voice Engine shared by WhatsApp replies and Content Factory.

Design ideas (versioned voice profiles, stylometric measurement, explicit consent for samples, distance
scoring) were taken from studying bceverly/proselign (BSD-3-Clause). No Proselign code is copied; this is a
small independent implementation sized for short Arabic/English messages.

Privacy rules enforced here:
  * Samples may come ONLY from owner-authorized sources (ALLOWED_SOURCES). Incoming messages from other
    people are rejected at the door, never silently used.
  * Every sample records its source and provenance.
  * Profiles are immutable versions; a new build creates version N+1.
"""
from __future__ import annotations

import hashlib
import json
import math
import re
import sqlite3
import time
from collections import Counter
from typing import Any

import database
import db

ALLOWED_SOURCES = frozenset({"owner_entry", "owner_manual", "owner_approved_sent"})
FORBIDDEN_SOURCES = frozenset({"incoming", "contact", "group", "inbound", "whatsapp_in"})
CONTENT_TYPES = ("general", "whatsapp_reply", "social_post", "email", "document")
MAX_SAMPLE_CHARS = 4000
MAX_PROFILE_SAMPLES = 60
MAX_EXEMPLARS = 3
EXEMPLAR_CHARS = 280

_EGYPTIAN = frozenset("ازاي دلوقتي كده عشان ده دي دول مش إيه ايه بقى بقي يعني أوي اوي خلاص طب لسه ليه فين امتى".split())
_MSA = frozenset("لذلك حيث سوف هذا هذه إنّ كما والتي الذي بالتالي علاوة فضلا".split())
_EMOJI = re.compile("[\U0001F300-\U0001FAFF\U00002600-\U000027BF\U0001F000-\U0001F2FF]")
_WORD = re.compile(r"[\w\u0600-\u06FF']+", re.UNICODE)
_SENT = re.compile(r"[.!؟?…\n]+")


class VoiceError(ValueError):
    pass


def _now() -> float:
    return time.time()


def _conn():
    database.init_database()
    return database.get_conn()


# ------------------------------------------------------------------------------------------------ samples
def add_sample(source: str, text: str, *, content_type: str = "general", provenance: dict[str, Any] | None = None) -> dict[str, Any]:
    """Register one owner-authorized writing sample. Raises VoiceError for any other source."""
    if source in FORBIDDEN_SOURCES or source not in ALLOWED_SOURCES:
        raise VoiceError(f"source {source!r} is not owner-authorized for style analysis")
    if content_type not in CONTENT_TYPES:
        raise VoiceError("unknown content_type")
    if not isinstance(text, str) or not text.strip():
        raise VoiceError("sample text is required")
    text = text.strip()[:MAX_SAMPLE_CHARS]
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
    conn = _conn()
    try:
        cur = conn.execute(
            "INSERT OR IGNORE INTO oracle_voice_samples(source,content_type,text,text_digest,provenance_json,created_at) "
            "VALUES(?,?,?,?,?,?)",
            (source, content_type, text, digest, json.dumps(provenance or {}, ensure_ascii=False), _now()))
        conn.commit()
        row = conn.execute("SELECT id FROM oracle_voice_samples WHERE text_digest=?", (digest,)).fetchone()
        return {"id": row["id"], "created": cur.rowcount == 1}
    finally:
        conn.close()


def sync_owner_entries(limit: int = 30) -> int:
    """Import the owner's own diary entries (the table Content Factory always used) as owner_entry samples."""
    added = 0
    try:
        conn = db.get_conn()
        rows = conn.execute("SELECT id, text FROM entries ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
        conn.close()
    except Exception:
        return 0
    for r in rows:
        if r["text"] and r["text"].strip():
            if add_sample("owner_entry", r["text"], content_type="general",
                          provenance={"entry_id": r["id"], "authorized": "owner diary"})["created"]:
                added += 1
    return added


# ------------------------------------------------------------------------------------------------ measurement
def measure(text: str) -> dict[str, float]:
    words = _WORD.findall(text)
    n = max(1, len(words))
    sentences = [s for s in _SENT.split(text) if s.strip()]
    lens = [len(_WORD.findall(s)) for s in sentences] or [0]
    mean = sum(lens) / len(lens)
    chars = max(1, len(text))
    arabic = sum(1 for c in text if "\u0600" <= c <= "\u06FF")
    latin = sum(1 for c in text if c.isascii() and c.isalpha())
    return {
        "avg_sentence_words": round(mean, 3),
        "sentence_len_std": round(math.sqrt(sum((x - mean) ** 2 for x in lens) / len(lens)), 3),
        "avg_word_len": round(sum(len(w) for w in words) / n, 3),
        "exclaim_rate": round(text.count("!") / chars * 100, 3),
        "question_rate": round((text.count("?") + text.count("؟")) / chars * 100, 3),
        "ellipsis_rate": round((text.count("…") + text.count("...")) / chars * 100, 3),
        "arabic_comma_rate": round(text.count("،") / chars * 100, 3),
        "emoji_rate": round(len(_EMOJI.findall(text)) / n * 100, 3),
        "arabic_ratio": round(arabic / max(1, arabic + latin), 3),
        "dialect_rate": round(sum(1 for w in words if w in _EGYPTIAN) / n * 100, 3),
        "msa_rate": round(sum(1 for w in words if w in _MSA) / n * 100, 3),
    }


def _aggregate(texts: list[str]) -> dict[str, Any]:
    per = [measure(t) for t in texts]
    keys = per[0].keys()
    avg = {k: round(sum(p[k] for p in per) / len(per), 3) for k in keys}
    emojis = Counter(e for t in texts for e in _EMOJI.findall(t))
    openers = Counter((_WORD.findall(t) or [""])[0] for t in texts)
    avg["top_emojis"] = [e for e, _ in emojis.most_common(5)]
    avg["common_openers"] = [w for w, c in openers.most_common(3) if w and c > 1]
    avg["formality"] = "formal" if avg["msa_rate"] > avg["dialect_rate"] and avg["msa_rate"] > 1 else "casual"
    return avg


# ------------------------------------------------------------------------------------------------ profiles
def build_profile(content_type: str = "general", *, min_samples: int = 2) -> dict[str, Any] | None:
    """Create the next immutable profile version for ``content_type`` (falls back to 'general' samples)."""
    if content_type not in CONTENT_TYPES:
        raise VoiceError("unknown content_type")
    conn = _conn()
    try:
        rows = conn.execute(
            "SELECT id,text FROM oracle_voice_samples WHERE content_type=? ORDER BY id DESC LIMIT ?",
            (content_type, MAX_PROFILE_SAMPLES)).fetchall()
        if len(rows) < min_samples and content_type != "general":
            rows = conn.execute(
                "SELECT id,text FROM oracle_voice_samples WHERE content_type IN (?, 'general') ORDER BY id DESC LIMIT ?",
                (content_type, MAX_PROFILE_SAMPLES)).fetchall()
        if len(rows) < min_samples:
            return None
        metrics = _aggregate([r["text"] for r in rows])
        ver = (conn.execute("SELECT COALESCE(MAX(version),0) v FROM oracle_voice_profiles WHERE content_type=?",
                            (content_type,)).fetchone()["v"]) + 1
        conn.execute(
            "INSERT INTO oracle_voice_profiles(content_type,version,metrics_json,sample_ids_json,created_at) VALUES(?,?,?,?,?)",
            (content_type, ver, json.dumps(metrics, ensure_ascii=False), json.dumps([r["id"] for r in rows]), _now()))
        conn.commit()
        return {"content_type": content_type, "version": ver, "metrics": metrics, "sample_ids": [r["id"] for r in rows]}
    finally:
        conn.close()


def save_profile(content_type: str, sample_ids: list[int]) -> int:
    """Store a new immutable version built from exactly these samples."""
    conn = _conn()
    try:
        marks = ",".join("?" * len(sample_ids))
        rows = conn.execute(f"SELECT id,text FROM oracle_voice_samples WHERE id IN ({marks})", sample_ids).fetchall()
        ver = (conn.execute("SELECT COALESCE(MAX(version),0) v FROM oracle_voice_profiles WHERE content_type=?",
                            (content_type,)).fetchone()["v"]) + 1
        conn.execute(
            "INSERT INTO oracle_voice_profiles(content_type,version,metrics_json,sample_ids_json,created_at) VALUES(?,?,?,?,?)",
            (content_type, ver, json.dumps(_aggregate([r["text"] for r in rows]), ensure_ascii=False),
             json.dumps([r["id"] for r in rows]), _now()))
        conn.commit()
        return ver
    finally:
        conn.close()


def profile_versions(content_type: str) -> list[int]:
    conn = _conn()
    try:
        return [r["version"] for r in conn.execute(
            "SELECT version FROM oracle_voice_profiles WHERE content_type=? ORDER BY version", (content_type,)).fetchall()]
    finally:
        conn.close()


def activate_profile(content_type: str, version: int, *, owner_authorized: bool) -> None:
    """Choose which version is used. This is also how an earlier one is restored."""
    if not owner_authorized:
        raise VoiceError("only the owner can choose the active writing profile")
    if version not in profile_versions(content_type):
        raise VoiceError("no such profile version")
    db.set_setting(f"voice_profile_active:{content_type}", str(version))


def get_profile(content_type: str = "general", version: int | None = None) -> dict[str, Any] | None:
    conn = _conn()
    try:
        if version is None:
            try:
                version = int(db.get_setting(f"voice_profile_active:{content_type}") or "") or None
            except (ValueError, sqlite3.Error):
                version = None
        for ct in ((content_type, "general") if content_type != "general" else ("general",)):
            if version is not None and ct == content_type:
                row = conn.execute("SELECT * FROM oracle_voice_profiles WHERE content_type=? AND version=?", (ct, version)).fetchone()
            else:
                row = conn.execute("SELECT * FROM oracle_voice_profiles WHERE content_type=? ORDER BY version DESC LIMIT 1", (ct,)).fetchone()
            if row:
                return {"content_type": ct, "version": row["version"], "metrics": json.loads(row["metrics_json"]),
                        "sample_ids": json.loads(row["sample_ids_json"])}
        return None
    finally:
        conn.close()


def evaluate(text: str, profile: dict[str, Any]) -> dict[str, Any]:
    """Distance (0 = identical, ~1 = far) between ``text`` and a profile, per metric and overall."""
    target, got = profile["metrics"], measure(text)
    parts: dict[str, float] = {}
    for k, v in got.items():
        t = target.get(k)
        if t is None:
            continue
        scale = max(abs(t), abs(v), 1.0)
        parts[k] = round(min(1.0, abs(v - t) / scale), 3)
    return {"distance": round(sum(parts.values()) / max(1, len(parts)), 3), "parts": parts,
            "profile_version": profile["version"]}


def style_context(content_type: str = "general", *, refresh_entries: bool = True) -> str:
    """The style block injected into prompts by BOTH WhatsApp Agent and Content Factory."""
    if refresh_entries:
        sync_owner_entries()
    profile = get_profile(content_type) or build_profile(content_type) or build_profile("general")
    if not profile:
        return ""
    m = profile["metrics"]
    lines = [
        f"ملف أسلوب صاحب الحساب (نسخة {profile['version']}، نوع المحتوى: {profile['content_type']}):",
        f"- متوسط طول الجملة ≈ {m['avg_sentence_words']} كلمة.",
        f"- مستوى الرسمية: {'رسمي' if m['formality'] == 'formal' else 'عامي'}"
        f" (نسبة العامية {m['dialect_rate']}%).",
        f"- الإيموچي: {'قليل جدًا/بدون' if m['emoji_rate'] < 0.5 else 'بيستخدمه ' + ' '.join(m['top_emojis'])}.",
        f"- التعجب/الأسئلة: {'كتير' if m['exclaim_rate'] > 0.8 else 'معتدل'}.",
    ]
    if m.get("common_openers"):
        lines.append("- بدايات متكررة: " + "، ".join(m["common_openers"]))
    conn = _conn()
    try:
        # Verbatim quotes can leak: sent replies carry one contact's details, diary entries are private. Both shape the
        # metrics, but a reply to a contact may only quote samples the owner added by hand.
        allowed = ("owner_manual",) if content_type == "whatsapp_reply" else ("owner_manual", "owner_entry")
        marks = ",".join("?" * len(allowed))
        ex = []
        for i in profile["sample_ids"]:
            r = conn.execute(f"SELECT text FROM oracle_voice_samples WHERE id=? AND source IN ({marks})", (i, *allowed)).fetchone()
            if r:
                ex.append(r)
            if len(ex) == MAX_EXEMPLARS:
                break
    finally:
        conn.close()
    import privacy
    shown = [r["text"][:EXEMPLAR_CHARS] for r in ex if r] if privacy.may_send("writing_style") else []
    if shown:
        lines.append("أمثلة قصيرة من كتابته (للأسلوب فقط، مش للنسخ):\n" + "\n---\n".join(shown))
    return "\n".join(lines)
