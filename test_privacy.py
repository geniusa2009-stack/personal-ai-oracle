"""What may reach an outside model, and the owner's rules. A fake HTTP layer records exactly what would be sent."""
import json
import time

import pytest

import ai_core
import capability_gateway as gw
import database
import db
import llm_provider
import oracle_memory
import permissions
import privacy
import search
import voice_engine
from test_whatsapp_reliability import _isolated  # noqa: F401

OUTSIDE = "https://api.example.com/v1"
SCOPE = "user:privacy"


@pytest.fixture(autouse=True)
def ready(monkeypatch):
    db.init_db()
    database.init_database()
    database.panic_wipe(["oracle_permissions", "oracle_privacy_log", "memories"])
    db.set_setting("privacy_mode", "redacted")
    for name in ("OPENROUTER_API_KEY", "OPENAI_API_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY"):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def wire(monkeypatch):
    sent = []

    class Reply:
        def __init__(self, text):
            self.text = text

        def raise_for_status(self):
            pass

        def json(self):
            return {"choices": [{"message": {"content": self.text}}]}

    def post(url, data=None, **kw):
        body = json.loads(data)
        sent.append(body["messages"])
        return Reply("ok " + body["messages"][-1]["content"])

    monkeypatch.setattr(llm_provider.requests, "post", post)
    return sent


def outside():
    return llm_provider.OpenAICompatibleProvider(name="x", base_url=OUTSIDE, api_key="k", model="m")


def test_identifiers_never_leave_and_come_back_in_the_answer(wire):
    db.upsert_contact("201000000001", "Mariam Adel")
    text = "Email sara@example.com, call +20 100 123 4567, card 4111 1111 1111 1111, tell Mariam Adel. Due 2026-12-23."
    reply = outside().chat([{"role": "user", "content": text}])
    shown = json.dumps(wire[0], ensure_ascii=False)
    for secret in ("sara@example.com", "100 123 4567", "4111", "Mariam"):
        assert secret not in shown
    assert "2026-12-23" in shown and reply == "ok " + text
    assert privacy.recent()[0]["hidden"] == 4 and "sara" not in json.dumps(privacy.recent())


def test_local_only_sends_nothing_and_a_local_model_is_not_limited(wire):
    privacy.set_mode("local_only", owner_authorized=True)
    with pytest.raises(llm_provider.OracleProviderError, match="local only"):
        outside().chat([{"role": "user", "content": "hello"}])
    assert wire == [] and search.web_search("anything") == []
    local = llm_provider.OpenAICompatibleProvider(name="ollama", base_url="http://127.0.0.1:11434/v1", model="m",
                                                  require_api_key=False)
    local.chat([{"role": "user", "content": "a@b.com"}])
    assert wire[0][0]["content"] == "a@b.com"


def test_split_placeholders_are_restored_in_a_stream():
    redaction = privacy.Redaction()
    hidden = redaction.hide("write to a@b.com now")
    parts = [hidden[:12], hidden[12:16], hidden[16:]]
    assert "".join(redaction.restore_stream(parts)) == "write to a@b.com now"


def test_memories_leave_only_when_shareable_or_released(monkeypatch):
    oracle_memory.remember(SCOPE, "falcon budget is secret", memory_type="fact")
    oracle_memory.remember(SCOPE, "falcon website is public", memory_type="fact", sensitivity="shareable")
    ask = [{"role": "user", "content": "tell me about falcon"}]

    def context(**kw):
        return json.dumps(ai_core._messages_with_memory(ask, SCOPE, **kw), ensure_ascii=False)

    assert "secret" in context(local=True)
    assert "secret" not in context(local=False) and "public" in context(local=False)
    permissions.set_rule("external", "models", "fact", True, owner_authorized=True, hours=1)
    assert "secret" not in context(local=False)                        # a release also needs authorized mode
    privacy.set_mode("authorized", owner_authorized=True)
    assert "secret" in context(local=False)
    conn = database.get_conn()
    conn.execute("UPDATE oracle_permissions SET expires_at=?", (time.time() - 1,))
    conn.commit()
    conn.close()
    assert "secret" not in context(local=False)                        # releases end
    privacy.set_mode("local_only", owner_authorized=True)
    assert "public" not in context(local=False)


def test_writing_samples_are_quoted_outside_only_after_release(monkeypatch):
    database.panic_wipe(["oracle_voice_samples", "oracle_voice_profiles"])
    for n in range(3):
        voice_engine.add_sample("owner_manual", f"this is my private sample sentence number {n}", content_type="general")
    monkeypatch.setenv("OPENAI_API_KEY", "k")
    assert "private sample" not in voice_engine.style_context("general")
    privacy.set_mode("authorized", owner_authorized=True)
    permissions.set_rule("external", "models", "writing_style", True, owner_authorized=True)
    assert "private sample" in voice_engine.style_context("general")


def test_owner_rules_only_take_access_away():
    import agent_system
    gw.register_tool(gw.ToolSpec("task.privacy_read", "fs.read", frozenset({"read"}),
                                 lambda p, s: {"status": "success", "result": "ok"}, "t"), scope=SCOPE)
    agent = agent_system.create_agent(SCOPE, "r", "researcher", "read", ["fs.read", "memory.read"])
    oracle_memory.remember(SCOPE, "falcon goal is growth", memory_type="goal")

    def run(**kw):
        return gw.invoke(gw.Request("task.privacy_read", {}, SCOPE, **kw))["status"]

    assert run(agent_id=agent, actor="agent") == "success"
    permissions.set_rule("agent", agent, "fs", False, owner_authorized=True)
    assert run(agent_id=agent, actor="agent") == "blocked" and run() == "success"
    permissions.set_rule("device", "cloud", "*", False, owner_authorized=True)
    assert run(actor="cloud") == "blocked"
    permissions.set_rule("agent", agent, "memory:goal", False, owner_authorized=True)
    with gw.agent_runtime(agent):
        assert oracle_memory.recall(SCOPE, "falcon goal") == []
    assert oracle_memory.recall(SCOPE, "falcon goal")
    with pytest.raises(ValueError):
        permissions.set_rule("external", "models", "fact", True, owner_authorized=False)


def test_more_identifiers_are_hidden_and_come_back():
    red = privacy.Redaction()
    text = "path /Users/somebody/x server 10.1.2.3 password: hunter22 db postgres://u:p4ss@host/db and ٠١٠٠١٢٣٤٥٦٧"
    safe = red.hide(text)
    for secret in ("somebody", "10.1.2.3", "hunter22", "u:p4ss", "٠١٠٠١٢٣٤٥٦٧"):
        assert secret not in safe
    assert red.restore(safe) == text and "127.0.0.1" in privacy.Redaction().hide("127.0.0.1")


def test_tool_output_goes_to_a_local_model_or_nowhere(monkeypatch):
    import ai_core
    import local_models
    monkeypatch.setenv("ORACLE_DEFAULT_PROVIDER", "openai")
    monkeypatch.setattr(local_models, "installed", lambda: [])
    out = ai_core.chat([{"role": "user", "content": "file says: the code is blue"}], private_material=True)
    assert out.startswith("⚠️") and "tool_results" in out
