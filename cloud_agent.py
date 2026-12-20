"""Outbound-polling Mac agent that connects the private cloud to local tools."""

from __future__ import annotations

import json
import os
import signal
import sys
import threading
import time
from pathlib import Path
from typing import Any

import requests

from local_config import load_local_environment

REMOTE_TOOLS = {
    "local.list_directory",
    "local.read_file",
    "local.write_file",
    "local.move_path",
    "local.find_files",
    "local.run_command",
    "local.open_app",
    "local.get_system_info",
    "local.list_processes",
    "local.list_applications",
    "local.get_mac_intelligence_status",
    "screen.inspect",
    "screen.status",
    "screen.click",
    "screen.type_text",
    "screen.scroll",
    "desktop.status",
    "desktop.observe",
    "desktop.act",
    "web.search",
    "web.navigate",
    "web.extract",
    "web.links",
    "web.open_browser",
}
STOPPING = False


def _on_signal(_signum, _frame) -> None:
    global STOPPING
    STOPPING = True


def _base_url() -> str:
    value = os.environ.get("ORACLE_CLOUD_API_URL", "").strip().rstrip("/")
    if not value:
        raise RuntimeError("ORACLE_CLOUD_API_URL is required to run the cloud-connected Mac agent.")
    if not value.startswith("https://") and not value.startswith(
        ("http://127.0.0.1", "http://localhost")
    ):
        raise RuntimeError("The Mac agent requires HTTPS for non-local cloud endpoints.")
    return value


def _device_token_path() -> Path:
    return Path(
        os.environ.get(
            "ORACLE_DEVICE_TOKEN_FILE",
            str(Path.home() / ".personal_ai_oracle" / "device-token.json"),
        )
    ).expanduser()


def _pair_if_needed(base_url: str, session: requests.Session) -> str:
    token = os.environ.get("ORACLE_DEVICE_TOKEN", "").strip()
    if token:
        return token
    path = _device_token_path()
    if path.exists():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            token = data.get("device_token", "")
            if isinstance(token, str) and len(token) > 30:
                return token
        except (OSError, ValueError):
            pass

    enrollment = os.environ.get("ORACLE_CLOUD_ENROLLMENT_TOKEN", "")
    if len(enrollment) < 32:
        raise RuntimeError(
            "Pair this Mac once by setting ORACLE_CLOUD_ENROLLMENT_TOKEN, or provide "
            "ORACLE_DEVICE_TOKEN from the private cloud pairing response."
        )
    response = session.post(
        f"{base_url}/v1/devices/pair",
        headers={"X-Enrollment-Token": enrollment},
        json={"name": os.environ.get("ORACLE_DEVICE_NAME", "Personal MacBook")},
        timeout=(10, 30),
    )
    response.raise_for_status()
    data = response.json()
    token = data.get("device_token")
    if not isinstance(token, str) or len(token) < 30:
        raise RuntimeError("Cloud API returned an invalid device token.")
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps({"device_token": token}), encoding="utf-8")
    os.chmod(temporary, 0o600)
    temporary.replace(path)
    return token


def _execute(job: dict[str, Any]) -> dict[str, Any]:
    tool_id = job.get("tool_id")
    if tool_id not in REMOTE_TOOLS:
        return {"name": str(tool_id), "status": "blocked", "result": "Tool is not in the Mac agent allowlist."}
    payload = job.get("input")
    if not isinstance(payload, dict):
        return {"name": tool_id, "status": "error", "result": "Invalid remote tool payload."}

    import capability_gateway
    scope = os.environ.get("ORACLE_MEMORY_SCOPE") or os.environ.get("ORACLE_WORKFLOW_SCOPE") or "user:oracle-owner"
    # One gateway for cloud jobs: Mac-local policy (authorize_remote_action), deletion approval and the audit
    # chain all happen inside it; desktop.* additionally passes desktop_router's gate and exclusive lease.
    result = capability_gateway.invoke(capability_gateway.Request(tool_id, payload, scope, actor="cloud"))
    if result.get("decision") == capability_gateway.DENY and result.get("status") == "blocked":
        result["result"] = "Mac-local policy blocked this remote action: " + str(result.get("reason", "not_allowed"))
    return result


