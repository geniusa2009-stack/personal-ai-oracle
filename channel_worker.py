"""
channel_worker.py — optional recovery worker for the WhatsApp pipeline.

NOT started automatically by the Flask app: the app has no background-task framework, and silently spawning a thread
inside a web process would be surprising. Start it explicitly:

    python channel_worker.py --loop            # long-running
    python channel_worker.py --once            # one recovery pass (cron/launchd friendly)

or from your own process: ``w = RecoveryWorker(); w.start(); ... w.stop()``.

What a pass does (bounded by ``batch``):
  * reprocess retryable inbound events and events whose claim lease expired (fenced by claim tokens);
  * escalate outbound operations stuck in 'sending' to 'needs_owner_resolution' (NEVER resend them);
  * continue outbound drafts the owner approved that never reached 'sending' (no request was made).
Unknown outbound outcomes are never retried; only the owner resolves them.

Only one worker runs at a time across processes: a lease row in ``oracle_worker_leases`` is acquired atomically
(BEGIN IMMEDIATE) and renewed every pass; a crashed worker's lease expires and another may take over.
Logs contain counts and ids only, never message text or credentials.
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import signal
import threading
import time
import uuid

import channel_layer
import database

log = logging.getLogger("oracle.whatsapp.worker")
NAME = "whatsapp-recovery"
_PROCESS_LOCK = threading.Lock()
_ACTIVE: "RecoveryWorker | None" = None


class RecoveryWorker:
    def __init__(self, *, interval: float = 15.0, batch: int = 20, lease_seconds: float = 60.0, owner: str | None = None) -> None:
        self.interval, self.batch, self.lease_seconds = max(0.5, interval), max(1, min(batch, 200)), lease_seconds
        self.owner = owner or f"{os.getpid()}-{uuid.uuid4().hex[:8]}"
        self._stop, self._thread = threading.Event(), None

    # ------------------------------------------------------------------ lease
    def acquire(self) -> bool:
        database.init_database()
        conn = database.get_conn()
        try:
            conn.execute("BEGIN IMMEDIATE")
            now = time.time()
            row = conn.execute("SELECT owner, lease_expires FROM oracle_worker_leases WHERE name=?", (NAME,)).fetchone()
            if row is None:
                conn.execute("INSERT INTO oracle_worker_leases(name,owner,lease_expires,heartbeat) VALUES(?,?,?,?)",
                             (NAME, self.owner, now + self.lease_seconds, now))
            elif row["owner"] == self.owner or row["lease_expires"] <= now:
                conn.execute("UPDATE oracle_worker_leases SET owner=?, lease_expires=?, heartbeat=? WHERE name=?",
                             (self.owner, now + self.lease_seconds, now, NAME))
            else:
                conn.rollback()
                return False
            conn.commit()
            return True
        finally:
            conn.close()

    def release(self) -> None:
        conn = database.get_conn()
        try:
            conn.execute("UPDATE oracle_worker_leases SET lease_expires=0 WHERE name=? AND owner=?", (NAME, self.owner))
            conn.commit()
        finally:
            conn.close()

    # ------------------------------------------------------------------ work
    def tick(self) -> dict:
        if not self.acquire():
            return {"skipped": "another_worker_active"}
        import whatsapp_agent
        def owns() -> bool:                      # renew before every item; stop on shutdown or lost worker lease
            return not self._stop.is_set() and self.acquire()
        events = whatsapp_agent.retry_pending_events(self.batch, should_continue=owns)
        outbound = (channel_layer.recover_outbound(limit=self.batch, should_continue=owns) if owns()
                    else {"escalated": 0, "resumed": 0, "approved_seen": 0})
        new_items = 0
        if owns():
            try:
                import proactive
                new_items = proactive.scan()["created"]
            except Exception as exc:                  # a detector bug must never stop message recovery
                log.error("proactive scan failed: %s", type(exc).__name__)
        stats = {"events_processed": len(events), **outbound, "proactive_new": new_items, "at": time.time()}
        conn = database.get_conn()
        try:
            conn.execute("UPDATE oracle_worker_leases SET stats_json=? WHERE name=? AND owner=?", (json.dumps(stats), NAME, self.owner))
            conn.commit()
        finally:
            conn.close()
        if events or outbound["escalated"] or outbound["resumed"]:
            log.info("recovery pass: %s", {k: v for k, v in stats.items() if k != "at"})
        return stats

    def start(self) -> bool:
        global _ACTIVE
        with _PROCESS_LOCK:
            if _ACTIVE is not None and _ACTIVE._thread is not None and _ACTIVE._thread.is_alive():
                return False                                  # no duplicate worker in this process
            self._stop.clear()
            self._thread = threading.Thread(target=self._run, name=NAME, daemon=True)
            _ACTIVE = self
            self._thread.start()
            return True

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                self.tick()
            except Exception as exc:                          # never die silently, never log content
                log.error("recovery pass failed: %s", type(exc).__name__)
            self._stop.wait(self.interval)
        self.release()

    def stop(self, timeout: float = 10.0) -> None:
        """Graceful: finish the current pass, then release the lease."""
        global _ACTIVE
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout)
            if self._thread.is_alive():          # still inside an item: keep the lease; the thread releases it on exit
                log.warning("worker still finishing its current item")
                return
        self.release()
        with _PROCESS_LOCK:
            if _ACTIVE is self:
                _ACTIVE = None

    def status(self) -> dict:
        database.init_database()
        conn = database.get_conn()
        try:
            lease = conn.execute("SELECT * FROM oracle_worker_leases WHERE name=?", (NAME,)).fetchone()
            ev = {r[0]: r[1] for r in conn.execute("SELECT processing_state, COUNT(*) FROM oracle_channel_events "
                                                   "WHERE kind='message' GROUP BY processing_state")}
            ob = {r[0]: r[1] for r in conn.execute("SELECT status, COUNT(*) FROM oracle_wa_outbound GROUP BY status")}
        finally:
            conn.close()
        return {"worker_owner": lease["owner"] if lease else None, "lease_active": bool(lease and lease["lease_expires"] > time.time()),
                "last_stats": json.loads(lease["stats_json"]) if lease else {}, "events": ev, "outbound": ob,
                "needs_owner": ob.get("unknown", 0) + ob.get("needs_owner_resolution", 0)}


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="Oracle WhatsApp recovery worker")
    ap.add_argument("--once", action="store_true")
    ap.add_argument("--loop", action="store_true")
    ap.add_argument("--interval", type=float, default=15.0)
    ap.add_argument("--batch", type=int, default=20)
    args = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    w = RecoveryWorker(interval=args.interval, batch=args.batch)
    signal.signal(signal.SIGTERM, lambda *_: w._stop.set())      # finish the current item, release the lease, exit
    if args.once or not args.loop:
        print(json.dumps(w.tick()))
        w.release()
    else:
        w.start()
        try:
            while w._thread and w._thread.is_alive():
                time.sleep(1)
        except KeyboardInterrupt:
            w.stop()
