"""Test-session safety: the suite must never read or write the owner's real Oracle database.

Several modules write at import time (for example gateway tool registration records a policy change), which runs before
any per-test fixture can redirect the database. So the database path is redirected here, before test modules import, and
the session fails if the real database file changed while tests ran. Set ORACLE_TEST_ALLOW_REAL_DB=1 to opt out.
"""
import os
import shutil
import tempfile
from pathlib import Path

_REAL = Path.home() / ".personal_ai_oracle" / "oracle.db"
_TMP = None
_BEFORE = None

if os.environ.get("ORACLE_TEST_ALLOW_REAL_DB") != "1":
    _TMP = tempfile.mkdtemp(prefix="oracle-pytest-")
    os.environ["ORACLE_DB_PATH"] = os.path.join(_TMP, "oracle.db")
    _BEFORE = _REAL.stat().st_mtime_ns if _REAL.exists() else None


def pytest_sessionfinish(session, exitstatus):
    if _TMP is None:
        return
    after = _REAL.stat().st_mtime_ns if _REAL.exists() else None
    shutil.rmtree(_TMP, ignore_errors=True)
    if after != _BEFORE:
        print("\nERROR: the real Oracle database was modified during the test session")
        session.exitstatus = 1
