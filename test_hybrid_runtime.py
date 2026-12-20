from __future__ import annotations

import hashlib
import ipaddress
import os

import pytest

import cloud_control
import web_browser


def test_cloud_control_exposes_only_policy_scoped_mutations():
    assert "local.read_file" in cloud_control.ALLOWED_REMOTE_TOOLS
    assert "local.list_directory" in cloud_control.ALLOWED_REMOTE_TOOLS
    assert "web.navigate" in cloud_control.ALLOWED_REMOTE_TOOLS
    for tool_id in (
        "local.write_file", "local.run_command", "local.open_app",
        "local.get_system_info", "local.list_processes",
        "local.list_applications", "local.get_mac_intelligence_status",
    ):
        assert tool_id in cloud_control.ALLOWED_REMOTE_TOOLS
    assert "local.move_path" in cloud_control.ALLOWED_REMOTE_TOOLS
    for tool_id in ("local.delete_path", "os.exec", "shell"):
        assert tool_id not in cloud_control.ALLOWED_REMOTE_TOOLS


def test_cloud_tokens_are_hashed():
    raw = "a-long-device-token-that-should-not-be-stored"
    assert cloud_control._hash_token(raw) == hashlib.sha256(raw.encode()).hexdigest()
    assert raw not in cloud_control._hash_token(raw)


def test_cloud_payload_size_is_bounded():
    from fastapi import HTTPException

    with pytest.raises(HTTPException) as error:
        cloud_control._json_size({"content": "x" * (cloud_control.MAX_JOB_BYTES + 10)}, 100)
    assert error.value.status_code == 413


def test_browser_rejects_non_http_schemes():
    for value in ("file:///etc/passwd", "javascript:alert(1)", "data:text/html,hello"):
        with pytest.raises(ValueError):
            web_browser._validate_url(value)


def test_browser_rejects_embedded_credentials():
    with pytest.raises(ValueError):
        web_browser._validate_url("https://user:password@example.com")


def test_browser_allows_public_http_url(monkeypatch):
    monkeypatch.setattr(web_browser.socket, "getaddrinfo", lambda *args, **kwargs: [
        (None, None, None, None, ("93.184.216.34", 443))
    ])
    monkeypatch.setenv("ORACLE_BROWSER_ALLOW_PRIVATE_NETWORK", "0")
    assert web_browser._validate_url("https://example.com") == "https://example.com"


def test_browser_rejects_loopback_dns(monkeypatch):
    monkeypatch.setattr(web_browser.socket, "getaddrinfo", lambda *args, **kwargs: [
        (None, None, None, None, ("127.0.0.1", 443))
    ])
    monkeypatch.setenv("ORACLE_BROWSER_ALLOW_PRIVATE_NETWORK", "0")
    with pytest.raises(PermissionError):
        web_browser._validate_url("https://internal.example")



