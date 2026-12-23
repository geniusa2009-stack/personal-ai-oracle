"""Copy Oracle's data to a folder you choose, and check a copy before you trust it.

    python backup.py save FOLDER [--with-keys]
    python backup.py check FOLDER
    python backup.py restore FOLDER EMPTY_FOLDER

Keys are left out unless you ask: data and keys kept together protect nothing. Restoring is a manual copy, on purpose
(docs/setup-and-recovery.md), so no command here can overwrite your live data.
"""
from __future__ import annotations

import sqlite3
import sys
from pathlib import Path

import db

SETTINGS_FILES = ("mac_intelligence.json", "mcp_servers.json")      # configuration, no secrets
KEY_FILES = ("checkpoint.key", "voice_studio.key")


def save(folder: str, *, with_keys: bool = False) -> list[str]:
    source = Path(db.DB_PATH)
    if not source.is_file():
        raise ValueError(f"there is no database at {source}")
    target = Path(folder).expanduser()
    target.mkdir(mode=0o700, parents=True, exist_ok=True)
    if any(target.iterdir()):
        raise ValueError("choose an empty folder, so an older backup is never overwritten")
    target.chmod(0o700)
    copy = target / "oracle.db"
    copy.touch(mode=0o600)
    live, out = sqlite3.connect(f"file:{source}?mode=ro", uri=True), sqlite3.connect(copy)
    try:
        live.backup(out)                        # consistent even while Oracle is running
        out.execute("PRAGMA journal_mode=DELETE")          # one self-contained file, no -wal beside it
    finally:
        out.close()
        live.close()
    for name in SETTINGS_FILES + (KEY_FILES if with_keys else ()):
        item = source.parent / name
        if item.is_file():
            (target / name).touch(mode=0o600)
            (target / name).write_bytes(item.read_bytes())
    check(folder)
    return sorted(p.name for p in target.iterdir())


def restore(folder: str, target: str) -> list[str]:
    """Copy a checked backup into an empty folder. It never touches the live data folder."""
    check(folder)
    source, out = Path(folder).expanduser(), Path(target).expanduser()
    out.mkdir(mode=0o700, parents=True, exist_ok=True)
    if any(out.iterdir()):
        raise ValueError("restore only into an empty folder")
    out.chmod(0o700)
    for item in source.iterdir():
        if item.name in ("oracle.db", *SETTINGS_FILES, *KEY_FILES) and item.is_file():
            (out / item.name).touch(mode=0o600)
            (out / item.name).write_bytes(item.read_bytes())
    return sorted(p.name for p in out.iterdir())


def check(folder: str) -> int:
    """Raise unless the copy opens and SQLite finds it intact. Returns the number of tables."""
    copy = Path(folder).expanduser() / "oracle.db"
    if not copy.is_file():
        raise ValueError("no oracle.db in that folder")
    conn = sqlite3.connect(f"file:{copy}?mode=ro", uri=True)
    try:
        if conn.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            raise ValueError("the copy is damaged")
        return conn.execute("SELECT COUNT(*) FROM sqlite_master WHERE type='table'").fetchone()[0]
    except sqlite3.DatabaseError as exc:
        raise ValueError("the copy is not a readable database") from exc
    finally:
        conn.close()


if __name__ == "__main__":
    args = [a for a in sys.argv[1:] if a != "--with-keys"]
    if (len(args), args[0] if args else "") not in ((2, "save"), (2, "check"), (3, "restore")):
        sys.exit(__doc__)
    try:
        if args[0] == "save":
            print("saved:", ", ".join(save(args[1], with_keys="--with-keys" in sys.argv)))
        elif args[0] == "restore":
            print("restored:", ", ".join(restore(args[1], args[2])))
        else:
            print("intact, tables:", check(args[1]))
    except ValueError as exc:
        sys.exit(str(exc))