def _heartbeat_loop(base_url: str, token: str, stop_event: threading.Event) -> None:
    """Keep the device presence fresh while a long local tool is executing."""
    with requests.Session() as heartbeat_session:
        heartbeat_session.headers.update({
            "Authorization": f"Bearer {token}",
            "User-Agent": "PersonalAIOracle-MacAgent/1.0",
        })
        while not stop_event.wait(20):
            try:
                heartbeat_session.post(
                    f"{base_url}/v1/agent/heartbeat",
                    timeout=(5, 10),
                ).raise_for_status()
            except requests.RequestException:
                # The main worker loop owns reconnect/backoff and reports connection failures.
                continue


def _bound_result(result: dict[str, Any], maximum_bytes: int = 50_000) -> dict[str, Any]:
    """Keep cloud result uploads below the API limit and avoid giant page/file payloads."""
    try:
        encoded = json.dumps(result, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    except (TypeError, ValueError):
        return {"name": str(result.get("name", "remote-tool")), "status": "error", "result": "Tool returned a non-serializable result."}
    if len(encoded) <= maximum_bytes:
        return result
    bounded = dict(result)
    value = bounded.get("result")
    if isinstance(value, str):
        bounded["result"] = value[:40_000] + "\\n[Output truncated before cloud upload.]"
    elif isinstance(value, dict):
        reduced = dict(value)
        if isinstance(reduced.get("text"), str):
            reduced["text"] = reduced["text"][:40_000] + "\\n[Output truncated before cloud upload.]"
        else:
            reduced = {"summary": str(value)[:40_000], "truncated": True}
        bounded["result"] = reduced
    else:
        bounded["result"] = "Output was too large and has been truncated."
    bounded["truncated"] = True
    try:
        bounded_size = len(json.dumps(bounded, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
    except (TypeError, ValueError):
        bounded_size = maximum_bytes + 1
    if bounded_size > maximum_bytes:
        return {
            "name": str(result.get("name", "remote-tool")),
            "status": str(result.get("status", "error")),
            "result": "Output exceeded the safe cloud-upload limit and was truncated.",
            "truncated": True,
        }
    return bounded


def _outbox_path() -> Path:
    return Path.home() / ".personal_ai_oracle" / "execution-outbox.json"

def _read_outbox() -> dict[str, Any]:
    path = _outbox_path()
    if not path.exists():
        return {}
    if path.is_symlink() or path.stat().st_size > 5 * 1024 * 1024:
        raise RuntimeError("Execution outbox is unsafe or exceeds its size limit.")
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise RuntimeError("Execution outbox cannot be read; refusing to replay jobs.") from exc
    if not isinstance(value, dict):
        raise RuntimeError("Execution outbox has an invalid format; refusing to replay jobs.")
    return value

def _write_outbox(value: dict[str, Any]) -> None:
    path = _outbox_path()
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(path.parent, 0o700)
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    os.chmod(temporary, 0o600)
    with temporary.open("rb") as stream:
        os.fsync(stream.fileno())
    temporary.replace(path)
    os.chmod(path, 0o600)

def _begin_outbox_job(job_id: str, lease_token: str) -> None:
    outbox = _read_outbox()
    outbox.setdefault(job_id, {"state": "started", "lease_token": lease_token, "started_at": time.time()})
    _write_outbox(outbox)

def _finish_outbox_job(job_id: str, result: dict[str, Any]) -> None:
    outbox = _read_outbox()
    entry = outbox.get(job_id, {})
    entry.update({"state": "done", "result": result, "finished_at": time.time()})
    outbox[job_id] = entry
    _write_outbox(outbox)

def _remove_outbox_job(job_id: str) -> None:
    outbox = _read_outbox()
    if job_id in outbox:
        outbox.pop(job_id, None)
        _write_outbox(outbox)


def _flush_outbox(session: requests.Session, base_url: str) -> None:
    outbox = _read_outbox()
    for job_id, entry in list(outbox.items()):
        if not isinstance(entry, dict):
            continue
        if entry.get("state") == "started":
            result = {"name": "remote-job", "status": "uncertain", "result": "The Mac agent restarted after recording the job start. The action was not replayed because its outcome is unknown."}
            entry.update({"state": "done", "result": result, "finished_at": time.time()})
            outbox[job_id] = entry
            _write_outbox(outbox)
        if entry.get("state") != "done" or not isinstance(entry.get("lease_token"), str):
            continue
        result = entry.get("result")
        if not isinstance(result, dict):
            continue
        status = result.get("status", "error")
        if status == "awaiting_approval":
            status = "blocked"   # approval is decided on the Mac; the job is re-dispatched afterwards
        elif status == "unverified":
            status = "success"
        if status not in {"success", "error", "blocked", "uncertain"}:
            status = "error"
        try:
            response = session.post(
                f"{base_url}/v1/agent/jobs/{job_id}/result",
                json={"lease_token": entry["lease_token"], "status": status, "result": result},
                timeout=(10, 30),
            )
            response.raise_for_status()
        except requests.RequestException:
            continue
        outbox.pop(job_id, None)
        _write_outbox(outbox)

def run_forever() -> int:
    global STOPPING
    load_local_environment()
    base_url = _base_url()
    session = requests.Session()
    session.headers.update({"User-Agent": "PersonalAIOracle-MacAgent/1.0"})
    session.verify = True
    token = _pair_if_needed(base_url, session)
    session.headers.update({"Authorization": f"Bearer {token}"})
    heartbeat_stop = threading.Event()
    heartbeat_thread = threading.Thread(
        target=_heartbeat_loop,
        args=(base_url, token, heartbeat_stop),
        name="oracle-cloud-heartbeat",
        daemon=True,
    )
    heartbeat_thread.start()
    print("[Oracle Mac Agent] Connected to private cloud control plane.", flush=True)

    while not STOPPING:
        try:
            session.post(f"{base_url}/v1/agent/heartbeat", timeout=(10, 20)).raise_for_status()
            _flush_outbox(session, base_url)
            response = session.get(
                f"{base_url}/v1/agent/jobs/next",
                params={"wait_seconds": 20},
                timeout=(10, 35),
            )
            response.raise_for_status()
            job = response.json()
            if not job.get("job_id"):
                continue
            lease_token = job.get("lease_token")
            job_id = str(job["job_id"])
            outbox = _read_outbox()
            existing = outbox.get(job_id)
            if isinstance(existing, dict) and existing.get("state") == "done":
                result = existing.get("result")
                if not isinstance(result, dict):
                    result = {"name": str(job.get("tool_id")), "status": "uncertain", "result": "Saved execution result is invalid; refusing to replay."}
            elif isinstance(existing, dict) and existing.get("state") == "started":
                result = {"name": str(job.get("tool_id")), "status": "uncertain", "result": "A previous execution attempt started but did not durably record its result. Oracle will not replay it automatically."}
                _finish_outbox_job(job_id, result)
            else:
                _begin_outbox_job(job_id, str(lease_token or ""))
                result = _bound_result(_execute(job))
                _finish_outbox_job(job_id, result)
            status = result.get("status", "error")
            if status not in {"success", "error", "blocked", "uncertain"}:
                status = "error"
            session.post(
                f"{base_url}/v1/agent/jobs/{job_id}/result",
                json={
                    "lease_token": lease_token,
                    "status": status,
                    "result": result,
                },
                timeout=(10, 30),
            ).raise_for_status()
            _remove_outbox_job(job_id)
        except requests.RequestException as exc:
            print(f"[Oracle Mac Agent] Cloud connection error: {type(exc).__name__}", file=sys.stderr, flush=True)
            time.sleep(5)
        except Exception as exc:
            print(f"[Oracle Mac Agent] Agent loop error: {type(exc).__name__}: {str(exc)[:300]}", file=sys.stderr, flush=True)
            time.sleep(3)
    heartbeat_stop.set()
    heartbeat_thread.join(timeout=2)
    session.close()
    return 0


if __name__ == "__main__":
    signal.signal(signal.SIGTERM, _on_signal)
    signal.signal(signal.SIGINT, _on_signal)
    raise SystemExit(run_forever())
