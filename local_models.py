"""Local language models through Ollama, sized for an 8 GB Mac.

One model is held at a time, with a small context and a short idle time. Before a model is loaded, the other large
models Oracle holds (speech) are asked to leave; before speech loads, the language model is. Nothing is loaded when
macOS reports critical memory pressure. Every setting can be changed for a bigger machine or a stronger model.
"""
from __future__ import annotations

import contextlib
import contextvars
import json
import os
from typing import Callable, Iterator, Mapping, Sequence

import requests

from llm_provider import OpenAICompatibleProvider, OracleProviderError

_releasers: dict[str, Callable[[], None]] = {}
_budget_mb: contextvars.ContextVar[int] = contextvars.ContextVar("oracle_model_budget_mb", default=0)


@contextlib.contextmanager
def budget(mb: int) -> Iterator[None]:
    """Inside this block no local model larger than ``mb`` may be used (0: no limit)."""
    token = _budget_mb.set(mb)
    try:
        yield
    finally:
        _budget_mb.reset(token)


def base_url() -> str:
    return os.environ.get("OLLAMA_BASE_URL", "http://127.0.0.1:11434/v1").rstrip("/").removesuffix("/v1")


def context_tokens() -> int:
    return int(os.environ.get("ORACLE_LOCAL_CONTEXT", "4096"))


def keep_alive() -> str:
    return os.environ.get("ORACLE_LOCAL_KEEP_ALIVE", "60s")


def holds(name: str, release: Callable[[], None]) -> None:
    """A component holding a large model says how to let it go."""
    _releasers[name] = release


def release_others() -> None:
    for release in list(_releasers.values()):
        try:
            release()
        except Exception:                      # a failed release only means less free memory
            pass


def _api(path: str, body: dict | None = None, timeout: float = 5.0):
    call = requests.get if body is None else requests.post
    kwargs = {} if body is None else {"data": json.dumps(body)}
    reply = call(base_url() + path, timeout=timeout, **kwargs)
    reply.raise_for_status()
    return reply.json()


def installed() -> list[dict]:
    try:
        return [{"name": m["name"], "mb": m["size"] // 2**20} for m in _api("/api/tags")["models"]]
    except (requests.RequestException, ValueError, KeyError, TypeError):
        return []


def loaded() -> list[str]:
    try:
        return [m["name"] for m in _api("/api/ps")["models"]]
    except (requests.RequestException, ValueError, KeyError, TypeError):
        return []


def unload() -> None:
    """Ask Ollama to drop every model it holds."""
    for name in loaded():
        try:
            _api("/api/generate", {"model": name, "keep_alive": 0}, timeout=30)
        except (requests.RequestException, ValueError):
            pass


def make_room(model: str) -> None:
    import speech_engine
    limit = _budget_mb.get()
    if limit:
        size = next((m["mb"] for m in installed() if m["name"] == model), None)
        if size is None or size > limit:
            raise OracleProviderError(f"{model} does not fit this agent's memory budget of {limit} MB")
    if model in loaded():
        return
    release_others()
    if speech_engine.memory_critical():
        raise OracleProviderError("the Mac is critically short of memory; close some apps and try again")


class OllamaProvider(OpenAICompatibleProvider):
    """Ollama's own API, so context size and unloading can be controlled. The privacy guard still applies."""

    CHAT_TIMEOUT = 300

    def _payload(self, messages: Sequence[dict], temperature: float, model: str, stream: bool) -> dict:
        safe, self._redaction = self._guarded(messages)
        return {"model": model, "messages": safe, "stream": stream, "keep_alive": keep_alive(),
                "options": {"temperature": temperature, "num_ctx": context_tokens()}}

    def chat(self, messages: Sequence[dict], temperature: float = 0.7, model: str | None = None,
             response_format: Mapping[str, object] | None = None) -> str:
        name = model or self.model
        make_room(name)
        payload = self._payload(messages, temperature, name, False)
        if response_format is not None:
            schema = response_format.get("json_schema")
            payload["format"] = schema["schema"] if schema else "json"
        try:
            reply = requests.post(base_url() + "/api/chat", data=json.dumps(payload, ensure_ascii=False).encode(),
                                  headers=self._headers(), timeout=self.CHAT_TIMEOUT)
            reply.raise_for_status()
            content = str(reply.json()["message"]["content"]).strip()
        except requests.RequestException as exc:
            raise OracleProviderError(f"ollama request failed: {exc}") from exc
        except (KeyError, TypeError, ValueError) as exc:
            raise OracleProviderError("ollama returned an invalid chat response") from exc
        return self._redaction.restore(content, as_json=response_format is not None) if self._redaction else content

    def stream(self, messages: Sequence[dict], temperature: float = 0.8, model: str | None = None):
        name = model or self.model
        make_room(name)
        payload = self._payload(messages, temperature, name, True)
        redaction = self._redaction
        chunks = self._lines(payload)
        yield from redaction.restore_stream(chunks) if redaction else chunks

    def _lines(self, payload: dict):
        try:
            with requests.post(base_url() + "/api/chat", data=json.dumps(payload, ensure_ascii=False).encode(),
                               headers=self._headers(), stream=True, timeout=self.CHAT_TIMEOUT) as reply:
                reply.raise_for_status()
                for raw in reply.iter_lines():
                    if raw:
                        try:
                            text = json.loads(raw)["message"]["content"]
                        except (ValueError, KeyError, TypeError):
                            continue
                        if text:
                            yield text
        except requests.RequestException as exc:
            raise OracleProviderError(f"ollama stream failed: {exc}") from exc
