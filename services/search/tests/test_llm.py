import json

import httpx
import pytest

from app.config import LLMConfig
from app.llm import LLMProviderError, OpenAICompatibleChatCompletionProvider


def make_config(**overrides):
    defaults = dict(
        backend="local",
        base_url="http://example.com",
        model="test-model",
        api_key=None,
        timeout_seconds=30.0,
    )
    defaults.update(overrides)
    return LLMConfig(**defaults)


def completion_response(content="respuesta"):
    return httpx.Response(200, json={"choices": [{"message": {"content": content}}]})


def client_with(handler):
    return httpx.Client(transport=httpx.MockTransport(handler))


def test_complete_posts_chat_completions_and_returns_content():
    captured = {}

    def handler(request):
        captured["method"] = request.method
        captured["path"] = request.url.path
        captured["body"] = json.loads(request.content)
        return completion_response("hola")

    provider = OpenAICompatibleChatCompletionProvider(
        make_config(), client_with(handler)
    )

    result = provider.complete("instrucciones", "pregunta")

    assert result == "hola"
    assert captured["method"] == "POST"
    assert captured["path"] == "/chat/completions"
    body = captured["body"]
    assert body["model"] == "test-model"
    assert body["temperature"] == 0
    assert body["max_tokens"] == 512
    assert body["messages"] == [
        {"role": "system", "content": "instrucciones"},
        {"role": "user", "content": "pregunta"},
    ]


def test_local_mode_omits_authorization():
    captured = {}

    def handler(request):
        captured["authorization"] = request.headers.get("Authorization")
        return completion_response()

    provider = OpenAICompatibleChatCompletionProvider(
        make_config(backend="local", api_key=None), client_with(handler)
    )

    provider.complete("s", "u")

    assert captured["authorization"] is None


def test_external_mode_sends_bearer_key():
    captured = {}

    def handler(request):
        captured["authorization"] = request.headers.get("Authorization")
        return completion_response()

    provider = OpenAICompatibleChatCompletionProvider(
        make_config(backend="external", api_key="sk-secret"), client_with(handler)
    )

    provider.complete("s", "u")

    assert captured["authorization"] == "Bearer sk-secret"


def test_non_2xx_raises_provider_error_without_body():
    def handler(request):
        return httpx.Response(500, text="upstream secret detail")

    provider = OpenAICompatibleChatCompletionProvider(
        make_config(), client_with(handler)
    )

    with pytest.raises(LLMProviderError) as exc:
        provider.complete("s", "u")

    assert "upstream secret detail" not in str(exc.value)


def test_malformed_json_raises_provider_error():
    def handler(request):
        return httpx.Response(200, text="not-json")

    provider = OpenAICompatibleChatCompletionProvider(
        make_config(), client_with(handler)
    )

    with pytest.raises(LLMProviderError):
        provider.complete("s", "u")


def test_missing_content_raises_provider_error():
    def handler(request):
        return httpx.Response(200, json={"choices": []})

    provider = OpenAICompatibleChatCompletionProvider(
        make_config(), client_with(handler)
    )

    with pytest.raises(LLMProviderError):
        provider.complete("s", "u")


def test_transport_error_raises_provider_error_without_key():
    def handler(request):
        raise httpx.ConnectTimeout("boom")

    provider = OpenAICompatibleChatCompletionProvider(
        make_config(backend="external", api_key="sk-secret"), client_with(handler)
    )

    with pytest.raises(LLMProviderError) as exc:
        provider.complete("s", "u")

    assert "sk-secret" not in str(exc.value)
    assert "boom" not in str(exc.value)
