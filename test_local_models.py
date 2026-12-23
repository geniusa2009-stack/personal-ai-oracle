"""The local model path without a model: short tool list, schema, fallback, budgets and team boundaries."""
import json

import pytest

import agent_system
import ai_core
import database
import db
import local_models
import planning_tools
import team
from llm_provider import OracleProviderError
from test_whatsapp_reliability import _isolated  # noqa: F401

SCOPE = "user:local"


@pytest.fixture(autouse=True)
def ready():
    db.init_db()
    database.init_database()


def test_the_short_list_is_small_and_keeps_the_tool_the_words_ask_for():
    import agent_orchestrator
    tools = agent_orchestrator.available_tools()
    picked = [t["tool_id"] for t in planning_tools.shortlist("امسح الملف /tmp/a", tools)]
    assert "local.delete_path" in picked and len(picked) <= 12
    schema = planning_tools.plan_schema(planning_tools.shortlist("read a file", tools))["json_schema"]["schema"]
    assert all("const" in c["properties"]["tool_id"] for c in schema["properties"]["steps"]["items"]["anyOf"])


def test_fallback_reads_only_what_exists(tmp_path):
    (tmp_path / "a.txt").write_text("x")
    assert planning_tools.fallback(f"what is in {tmp_path}/a.txt?") == (
        "local.read_file", json.dumps({"path": str(tmp_path / "a.txt")}))
    assert planning_tools.fallback("see https://example.com/x and /no/such/file") is None


def test_a_model_over_the_agents_memory_budget_is_refused(monkeypatch):
    monkeypatch.setattr(local_models, "installed", lambda: [{"name": "big", "mb": 9000}])
    monkeypatch.setattr(local_models, "loaded", lambda: ["big"])
    with local_models.budget(2000), pytest.raises(OracleProviderError, match="budget"):
        local_models.make_room("big")
    local_models.make_room("big")


def test_the_owner_model_choice_applies_and_the_environment_wins(monkeypatch):
    monkeypatch.delenv("ORACLE_DEFAULT_PROVIDER", raising=False)
    db.set_setting("model_provider", "ollama")
    assert ai_core.default_provider_name() == "ollama"
    monkeypatch.setenv("ORACLE_DEFAULT_PROVIDER", "openai")
    assert ai_core.default_provider_name() == "openai"


def test_automatic_specialists_only_read():
    agent_id, how = team.select(SCOPE, "look at a file", "fs.read")
    assert "new read-only" in how and agent_system.get_agent(SCOPE, agent_id)["capabilities"] == ["fs.read"]
    assert team.select(SCOPE, "again", "fs.read")[0] == agent_id
    with pytest.raises(agent_system.AgentError, match="create one"):
        team.select(SCOPE, "change a file", "fs.write")


def test_an_agent_out_of_time_is_not_chosen():
    first, _ = team.select(SCOPE, "look", "fs.read")
    agent_system.set_limits(SCOPE, first, time_budget_s=1)
    agent_system.spend_time(SCOPE, first, 2)
    assert agent_system.out_of_time(SCOPE, first) and team.select(SCOPE, "look", "fs.read")[0] != first
