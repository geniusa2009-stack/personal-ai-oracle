"""Backup copies, on temporary files only."""
import sqlite3

import pytest

import backup
import db


@pytest.fixture
def data(tmp_path, monkeypatch):
    home = tmp_path / "oracle"
    home.mkdir()
    conn = sqlite3.connect(home / "oracle.db")
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("CREATE TABLE notes (body TEXT)")
    conn.execute("INSERT INTO notes VALUES ('kept')")
    conn.commit()                                 # left open: the copy must work while Oracle runs
    (home / "voice_studio.key").write_text("secret")
    monkeypatch.setattr(db, "DB_PATH", str(home / "oracle.db"))
    yield tmp_path
    conn.close()


def test_copy_is_private_complete_and_leaves_keys_out(data):
    out = data / "copy"
    assert backup.save(str(out)) == ["oracle.db"]
    assert (out / "oracle.db").stat().st_mode & 0o777 == 0o600 and out.stat().st_mode & 0o777 == 0o700
    conn = sqlite3.connect(out / "oracle.db")
    assert conn.execute("SELECT body FROM notes").fetchone()[0] == "kept"
    conn.close()
    assert "voice_studio.key" in backup.save(str(data / "with-keys"), with_keys=True)


def test_never_overwrites_and_rejects_a_damaged_copy(data):
    backup.save(str(data / "copy"))
    with pytest.raises(ValueError, match="empty folder"):
        backup.save(str(data / "copy"))
    (data / "copy" / "oracle.db").write_bytes(b"not a database" * 100)
    with pytest.raises(ValueError):
        backup.check(str(data / "copy"))
