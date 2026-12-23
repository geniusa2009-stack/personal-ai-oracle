"""Control Center routes for the knowledge graph and the identity engine. Every change is the owner's."""
from __future__ import annotations

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, ConfigDict, Field

import identity
import knowledge_graph as graph
import oracle_contracts as contracts


class Entity(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    name: str = Field(max_length=180)
    type: str = Field(max_length=20)


class Relation(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    source: int
    target: int
    relation: str = Field(max_length=64)
    valid_from: str = Field(default="", max_length=10)


class GraphAction(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    action: str = Field(max_length=20)
    id: int = 0


class Attribute(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    category: str = Field(max_length=30)
    value: str = Field(max_length=500)
    visibility: str = Field(default="local", max_length=10)


class Change(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    id: int
    value: str | None = Field(default=None, max_length=500)
    visibility: str | None = Field(default=None, max_length=10)
    enabled: bool | None = None
    delete: bool = False


def safely(work):
    try:
        return work()
    except (graph.KnowledgeGraphError, identity.IdentityError) as exc:
        raise HTTPException(409, str(exc))


def register(app: FastAPI, guards: list) -> None:
    @app.get("/api/graph", dependencies=guards)
    def overview():
        scope = contracts.owner_scope()
        return {**graph.export(scope), "conflicts": graph.conflicts(scope), "types": sorted(graph.ENTITY_TYPES)}

    @app.post("/api/graph/entity", dependencies=guards)
    def entity(body: Entity):
        safely(lambda: graph.add_entity(contracts.owner_scope(), body.name, body.type))
        return {"ok": True}

    @app.post("/api/graph/relation", dependencies=guards)
    def relation(body: Relation):
        safely(lambda: graph.link_entities(contracts.owner_scope(), body.source, body.target, body.relation,
                                           valid_from=body.valid_from, source="owner"))
        return {"ok": True}

    @app.post("/api/graph/action", dependencies=guards)
    def action(body: GraphAction):
        scope = contracts.owner_scope()
        work = {
            "discover": lambda: graph.discover(scope),
            "confirm": lambda: graph.decide(scope, body.id, "confirmed"),
            "reject": lambda: graph.decide(scope, body.id, "rejected"),
            "end": lambda: graph.end_relation(scope, body.id),
            "delete_relation": lambda: graph.delete_relation(scope, body.id),
            "delete_entity": lambda: graph.delete_entity(scope, body.id),
            "forget_stale": lambda: graph.forget_stale(scope, body.id),
        }.get(body.action)
        if work is None:
            raise HTTPException(409, "unknown action")
        return {"result": safely(work)}

    @app.get("/api/identity", dependencies=guards)
    def who():
        return {"attributes": identity.attributes(), "categories": identity.CATEGORIES,
                "shared": identity.context(external=True)}

    @app.post("/api/identity/add", dependencies=guards)
    def add(body: Attribute):
        safely(lambda: identity.add(body.category, body.value, visibility=body.visibility, owner_authorized=True))
        return {"ok": True}

    @app.post("/api/identity/change", dependencies=guards)
    def change(body: Change):
        safely(lambda: identity.delete(body.id) if body.delete else identity.change(
            body.id, value=body.value, visibility=body.visibility, enabled=body.enabled, owner_authorized=True))
        return {"ok": True}

    @app.post("/api/identity/suggest", dependencies=guards)
    def suggest():
        return {"added": identity.suggest()}
