"""
database.py — وحدة قاعدة البيانات المحلية (SQLite) للذاكرة والمنح المكتشفة
Local SQLite module managing two core tables:

  - whatsapp_chats         : ذاكرة محادثات الواتساب (مرسِل، رسالة واردة، رد ذكي، توقيت)
  - discovered_scholarships: المنح المكتشفة تلقائياً (اسم، رابط، شروط، تاريخ الاكتشاف)

تستخدم نفس ملف SQLite الخاص بـ db.py (قاعدة بيانات واحدة متماسكة)، ومساره عبر
متغيّر البيئة ORACLE_DB_PATH.
"""

from datetime import datetime
import os

# نعيد استخدام نفس الاتصال/المسار/الإعدادات من db.py لضمان قاعدة بيانات واحدة
import sqlite3

from db import get_conn, init_db, DB_PATH, get_setting, set_setting  # noqa: F401


# --------------------------------------------------------------------------
# التهيئة
# --------------------------------------------------------------------------
def init_database():
    """ينشئ الجدولين إن لم يكونا موجودين. آمن للاستدعاء أكثر من مرة."""
    conn = get_conn()
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS whatsapp_chats (
            id               INTEGER PRIMARY KEY AUTOINCREMENT,
            sender           TEXT,
            incoming_message TEXT,
            smart_reply      TEXT,
            timestamp        TEXT
        );
        CREATE INDEX IF NOT EXISTS idx_chats_sender ON whatsapp_chats(sender);

        CREATE TABLE IF NOT EXISTS discovered_scholarships (
            id            INTEGER PRIMARY KEY AUTOINCREMENT,
            name          TEXT,
            url           TEXT UNIQUE,
            requirements  TEXT,
            source        TEXT,
            discovered_at TEXT
        );

        CREATE TABLE IF NOT EXISTS schedules (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            day         TEXT UNIQUE,
            created_at  TEXT,
            plan_json   TEXT,
            goals_json  TEXT,
            energy_json TEXT
        );

        CREATE TABLE IF NOT EXISTS generated_content (
            id           INTEGER PRIMARY KEY AUTOINCREMENT,
            created_at   TEXT,
            content_type TEXT,
            topic        TEXT,
            body         TEXT
        );

        CREATE TABLE IF NOT EXISTS feature_log (
            id           INTEGER PRIMARY KEY AUTOINCREMENT,
            ts           TEXT,
            feature_id   INTEGER,
            feature_name TEXT,
            status       TEXT,
            detail       TEXT
        );

        -- الوحدة الخارقة: جداول الميزات المتقدمة
        CREATE TABLE IF NOT EXISTS promises (
            id        INTEGER PRIMARY KEY AUTOINCREMENT,
            ts        TEXT,
            person    TEXT,
            promise   TEXT,
            due       TEXT,
            status    TEXT DEFAULT 'open'
        );

        CREATE TABLE IF NOT EXISTS bills (
            id        INTEGER PRIMARY KEY AUTOINCREMENT,
            name      TEXT,
            amount    REAL,
            cycle     TEXT,
            next_due  TEXT,
            note      TEXT,
            created_at TEXT
        );

        CREATE TABLE IF NOT EXISTS financial_tracker (
            id        INTEGER PRIMARY KEY AUTOINCREMENT,
            date      TEXT,
            type      TEXT,          -- income | expense | subscription
            category  TEXT,
            amount    REAL,
            currency  TEXT DEFAULT 'EGP',
            note      TEXT
        );

        CREATE TABLE IF NOT EXISTS user_wellbeing (
            id        INTEGER PRIMARY KEY AUTOINCREMENT,
            date      TEXT,
            mood      INTEGER,
            energy    INTEGER,
            stress    INTEGER,
            note      TEXT
        );

        CREATE TABLE IF NOT EXISTS password_vault (
            id         INTEGER PRIMARY KEY AUTOINCREMENT,
            label      TEXT,
            username   TEXT,
            secret_enc TEXT,
            created_at TEXT
        );

        -- ماكينة الدخل التلقائي (income_hunter)
        CREATE TABLE IF NOT EXISTS freelance_proposals (
            id        INTEGER PRIMARY KEY AUTOINCREMENT,
            ts        TEXT,
            platform  TEXT,
            project   TEXT,
            skills    TEXT,
            price     REAL,
            currency  TEXT DEFAULT 'USD',
            proposal  TEXT,
            status    TEXT DEFAULT 'drafted'   -- lead | drafted | sent | won | lost
        );

        CREATE TABLE IF NOT EXISTS digital_sales (
            id        INTEGER PRIMARY KEY AUTOINCREMENT,
            ts        TEXT,
            product   TEXT,
            price     REAL,
            currency  TEXT DEFAULT 'USD',
            buyer     TEXT,
            link      TEXT,
            status    TEXT DEFAULT 'product'   -- product | sold
        );

        CREATE TABLE IF NOT EXISTS affiliate_clicks (
            id             INTEGER PRIMARY KEY AUTOINCREMENT,
            ts             TEXT,
            product        TEXT,
            link           TEXT,
            clicks         INTEGER DEFAULT 0,
            est_commission REAL DEFAULT 0,
            currency       TEXT DEFAULT 'USD'
        );

        CREATE TABLE IF NOT EXISTS ad_revenue (
            id        INTEGER PRIMARY KEY AUTOINCREMENT,
            date      TEXT,
            source    TEXT,
            amount    REAL,
            currency  TEXT DEFAULT 'USD',
            views     INTEGER DEFAULT 0
        );

        -- إمبراطورية الدخل (wealth_empire)
        CREATE TABLE IF NOT EXISTS revenue_streams (
            id        INTEGER PRIMARY KEY AUTOINCREMENT,
            ts        TEXT,
            stream    TEXT,          -- freelance | digital | affiliate | seo | arbitrage | agency
            amount    REAL,
            currency  TEXT DEFAULT 'USD',
            note      TEXT
        );

        CREATE TABLE IF NOT EXISTS affiliate_logs (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            ts          TEXT,
            product     TEXT,
            link        TEXT,
            clicks      INTEGER DEFAULT 0,
            conversions INTEGER DEFAULT 0,
            revenue     REAL DEFAULT 0,
            currency    TEXT DEFAULT 'USD'
        );

        CREATE TABLE IF NOT EXISTS seo_metrics (
            id         INTEGER PRIMARY KEY AUTOINCREMENT,
            ts         TEXT,
            keyword    TEXT,
            cpm        REAL,
            difficulty TEXT,
            url        TEXT,
            status     TEXT DEFAULT 'idea'   -- idea | drafted | published
        );

        CREATE TABLE IF NOT EXISTS freelance_contracts (
            id        INTEGER PRIMARY KEY AUTOINCREMENT,
            ts        TEXT,
            client    TEXT,
            project   TEXT,
            amount    REAL,
            currency  TEXT DEFAULT 'USD',
            status    TEXT DEFAULT 'draft',  -- draft | sent | signed | paid
            body      TEXT
        );

        -- محراب الانضباط (discipline_oracle)
        CREATE TABLE IF NOT EXISTS future_milestones (
            id         INTEGER PRIMARY KEY AUTOINCREMENT,
            created_at TEXT,
            level      TEXT,          -- decade | year | month | day
            horizon    TEXT,          -- وصف الأفق الزمني
            title      TEXT,
            detail     TEXT,
            due        TEXT,
            status     TEXT DEFAULT 'open'
        );

        CREATE TABLE IF NOT EXISTS youtube_automation_logs (
            id      INTEGER PRIMARY KEY AUTOINCREMENT,
            ts      TEXT,
            action  TEXT,             -- script | comment_draft | trend
            video   TEXT,
            detail  TEXT
        );

        CREATE TABLE IF NOT EXISTS discipline_matrix (
            id      INTEGER PRIMARY KEY AUTOINCREMENT,
            date    TEXT,
            command TEXT,
            status  TEXT DEFAULT 'issued',  -- issued | done | skipped
            note    TEXT
        );

        CREATE TABLE IF NOT EXISTS memories (
            id                 INTEGER PRIMARY KEY AUTOINCREMENT,
            content            TEXT NOT NULL,
            normalized_content TEXT NOT NULL,
            memory_type        TEXT NOT NULL,
            scope              TEXT NOT NULL,
            source             TEXT NOT NULL,
            created_at         TEXT NOT NULL,
            UNIQUE(normalized_content, memory_type, scope)
        );
        CREATE INDEX IF NOT EXISTS idx_memories_scope_created
            ON memories(scope, created_at DESC, id DESC);

        CREATE TABLE IF NOT EXISTS knowledge_entities (
            id              INTEGER PRIMARY KEY AUTOINCREMENT,
            scope           TEXT NOT NULL,
            name            TEXT NOT NULL,
            normalized_name TEXT NOT NULL,
            entity_type     TEXT NOT NULL,
            attributes_json TEXT NOT NULL DEFAULT '{}',
            created_at      TEXT NOT NULL,
            updated_at      TEXT NOT NULL,
            UNIQUE(scope, normalized_name),
            UNIQUE(id, scope)
        );
        CREATE INDEX IF NOT EXISTS idx_knowledge_entities_scope_name
            ON knowledge_entities(scope, normalized_name);

        CREATE TABLE IF NOT EXISTS knowledge_relations (
            id               INTEGER PRIMARY KEY AUTOINCREMENT,
            scope            TEXT NOT NULL,
            source_entity_id INTEGER NOT NULL,
            target_entity_id INTEGER NOT NULL,
            relation_type    TEXT NOT NULL,
            evidence         TEXT NOT NULL DEFAULT '',
            created_at       TEXT NOT NULL,
            UNIQUE(scope, source_entity_id, target_entity_id, relation_type)
        );
        CREATE INDEX IF NOT EXISTS idx_knowledge_relations_source
            ON knowledge_relations(scope, source_entity_id, relation_type);
        CREATE INDEX IF NOT EXISTS idx_knowledge_relations_target
            ON knowledge_relations(scope, target_entity_id, relation_type);

        CREATE TABLE IF NOT EXISTS oracle_workflow_runs (
            workflow_id  TEXT PRIMARY KEY,
            scope        TEXT NOT NULL,
            task_digest  TEXT NOT NULL,
            status       TEXT NOT NULL,
            max_steps    INTEGER NOT NULL,
            created_at   TEXT NOT NULL,
            updated_at   TEXT NOT NULL,
            finished_at  TEXT,
            error_code   TEXT NOT NULL DEFAULT ''
        );
        CREATE INDEX IF NOT EXISTS idx_oracle_workflow_runs_scope_created
            ON oracle_workflow_runs(scope, created_at DESC);

        CREATE TABLE IF NOT EXISTS oracle_workflow_steps (
            id             INTEGER PRIMARY KEY AUTOINCREMENT,
            workflow_id    TEXT NOT NULL,
            scope          TEXT NOT NULL,
            step_index     INTEGER NOT NULL,
            tool_id        TEXT NOT NULL,
            status         TEXT NOT NULL,
            input_digest   TEXT NOT NULL,
            output_digest  TEXT NOT NULL DEFAULT '',
            input_length   INTEGER NOT NULL DEFAULT 0,
            output_length  INTEGER NOT NULL DEFAULT 0,
            duration_ms    INTEGER,
            created_at     TEXT NOT NULL,
            updated_at     TEXT NOT NULL,
            UNIQUE(workflow_id, step_index)
        );
        CREATE INDEX IF NOT EXISTS idx_oracle_workflow_steps_scope_run
            ON oracle_workflow_steps(scope, workflow_id, step_index);

        CREATE TABLE IF NOT EXISTS oracle_execution_approvals (
            approval_id TEXT PRIMARY KEY, scope TEXT NOT NULL, tool_id TEXT NOT NULL,
            action_digest TEXT NOT NULL, preview_json TEXT NOT NULL, status TEXT NOT NULL,
            created_at REAL NOT NULL, expires_at REAL NOT NULL, decided_at REAL,
            checkpoint_id TEXT NOT NULL DEFAULT ''
        );
        CREATE INDEX IF NOT EXISTS idx_oracle_approvals_scope_status
            ON oracle_execution_approvals(scope, status, created_at DESC);

        CREATE TABLE IF NOT EXISTS oracle_workflow_checkpoints (
            checkpoint_id TEXT PRIMARY KEY, scope TEXT NOT NULL, ciphertext TEXT NOT NULL,
            created_at REAL NOT NULL, updated_at REAL NOT NULL, expires_at REAL NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_oracle_checkpoints_scope_expiry
            ON oracle_workflow_checkpoints(scope, expires_at);

        CREATE TABLE IF NOT EXISTS oracle_model_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT, scope TEXT NOT NULL, provider TEXT NOT NULL,
            model TEXT NOT NULL, route_reason TEXT NOT NULL, latency_ms INTEGER NOT NULL,
            outcome TEXT NOT NULL, output_chars INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_oracle_model_events_scope_id
            ON oracle_model_events(scope, id DESC);

        -- Unified intelligence platform (additive; no existing table is altered destructively).
        CREATE TABLE IF NOT EXISTS oracle_gateway_audit (
            id INTEGER PRIMARY KEY AUTOINCREMENT, scope TEXT NOT NULL, invocation_id TEXT NOT NULL,
            task_id TEXT NOT NULL DEFAULT '', agent_id TEXT NOT NULL DEFAULT '', skill_id TEXT NOT NULL DEFAULT '',
            tool_id TEXT NOT NULL, capability TEXT NOT NULL, risk TEXT NOT NULL, decision TEXT NOT NULL,
            reason TEXT NOT NULL, approval_id TEXT NOT NULL DEFAULT '', action_digest TEXT NOT NULL DEFAULT '',
            outcome TEXT NOT NULL DEFAULT '', prev_hash TEXT NOT NULL, entry_hash TEXT NOT NULL, created_at REAL NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_oracle_gateway_audit_scope ON oracle_gateway_audit(scope, id DESC);
        CREATE INDEX IF NOT EXISTS idx_oracle_gateway_audit_task ON oracle_gateway_audit(task_id);

        CREATE TABLE IF NOT EXISTS oracle_gateway_policy_log (
            id INTEGER PRIMARY KEY AUTOINCREMENT, scope TEXT NOT NULL, change_type TEXT NOT NULL,
            subject TEXT NOT NULL, detail_json TEXT NOT NULL, actor TEXT NOT NULL,
            prev_hash TEXT NOT NULL, entry_hash TEXT NOT NULL, created_at REAL NOT NULL
        );

        CREATE TABLE IF NOT EXISTS oracle_agents (
            agent_id TEXT PRIMARY KEY, scope TEXT NOT NULL, name TEXT NOT NULL, role TEXT NOT NULL,
            objective TEXT NOT NULL, capabilities_json TEXT NOT NULL, parent_agent_id TEXT NOT NULL DEFAULT '',
            state TEXT NOT NULL, created_at REAL NOT NULL, updated_at REAL NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_oracle_agents_scope ON oracle_agents(scope, state);
        CREATE TABLE IF NOT EXISTS oracle_agent_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT, agent_id TEXT NOT NULL, scope TEXT NOT NULL,
            event TEXT NOT NULL, detail_json TEXT NOT NULL DEFAULT '{}', created_at REAL NOT NULL
        );

        CREATE TABLE IF NOT EXISTS oracle_tasks (
            task_id TEXT PRIMARY KEY, scope TEXT NOT NULL, goal_digest TEXT NOT NULL, title TEXT NOT NULL,
            status TEXT NOT NULL, steps_json TEXT NOT NULL, next_step INTEGER NOT NULL DEFAULT 0,
            deps_json TEXT NOT NULL DEFAULT '[]', parent_task_id TEXT NOT NULL DEFAULT '',
            agent_id TEXT NOT NULL DEFAULT '', skill_id TEXT NOT NULL DEFAULT '',
            workflow_id TEXT NOT NULL DEFAULT '', attempts INTEGER NOT NULL DEFAULT 0,
            max_attempts INTEGER NOT NULL DEFAULT 3, not_before REAL NOT NULL DEFAULT 0,
            lease_owner TEXT NOT NULL DEFAULT '', lease_expires REAL NOT NULL DEFAULT 0,
            approval_id TEXT NOT NULL DEFAULT '', last_error TEXT NOT NULL DEFAULT '',
            results_json TEXT NOT NULL DEFAULT '[]', memory_refs_json TEXT NOT NULL DEFAULT '[]',
            created_at REAL NOT NULL, updated_at REAL NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_oracle_tasks_scope_status ON oracle_tasks(scope, status, not_before);

        -- WhatsApp ecosystem (additive; message text stays in wa_messages, never duplicated here)
        CREATE TABLE IF NOT EXISTS oracle_channel_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT, event_id TEXT NOT NULL UNIQUE,
            idempotency_key TEXT NOT NULL UNIQUE, transport TEXT NOT NULL, account TEXT NOT NULL,
            external_id TEXT NOT NULL, kind TEXT NOT NULL, conversation_id TEXT NOT NULL,
            sender_id TEXT NOT NULL DEFAULT '', recipient_id TEXT NOT NULL DEFAULT '',
            group_id TEXT NOT NULL DEFAULT '', message_type TEXT NOT NULL DEFAULT 'text',
            delivery_state TEXT NOT NULL DEFAULT '', reply_to TEXT NOT NULL DEFAULT '',
            media_json TEXT NOT NULL DEFAULT '[]', metadata_json TEXT NOT NULL DEFAULT '{}',
            processing_state TEXT NOT NULL DEFAULT 'received', provenance TEXT NOT NULL DEFAULT '',
            event_ts REAL NOT NULL DEFAULT 0, created_at REAL NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_channel_events_conv ON oracle_channel_events(conversation_id, id);

        CREATE TABLE IF NOT EXISTS oracle_channel_conversations (
            conversation_id TEXT PRIMARY KEY, transport TEXT NOT NULL, account TEXT NOT NULL,
            peer_id TEXT NOT NULL, kind TEXT NOT NULL, display_name TEXT NOT NULL DEFAULT '',
            agent_access INTEGER NOT NULL DEFAULT 0, policy_json TEXT NOT NULL DEFAULT '{}',
            updated_at REAL NOT NULL
        );

        CREATE TABLE IF NOT EXISTS oracle_wa_outbound (
            id INTEGER PRIMARY KEY AUTOINCREMENT, wa_message_id INTEGER NOT NULL UNIQUE,
            transport TEXT NOT NULL, account TEXT NOT NULL, recipient TEXT NOT NULL,
            payload_digest TEXT NOT NULL, status TEXT NOT NULL, created_by TEXT NOT NULL DEFAULT '',
            created_at REAL NOT NULL, expires_at REAL NOT NULL, approved_by TEXT NOT NULL DEFAULT '',
            approved_at REAL NOT NULL DEFAULT 0, attempts INTEGER NOT NULL DEFAULT 0,
            external_id TEXT NOT NULL DEFAULT '', error_class TEXT NOT NULL DEFAULT '',
            delivery_state TEXT NOT NULL DEFAULT '', updated_at REAL NOT NULL
        );

        CREATE TABLE IF NOT EXISTS oracle_channel_audit (
            id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL NOT NULL, actor TEXT NOT NULL,
            action TEXT NOT NULL, conversation_id TEXT NOT NULL DEFAULT '', detail_json TEXT NOT NULL DEFAULT '{}'
        );

        CREATE TABLE IF NOT EXISTS oracle_voice_samples (
            id INTEGER PRIMARY KEY AUTOINCREMENT, source TEXT NOT NULL, content_type TEXT NOT NULL,
            text TEXT NOT NULL, text_digest TEXT NOT NULL UNIQUE, provenance_json TEXT NOT NULL DEFAULT '{}',
            created_at REAL NOT NULL
        );
        CREATE TABLE IF NOT EXISTS oracle_voice_profiles (
            id INTEGER PRIMARY KEY AUTOINCREMENT, content_type TEXT NOT NULL, version INTEGER NOT NULL,
            metrics_json TEXT NOT NULL, sample_ids_json TEXT NOT NULL, created_at REAL NOT NULL,
            UNIQUE(content_type, version)
        );

        CREATE TABLE IF NOT EXISTS oracle_media (
            media_id TEXT PRIMARY KEY, event_id TEXT NOT NULL DEFAULT '', conversation_id TEXT NOT NULL,
            mime TEXT NOT NULL, size INTEGER NOT NULL, sha256 TEXT NOT NULL, stored_name TEXT NOT NULL,
            state TEXT NOT NULL, created_at REAL NOT NULL, expires_at REAL NOT NULL
        );
        """
    )
    _migrate_unified_platform(conn)
    _migrate_whatsapp_hardening(conn)
    conn.commit()
    conn.close()


_MEMORY_PLATFORM_COLUMNS = (
    ("status", "TEXT NOT NULL DEFAULT 'active'"),        # active | superseded | conflicted | consolidated
    ("certainty", "TEXT NOT NULL DEFAULT 'unverified'"),  # confirmed | assumed | unverified
    ("subject_key", "TEXT NOT NULL DEFAULT ''"),
    ("sensitivity", "TEXT NOT NULL DEFAULT 'private'"),   # private | shareable
    ("provenance_json", "TEXT NOT NULL DEFAULT '{}'"),
    ("task_id", "TEXT NOT NULL DEFAULT ''"),
    ("supersedes_id", "INTEGER NOT NULL DEFAULT 0"),
    ("updated_at", "TEXT NOT NULL DEFAULT ''"),
)


def _add_column(conn, table: str, name: str, ddl: str) -> None:
    """Two threads or processes may migrate a fresh database at once: the loser finds the column already there."""
    try:
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}")
    except sqlite3.OperationalError as exc:
        if "duplicate column name" not in str(exc):
            raise


def _migrate_unified_platform(conn) -> None:
    """Additive, idempotent column migration for ``memories``; never drops or rewrites rows."""
    existing = {row[1] for row in conn.execute("PRAGMA table_info(memories)").fetchall()}
    for name, ddl in _MEMORY_PLATFORM_COLUMNS:
        if name not in existing:
            _add_column(conn, "memories", name, ddl)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_memories_subject ON memories(scope, subject_key, status)")
    if conn.execute("SELECT 1 FROM memories WHERE updated_at = '' LIMIT 1").fetchone():
        conn.execute("UPDATE memories SET updated_at = created_at WHERE updated_at = ''")


_WA_HARDENING_COLUMNS = {
    "oracle_wa_outbound": (("conversation_id", "TEXT NOT NULL DEFAULT ''"), ("source_event_id", "TEXT NOT NULL DEFAULT ''"),
                           ("channel", "TEXT NOT NULL DEFAULT 'whatsapp'"), ("attempt_token", "TEXT NOT NULL DEFAULT ''"),
                           ("sending_started_at", "REAL NOT NULL DEFAULT 0"), ("resolution", "TEXT NOT NULL DEFAULT ''"),
                           ("resolved_at", "REAL NOT NULL DEFAULT 0")),
    "oracle_channel_events": (("attempts", "INTEGER NOT NULL DEFAULT 0"), ("last_error", "TEXT NOT NULL DEFAULT ''"),
                              ("lease_expires", "REAL NOT NULL DEFAULT 0"), ("not_before", "REAL NOT NULL DEFAULT 0"),
                              ("updated_at", "REAL NOT NULL DEFAULT 0"), ("inbound_message_id", "INTEGER NOT NULL DEFAULT 0"),
                              ("claim_token", "TEXT NOT NULL DEFAULT ''")),
    "whatsapp_chats": (("conversation_id", "TEXT NOT NULL DEFAULT ''"), ("source_event_id", "TEXT NOT NULL DEFAULT ''")),
}


def _migrate_whatsapp_hardening(conn) -> None:
    """Additive, idempotent. Legacy rows keep '' for the new identity columns (= unknown account, fail closed)."""
    for table, cols in _WA_HARDENING_COLUMNS.items():
        existing = {row[1] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}
        for name, ddl in cols:
            if name not in existing:
                _add_column(conn, table, name, ddl)
    # PR #29 named the uncertain outbound state 'send_unknown'; it is now 'needs_owner_resolution' (same meaning, owner resolves).
    conn.execute("UPDATE oracle_wa_outbound SET status='needs_owner_resolution' WHERE status='send_unknown'")
    conn.execute("CREATE TABLE IF NOT EXISTS oracle_channel_contacts (transport TEXT NOT NULL, account TEXT NOT NULL, "
                 "peer_id TEXT NOT NULL, name TEXT NOT NULL DEFAULT '', relationship TEXT NOT NULL DEFAULT '', "
                 "notes TEXT NOT NULL DEFAULT '', updated_at REAL NOT NULL DEFAULT 0, PRIMARY KEY(transport, account, peer_id))")
    conn.execute("CREATE TABLE IF NOT EXISTS oracle_writing_corrections (wa_message_id INTEGER PRIMARY KEY, transport TEXT NOT NULL, "
                 "account TEXT NOT NULL, original_text TEXT NOT NULL, learned INTEGER NOT NULL DEFAULT 0, created_at REAL NOT NULL)")
    conn.execute("CREATE TABLE IF NOT EXISTS oracle_proactive_items (id INTEGER PRIMARY KEY AUTOINCREMENT, dedupe_key TEXT NOT NULL UNIQUE, "
                 "kind TEXT NOT NULL, transport TEXT NOT NULL DEFAULT '', account TEXT NOT NULL DEFAULT '', "
                 "conversation_id TEXT NOT NULL DEFAULT '', source_message_id INTEGER NOT NULL DEFAULT 0, "
                 "confidence REAL NOT NULL, priority INTEGER NOT NULL, due_at REAL NOT NULL DEFAULT 0, "
                 "status TEXT NOT NULL DEFAULT 'open', created_at REAL NOT NULL, updated_at REAL NOT NULL, "
                 "notified_at REAL NOT NULL DEFAULT 0)")
    conn.execute("CREATE TABLE IF NOT EXISTS oracle_notifications (id INTEGER PRIMARY KEY AUTOINCREMENT, dedup_key TEXT NOT NULL UNIQUE, "
                 "kind TEXT NOT NULL, title TEXT NOT NULL, body TEXT NOT NULL DEFAULT '', priority INTEGER NOT NULL, "
                 "status TEXT NOT NULL, not_before REAL NOT NULL DEFAULT 0, attempts INTEGER NOT NULL DEFAULT 0, "
                 "attempted_at REAL NOT NULL DEFAULT 0, created_at REAL NOT NULL, updated_at REAL NOT NULL)")
    conn.execute("CREATE TABLE IF NOT EXISTS oracle_speaker_profiles (id TEXT PRIMARY KEY, name TEXT NOT NULL, "
                 "reference_id TEXT NOT NULL DEFAULT '', created_at REAL NOT NULL)")
    conn.execute("CREATE TABLE IF NOT EXISTS oracle_speaker_samples (id TEXT PRIMARY KEY, profile_id TEXT NOT NULL, "
                 "audio BLOB NOT NULL, meta BLOB NOT NULL, created_at REAL NOT NULL)")
    conn.execute("CREATE TABLE IF NOT EXISTS oracle_mcp_tools (server TEXT NOT NULL, tool TEXT NOT NULL, "
                 "effects TEXT NOT NULL, say TEXT NOT NULL, argument TEXT NOT NULL, pin TEXT NOT NULL, "
                 "description TEXT NOT NULL, schema TEXT NOT NULL, version TEXT NOT NULL, activated_at REAL NOT NULL, "
                 "PRIMARY KEY (server, tool))")
    conn.execute("CREATE TABLE IF NOT EXISTS oracle_mcp_calls (server TEXT NOT NULL, tool TEXT NOT NULL, "
                 "status TEXT NOT NULL, ms INTEGER NOT NULL, at REAL NOT NULL)")
    conn.execute("CREATE TABLE IF NOT EXISTS oracle_eval_runs (id INTEGER PRIMARY KEY AUTOINCREMENT, at REAL NOT NULL, "
                 "version TEXT NOT NULL, detail TEXT NOT NULL)")
    have = {r[1] for r in conn.execute("PRAGMA table_info(knowledge_relations)").fetchall()}
    for column, kind in (("status", "TEXT NOT NULL DEFAULT 'confirmed'"), ("confidence", "REAL NOT NULL DEFAULT 1.0"),
                         ("source", "TEXT NOT NULL DEFAULT 'explicit'"), ("valid_from", "TEXT NOT NULL DEFAULT ''"),
                         ("valid_to", "TEXT NOT NULL DEFAULT ''")):
        if have and column not in have:
            _add_column(conn, "knowledge_relations", column, kind)
    have = {r[1] for r in conn.execute("PRAGMA table_info(oracle_agents)").fetchall()}
    for column, kind in (("step_budget", "INTEGER NOT NULL DEFAULT 100"), ("steps_used", "INTEGER NOT NULL DEFAULT 0"),
                         ("time_budget_s", "INTEGER NOT NULL DEFAULT 0"), ("seconds_used", "REAL NOT NULL DEFAULT 0"),
                         ("memory_mb", "INTEGER NOT NULL DEFAULT 0")):
        if have and column not in have:
            _add_column(conn, "oracle_agents", column, kind)
    conn.execute("CREATE TABLE IF NOT EXISTS oracle_identity (id INTEGER PRIMARY KEY AUTOINCREMENT, category TEXT NOT NULL, "
                 "value TEXT NOT NULL, source TEXT NOT NULL, confidence REAL NOT NULL, visibility TEXT NOT NULL, "
                 "enabled INTEGER NOT NULL DEFAULT 1, updated_at REAL NOT NULL, UNIQUE(category, value))")
    conn.execute("CREATE TABLE IF NOT EXISTS oracle_permissions (kind TEXT NOT NULL, subject TEXT NOT NULL, "
                 "resource TEXT NOT NULL, allowed INTEGER NOT NULL, expires_at REAL NOT NULL DEFAULT 0, "
                 "updated_at REAL NOT NULL, PRIMARY KEY(kind, subject, resource))")
    conn.execute("CREATE TABLE IF NOT EXISTS oracle_privacy_log (id INTEGER PRIMARY KEY AUTOINCREMENT, at REAL NOT NULL, "
                 "destination TEXT NOT NULL, mode TEXT NOT NULL, hidden INTEGER NOT NULL, outcome TEXT NOT NULL)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_proactive_open ON oracle_proactive_items(status, priority, created_at)")
    conn.execute("CREATE TABLE IF NOT EXISTS oracle_worker_leases (name TEXT PRIMARY KEY, owner TEXT NOT NULL, "
                 "lease_expires REAL NOT NULL, heartbeat REAL NOT NULL, stats_json TEXT NOT NULL DEFAULT '{}')")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_outbound_status ON oracle_wa_outbound(status, sending_started_at)")
    conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS uq_outbound_source_event ON oracle_wa_outbound(source_event_id) "
                 "WHERE source_event_id <> ''")
    conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS uq_chats_source_event ON whatsapp_chats(source_event_id) "
                 "WHERE source_event_id <> ''")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_chats_conversation ON whatsapp_chats(conversation_id, id)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_channel_events_state ON oracle_channel_events(processing_state, lease_expires)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_outbound_external ON oracle_wa_outbound(transport, account, external_id)")


# --------------------------------------------------------------------------
# whatsapp_chats — ذاكرة المحادثات
# --------------------------------------------------------------------------
def save_chat(sender: str, incoming_message: str, smart_reply: str, conversation_id: str = "",
              source_event_id: str = "", claim: tuple = None) -> int:
    """Save one exchange. With ``source_event_id`` the write is idempotent (a retried event cannot duplicate history)."""
    init_database()
    conn = get_conn()
    sql = ("INSERT OR IGNORE INTO whatsapp_chats(sender, incoming_message, smart_reply, timestamp, conversation_id, source_event_id) "
           "SELECT ?,?,?,?,?,?")
    args = [sender, incoming_message, smart_reply, datetime.now().isoformat(timespec="seconds"), conversation_id, source_event_id]
    if claim is not None:      # (event_id, claim_token): the row is written only while that claim is live, in one statement
        sql += (" WHERE EXISTS(SELECT 1 FROM oracle_channel_events WHERE event_id=? AND claim_token=? AND claim_token<>'' "
                "AND processing_state IN ('claimed','processing') AND lease_expires>?)")
        args += [claim[0], claim[1], datetime.now().timestamp()]
    cur = conn.execute(sql, args)
    conn.commit()
    rid = cur.lastrowid
    conn.close()
    return rid


def get_chat_history(sender: str, limit: int = 6, conversation_id: str = "") -> list:
    """Recent exchanges, oldest first. With ``conversation_id`` only that transport+account conversation is returned
    (legacy rows with no conversation identity are excluded); without it, the legacy sender-only lookup is kept."""
    conn = get_conn()
    if conversation_id:
        rows = conn.execute("SELECT * FROM whatsapp_chats WHERE conversation_id = ? ORDER BY id DESC LIMIT ?",
                            (conversation_id, limit)).fetchall()
    else:
        rows = conn.execute("SELECT * FROM whatsapp_chats WHERE sender = ? ORDER BY id DESC LIMIT ?",
                            (sender, limit)).fetchall()
    conn.close()
    return [dict(r) for r in reversed(rows)]


def list_chats(limit: int = 100) -> list:
    conn = get_conn()
    rows = conn.execute(
        "SELECT * FROM whatsapp_chats ORDER BY id DESC LIMIT ?", (limit,)
    ).fetchall()
    conn.close()
    return [dict(r) for r in rows]


# --------------------------------------------------------------------------
# discovered_scholarships — المنح المكتشفة
# --------------------------------------------------------------------------
def save_scholarship(name: str, url: str, requirements: str = "",
                     source: str = "") -> int:
    """يحفظ منحة مكتشفة (تجاهل المكرر حسب الرابط). يُعيد 1 إذا أُضيفت، 0 إن كانت موجودة."""
    url = (url or "").strip()
    if not url:
        return 0
    init_database()
    conn = get_conn()
    cur = conn.execute(
        "INSERT OR IGNORE INTO discovered_scholarships"
        "(name, url, requirements, source, discovered_at) VALUES(?,?,?,?,?)",
        (name or url, url, requirements or "", source or "",
         datetime.now().isoformat(timespec="seconds")),
    )
    conn.commit()
    n = cur.rowcount
    conn.close()
    return n


def save_scholarships(items: list) -> int:
    """يحفظ قائمة منح. كل عنصر: {name, url, requirements?, source?}. يُعيد عدد المُضاف."""
    added = 0
    for it in items or []:
        added += save_scholarship(
            it.get("name", ""), it.get("url", ""),
            it.get("requirements", ""), it.get("source", ""),
        )
    return added


def list_discovered_scholarships(limit: int = 200) -> list:
    conn = get_conn()
    rows = conn.execute(
        "SELECT name, url, requirements, source, discovered_at "
        "FROM discovered_scholarships ORDER BY id DESC LIMIT ?", (limit,)
    ).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def discovered_count() -> int:
    conn = get_conn()
    n = conn.execute("SELECT COUNT(*) AS c FROM discovered_scholarships").fetchone()["c"]
    conn.close()
    return n


def clear_discovered():
    conn = get_conn()
    conn.execute("DELETE FROM discovered_scholarships")
    conn.commit()
    conn.close()


import json as _json


# --------------------------------------------------------------------------
# schedules — جداول الحركة اليومية (المخطط الصارم)
# --------------------------------------------------------------------------
def save_schedule(day: str, plan: list, goals: list, energy: dict) -> None:
    init_database()
    conn = get_conn()
    conn.execute(
        "INSERT INTO schedules(day, created_at, plan_json, goals_json, energy_json) "
        "VALUES(?,?,?,?,?) ON CONFLICT(day) DO UPDATE SET "
        "created_at=excluded.created_at, plan_json=excluded.plan_json, "
        "goals_json=excluded.goals_json, energy_json=excluded.energy_json",
        (day, datetime.now().isoformat(timespec="seconds"),
         _json.dumps(plan, ensure_ascii=False),
         _json.dumps(goals, ensure_ascii=False),
         _json.dumps(energy, ensure_ascii=False)),
    )
    conn.commit()
    conn.close()


def get_schedule(day: str):
    conn = get_conn()
    row = conn.execute("SELECT * FROM schedules WHERE day = ?", (day,)).fetchone()
    conn.close()
    if not row:
        return None
    return {
        "day": row["day"], "created_at": row["created_at"],
        "plan": _json.loads(row["plan_json"] or "[]"),
        "goals": _json.loads(row["goals_json"] or "[]"),
        "energy": _json.loads(row["energy_json"] or "{}"),
    }


# --------------------------------------------------------------------------
# generated_content — المحتوى المُولَّد
# --------------------------------------------------------------------------
def save_content(content_type: str, topic: str, body: str) -> int:
    init_database()
    conn = get_conn()
    cur = conn.execute(
        "INSERT INTO generated_content(created_at, content_type, topic, body) VALUES(?,?,?,?)",
        (datetime.now().isoformat(timespec="seconds"), content_type, topic, body),
    )
    conn.commit()
    rid = cur.lastrowid
    conn.close()
    return rid


def list_content(limit: int = 50) -> list:
    conn = get_conn()
    rows = conn.execute(
        "SELECT * FROM generated_content ORDER BY id DESC LIMIT ?", (limit,)
    ).fetchall()
    conn.close()
    return [dict(r) for r in rows]


# --------------------------------------------------------------------------
# feature_log — سجل تشغيل الـ50 ميزة
# --------------------------------------------------------------------------
def log_feature(feature_id: int, feature_name: str, status: str, detail: str = "") -> None:
    init_database()
    conn = get_conn()
    conn.execute(
        "INSERT INTO feature_log(ts, feature_id, feature_name, status, detail) VALUES(?,?,?,?,?)",
        (datetime.now().isoformat(timespec="seconds"), feature_id, feature_name,
         status, (detail or "")[:500]),
    )
    conn.commit()
    conn.close()


def list_feature_log(limit: int = 30) -> list:
    conn = get_conn()
    rows = conn.execute(
        "SELECT ts, feature_id, feature_name, status, detail FROM feature_log "
        "ORDER BY id DESC LIMIT ?", (limit,)
    ).fetchall()
    conn.close()
    return [dict(r) for r in rows]


# --------------------------------------------------------------------------
# promises — حافظ الوعود
# --------------------------------------------------------------------------
def add_promise(person: str, promise: str, due: str = "") -> int:
    init_database()
    conn = get_conn()
    cur = conn.execute(
        "INSERT INTO promises(ts, person, promise, due, status) VALUES(?,?,?,?, 'open')",
        (datetime.now().isoformat(timespec="seconds"), person, promise, due),
    )
    conn.commit(); rid = cur.lastrowid; conn.close()
    return rid


def list_promises(limit: int = 100) -> list:
    conn = get_conn()
    rows = conn.execute("SELECT * FROM promises ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def set_promise_status(pid: int, status: str):
    conn = get_conn()
    conn.execute("UPDATE promises SET status = ? WHERE id = ?", (status, pid))
    conn.commit(); conn.close()


# --------------------------------------------------------------------------
# bills + financial_tracker — المال
# --------------------------------------------------------------------------
def add_bill(name: str, amount: float, cycle: str, next_due: str, note: str = "") -> int:
    init_database()
    conn = get_conn()
    cur = conn.execute(
        "INSERT INTO bills(name, amount, cycle, next_due, note, created_at) VALUES(?,?,?,?,?,?)",
        (name, float(amount or 0), cycle, next_due, note,
         datetime.now().isoformat(timespec="seconds")),
    )
    conn.commit(); rid = cur.lastrowid; conn.close()
    return rid


def list_bills(limit: int = 100) -> list:
    conn = get_conn()
    rows = conn.execute("SELECT * FROM bills ORDER BY next_due ASC LIMIT ?", (limit,)).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def add_finance(date: str, type_: str, category: str, amount: float,
                currency: str = "EGP", note: str = "") -> int:
    init_database()
    conn = get_conn()
    cur = conn.execute(
        "INSERT INTO financial_tracker(date, type, category, amount, currency, note) "
        "VALUES(?,?,?,?,?,?)",
        (date or datetime.now().strftime("%Y-%m-%d"), type_, category,
         float(amount or 0), currency, note),
    )
    conn.commit(); rid = cur.lastrowid; conn.close()
    return rid


def list_finance(limit: int = 200) -> list:
    conn = get_conn()
    rows = conn.execute("SELECT * FROM financial_tracker ORDER BY id DESC LIMIT ?",
                        (limit,)).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def finance_summary() -> dict:
    conn = get_conn()
    rows = conn.execute("SELECT type, SUM(amount) AS total FROM financial_tracker "
                        "GROUP BY type").fetchall()
    conn.close()
    out = {"income": 0.0, "expense": 0.0, "subscription": 0.0}
    for r in rows:
        out[r["type"]] = round(r["total"] or 0, 2)
    out["balance"] = round(out["income"] - out["expense"] - out["subscription"], 2)
    return out


# --------------------------------------------------------------------------
# user_wellbeing — الطاقة والمود والتوتر
# --------------------------------------------------------------------------
def add_wellbeing(mood: int, energy: int, stress: int, note: str = "") -> int:
    init_database()
    conn = get_conn()
    cur = conn.execute(
        "INSERT INTO user_wellbeing(date, mood, energy, stress, note) VALUES(?,?,?,?,?)",
        (datetime.now().strftime("%Y-%m-%d %H:%M"), int(mood), int(energy),
         int(stress), note),
    )
    conn.commit(); rid = cur.lastrowid; conn.close()
    return rid


def list_wellbeing(limit: int = 60) -> list:
    conn = get_conn()
    rows = conn.execute("SELECT * FROM user_wellbeing ORDER BY id DESC LIMIT ?",
                        (limit,)).fetchall()
    conn.close()
    return [dict(r) for r in rows]


# --------------------------------------------------------------------------
# password_vault — خزنة كلمات السر
# --------------------------------------------------------------------------
class VaultConfigurationError(RuntimeError):
    """Raised when the external encryption key is missing or invalid."""


class VaultMigrationError(RuntimeError):
    """Raised when an existing vault cannot be safely re-encrypted."""


def _fernet():
    """Build Fernet only from an environment secret, never from the database."""
    try:
        from cryptography.fernet import Fernet
    except ImportError as exc:
        raise VaultConfigurationError(
            "cryptography is required to use the password vault"
        ) from exc

    key = os.environ.get("ORACLE_VAULT_KEY", "").strip()
    if not key:
        return None
    try:
        return Fernet(key.encode("ascii"))
    except (ValueError, UnicodeEncodeError) as exc:
        raise VaultConfigurationError(
            "ORACLE_VAULT_KEY must be a valid Fernet key"
        ) from exc


def _enc(secret: str) -> str:
    fernet = _fernet()
    if fernet is None:
        raise VaultConfigurationError(
            "Set ORACLE_VAULT_KEY before saving passwords; plaintext/Base64 fallback is disabled"
        )
    if not isinstance(secret, str):
        raise TypeError("vault secret must be text")
    return "f:" + fernet.encrypt(secret.encode("utf-8")).decode("ascii")


def _dec(blob: str) -> str:
    if not isinstance(blob, str) or not blob.startswith("f:"):
        return "🔒(تحتاج ترحيلاً إلى مفتاح الخزنة الخارجي)"
    fernet = _fernet()
    if fernet is None:
        return "🔒(اضبط ORACLE_VAULT_KEY لعرض الأسرار)"
    try:
        return fernet.decrypt(blob[2:].encode("ascii")).decode("utf-8")
    except Exception:
        return "🔒(مفتاح الخزنة غير مطابق أو البيانات تالفة)"


def migrate_legacy_vault_key() -> int:
    """Re-encrypt legacy DB-key/Base64 rows with ORACLE_VAULT_KEY, then remove the DB key."""
    fernet = _fernet()
    if fernet is None:
        return 0

    try:
        from cryptography.fernet import Fernet, InvalidToken
    except ImportError as exc:  # pragma: no cover - guarded by _fernet
        raise VaultConfigurationError("cryptography is required") from exc

    init_db()
    conn = get_conn()
    try:
        conn.execute("BEGIN IMMEDIATE")
        key_row = conn.execute(
            "SELECT value FROM settings WHERE key = 'vault_key'"
        ).fetchone()
        legacy_fernet = None
        if key_row is not None:
            try:
                legacy_fernet = Fernet(key_row["value"].encode("ascii"))
            except Exception as exc:
                raise VaultMigrationError(
                    "The legacy vault key is invalid; no records were changed"
                ) from exc

        rows = conn.execute(
            "SELECT id, secret_enc FROM password_vault ORDER BY id"
        ).fetchall()
        migrated = 0
        for row in rows:
            blob = row["secret_enc"] or ""
            try:
                if blob.startswith("f:"):
                    token = blob[2:].encode("ascii")
                    try:
                        plaintext = fernet.decrypt(token)
                    except InvalidToken:
                        if legacy_fernet is None:
                            raise VaultMigrationError(
                                f"Vault record {row['id']} needs its legacy key"
                            )
                        plaintext = legacy_fernet.decrypt(token)
                elif blob.startswith("b:"):
                    import base64
                    plaintext = base64.b64decode(blob[2:].encode("ascii"), validate=True)
                else:
                    raise VaultMigrationError(
                        f"Vault record {row['id']} has an unsupported legacy format"
                    )
                encrypted = "f:" + fernet.encrypt(plaintext).decode("ascii")
            except (InvalidToken, ValueError, UnicodeEncodeError) as exc:
                raise VaultMigrationError(
                    f"Vault record {row['id']} could not be migrated; no records were changed"
                ) from exc

            conn.execute(
                "UPDATE password_vault SET secret_enc = ? WHERE id = ?",
                (encrypted, row["id"]),
            )
            migrated += 1

        conn.execute("DELETE FROM settings WHERE key = 'vault_key'")
        conn.commit()
        return migrated
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def add_vault_entry(label: str, username: str, secret: str) -> int:
    init_database()
    encrypted = _enc(secret)
    conn = get_conn()
    try:
        cur = conn.execute(
            "INSERT INTO password_vault(label, username, secret_enc, created_at) VALUES(?,?,?,?)",
            (label, username, encrypted, datetime.now().isoformat(timespec="seconds")),
        )
        conn.commit()
        return cur.lastrowid
    finally:
        conn.close()


def list_vault(reveal: bool = False) -> list:
    if reveal:
        migrate_legacy_vault_key()
    conn = get_conn()
    try:
        rows = conn.execute("SELECT * FROM password_vault ORDER BY id DESC").fetchall()
        out = []
        for row in rows:
            item = dict(row)
            item["secret"] = _dec(item["secret_enc"]) if reveal else "••••••••"
            item.pop("secret_enc", None)
            out.append(item)
        return out
    finally:
        conn.close()


# --------------------------------------------------------------------------
# ماكينة الدخل — freelance_proposals / digital_sales / affiliate / ad_revenue
# --------------------------------------------------------------------------
def add_proposal(platform, project, skills, price, currency, proposal, status="drafted") -> int:
    init_database()
    conn = get_conn()
    cur = conn.execute(
        "INSERT INTO freelance_proposals(ts, platform, project, skills, price, currency, "
        "proposal, status) VALUES(?,?,?,?,?,?,?,?)",
        (datetime.now().isoformat(timespec="seconds"), platform, project,
         skills, float(price or 0), currency, proposal, status),
    )
    conn.commit(); rid = cur.lastrowid; conn.close()
    return rid


def list_proposals(limit: int = 100) -> list:
    conn = get_conn()
    rows = conn.execute("SELECT * FROM freelance_proposals ORDER BY id DESC LIMIT ?",
                        (limit,)).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def set_proposal_status(pid: int, status: str):
    conn = get_conn()
    conn.execute("UPDATE freelance_proposals SET status = ? WHERE id = ?", (status, pid))
    conn.commit(); conn.close()


def add_digital_product(product, price, currency="USD", link="") -> int:
    init_database()
    conn = get_conn()
    cur = conn.execute(
        "INSERT INTO digital_sales(ts, product, price, currency, buyer, link, status) "
        "VALUES(?,?,?,?,?,?, 'product')",
        (datetime.now().isoformat(timespec="seconds"), product, float(price or 0),
         currency, "", link),
    )
    conn.commit(); rid = cur.lastrowid; conn.close()
    return rid


def record_sale(product, price, currency="USD", buyer="", link="") -> int:
    init_database()
    conn = get_conn()
    cur = conn.execute(
        "INSERT INTO digital_sales(ts, product, price, currency, buyer, link, status) "
        "VALUES(?,?,?,?,?,?, 'sold')",
        (datetime.now().isoformat(timespec="seconds"), product, float(price or 0),
         currency, buyer, link),
    )
    conn.commit(); rid = cur.lastrowid; conn.close()
    return rid


def list_digital_sales(limit: int = 100) -> list:
    conn = get_conn()
    rows = conn.execute("SELECT * FROM digital_sales ORDER BY id DESC LIMIT ?",
                        (limit,)).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def add_affiliate(product, link, clicks=0, est_commission=0.0, currency="USD") -> int:
    init_database()
    conn = get_conn()
    cur = conn.execute(
        "INSERT INTO affiliate_clicks(ts, product, link, clicks, est_commission, currency) "
        "VALUES(?,?,?,?,?,?)",
        (datetime.now().isoformat(timespec="seconds"), product, link,
         int(clicks or 0), float(est_commission or 0), currency),
    )
    conn.commit(); rid = cur.lastrowid; conn.close()
    return rid


def list_affiliate(limit: int = 100) -> list:
    conn = get_conn()
    rows = conn.execute("SELECT * FROM affiliate_clicks ORDER BY id DESC LIMIT ?",
                        (limit,)).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def add_ad_revenue(date, source, amount, currency="USD", views=0) -> int:
    init_database()
    conn = get_conn()
    cur = conn.execute(
        "INSERT INTO ad_revenue(date, source, amount, currency, views) VALUES(?,?,?,?,?)",
        (date or datetime.now().strftime("%Y-%m-%d"), source,
         float(amount or 0), currency, int(views or 0)),
    )
    conn.commit(); rid = cur.lastrowid; conn.close()
    return rid


def list_ad_revenue(limit: int = 100) -> list:
    conn = get_conn()
    rows = conn.execute("SELECT * FROM ad_revenue ORDER BY id DESC LIMIT ?",
                        (limit,)).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def revenue_summary() -> dict:
    """يجمّع مؤشرات الأرباح من كل المصادر. العملات مفصولة USD/EGP."""
    conn = get_conn()
    q = conn.execute
    proposals_total = q("SELECT COUNT(*) c FROM freelance_proposals").fetchone()["c"]
    proposals_sent = q("SELECT COUNT(*) c FROM freelance_proposals "
                       "WHERE status IN ('sent','won')").fetchone()["c"]
    proposals_won = q("SELECT COUNT(*) c FROM freelance_proposals "
                      "WHERE status='won'").fetchone()["c"]
    products = q("SELECT COUNT(*) c FROM digital_sales WHERE status='product'").fetchone()["c"]
    sold = q("SELECT COUNT(*) c FROM digital_sales WHERE status='sold'").fetchone()["c"]

    def _sum(query):
        return {r["currency"] or "USD": round(r["t"] or 0, 2) for r in q(query).fetchall()}

    sales_rev = _sum("SELECT currency, SUM(price) t FROM digital_sales "
                     "WHERE status='sold' GROUP BY currency")
    aff_rev = _sum("SELECT currency, SUM(est_commission) t FROM affiliate_clicks GROUP BY currency")
    ad_rev = _sum("SELECT currency, SUM(amount) t FROM ad_revenue GROUP BY currency")
    clicks = q("SELECT COALESCE(SUM(clicks),0) c FROM affiliate_clicks").fetchone()["c"]
    conn.close()

    def merge(*dicts):
        out = {"USD": 0.0, "EGP": 0.0}
        for d in dicts:
            for k, v in d.items():
                out[k] = round(out.get(k, 0) + v, 2)
        return out

    total = merge(sales_rev, aff_rev, ad_rev)
    leads_funnel = proposals_total + clicks
    conversion = round((sold / leads_funnel * 100), 1) if leads_funnel else 0.0
    return {
        "proposals_total": proposals_total, "proposals_sent": proposals_sent,
        "proposals_won": proposals_won, "products": products, "sold": sold,
        "affiliate_clicks": clicks,
        "sales_revenue": sales_rev, "affiliate_revenue": aff_rev, "ad_revenue": ad_rev,
        "total_revenue": total, "conversion_rate": conversion,
    }


# --------------------------------------------------------------------------
# إمبراطورية الدخل — revenue_streams / affiliate_logs / seo_metrics / freelance_contracts
# --------------------------------------------------------------------------
def add_revenue_stream(stream, amount, currency="USD", note="") -> int:
    init_database()
    conn = get_conn()
    cur = conn.execute(
        "INSERT INTO revenue_streams(ts, stream, amount, currency, note) VALUES(?,?,?,?,?)",
        (datetime.now().isoformat(timespec="seconds"), stream, float(amount or 0),
         currency, note))
    conn.commit(); rid = cur.lastrowid; conn.close()
    return rid


def revenue_by_stream() -> dict:
    conn = get_conn()
    rows = conn.execute("SELECT stream, currency, SUM(amount) t FROM revenue_streams "
                        "GROUP BY stream, currency").fetchall()
    conn.close()
    out = {}
    for r in rows:
        out.setdefault(r["stream"], {})[r["currency"] or "USD"] = round(r["t"] or 0, 2)
    return out


def add_affiliate_log(product, link, clicks=0, conversions=0, revenue=0.0, currency="USD") -> int:
    init_database()
    conn = get_conn()
    cur = conn.execute(
        "INSERT INTO affiliate_logs(ts, product, link, clicks, conversions, revenue, currency) "
        "VALUES(?,?,?,?,?,?,?)",
        (datetime.now().isoformat(timespec="seconds"), product, link, int(clicks or 0),
         int(conversions or 0), float(revenue or 0), currency))
    conn.commit(); rid = cur.lastrowid; conn.close()
    return rid


def list_affiliate_logs(limit: int = 100) -> list:
    conn = get_conn()
    rows = conn.execute("SELECT * FROM affiliate_logs ORDER BY id DESC LIMIT ?",
                        (limit,)).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def add_seo_metric(keyword, cpm, difficulty="", url="", status="idea") -> int:
    init_database()
    conn = get_conn()
    cur = conn.execute(
        "INSERT INTO seo_metrics(ts, keyword, cpm, difficulty, url, status) VALUES(?,?,?,?,?,?)",
        (datetime.now().isoformat(timespec="seconds"), keyword, float(cpm or 0),
         difficulty, url, status))
    conn.commit(); rid = cur.lastrowid; conn.close()
    return rid


def list_seo_metrics(limit: int = 100) -> list:
    conn = get_conn()
    rows = conn.execute("SELECT * FROM seo_metrics ORDER BY id DESC LIMIT ?",
                        (limit,)).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def add_contract(client, project, amount, currency="USD", status="draft", body="") -> int:
    init_database()
    conn = get_conn()
    cur = conn.execute(
        "INSERT INTO freelance_contracts(ts, client, project, amount, currency, status, body) "
        "VALUES(?,?,?,?,?,?,?)",
        (datetime.now().isoformat(timespec="seconds"), client, project,
         float(amount or 0), currency, status, body))
    conn.commit(); rid = cur.lastrowid; conn.close()
    return rid


def list_contracts(limit: int = 100) -> list:
    conn = get_conn()
    rows = conn.execute("SELECT * FROM freelance_contracts ORDER BY id DESC LIMIT ?",
                        (limit,)).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def roi_dashboard() -> dict:
    """عائد كل قطاع مالي (من revenue_streams) لتوجيه التركيز للأعلى ربحاً."""
    by = revenue_by_stream()
    totals = {k: sum(v.values()) for k, v in by.items()}
    best = max(totals, key=totals.get) if totals else None
    return {"by_stream": by, "totals_mixed": totals, "best_stream": best}


# --------------------------------------------------------------------------
# محراب الانضباط — future_milestones / youtube_automation_logs / discipline_matrix
# --------------------------------------------------------------------------
def add_milestone(level, horizon, title, detail="", due="") -> int:
    init_database()
    conn = get_conn()
    cur = conn.execute(
        "INSERT INTO future_milestones(created_at, level, horizon, title, detail, due, status) "
        "VALUES(?,?,?,?,?,?, 'open')",
        (datetime.now().isoformat(timespec="seconds"), level, horizon, title, detail, due))
    conn.commit(); rid = cur.lastrowid; conn.close()
    return rid


def list_milestones(level: str = None, limit: int = 200) -> list:
    conn = get_conn()
    if level:
        rows = conn.execute("SELECT * FROM future_milestones WHERE level = ? ORDER BY id DESC "
                            "LIMIT ?", (level, limit)).fetchall()
    else:
        rows = conn.execute("SELECT * FROM future_milestones ORDER BY id DESC LIMIT ?",
                            (limit,)).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def clear_milestones():
    conn = get_conn()
    conn.execute("DELETE FROM future_milestones")
    conn.commit(); conn.close()


def add_youtube_log(action, video, detail="") -> int:
    init_database()
    conn = get_conn()
    cur = conn.execute(
        "INSERT INTO youtube_automation_logs(ts, action, video, detail) VALUES(?,?,?,?)",
        (datetime.now().isoformat(timespec="seconds"), action, video, (detail or "")[:1000]))
    conn.commit(); rid = cur.lastrowid; conn.close()
    return rid


def list_youtube_logs(limit: int = 50) -> list:
    conn = get_conn()
    rows = conn.execute("SELECT * FROM youtube_automation_logs ORDER BY id DESC LIMIT ?",
                        (limit,)).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def add_discipline(command, status="issued", note="") -> int:
    init_database()
    conn = get_conn()
    cur = conn.execute(
        "INSERT INTO discipline_matrix(date, command, status, note) VALUES(?,?,?,?)",
        (datetime.now().strftime("%Y-%m-%d %H:%M"), command, status, note))
    conn.commit(); rid = cur.lastrowid; conn.close()
    return rid


def list_discipline(limit: int = 50) -> list:
    conn = get_conn()
    rows = conn.execute("SELECT * FROM discipline_matrix ORDER BY id DESC LIMIT ?",
                        (limit,)).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def set_discipline_status(did: int, status: str):
    conn = get_conn()
    conn.execute("UPDATE discipline_matrix SET status = ? WHERE id = ?", (status, did))
    conn.commit(); conn.close()


# --------------------------------------------------------------------------
# 🛑 Panic Button — التدمير الذاتي للسجلات الحساسة
# --------------------------------------------------------------------------
SENSITIVE_TABLES = [
    "whatsapp_chats", "wa_messages", "contacts", "entries", "generated_content",
    "financial_tracker", "bills", "user_wellbeing", "promises", "password_vault",
    "feature_log", "memories", "knowledge_relations", "knowledge_entities",
    "oracle_workflow_steps", "oracle_workflow_runs", "oracle_execution_approvals",
    "oracle_workflow_checkpoints", "oracle_model_events", "wa_processed_messages",
    "oracle_channel_events", "oracle_channel_conversations", "oracle_wa_outbound", "oracle_channel_audit",
    "oracle_voice_samples", "oracle_voice_profiles", "oracle_media", "oracle_channel_contacts",
    "oracle_writing_corrections", "oracle_proactive_items", "oracle_notifications",
    "oracle_speaker_samples", "oracle_speaker_profiles",
    "oracle_mcp_tools", "oracle_mcp_calls", "oracle_eval_runs", "oracle_identity", "oracle_permissions", "oracle_privacy_log",
]


def panic_wipe(tables: list = None) -> dict:
    """Delete only explicitly allowlisted sensitive tables in one transaction."""
    init_database()
    allowed = set(SENSITIVE_TABLES)
    if tables is None:
        targets = list(SENSITIVE_TABLES)
    else:
        if not isinstance(tables, (list, tuple, set)):
            raise TypeError("tables must be a list, tuple, set, or None")
        requested = list(tables)
        invalid = [
            item for item in requested
            if not isinstance(item, str) or item not in allowed
        ]
        if invalid:
            raise ValueError("panic wipe accepts allowlisted table names only")
        targets = list(dict.fromkeys(requested))

    if not targets:
        return {}

    conn = get_conn()
    wiped = {}
    try:
        conn.execute("BEGIN IMMEDIATE")
        for table_name in targets:
            count = conn.execute(
                f"SELECT COUNT(*) AS c FROM {table_name}"
            ).fetchone()["c"]
            conn.execute(f"DELETE FROM {table_name}")
            wiped[table_name] = count
        conn.commit()
        return wiped
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


if __name__ == "__main__":
    init_database()
    print("✅ database.py initialized at:", DB_PATH)
    print("chats:", len(list_chats()), "| scholarships:", discovered_count())
