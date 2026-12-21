"""
wa_media.py — safe handling of media received over WhatsApp.

Everything received is untrusted: nothing is executed, opened by a viewer, or scanned for instructions.
What exists: MIME allowlist + magic-byte check, size caps, sanitized storage names, 0600 files in a private
directory, SHA-256 recording, quarantine state, SSRF-safe download host allowlist, owner-approved deletion.
What does NOT exist: OCR, transcription, malware scanning (no verified engine is configured).
"""
from __future__ import annotations

import hashlib
import os
import re
import time
import uuid
from pathlib import Path
from urllib.parse import urlparse

import database

MAX_BYTES = {"image": 10 * 1024 * 1024, "document": 20 * 1024 * 1024, "audio": 16 * 1024 * 1024, "video": 32 * 1024 * 1024}
RETENTION_SECONDS = int(os.environ.get("WA_MEDIA_RETENTION_DAYS", "7")) * 86400
DOWNLOAD_HOSTS = frozenset({"graph.facebook.com", "lookaside.fbsbx.com"})

# mime -> (class, magic prefixes)
_ALLOWED = {
    "image/jpeg": ("image", (b"\xff\xd8\xff",)),
    "image/png": ("image", (b"\x89PNG\r\n\x1a\n",)),
    "image/webp": ("image", (b"RIFF",)),
    "application/pdf": ("document", (b"%PDF-",)),
    "audio/ogg": ("audio", (b"OggS",)),
    "audio/mpeg": ("audio", (b"ID3", b"\xff\xfb", b"\xff\xf3")),
    "video/mp4": ("video", (b"\x00\x00\x00",)),
}
_DANGEROUS_EXT = frozenset({".exe", ".dll", ".bat", ".cmd", ".sh", ".app", ".command", ".js", ".jar", ".scr", ".msi",
                            ".dmg", ".pkg", ".py", ".ps1", ".vbs", ".html", ".htm", ".svg", ".docm", ".xlsm"})


class MediaRejected(ValueError):
    pass


def media_dir() -> Path:
    base = Path(os.environ.get("ORACLE_MEDIA_DIR") or (Path(database.DB_PATH).parent / "wa_media"))
    base.mkdir(parents=True, exist_ok=True, mode=0o700)
    return base


def sanitize_name(name: str) -> str:
    base = re.sub(r"[^A-Za-z0-9._-]", "_", os.path.basename(name or ""))[:60].strip("._")
    return base or "file"


def validate(data: bytes, declared_mime: str, filename: str = "") -> tuple[str, str]:
    """Return (mime, class) or raise MediaRejected. The declared MIME must match the real bytes."""
    mime = (declared_mime or "").split(";")[0].strip().lower()
    if mime not in _ALLOWED:
        raise MediaRejected("mime_not_allowed")
    cls, magics = _ALLOWED[mime]
    if Path(filename or "").suffix.lower() in _DANGEROUS_EXT:
        raise MediaRejected("dangerous_extension")
    if not data or len(data) > MAX_BYTES[cls]:
        raise MediaRejected("size_out_of_bounds")
    if not any(data.startswith(m) for m in magics):
        raise MediaRejected("content_does_not_match_mime")
    if mime == "video/mp4" and data[4:8] != b"ftyp":
        raise MediaRejected("content_does_not_match_mime")
    if mime == "image/webp" and data[8:12] != b"WEBP":
        raise MediaRejected("content_does_not_match_mime")
    return mime, cls


def store(conversation_id: str, data: bytes, declared_mime: str, filename: str = "", event_id: str = "") -> dict:
    """Validate then store as quarantined, mode 0600, under a generated name (never the sender's name)."""
    mime, _cls = validate(data, declared_mime, filename)
    media_id = uuid.uuid4().hex
    stored = f"{media_id}_{sanitize_name(filename)}.bin"
    path = media_dir() / stored
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600)
    with os.fdopen(fd, "wb") as fh:
        fh.write(data)
    now = time.time()
    database.init_database()
    conn = database.get_conn()
    try:
        conn.execute("INSERT INTO oracle_media(media_id,event_id,conversation_id,mime,size,sha256,stored_name,state,created_at,expires_at) "
                     "VALUES(?,?,?,?,?,?,?,?,?,?)",
                     (media_id, event_id, conversation_id, mime, len(data), hashlib.sha256(data).hexdigest(), stored,
                      "quarantined", now, now + RETENTION_SECONDS))
        conn.commit()
    finally:
        conn.close()
    return {"media_id": media_id, "mime": mime, "size": len(data), "state": "quarantined"}


def path_for(media_id: str) -> Path:
    """Resolved path of a stored file; refuses anything outside the media directory."""
    database.init_database()
    conn = database.get_conn()
    try:
        row = conn.execute("SELECT stored_name FROM oracle_media WHERE media_id=?", (media_id,)).fetchone()
    finally:
        conn.close()
    if not row:
        raise MediaRejected("unknown_media")
    p = (media_dir() / row["stored_name"]).resolve()
    if media_dir().resolve() not in p.parents:
        raise MediaRejected("path_escape")
    return p


def download_allowed(url: str) -> bool:
    """SSRF guard: https only, host must be on the Meta allowlist, no credentials in the URL, default port."""
    u = urlparse(url)
    return u.scheme == "https" and (u.hostname or "") in DOWNLOAD_HOSTS and not u.username and u.port in (None, 443)


def purge_expired(*, owner_approved: bool = False) -> int:
    """Delete expired media files. Deleting data requires explicit owner approval."""
    if not owner_approved:
        raise PermissionError("media deletion requires owner approval")
    database.init_database()
    conn = database.get_conn()
    removed = 0
    try:
        for r in conn.execute("SELECT media_id,stored_name FROM oracle_media WHERE expires_at<? AND state<>'deleted'", (time.time(),)).fetchall():
            p = media_dir() / r["stored_name"]
            if p.is_file() and not p.is_symlink():
                p.unlink()
            conn.execute("UPDATE oracle_media SET state='deleted' WHERE media_id=?", (r["media_id"],))
            removed += 1
        conn.commit()
    finally:
        conn.close()
    return removed
