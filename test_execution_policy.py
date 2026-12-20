import json

import db
import execution_policy


def _database(monkeypatch, tmp_path):
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "execution-policy.db"))


def test_read_only_tools_are_allowed_without_approval(monkeypatch, tmp_path):
    _database(monkeypatch, tmp_path)
    result = execution_policy.authorize_action(
        "local.read_file", {"path": "/tmp/readme.txt"}, scope="owner-a"
    )
    assert result == {"allowed": True, "reason": "read_only"}
    assert execution_policy.list_approvals("owner-a") == []


def test_mac_diagnostic_tools_are_read_only_without_approval(monkeypatch, tmp_path):
    _database(monkeypatch, tmp_path)
    for tool_id in (
        "local.get_system_info", "local.list_processes",
        "local.list_applications", "local.get_mac_intelligence_status",
    ):
        result = execution_policy.authorize_action(tool_id, {}, scope="owner-a")
        assert result == {"allowed": True, "reason": "read_only"}
    assert execution_policy.list_approvals("owner-a") == []


def test_mutation_requires_exact_one_time_owner_approval(monkeypatch, tmp_path):
    _database(monkeypatch, tmp_path)
    payload = {"path": "/tmp/note.txt", "content": "private content"}
    pending = execution_policy.authorize_action("local.write_file", payload, scope="owner-a")
    assert pending["allowed"] is False
    assert pending["reason"] == "human_approval_required"
    assert pending["preview"]["content_included"] is False
    assert "private content" not in json.dumps(pending["preview"])

    assert execution_policy.decide_approval(
        pending["approval_id"], scope="owner-a", approve=True
    ) is True
    consumed = execution_policy.authorize_action("local.write_file", payload, scope="owner-a")
    assert consumed["allowed"] is True
    assert consumed["reason"] == "one_time_approval"

    second_use = execution_policy.authorize_action("local.write_file", payload, scope="owner-a")
    assert second_use["allowed"] is False
    assert second_use["approval_id"] != pending["approval_id"]


def test_approval_is_scope_and_payload_bound(monkeypatch, tmp_path):
    _database(monkeypatch, tmp_path)
    payload = {"path": "/tmp/a.txt", "content": "A"}
    pending = execution_policy.authorize_action("local.write_file", payload, scope="owner-a")
    assert execution_policy.decide_approval(
        pending["approval_id"], scope="owner-b", approve=True
    ) is False
    assert execution_policy.decide_approval(
        pending["approval_id"], scope="owner-a", approve=True
    ) is True

    altered = execution_policy.authorize_action(
        "local.write_file", {"path": "/tmp/b.txt", "content": "A"}, scope="owner-a"
    )
    assert altered["allowed"] is False
    assert altered["approval_id"] != pending["approval_id"]
    original = execution_policy.authorize_action("local.write_file", payload, scope="owner-a")
    assert original["allowed"] is True


def test_unknown_local_tool_fails_closed(monkeypatch, tmp_path):
    _database(monkeypatch, tmp_path)
    result = execution_policy.authorize_action(
        "local.unknown_power", {}, scope="owner-a"
    )
    assert result["allowed"] is False
    assert result["reason"] == "unknown_local_tool"
    assert execution_policy.list_approvals("owner-a") == []


def test_command_preview_redacts_authorization_header(monkeypatch, tmp_path):
    _database(monkeypatch, tmp_path)
    payload = {
        "command": ["curl", "-H", "Authorization", "Bearer super-secret-token-value"],
    }
    result = execution_policy.authorize_action(
        "local.run_command", payload, scope="owner-a"
    )
    preview = json.dumps(result["preview"])
    assert "super-secret-token-value" not in preview
    assert "[REDACTED]" in preview

def test_detected_delete_commands_require_approval_even_in_owner_full_access(monkeypatch, tmp_path):
    import mac_intelligence

    _database(monkeypatch, tmp_path)
    policy_path = tmp_path / "mac_intelligence.json"
    policy_path.write_text(
        json.dumps({"version": 1, "owner_full_access": True}),
        encoding="utf-8",
    )
    monkeypatch.setenv("ORACLE_MAC_INTELLIGENCE_POLICY_FILE", str(policy_path))
    payload = {"command": ["rm", "-rf", "/tmp/oracle-test"]}
    pending = execution_policy.authorize_action(
        "local.run_command", payload, scope="owner-a"
    )
    assert pending["allowed"] is False
    assert pending["reason"] == "human_approval_required"
    assert pending["preview"]["operation"] == "run_command"
    assert execution_policy.decide_approval(
        pending["approval_id"], scope="owner-a", approve=True
    ) is True
    assert execution_policy.authorize_action(
        "local.run_command", payload, scope="owner-a"
    )["reason"] == "one_time_approval"
