import json
import os
from unittest.mock import Mock, patch

import ai_core
from ai_executor import AIExecutionError, AIExecutor, AIResult
from ai_request import AIRequest, Context
from llm_provider import OpenRouterProvider, OracleProviderError
from model_router import ModelRouter, RouteDecision


class FakeStreamResponse:
    def __init__(self, lines):
        self.lines = lines

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False

    def raise_for_status(self):
        return None

    def iter_lines(self):
        return self.lines


def _executor(provider, router=None):
    return AIExecutor(
        router=router or ModelRouter("openrouter", "default/model"),
        provider=provider,
    )


def test_executor_normalizes_chat_result_and_propagates_route():
    provider = Mock()
    provider.chat.return_value = "answer"
    router = ModelRouter("openrouter", "default/model")
    request = AIRequest(messages=({"role": "user", "content": "hello"},), temperature=0.4)

    result = _executor(provider, router).execute(request)

    assert result == AIResult("answer", "default/model", "openrouter", "default")
    provider.chat.assert_called_once_with(
        [{"role": "user", "content": "hello"}], temperature=0.4, model="default/model"
    )


def test_executor_uses_requested_model_without_global_mutation(monkeypatch):
    monkeypatch.setenv("OPENROUTER_MODEL", "global/model")
    provider = Mock()
    provider.chat.return_value = "answer"
    request = AIRequest(
        messages=({"role": "user", "content": "hello"},),
        temperature=0.7,
        requested_model="request/model",
    )

    result = _executor(provider).execute(request)

    assert result.model == "request/model"
    assert os.environ["OPENROUTER_MODEL"] == "global/model"
    provider.chat.assert_called_once_with(
        [{"role": "user", "content": "hello"}], temperature=0.7, model="request/model"
    )


def test_executor_propagates_provider_errors_without_fallback():
    provider = Mock()
    provider.chat.side_effect = OracleProviderError("provider failed")
    request = AIRequest(messages=({"role": "user", "content": "hello"},), temperature=0.7)

    try:
        _executor(provider).execute(request)
    except OracleProviderError as exc:
        assert str(exc) == "provider failed"
    else:
        raise AssertionError("Expected OracleProviderError")

    provider.chat.assert_called_once()


def test_executor_streams_incrementally():
    provider = Mock()
    provider.stream.return_value = iter(["first", " second"])
    request = AIRequest(
        messages=({"role": "user", "content": "hello"},), temperature=0.8, streaming=True
    )

    result = _executor(provider).execute_stream(request)

    assert hasattr(result, "__iter__")
    assert next(result) == "first"
    assert list(result) == [" second"]
    provider.stream.assert_called_once_with(
        [{"role": "user", "content": "hello"}], temperature=0.8, model="default/model"
    )


def test_executor_rejects_invalid_request_or_route():
    provider = Mock()
    executor = _executor(provider)

    for request in (None, AIRequest(messages=(), temperature=0.7)):
        try:
            executor.execute(request)  # type: ignore[arg-type]
        except AIExecutionError:
            pass
        else:
            raise AssertionError("Expected AIExecutionError")

    invalid_router = Mock()
    invalid_router.route.return_value = RouteDecision("other", "model", "default")
    request = AIRequest(messages=({"role": "user", "content": "hello"},), temperature=0.7)
    try:
        _executor(provider, invalid_router).execute(request)
    except AIExecutionError:
        pass
    else:
        raise AssertionError("Expected AIExecutionError")


def test_executor_has_no_http_dependency():
    provider = Mock()
    provider.chat.return_value = "answer"
    request = AIRequest(messages=({"role": "user", "content": "hello"},), temperature=0.7)

    with patch("llm_provider.requests.post") as post:
        _executor(provider).execute(request)
        post.assert_not_called()


