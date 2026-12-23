"""Unified long-term memory for Oracle, layered on the existing ``memories`` + knowledge-graph tables.

Nothing here replaces the old tables: ``memories`` gained additive columns (see
``database._migrate_unified_platform``) and ``memory.py`` / ``knowledge_graph.py`` keep working.

Capabilities
* Hybrid retrieval: BM25 (lexical) + character-trigram cosine (local, dependency-free similarity)
  fused with reciprocal-rank fusion, boosted by knowledge-graph neighbours. This is NOT a neural
  embedding model; ``set_embedder`` lets the owner plug one in (vectors are computed on the fly, not stored).
* Update instead of duplicate: same subject updates in place (old row kept as ``superseded``).
* Contradictions: a differing value for a subject whose current value is *confirmed* is never overwritten;
  both rows become ``conflicted`` until the owner resolves it.
* Certainty: ``confirmed`` (verified execution evidence or owner), ``assumed`` (agent/inferred),
  ``unverified``. Agent claims can never be written as confirmed.
* Privacy: memories are ``private`` by default; nothing is returned for an external provider unless the
  caller states authorization and the memory is marked ``shareable``.
* Provenance + timestamps on every row. Consolidation is non-destructive (originals kept, status changes).
"""
from __future__ import annotations

import json
import math
import re
from collections import Counter
from datetime import datetime
from typing import Any, Callable

import capability_gateway as gateway
import knowledge_graph
import memory as base
import permissions
import privacy
from database import init_database
from db import get_conn

EXTRA_TYPES = frozenset({"project", "decision", "execution_result", "error_solution", "skill",
                         "agent", "workflow", "relationship", "file", "repository"})
CERTAINTY = ("unverified", "assumed", "confirmed")
MAX_CANDIDATES = 2000
_embedder: Callable[[str], list[float]] | None = None


class MemoryRecordError(ValueError):
    pass


def set_embedder(fn: Callable[[str], list[float]] | None) -> None:
    """Optional owner-supplied embedding function used as an additional ranking channel."""
    global _embedder
    _embedder = fn


def _now() -> str:
    return datetime.now().isoformat(timespec="microseconds")


def _type(value: str) -> str:
    if value in base.MEMORY_TYPES or value in EXTRA_TYPES:
        return value
    raise MemoryRecordError("unsupported memory_type")