def test_cloud_job_round_trip_and_device_pairing(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    monkeypatch.setenv("ORACLE_CLOUD_DB_PATH", str(tmp_path / "control.db"))
    monkeypatch.setenv("ORACLE_CLOUD_CONTROL_TOKEN", "c" * 48)
    monkeypatch.setenv("ORACLE_CLOUD_ENROLLMENT_TOKEN", "e" * 48)
    cloud_control.init_db()

    with TestClient(cloud_control.app) as client:
        paired = client.post(
            "/v1/devices/pair",
            headers={"X-Enrollment-Token": "e" * 48},
            json={"name": "Test Mac"},
        )
        assert paired.status_code == 200
        device_token = paired.json()["device_token"]
        assert len(device_token) >= 48

        control_headers = {"Authorization": "Bearer " + "c" * 48}
        agent_headers = {"Authorization": "Bearer " + device_token}
        queued = client.post(
            "/v1/jobs",
            headers=control_headers,
            json={
                "tool_id": "local.read_file",
                "input": {"path": "/tmp/example.txt"},
                "task": "Read a test file",
                "idempotency_key": "test-job-001",
            },
        )
        assert queued.status_code == 200
        job_id = queued.json()["job_id"]

        claimed = client.get(
            "/v1/agent/jobs/next",
            headers=agent_headers,
            params={"wait_seconds": 0},
        )
        assert claimed.status_code == 200
        job = claimed.json()
        assert job["job_id"] == job_id
        assert job["input"] == {"path": "/tmp/example.txt"}

        completed = client.post(
            f"/v1/agent/jobs/{job_id}/result",
            headers=agent_headers,
            json={
                "lease_token": job["lease_token"],
                "status": "success",
                "result": {"status": "success", "result": "done"},
            },
        )
        assert completed.status_code == 200
        repeated = client.post(
            f"/v1/agent/jobs/{job_id}/result",
            headers=agent_headers,
            json={
                "lease_token": job["lease_token"],
                "status": "success",
                "result": {"status": "success", "result": "done"},
            },
        )
        assert repeated.status_code == 200
        assert repeated.json()["status"] == "already_recorded"

        final = client.get(f"/v1/jobs/{job_id}", headers=control_headers)
        assert final.status_code == 200
        assert final.json()["status"] == "success"
        assert final.json()["result"]["result"] == "done"


def test_cloud_api_rejects_remote_mutation_until_mac_approval_exchange_exists(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    monkeypatch.setenv("ORACLE_CLOUD_DB_PATH", str(tmp_path / "remote-mutation.db"))
    monkeypatch.setenv("ORACLE_CLOUD_CONTROL_TOKEN", "c" * 48)
    with TestClient(cloud_control.app) as client:
        response = client.post(
            "/v1/jobs",
            headers={"Authorization": "Bearer " + "c" * 48},
            json={
                "tool_id": "local.delete_path",
                "input": {"path": "/tmp/example", "recursive": True},
                "task": "delete one path",
            },
        )
        assert response.status_code == 422


def test_cloud_api_rejects_unknown_remote_tool(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    monkeypatch.setenv("ORACLE_CLOUD_DB_PATH", str(tmp_path / "control.db"))
    monkeypatch.setenv("ORACLE_CLOUD_CONTROL_TOKEN", "c" * 48)
    with TestClient(cloud_control.app) as client:
        response = client.post(
            "/v1/jobs",
            headers={"Authorization": "Bearer " + "c" * 48},
            json={"tool_id": "shell.execute", "input": {"command": "anything"}},
        )
        assert response.status_code == 422



def test_cloud_result_body_expires_after_retention_window(tmp_path, monkeypatch):
    import time

    monkeypatch.setenv("ORACLE_CLOUD_DB_PATH", str(tmp_path / "retention.db"))
    monkeypatch.setenv("ORACLE_CLOUD_RESULT_RETENTION_HOURS", "24")
    monkeypatch.setenv("ORACLE_CLOUD_JOB_RETENTION_DAYS", "7")
    cloud_control.init_db()
    now = time.time()
    with cloud_control._db_connection() as connection:
        connection.execute(
            """INSERT INTO jobs(
                job_id,tool_id,tool_input,task,status,created_at,updated_at,result_json,error
            ) VALUES(?,?,?,?,?,?,?,?,?)""",
            (
                "retention-test",
                "local.read_file",
                '{"path":"/private/notes.txt"}',
                "retention test includes private context",
                "success",
                now - 3600,
                now - 25 * 3600,
                '{"private":"example"}',
                "sensitive remote error",
            ),
        )
    cloud_control.init_db()
    with cloud_control._db_connection() as connection:
        row = connection.execute(
            "SELECT result_json,task,tool_input,error FROM jobs WHERE job_id='retention-test'"
        ).fetchone()
    assert row["result_json"] is None
    assert row["task"] == ""
    assert row["tool_input"] == "{}"
    assert row["error"] is None


def test_cloud_agent_bounds_oversized_tool_output():
    from cloud_agent import _bound_result

    result = _bound_result({"name": "local.read_file", "status": "success", "result": "x" * 100_000})
    assert result.get("truncated") is True
    assert len(__import__("json").dumps(result).encode("utf-8")) < 65_536

def test_expired_mac_job_is_uncertain_and_not_requeued(tmp_path, monkeypatch):
    import time
    from fastapi.testclient import TestClient

    monkeypatch.setenv("ORACLE_CLOUD_DB_PATH", str(tmp_path / "uncertain.db"))
    monkeypatch.setenv("ORACLE_CLOUD_CONTROL_TOKEN", "c" * 48)
    monkeypatch.setenv("ORACLE_CLOUD_ENROLLMENT_TOKEN", "e" * 48)
    cloud_control.init_db()
    lease_token = "late-result-lease-token"
    with TestClient(cloud_control.app) as client:
        paired = client.post(
            "/v1/devices/pair",
            headers={"X-Enrollment-Token": "e" * 48},
            json={"name": "Test Mac"},
        )
        device_token = paired.json()["device_token"]
        device_headers = {"Authorization": "Bearer " + device_token}
        control_headers = {"Authorization": "Bearer " + "c" * 48}
        now = time.time()
        with cloud_control._db_connection() as connection:
            connection.execute(
                """INSERT INTO jobs(
                    job_id,tool_id,tool_input,task,status,created_at,updated_at,
                    device_id,lease_token_hash,lease_expires
                ) VALUES(?,?,?,?,?,?,?,?,?,?)""",
                (
                    "expired-job", "local.run_command", '{"command":["git","status"]}',
                    "test uncertain lease", "leased", now - 700, now - 700,
                    paired.json()["device_id"], cloud_control._hash_token(lease_token), now - 1,
                ),
            )
        next_job = client.get(
            "/v1/agent/jobs/next", headers=device_headers, params={"wait_seconds": 0}
        )
        assert next_job.json() == {"job": None}
        pending = client.get("/v1/jobs/expired-job", headers=control_headers)
        assert pending.json()["status"] == "uncertain"

        settled = client.post(
            "/v1/agent/jobs/expired-job/result",
            headers=device_headers,
            json={
                "lease_token": lease_token,
                "status": "uncertain",
                "result": {"status": "uncertain", "result": "not replayed"},
            },
        )
        assert settled.status_code == 200
        final = client.get("/v1/jobs/expired-job", headers=control_headers)
        assert final.json()["status"] == "uncertain"