def test_provider_reads_existing_configuration(monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")
    monkeypatch.setenv("OPENROUTER_MODEL", "test/model")
    provider = OpenRouterProvider()
    assert provider.api_key == "test-key"
    assert provider.model == "test/model"
    assert provider.url == OpenRouterProvider.DEFAULT_URL


def test_provider_uses_default_model(monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")
    monkeypatch.delenv("OPENROUTER_MODEL", raising=False)
    assert OpenRouterProvider().model == "deepseek/deepseek-chat"


def test_provider_chat_builds_request_and_parses_response(monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")
    provider = OpenRouterProvider()
    response = Mock()
    response.raise_for_status.return_value = None
    response.json.return_value = {"choices": [{"message": {"content": " hello "}}]}

    with patch("llm_provider.requests.post", return_value=response) as post:
        result = provider.chat([{"role": "user", "content": "hi"}], temperature=0.4)

    assert result == "hello"
    kwargs = post.call_args.kwargs
    assert kwargs["timeout"] == 120
    assert kwargs["headers"]["Authorization"] == "Bearer test-key"
    payload = json.loads(kwargs["data"])
    assert payload["model"] == "deepseek/deepseek-chat"
    assert payload["temperature"] == 0.4
    assert payload["messages"] == [{"role": "user", "content": "hi"}]


def test_provider_request_scoped_model_override_does_not_mutate_configuration(monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")
    monkeypatch.setenv("OPENROUTER_MODEL", "default/model")
    provider = OpenRouterProvider()
    response = Mock()
    response.raise_for_status.return_value = None
    response.json.return_value = {"choices": [{"message": {"content": "answer"}}]}

    with patch("llm_provider.requests.post", return_value=response) as post:
        assert provider.chat([], model="request/model") == "answer"

    payload = json.loads(post.call_args.kwargs["data"])
    assert payload["model"] == "request/model"
    assert provider.model == "default/model"
    assert os.environ["OPENROUTER_MODEL"] == "default/model"


def test_provider_stream_parses_sse_and_uses_timeout(monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")
    provider = OpenRouterProvider()
    lines = [
        b'data: {"choices":[{"delta":{"content":"Hello"}}]}',
        b'data: {"choices":[{"delta":{"content":" world"}}]}',
        b'data: [DONE]',
    ]

    with patch(
        "llm_provider.requests.post",
        return_value=FakeStreamResponse(lines),
    ) as post:
        result = list(provider.stream([{"role": "user", "content": "hi"}], temperature=0.8))

    assert result == ["Hello", " world"]
    kwargs = post.call_args.kwargs
    assert kwargs["stream"] is True
    assert kwargs["timeout"] == 180
    payload = json.loads(kwargs["data"])
    assert payload["stream"] is True
    assert payload["temperature"] == 0.8


def test_provider_requires_api_key(monkeypatch):
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    provider = OpenRouterProvider()
    try:
        provider.chat([])
    except OracleProviderError as exc:
        assert "missing OpenRouter API key" in str(exc)
    else:
        raise AssertionError("Expected OracleProviderError")


def test_ai_request_construction():
    request = AIRequest(
        messages=({"role": "user", "content": "hello"},),
        temperature=0.7,
        task_type="reasoning",
        streaming=False,
    )
    assert request.messages == ({"role": "user", "content": "hello"},)
    assert request.temperature == 0.7
    assert request.task_type == "reasoning"
    assert request.streaming is False
    assert isinstance(request.context, Context)


def test_ai_request_is_frozen_and_copies_messages():
    messages = [{"role": "user", "content": "hello"}]
    request = AIRequest(messages=messages, temperature=0.7)
    messages[0]["content"] = "changed outside request"
    messages.append({"role": "user", "content": "second"})

    assert request.messages == ({"role": "user", "content": "hello"},)
    try:
        request.temperature = 0.2
    except AttributeError:
        pass
    else:
        raise AssertionError("AIRequest should be immutable")


def test_context_construction_is_deterministic_and_isolated():
    metadata = {"source": "legacy"}
    context = Context(metadata=metadata, constraints=["short"])
    metadata["source"] = "changed outside context"

    assert context.metadata["source"] == "legacy"
    assert context.constraints == ("short",)
    assert context.metadata == {"source": "legacy"}


def test_model_router_routes_ai_request():
    router = ModelRouter(
        default_provider="openrouter",
        default_model="default/model",
        category_models={"reasoning": "reasoning/model"},
    )
    request = AIRequest(messages=(), temperature=0.7, task_type="reasoning")
    assert router.route(request) == RouteDecision(
        provider="openrouter",
        model="reasoning/model",
        reason="reasoning",
    )


def test_model_router_default_route(monkeypatch):
    monkeypatch.setenv("OPENROUTER_MODEL", "deepseek/deepseek-chat")
    router = ModelRouter(default_provider="openrouter", default_model="deepseek/deepseek-chat")
    decision = router.route()
    assert decision == RouteDecision(
        provider="openrouter",
        model="deepseek/deepseek-chat",
        reason="default",
    )


def test_model_router_is_deterministic():
    router = ModelRouter(
        default_provider="openrouter",
        default_model="default/model",
        category_models={"reasoning": "reasoning/model"},
    )
    first = router.route(task_type="reasoning")
    second = router.route(task_type="reasoning")
    assert first == second


def test_model_router_explicit_model_selection():
    router = ModelRouter(default_provider="openrouter", default_model="default/model")
    decision = router.route(requested_model="requested/model")
    assert decision == RouteDecision(
        provider="openrouter",
        model="requested/model",
        reason="explicit_model",
    )


def test_model_router_rule_based_category():
    router = ModelRouter(
        default_provider="openrouter",
        default_model="default/model",
        category_models={"reasoning": "reasoning/model"},
    )
    decision = router.route(task_type="reasoning")
    assert decision.model == "reasoning/model"
    assert decision.reason == "reasoning"


def test_model_router_unknown_category_uses_default():
    router = ModelRouter(
        default_provider="openrouter",
        default_model="default/model",
        category_models={"reasoning": "reasoning/model"},
    )
    decision = router.route(task_type="unknown")
    assert decision.model == "default/model"
    assert decision.reason == "default"


def test_model_router_has_no_http_dependency():
    router = ModelRouter(default_provider="openrouter", default_model="default/model")
    with patch("llm_provider.requests.post") as post:
        router.route()
        post.assert_not_called()


def test_model_router_does_not_mutate_environment():
    previous = os.environ.get("OPENROUTER_MODEL")
    os.environ["OPENROUTER_MODEL"] = "default/model"
    try:
        router = ModelRouter(default_provider="openrouter", default_model="default/model")
        request = AIRequest(messages=(), temperature=0.7, requested_model="request/model")
        decision = router.route(request)
        assert decision.model == "request/model"
        assert os.environ["OPENROUTER_MODEL"] == "default/model"
    finally:
        if previous is None:
            os.environ.pop("OPENROUTER_MODEL", None)
        else:
            os.environ["OPENROUTER_MODEL"] = previous


def test_legacy_has_key(monkeypatch):
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    assert ai_core.has_key() is False
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")
    assert ai_core.has_key() is True


def test_legacy_system_prompt_behavior():
    assert ai_core.system_prompt("friendly", "do this") == (
        ai_core.BASE + ai_core.PERSONAS["friendly"] + "\nمهمتك تحديداً: do this"
    )
    assert ai_core.system_prompt("unknown") == ai_core.BASE + ai_core.PERSONAS["friendly"]


def test_legacy_openrouter_url_symbol():
    assert ai_core.OPENROUTER_URL == OpenRouterProvider.DEFAULT_URL
    assert ai_core.OPENROUTER_URL == "https://openrouter.ai/api/v1/chat/completions"


def test_legacy_llm_forwards_arguments(monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")
    with patch.object(ai_core.OpenRouterProvider, "chat", return_value="answer") as chat:
        result = ai_core.llm("do this", "  user input  ", "coach", 0.5)

    assert result == "answer"
    chat.assert_called_once_with(
        [
            {"role": "system", "content": ai_core.system_prompt("coach", "do this")},
            {"role": "user", "content": "user input"},
        ],
        temperature=0.5,
        model="deepseek/deepseek-chat",
    )


def test_legacy_llm_missing_key_behavior(monkeypatch):
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    result = ai_core.llm("instruction", "input", "friendly", 0.7)
    assert result == "⚠️ أضف مفتاح OpenRouter في القائمة الجانبية لتشغيل هذه الميزة."


def test_legacy_llm_returns_string(monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")
    with patch.object(ai_core.OpenRouterProvider, "chat", return_value="answer") as chat:
        result = ai_core.llm("instruction", "input", "coach", 0.5)
    assert isinstance(result, str)
    assert result == "answer"
    chat.assert_called_once()


def test_legacy_stream_remains_iterable(monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")
    with patch.object(ai_core.OpenRouterProvider, "stream", return_value=iter(["a", "b"])):
        result = ai_core.stream([{"role": "user", "content": "hi"}])
        assert hasattr(result, "__iter__")
        assert list(result) == ["a", "b"]


def test_legacy_stream_provider_error_behavior(monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")

    def raise_provider_error(*args, **kwargs):
        raise OracleProviderError("provider failed")

    with patch.object(ai_core.OpenRouterProvider, "stream", side_effect=raise_provider_error):
        result = ai_core.stream([{"role": "user", "content": "hi"}])
        assert hasattr(result, "__iter__")
        assert list(result) == ["\n\n(تعذّر البثّ: provider failed)"]


def test_legacy_stream_empty_messages_yields_controlled_error(monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")

    with patch.object(ai_core.OpenRouterProvider, "stream") as provider_stream:
        result = ai_core.stream([])
        assert hasattr(result, "__iter__")
        try:
            chunks = list(result)
        except AIExecutionError as exc:
            raise AssertionError("stream([]) leaked AIExecutionError") from exc

    assert chunks == ["\n\n(تعذّر البثّ: request requires messages)"]
    provider_stream.assert_not_called()


def test_ai_request_deeply_freezes_nested_messages_and_context():
    nested = {"parts": [{"text": "original"}]}
    metadata = {"profile": {"tags": ["one", "two"]}}
    request = AIRequest(
        messages=[{"role": "user", "content": nested}],
        temperature=0.7,
        context=Context(metadata=metadata),
    )

    nested["parts"][0]["text"] = "mutated outside"
    metadata["profile"]["tags"].append("three")

    assert request.messages[0]["content"]["parts"][0]["text"] == "original"
    assert request.context.metadata["profile"]["tags"] == ("one", "two")
    try:
        request.messages[0]["content"]["parts"][0]["text"] = "mutated inside"
    except TypeError:
        pass
    else:
        raise AssertionError("Nested request content must be immutable")


def test_ai_request_rejects_invalid_temperature_and_message_shape():
    invalid_temperatures = [-0.1, 2.1, float("nan"), float("inf"), True]
    for temperature in invalid_temperatures:
        try:
            AIRequest(messages=({"role": "user", "content": "x"},), temperature=temperature)
        except ValueError:
            pass
        else:
            raise AssertionError(f"Expected invalid temperature rejection: {temperature}")

    for messages in ({"role": "user"}, ("not-a-message",), ({"content": "missing role"},)):
        try:
            AIRequest(messages=messages, temperature=0.7)
        except ValueError:
            pass
        else:
            raise AssertionError(f"Expected invalid message rejection: {messages}")


def test_request_to_messages_returns_fresh_mutable_provider_payload():
    request = AIRequest(
        messages=({"role": "user", "content": {"items": ["safe"]}},),
        temperature=0.7,
    )
    payload = request.to_messages()
    payload[0]["content"]["items"].append("mutated")

    assert request.messages[0]["content"]["items"] == ("safe",)


def test_executor_rejects_mismatched_streaming_mode():
    provider = Mock()
    executor = _executor(provider)
    non_streaming = AIRequest(
        messages=({"role": "user", "content": "hello"},), temperature=0.7
    )
    streaming = AIRequest(
        messages=({"role": "user", "content": "hello"},),
        temperature=0.7,
        streaming=True,
    )

    try:
        list(executor.execute_stream(non_streaming))
    except AIExecutionError:
        pass
    else:
        raise AssertionError("Expected non-streaming request to be rejected by execute_stream")

    try:
        executor.execute(streaming)
    except AIExecutionError:
        pass
    else:
        raise AssertionError("Expected streaming request to be rejected by execute")

    provider.chat.assert_not_called()
    provider.stream.assert_not_called()


def test_ai_core_routes_task_type_using_environment(monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "environment-key")
    monkeypatch.setenv("ORACLE_MODEL_RESEARCH", "research/model")
    with patch.object(ai_core.OpenRouterProvider, "chat", return_value="answer") as chat:
        result = ai_core.llm("research", "question", task_type="research")

    assert result == "answer"
    assert chat.call_args.kwargs["model"] == "research/model"


def test_ai_core_explicit_model_overrides_task_policy(monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "environment-key")
    monkeypatch.setenv("ORACLE_MODEL_RESEARCH", "research/model")
    with patch.object(ai_core.OpenRouterProvider, "chat", return_value="answer") as chat:
        ai_core.llm(
            "research", "question", task_type="research", requested_model="explicit/model"
        )

    assert chat.call_args.kwargs["model"] == "explicit/model"


def test_ai_core_request_api_key_does_not_mutate_process_environment(monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "environment-key")
    with patch.object(ai_core.OpenRouterProvider, "chat", return_value="answer") as chat:
        result = ai_core.llm("instruction", "input", api_key="session-key")

    assert result == "answer"
    assert chat.call_args.kwargs["model"] == "deepseek/deepseek-chat"
    assert os.environ["OPENROUTER_API_KEY"] == "environment-key"


def test_ai_request_freezes_structured_response_format():
    response_format = {"type": "json_object", "schema": {"required": ["answer"]}}
    request = AIRequest(
        messages=({"role": "user", "content": "return JSON"},),
        temperature=0.1,
        response_format=response_format,
    )
    response_format["schema"]["required"].append("secret")

    assert request.response_format["schema"]["required"] == ("answer",)


def test_executor_forwards_response_format_only_when_requested():
    provider = Mock()
    provider.chat.return_value = "answer"
    request = AIRequest(
        messages=({"role": "user", "content": "return JSON"},),
        temperature=0.2,
        response_format={"type": "json_object"},
    )

    _executor(provider).execute(request)

    provider.chat.assert_called_once_with(
        [{"role": "user", "content": "return JSON"}],
        temperature=0.2,
        model="default/model",
        response_format={"type": "json_object"},
    )


def test_provider_includes_structured_output_format(monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")
    provider = OpenRouterProvider()
    response = Mock()
    response.raise_for_status.return_value = None
    response.json.return_value = {"choices": [{"message": {"content": '{"ok":true}'}}]}

    with patch("llm_provider.requests.post", return_value=response) as post:
        assert provider.chat(
            [{"role": "user", "content": "JSON"}],
            response_format={"type": "json_object"},
        ) == '{"ok":true}'

    payload = json.loads(post.call_args.kwargs["data"])
    assert payload["response_format"] == {"type": "json_object"}


def test_ai_core_injects_only_explicit_memories_from_requested_scope(monkeypatch, tmp_path):
    import db
    import memory

    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "oracle-ai-memory.db"))
    memory.write_memory("Prefers concise Egyptian Arabic", "preference", "user:owner", "manual")
    memory.write_memory("Private fact for another scope", "fact", "user:other", "manual")
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")
    # an outside model sees private memory only once the owner releases that category
    import permissions
    import privacy
    db.init_db()
    privacy.set_mode("authorized", owner_authorized=True)
    permissions.set_rule("external", "models", "preference", True, owner_authorized=True)

    with patch.object(ai_core.OpenRouterProvider, "chat", return_value="answer") as chat:
        result = ai_core.chat(
            [{"role": "system", "content": "Be useful."},
             {"role": "user", "content": "Please reply in concise Egyptian Arabic"}],
            memory_scope="user:owner",
        )

    assert result == "answer"
    sent_messages = chat.call_args.args[0]
    system = next(item["content"] for item in sent_messages if item["role"] == "system")
    assert "Prefers concise Egyptian Arabic" in system
    assert "Private fact for another scope" not in system


def test_ai_core_without_memory_scope_does_not_read_memory(monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")
    with patch("memory.list_memories", side_effect=AssertionError("memory should not be read")):
        with patch.object(ai_core.OpenRouterProvider, "chat", return_value="answer"):
            assert ai_core.chat(
                [{"role": "user", "content": "Hello"}]
            ) == "answer"