# ---------------------------------------------------------------------------------------------- write
def remember(scope: str, content: str, *, memory_type: str = "fact", subject: str = "", certainty: str = "unverified",
             source: str = "oracle", sensitivity: str = "private", provenance: dict[str, Any] | None = None,
             task_id: str = "", entities: list[tuple[str, str]] | None = None, agent_id: str = "") -> dict[str, Any]:
    """Store or update a memory. Returns {id, action, conflict}."""
    content, normalized = base._validate_content(content)
    memory_type = _type(memory_type)
    scope = base._validate_identifier(scope, "scope", base.MAX_SCOPE_LENGTH)
    source = base._validate_identifier(source, "source", base.MAX_SOURCE_LENGTH)
    if certainty not in CERTAINTY:
        raise MemoryRecordError("certainty must be unverified, assumed or confirmed")
    if sensitivity not in {"private", "shareable"}:
        raise MemoryRecordError("sensitivity must be private or shareable")
    if agent_id and certainty == "confirmed":
        raise MemoryRecordError("an agent's claim cannot be recorded as confirmed; only verified evidence or the owner can")
    subject_key = " ".join(subject.casefold().split())[:200] if subject else ""
    prov = dict(provenance or {})
    prov.setdefault("source", source)
    if agent_id:
        prov["agent_id"] = agent_id
    if task_id:
        prov["task_id"] = task_id
    names = [n for n, _ in (entities or [])]
    if names:
        prov["entities"] = names[:20]
    now = _now()

    init_database()
    conn = get_conn()
    try:
        conn.execute("BEGIN IMMEDIATE")
        same = conn.execute(
            "SELECT * FROM memories WHERE scope=? AND memory_type=? AND normalized_content=?",
            (scope, memory_type, normalized)).fetchone()
        current = None
        if subject_key:
            current = conn.execute(
                "SELECT * FROM memories WHERE scope=? AND subject_key=? AND status IN ('active','conflicted') "
                "ORDER BY id DESC LIMIT 1", (scope, subject_key)).fetchone()
        action, conflict, mem_id = "created", False, 0
        if same is not None:
            merged = {**json.loads(same["provenance_json"] or "{}"), **prov}
            best = max(CERTAINTY.index(same["certainty"]), CERTAINTY.index(certainty))
            conn.execute("UPDATE memories SET status='active', certainty=?, provenance_json=?, updated_at=?, "
                         "sensitivity=?, task_id=CASE WHEN ?<>'' THEN ? ELSE task_id END WHERE id=?",
                         (CERTAINTY[best], json.dumps(merged), now,
                          "private" if "private" in (same["sensitivity"], sensitivity) else "shareable",
                          task_id, task_id, same["id"]))
            action, mem_id = "refreshed", same["id"]
            if current is not None and current["id"] != same["id"]:
                conn.execute("UPDATE memories SET status='superseded', updated_at=? WHERE id=?", (now, current["id"]))
        else:
            status, supersedes = "active", 0
            if current is not None:
                if current["certainty"] == "confirmed" and certainty != "confirmed":
                    status, conflict = "conflicted", True          # weaker claim never overwrites confirmed fact
                elif current["certainty"] == "confirmed" and certainty == "confirmed":
                    status, conflict = "conflicted", True          # two confirmed values: owner must resolve
                    conn.execute("UPDATE memories SET status='conflicted', updated_at=? WHERE id=?", (now, current["id"]))
                else:
                    supersedes = current["id"]
                    conn.execute("UPDATE memories SET status='superseded', updated_at=? WHERE id=?", (now, current["id"]))
                    action = "updated"
            cur = conn.execute(
                """INSERT INTO memories(content,normalized_content,memory_type,scope,source,created_at,status,certainty,
                   subject_key,sensitivity,provenance_json,task_id,supersedes_id,updated_at)
                   VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (content, normalized, memory_type, scope, source, now, status, certainty, subject_key,
                 sensitivity, json.dumps(prov), task_id, supersedes, now))
            mem_id = int(cur.lastrowid)
            if conflict:
                action = "conflicted"
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
    for name, etype in entities or []:
        try:
            knowledge_graph.add_entity(scope, name, etype or "concept")
        except knowledge_graph.KnowledgeGraphError:
            pass
    return {"id": mem_id, "action": action, "conflict": conflict}


def relate(scope: str, source: tuple[str, str], relation: str, target: tuple[str, str], *, evidence: str = "") -> bool:
    """Link two entities (project -> uses -> tool, error -> solved_by -> solution, ...)."""
    a = knowledge_graph.add_entity(scope, source[0], source[1])
    b = knowledge_graph.add_entity(scope, target[0], target[1])
    return knowledge_graph.link_entities(scope, a.id, b.id, relation, evidence=evidence)


def resolve_conflict(scope: str, keep_id: int) -> int:
    """Owner decision: keep one conflicted memory (becomes confirmed); the others are superseded, not deleted."""
    conn = get_conn()
    try:
        row = conn.execute("SELECT subject_key FROM memories WHERE id=? AND scope=? AND status='conflicted'",
                           (keep_id, scope)).fetchone()
        if row is None or not row["subject_key"]:
            raise MemoryRecordError("no such conflicted memory")
        now = _now()
        conn.execute("UPDATE memories SET status='superseded', updated_at=? WHERE scope=? AND subject_key=? "
                     "AND status IN ('active','conflicted') AND id<>?", (now, scope, row["subject_key"], keep_id))
        conn.execute("UPDATE memories SET status='active', certainty='confirmed', updated_at=? WHERE id=?", (now, keep_id))
        conn.commit()
        return keep_id
    finally:
        conn.close()


def list_conflicts(scope: str) -> list[dict[str, Any]]:
    conn = get_conn()
    try:
        rows = conn.execute("SELECT id, content, subject_key, certainty, created_at FROM memories "
                            "WHERE scope=? AND status='conflicted' ORDER BY subject_key, id", (scope,)).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


# --------------------------------------------------------------------------------- verified outcomes
def record_task_outcome(scope: str, task_id: str, title: str, results: list[dict[str, Any]], *, workflow_id: str = "",
                        agent_id: str = "", skill_id: str = "") -> int:
    """Promote a fully verified durable task to trusted execution knowledge (certainty=confirmed)."""
    final = {r["i"]: r for r in results}
    if not final or not all(r["status"] in {"success", "completed", "active"} for r in final.values()):
        return 0
    tools = ", ".join(sorted({r["tool_id"] for r in final.values()}))
    out = remember(
        scope, f"Verified: task '{title}' completed all {len(final)} steps using {tools}.",
        memory_type="execution_result", subject=f"task:{task_id}", certainty="confirmed",
        source="verified_execution", task_id=task_id,
        provenance={"workflow_id": workflow_id, "agent_id": agent_id, "skill_id": skill_id,
                    "steps": [{"i": r["i"], "tool_id": r["tool_id"], "result_digest": r.get("result_digest", ""),
                               "invocation_id": r.get("invocation_id", "")} for r in final.values()]},
        entities=[(title[:120], "workflow")])
    return out["id"]


def record_agent_claim(scope: str, agent_id: str, claim: str, *, task_id: str = "") -> dict[str, Any]:
    """An agent's statement is stored as an assumption with its provenance, never as a verified fact."""
    return remember(scope, claim, memory_type="fact", certainty="assumed", source=f"agent:{agent_id}"[:255],
                    task_id=task_id, agent_id=agent_id)


def promote(scope: str, memory_id: int, *, evidence_task_id: str) -> bool:
    """Raise a claim to confirmed only if a *completed, verified* durable task is the cited evidence."""
    conn = get_conn()
    try:
        task = conn.execute("SELECT status, results_json, steps_json FROM oracle_tasks WHERE task_id=? AND scope=?",
                            (evidence_task_id, scope)).fetchone()
        if task is None or task["status"] != "completed":
            return False
        last = {r["i"]: r["status"] for r in json.loads(task["results_json"])}
        if len(last) != len(json.loads(task["steps_json"])["steps"]) or any(v not in {"success", "completed", "active"} for v in last.values()):
            return False
        cur = conn.execute("UPDATE memories SET certainty='confirmed', task_id=?, updated_at=? WHERE id=? AND scope=?",
                           (evidence_task_id, _now(), memory_id, scope))
        conn.commit()
        return cur.rowcount == 1
    finally:
        conn.close()


# --------------------------------------------------------------------------------------- retrieval
def _tokens(text: str) -> list[str]:
    return [t.casefold() for t in re.findall(r"[A-Za-z0-9_]{2,}|[\u0600-\u06FF]{2,}", text or "")]


def _trigrams(text: str) -> Counter:
    s = " " + " ".join(_tokens(text)) + " "
    return Counter(s[i:i + 3] for i in range(len(s) - 2))


def _cosine(a: Counter, b: Counter) -> float:
    if not a or not b:
        return 0.0
    dot = sum(v * b.get(k, 0) for k, v in a.items())
    return dot / (math.sqrt(sum(v * v for v in a.values())) * math.sqrt(sum(v * v for v in b.values())) or 1.0)


def _bm25(query: list[str], docs: list[list[str]]) -> list[float]:
    n = len(docs) or 1
    avg = sum(len(d) for d in docs) / n or 1.0
    df = Counter(t for d in docs for t in set(d))
    scores = []
    for d in docs:
        tf, score = Counter(d), 0.0
        for t in set(query):
            if t in tf:
                idf = math.log(1 + (n - df[t] + 0.5) / (df[t] + 0.5))
                score += idf * tf[t] * 2.5 / (tf[t] + 1.5 * (0.25 + 0.75 * len(d) / avg))
        scores.append(score)
    return scores


def recall(scope: str, query: str, *, limit: int = 6, token_budget: int = 1200, external: bool = False,
           external_authorized: bool = False) -> list[dict[str, Any]]:
    """Return only the memories relevant to ``query``, within a token budget.

    ``external=True`` is for text that will leave the machine: it yields nothing unless the owner authorized
    it for this call AND the memory is marked ``shareable``.
    """
    if external and not external_authorized:
        return []
    if not isinstance(query, str) or not query.strip():
        return []
    init_database()
    conn = get_conn()
    try:
        sql = ("SELECT id,content,memory_type,certainty,status,subject_key,sensitivity,provenance_json,created_at,updated_at "
               "FROM memories WHERE scope=? AND status IN ('active','conflicted')")
        if external:
            sql += " AND sensitivity='shareable'"
        rows = conn.execute(sql + " ORDER BY id DESC LIMIT ?", (scope, MAX_CANDIDATES)).fetchall()
    finally:
        conn.close()
    agent = gateway.current_agent() or _req_agent()
    if agent:           # categories the owner took away from this agent
        taken = permissions.blocked("agent", agent)
        rows = [r for r in rows if not ({"*", "memory:*", "memory:" + r["memory_type"]} & taken)]
    if not rows:
        return []
    q_tokens = _tokens(query)
    docs = [_tokens(r["content"] + " " + r["subject_key"]) for r in rows]
    lexical = _bm25(q_tokens, docs)
    qtri = _trigrams(query)
    semantic = [_cosine(qtri, _trigrams(r["content"])) for r in rows]
    if _embedder is not None:
        try:
            qv = _embedder(query)
            semantic = [max(s, _vec_cos(qv, _embedder(r["content"]))) for s, r in zip(semantic, rows)]
        except Exception:
            pass
    graph_names: set[str] = set()
    try:
        for seed in knowledge_graph.search_entities(scope, query, limit=5):
            graph_names.add(seed.name.casefold())
            for nb in knowledge_graph.related_entities(scope, seed.id, depth=1, limit=8):
                graph_names.add(nb.entity.name.casefold())
    except knowledge_graph.KnowledgeGraphError:
        pass

    def ranks(scores: list[float]) -> dict[int, int]:
        order = sorted((i for i, s in enumerate(scores) if s > 0), key=lambda i: -scores[i])
        return {i: pos for pos, i in enumerate(order)}
    r_lex, r_sem = ranks(lexical), ranks(semantic)
    fused: list[tuple[float, int]] = []
    for i, row in enumerate(rows):
        score = sum(1.0 / (60 + r[i]) for r in (r_lex, r_sem) if i in r)
        if score == 0:
            continue
        prov = json.loads(row["provenance_json"] or "{}")
        if graph_names and (graph_names & {str(e).casefold() for e in prov.get("entities", [])}
                            or any(name in row["content"].casefold() for name in graph_names)):
            score *= 1.25
        score *= {"confirmed": 1.15, "assumed": 0.95, "unverified": 0.9}[row["certainty"]]
        fused.append((score, i))
    fused.sort(reverse=True)
    out, used = [], 0
    for score, i in fused[:max(1, min(limit, 50))]:
        row = rows[i]
        cost = max(1, len(row["content"]) // 4)
        if out and used + cost > token_budget:
            break
        used += cost
        out.append({"id": row["id"], "content": row["content"], "memory_type": row["memory_type"],
                    "certainty": row["certainty"], "status": row["status"], "score": round(score, 5),
                    "conflict": row["status"] == "conflicted", "updated_at": row["updated_at"],
                    "provenance": json.loads(row["provenance_json"] or "{}")})
    return out


def _vec_cos(a: list[float], b: list[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b))
    return dot / ((math.sqrt(sum(x * x for x in a)) * math.sqrt(sum(y * y for y in b))) or 1.0)


def context_block(scope: str, query: str, *, external: bool = False, external_authorized: bool = False) -> str:
    """Compact prompt context with explicit certainty labels (assumptions are never presented as facts)."""
    lines = []
    for m in recall(scope, query, external=external, external_authorized=external_authorized):
        tag = {"confirmed": "CONFIRMED", "assumed": "ASSUMPTION", "unverified": "UNVERIFIED"}[m["certainty"]]
        lines.append(f"- [{tag}{' / CONFLICTING' if m['conflict'] else ''}] {m['content']}")
    return "\n".join(lines)


# ----------------------------------------------------------------------------------- consolidation
def consolidate(scope: str, *, min_history: int = 3) -> dict[str, int]:
    """Non-destructive: summarize long superseded histories and merge near-duplicate unverified notes."""
    conn = get_conn()
    summarized = merged = 0
    try:
        groups = conn.execute(
            "SELECT subject_key, COUNT(*) c FROM memories WHERE scope=? AND status='superseded' AND subject_key<>'' "
            "GROUP BY subject_key HAVING c>=?", (scope, min_history)).fetchall()
        for g in groups:
            rows = conn.execute("SELECT id, content FROM memories WHERE scope=? AND subject_key=? AND status='superseded' "
                                "ORDER BY id", (scope, g["subject_key"])).fetchall()
            summary = f"History of '{g['subject_key']}': " + " -> ".join(r["content"][:120] for r in rows)
            conn.commit()
            remember(scope, summary[:3900], memory_type="fact", certainty="assumed", source="consolidation",
                     subject=f"history:{g['subject_key']}")
            conn = get_conn() if conn is None else conn
            conn.execute("UPDATE memories SET status='consolidated', updated_at=? WHERE id IN (%s)" %
                         ",".join("?" * len(rows)), (_now(), *[r["id"] for r in rows]))
            summarized += 1
        rows = conn.execute("SELECT id, content FROM memories WHERE scope=? AND status='active' AND certainty='unverified' "
                            "AND subject_key='' ORDER BY id", (scope,)).fetchall()
        tris = [(r["id"], _trigrams(r["content"])) for r in rows]
        gone: set[int] = set()
        for i, (ida, ta) in enumerate(tris):
            if ida in gone:
                continue
            for idb, tb in tris[i + 1:]:
                if idb not in gone and _cosine(ta, tb) >= 0.92:
                    conn.execute("UPDATE memories SET status='consolidated', updated_at=?, supersedes_id=? WHERE id=?",
                                 (_now(), ida, idb))
                    gone.add(idb)
                    merged += 1
        conn.commit()
    finally:
        conn.close()
    return {"histories_summarized": summarized, "duplicates_merged": merged}


# -------------------------------------------------------------------------------------- gateway tools
def _req_agent() -> str:
    req = gateway.current_request()
    return req.agent_id if req else ""


def _h_recall(payload: dict[str, Any], scope: str) -> dict[str, Any]:
    items = recall(scope, str(payload.get("query", "")), limit=int(payload.get("limit", 6)))
    req = gateway.current_request()
    if req and req.actor in {"orchestrator", "agent"} and not privacy.only_local_models():
        # these results go into the next prompt of a model that may be outside this computer
        fine = base.shareable_ids([m["id"] for m in items]) if privacy.mode() != "local_only" else set()
        items = [m for m in items if m["id"] in fine or privacy.may_send(m["memory_type"], local=False)]
    return {"name": "memory.recall", "status": "success", "result": json.dumps(items, ensure_ascii=False)[:8000]}


def _h_remember(payload: dict[str, Any], scope: str) -> dict[str, Any]:
    agent = _req_agent()
    try:
        out = remember(scope, str(payload.get("content", "")), memory_type=str(payload.get("memory_type", "fact")),
                       subject=str(payload.get("subject", "")),
                       certainty="assumed" if agent else str(payload.get("certainty", "unverified")),
                       source=f"agent:{agent}" if agent else "oracle", agent_id=agent,
                       task_id=str(payload.get("task_id", "")))
    except (MemoryRecordError, base.MemoryValidationError) as exc:
        return {"name": "memory.remember", "status": "error", "result": str(exc)}
    return {"name": "memory.remember", "status": "success", "result": json.dumps(out)}


def _h_forget(payload: dict[str, Any], scope: str) -> dict[str, Any]:
    # Reached only after the gateway consumed a one-time approval bound to this exact memory id.
    mid = payload.get("memory_id")
    if isinstance(mid, bool) or not isinstance(mid, int):
        return {"name": "memory.forget", "status": "error", "result": "memory_id must be an integer"}
    ok = base.delete_memory(mid, scope)
    return {"name": "memory.forget", "status": "success" if ok else "error", "result": "deleted" if ok else "not found"}


gateway.register_tool(gateway.ToolSpec("memory.recall", "memory.read", frozenset({"read"}), _h_recall, "oracle_memory"))
gateway.register_tool(gateway.ToolSpec("memory.remember", "memory.write", frozenset({"write"}), _h_remember, "oracle_memory"))
gateway.register_tool(gateway.ToolSpec("memory.forget", "memory.delete", frozenset({"delete"}), _h_forget, "oracle_memory"))
