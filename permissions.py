"""Owner rules about who may use what. One table, read by the gateway, memory retrieval and the privacy policy.

kind "external": what may leave the machine for an outside model. Nothing may, until the owner releases a category.
kinds "agent", "device", "integration": what is taken away from them. They keep what other policy already allows.
A rule here can only narrow access, except an explicit external release, which only the owner can make.
"""
from __future__ import annotations

import sqlite3
import time

from db import get_conn

KINDS = ("external", "agent", "device", "integration")
CATEGORIES = ("fact", "preference", "goal", "project", "decision", "execution_result", "error_solution", "skill",
              "agent", "workflow", "relationship", "file", "repository", "graph", "writing_style", "conversations",
              "journal", "tool_results")
MODELS = "models"              # the one "external" subject: outside AI services


class PermissionError_(ValueError):
    pass


def _rows(sql: str, args: tuple) -> list:
    conn = get_conn()
    try:
        return conn.execute(sql, args).fetchall()
    except sqlite3.OperationalError as exc:
        if "no such table" in str(exc):
            return []                    # no rule was ever written
        raise
    finally:
        conn.close()


def released(category: str) -> bool:
    """May this category be sent to an outside model now?"""
    return any(r["allowed"] for r in _rows(
        "SELECT allowed FROM oracle_permissions WHERE kind='external' AND subject=? AND resource=? "
        "AND (expires_at=0 OR expires_at>?)", (MODELS, category, time.time())))


def blocked(kind: str, subject: str) -> set[str]:
    return {r["resource"] for r in _rows(
        "SELECT resource FROM oracle_permissions WHERE kind=? AND subject=? AND allowed=0 "
        "AND (expires_at=0 OR expires_at>?)", (kind, subject, time.time()))}


def covers(rules: set[str], capability: str) -> bool:
    """"*", the exact name, or its family ("fs" or "fs.*" covers "fs.write")."""
    family = capability.split(".")[0]
    return bool(rules & {"*", capability, family, family + ".*"})


def set_rule(kind: str, subject: str, resource: str, allowed: bool, *, owner_authorized: bool,
             hours: float = 0) -> None:
    if owner_authorized is not True:
        raise PermissionError_("only the owner changes permissions")
    if kind not in KINDS:
        raise PermissionError_("unknown kind of rule")
    subject, resource = subject.strip(), resource.strip()
    if not 0 < len(subject) <= 200 or not 0 < len(resource) <= 100:
        raise PermissionError_("a rule needs a subject and a resource")
    if kind == "external" and (subject != MODELS or resource not in CATEGORIES):
        raise PermissionError_("only a known category can be released to outside models")
    if not 0 <= hours <= 24 * 365:
        raise PermissionError_("hours must be between 0 (no end) and a year")
    import database
    database.init_database()
    conn = get_conn()
    try:
        conn.execute("INSERT OR REPLACE INTO oracle_permissions(kind,subject,resource,allowed,expires_at,updated_at) "
                     "VALUES(?,?,?,?,?,?)", (kind, subject, resource, int(bool(allowed)),
                                             time.time() + hours * 3600 if hours else 0, time.time()))
        conn.commit()
    finally:
        conn.close()
    import capability_gateway
    capability_gateway.record_policy_change("user:oracle-owner", "permission_rule", f"{kind}:{subject}",
                                            {"resource": resource, "allowed": bool(allowed), "hours": hours},
                                            actor="owner")


def remove_rule(kind: str, subject: str, resource: str, *, owner_authorized: bool) -> bool:
    if owner_authorized is not True:
        raise PermissionError_("only the owner changes permissions")
    conn = get_conn()
    try:
        done = conn.execute("DELETE FROM oracle_permissions WHERE kind=? AND subject=? AND resource=?",
                            (kind, subject, resource)).rowcount == 1
        conn.commit()
    finally:
        conn.close()
    if done:
        import capability_gateway
        capability_gateway.record_policy_change("user:oracle-owner", "permission_rule_removed", f"{kind}:{subject}",
                                                {"resource": resource}, actor="owner")
    return done


def rules() -> list[dict]:
    return [dict(r) for r in _rows("SELECT kind,subject,resource,allowed,expires_at FROM oracle_permissions "
                                   "ORDER BY kind,subject,resource", ())]
