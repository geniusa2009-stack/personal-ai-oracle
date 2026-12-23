# Setup and recovery (macOS)

## Set up
    python3 -m venv .venv
    .venv/bin/python -m pip install -r requirements.txt pytest
    .venv/bin/python -m pytest -q                 # uses temporary data; see qualification.md
    .venv/bin/python control_center.py            # http://127.0.0.1:8765

The sign-in token is in `~/.personal_ai_oracle/control_center.token`. Speech is optional: see
[voice-intelligence.md](architecture/voice-intelligence.md) for whisper.cpp and the pinned models, and
[voice-identity.md](architecture/voice-identity.md) for audio-cpp and the non-commercial voice model.

## Where your data is
All in `~/.personal_ai_oracle/`: `oracle.db` (everything, voice recordings encrypted), `voice_studio.key`,
`checkpoint.key`, `control_center.token`, `models/` (can be downloaded again), and the two settings files.
`ORACLE_DB_PATH` moves the database. Upgrades add missing columns at start-up; nothing is dropped.

## Back up
    .venv/bin/python backup.py save ~/OracleBackups/2026-12-23
    .venv/bin/python backup.py check ~/OracleBackups/2026-12-23

`--with-keys` adds the two keys. Without the voice key a restored copy cannot play your recordings. Keep keys apart from
the data. **Deleting something in Oracle does not remove it from older backups**, including voice samples: delete those
folders too.

## Restore
1. Stop Oracle.
2. Move `oracle.db`, `oracle.db-wal` and `oracle.db-shm` somewhere safe.
3. Copy the backup's `oracle.db` (and keys, if needed) into `~/.personal_ai_oracle/`.
4. Start Oracle. Restored approvals and unfinished tasks are older than reality: check the task list and anything
   already sent before approving.

## When something goes wrong
| Symptom | What to do |
|---|---|
| A send or task shows "uncertain" | Check the real outcome, then mark it in the Control Center. Never just repeat it |
| An MCP server misbehaves | Integrations view: emergency stop, then deactivate the tool |
| Speech or voice fails | The rest of Oracle keeps working; see the message and the voice documents |
| Lost the voice key | Delete the voice profile and record again; it cannot be recovered |
