from __future__ import annotations

import json
import urllib.request
from urllib.error import HTTPError, URLError

import pytest

from omniagent.providers import HTTPProvider
from omniagent.router import (
    LLMRouter,
    configured_router_from_environment,
    model_catalog_from_environment,
)


class Response:
    def __enter__(self):
        return self

    def __exit__(self, *args):
        return None

    def read(self):
        return json.dumps({"choices": [{"message": {"content": "answer"}}]}).encode()


def test_environment_model_catalog_and_router_capture_configuration(monkeypatch):
    monkeypatch.setenv("OMNIAGENT_PROVIDER", "openai-chat")
    monkeypatch.setenv("OMNIAGENT_MODEL", "primary-model")
    monkeypatch.setenv("OMNIAGENT_API_KEY", "global-secret")
    monkeypatch.setenv("OPENAI_API_KEY", "openai-secret")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "anthropic-secret")
    monkeypatch.setenv("OMNIAGENT_ENDPOINT", "http://primary.test/chat")
    monkeypatch.setenv("OMNIAGENT_REQUEST_TIMEOUT", "2.5")
    monkeypatch.setenv(
        "OMNIAGENT_MODEL_FALLBACKS",
        json.dumps([
            {"provider": "anthropic", "model": "backup-model"},
            {
                "provider": "openai-chat",
                "model": "explicit-endpoint-model",
                "endpoint": "http://fallback.test/chat",
            },
            {"provider": "local-text"},
        ]),
    )

    catalog = model_catalog_from_environment()
    assert [profile["id"] for profile in catalog] == [
        "openai-chat:primary-model",
        "anthropic:backup-model",
        "openai-chat:explicit-endpoint-model",
        "local-text:local-text",
    ]
    assert all(profile["available"] for profile in catalog)
    assert "global-secret" not in json.dumps(catalog)
    assert "anthropic-secret" not in json.dumps(catalog)

    router = configured_router_from_environment(model_id="anthropic:backup-model")
    assert router.default_order == [
        "anthropic:backup-model",
        "openai-chat:primary-model",
        "openai-chat:explicit-endpoint-model",
        "local-text:local-text",
    ]
    assert router.providers["openai-chat:primary-model"].endpoint == "http://primary.test/chat"
    assert router.providers["anthropic:backup-model"].endpoint == (
        "https://api.anthropic.com/v1/messages"
    )
    assert router.providers["openai-chat:explicit-endpoint-model"].endpoint == (
        "http://fallback.test/chat"
    )
    assert router.providers["openai-chat:primary-model"].api_key == "global-secret"
    assert router.providers["anthropic:backup-model"].api_key == "global-secret"
    assert router.providers["openai-chat:primary-model"].timeout == 2.5

    monkeypatch.setenv("OMNIAGENT_API_KEY", "changed-secret")
    monkeypatch.setenv("OMNIAGENT_ENDPOINT", "http://changed.test/chat")
    monkeypatch.setenv("OMNIAGENT_REQUEST_TIMEOUT", "5")
    assert router.providers["openai-chat:primary-model"].api_key == "global-secret"
    assert router.providers["openai-chat:primary-model"].endpoint == "http://primary.test/chat"
    assert router.providers["openai-chat:primary-model"].timeout == 2.5


def test_catalog_marks_remote_profiles_unavailable_without_credentials(monkeypatch):
    monkeypatch.setenv("OMNIAGENT_PROVIDER", "gemini")
    monkeypatch.setenv("OMNIAGENT_MODEL", "gemini-test")
    monkeypatch.delenv("OMNIAGENT_API_KEY", raising=False)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("OMNIAGENT_MODEL_FALLBACKS", raising=False)

    assert model_catalog_from_environment() == [
        {
            "id": "gemini:gemini-test",
            "provider": "gemini",
            "model": "gemini-test",
            "available": False,
        }
    ]


def test_generate_result_reports_selected_profile_and_fallback():
    class Broken:
        def generate(self, prompt, **options):
            raise OSError("details must not leak")

    class Working:
        def generate(self, prompt, **options):
            return "completed"

    router = LLMRouter(
        {"primary": Broken(), "backup": Working()},
        retries=0,
        default_order=["primary", "backup"],
        profiles={
            "primary": {"provider": "provider-a", "model": "model-a"},
            "backup": {"provider": "provider-b", "model": "model-b"},
        },
    )

    result = router.generate_result("prompt", model_id="primary")
    assert result == {
        "output": "completed",
        "profile_id": "backup",
        "provider": "provider-b",
        "model": "model-b",
        "fallback_from": "primary",
        "fallback_reason": "provider error",
    }
    assert "details must not leak" not in str(result)
    assert router.generate("prompt", order=["backup"]) == "completed"


def test_http_provider_retries_429_and_uses_configured_timeout(monkeypatch):
    requests = []

    def fake_urlopen(request, *, timeout):
        requests.append((request, timeout))
        if len(requests) == 1:
            raise HTTPError(request.full_url, 429, "busy", {}, None)
        return Response()

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    provider = HTTPProvider("http://provider.test/chat", "secret", "openai-chat", "model", 3.25)
    router = LLMRouter({"selected": provider}, retries=1, backoff=0)

    result = router.generate_result("prompt", model_id="selected")
    assert result["output"] == "answer"
    assert result["profile_id"] == "selected"
    assert len(requests) == 2
    assert [timeout for _, timeout in requests] == [3.25, 3.25]


def test_http_provider_retries_timeout(monkeypatch):
    requests = []

    def fake_urlopen(request, *, timeout):
        requests.append(timeout)
        if len(requests) == 1:
            raise TimeoutError("private details")
        return Response()

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    provider = HTTPProvider("http://provider.test/chat", "secret", "openai-chat", "model")
    router = LLMRouter({"selected": provider}, retries=1, backoff=0)

    assert router.generate("prompt") == "answer"
    assert requests == [60.0, 60.0]


def test_exhausted_429_opens_circuit_and_falls_back(monkeypatch):
    requests = []

    def fake_urlopen(request, *, timeout):
        requests.append(request)
        if request.full_url == "http://primary.test/responses":
            raise HTTPError(request.full_url, 429, "busy", {}, None)
        return AnthropicResponse()

    class AnthropicResponse(Response):
        def read(self):
            return json.dumps({"content": [{"type": "text", "text": "backup answer"}]}).encode()

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    router = LLMRouter(
        {
            "primary": HTTPProvider(
                "http://primary.test/responses",
                "primary-secret",
                "openai-responses",
                "primary-model",
            ),
            "backup": HTTPProvider(
                "http://backup.test/messages", "backup-secret", "anthropic", "backup-model"
            ),
        },
        retries=1,
        threshold=3,
        backoff=0,
        default_order=["primary", "backup"],
        profiles={
            "primary": {"provider": "openai-responses", "model": "primary-model"},
            "backup": {"provider": "anthropic", "model": "backup-model"},
        },
    )

    result = router.generate_result("prompt", max_output_tokens=512)
    assert len(requests) == 3
    assert router.circuits["primary"].open_until == 0
    assert result == {
        "output": "backup answer",
        "profile_id": "backup",
        "provider": "anthropic",
        "model": "backup-model",
        "fallback_from": "primary",
        "fallback_reason": "HTTP 429",
    }
    backup_body = json.loads(requests[-1].data)
    assert backup_body["max_tokens"] == 512
    assert "max_output_tokens" not in backup_body


def test_http_provider_maps_token_limit_to_each_provider_option(monkeypatch):
    requests = []

    def fake_urlopen(request, *, timeout):
        requests.append((request, json.loads(request.data)))
        if request.full_url.endswith("/responses"):
            return ResponsesResponse()
        if request.full_url.endswith("/chat/completions"):
            return Response()
        if request.full_url.endswith("/messages"):
            return AnthropicResponse()
        return GeminiResponse()

    class ResponsesResponse(Response):
        def read(self):
            return json.dumps({
                "output": [{"content": [{"type": "output_text", "text": "answer"}]}]
            }).encode()

    class AnthropicResponse(Response):
        def read(self):
            return json.dumps({"content": [{"type": "text", "text": "answer"}]}).encode()

    class GeminiResponse(Response):
        def read(self):
            return json.dumps({
                "candidates": [{"content": {"parts": [{"text": "answer"}]}}]
            }).encode()

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    provider_names = ["openai-responses", "openai-chat", "anthropic", "gemini"]
    endpoint_paths = {
        "openai-responses": "responses",
        "openai-chat": "chat/completions",
        "anthropic": "messages",
        "gemini": "generateContent",
    }
    for index, provider_name in enumerate(provider_names):
        provider = HTTPProvider(
            f"http://provider.test/{endpoint_paths[provider_name]}",
            "secret",
            provider_name,
            "model",
        )
        assert provider.generate("prompt", max_output_tokens=256) == "answer"
        request, body = requests[index]
        token_option = {
            "openai-responses": "max_output_tokens",
            "openai-chat": "max_tokens",
            "anthropic": "max_tokens",
            "gemini": "maxOutputTokens",
        }[provider_name]
        if provider_name == "gemini":
            assert body["generationConfig"][token_option] == 256
            assert "max_output_tokens" not in body["generationConfig"]
        else:
            assert body[token_option] == 256
            assert not (
                {"max_output_tokens", "max_tokens", "maxOutputTokens"} - {token_option}
            ) & body.keys()

    assert len(requests) == len(provider_names)


def test_unavailable_selected_profile_falls_back_with_reason(monkeypatch):
    monkeypatch.setenv("OMNIAGENT_PROVIDER", "openai-chat")
    monkeypatch.setenv("OMNIAGENT_MODEL", "private-primary")
    monkeypatch.delenv("OMNIAGENT_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.setenv("OMNIAGENT_MODEL_FALLBACKS", '[{"provider":"local-text"}]')

    router = configured_router_from_environment(model_id="openai-chat:private-primary")
    result = router.generate_result(
        "待整理文本：Fallback works.", model_id="openai-chat:private-primary"
    )

    assert result["profile_id"] == "local-text:local-text"
    assert result["fallback_from"] == "openai-chat:private-primary"
    assert result["fallback_reason"] == "unavailable"


def test_http_provider_retries_urllib_timeout_then_falls_back(monkeypatch):
    request_timeouts = []

    def fake_urlopen(request, *, timeout):
        request_timeouts.append(timeout)
        raise URLError(TimeoutError("private endpoint and credential details"))

    class Backup:
        def generate(self, prompt, **options):
            return "backup answer"

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    router = LLMRouter(
        {
            "primary": HTTPProvider(
                "http://private.test/path?key=secret", "secret", "openai-chat", "model"
            ),
            "backup": Backup(),
        },
        retries=1,
        backoff=0,
        default_order=["primary", "backup"],
        profiles={
            "primary": {"provider": "openai-chat", "model": "primary-model"},
            "backup": {"provider": "anthropic", "model": "backup-model"},
        },
    )

    result = router.generate_result("private prompt")

    assert request_timeouts == [60.0, 60.0]
    assert result["profile_id"] == "backup"
    assert result["fallback_from"] == "primary"
    assert result["fallback_reason"] == "timeout"
    assert result["provider"] == "anthropic"
    assert result["model"] == "backup-model"
    assert "private" not in str(result)
    assert "secret" not in str(result)


def test_failed_http_error_does_not_leak_request_details(monkeypatch):
    endpoint = "https://private.test/path?key=endpoint-secret"
    api_key = "api-key-secret"
    prompt = "prompt-secret"

    def fake_urlopen(request, *, timeout):
        raise HTTPError(endpoint, 500, f"{api_key} {prompt}", {}, None)

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    router = LLMRouter(
        {"primary": HTTPProvider(endpoint, api_key, "openai-chat", "model")},
        retries=2,
        backoff=0,
        default_order=["primary"],
    )

    with pytest.raises(RuntimeError) as error:
        router.generate(prompt)

    message = str(error.value)
    assert "HTTPError status=500" in message
    assert endpoint not in message
    assert api_key not in message
    assert prompt not in message


def test_non_retryable_http_client_error_stops_without_retry_or_fallback(monkeypatch):
    requests = []
    backup_calls = []

    def fake_urlopen(request, *, timeout):
        requests.append(request)
        raise HTTPError(request.full_url, 400, "bad request", {}, None)

    class Backup:
        def generate(self, prompt, **options):
            backup_calls.append(prompt)
            return "backup answer"

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    router = LLMRouter(
        {
            "primary": HTTPProvider("http://provider.test/chat", "secret", "openai-chat", "model"),
            "backup": Backup(),
        },
        retries=2,
        backoff=0,
        default_order=["primary", "backup"],
    )

    with pytest.raises(RuntimeError, match="HTTPError status=400"):
        router.generate("prompt")
    assert len(requests) == 1
    assert backup_calls == []


def test_exhausted_503_retries_fall_back_to_next_profile(monkeypatch):
    requests = []

    def fake_urlopen(request, *, timeout):
        requests.append(request)
        if request.full_url.endswith("/primary"):
            raise HTTPError(request.full_url, 503, "temporarily unavailable", {}, None)
        return Response()

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    router = LLMRouter(
        {
            "primary": HTTPProvider(
                "http://provider.test/primary", "secret", "openai-chat", "primary-model"
            ),
            "backup": HTTPProvider(
                "http://provider.test/backup", "secret", "openai-chat", "backup-model"
            ),
        },
        retries=2,
        backoff=0,
        default_order=["primary", "backup"],
        profiles={
            "primary": {"provider": "openai-chat", "model": "primary-model"},
            "backup": {"provider": "openai-chat", "model": "backup-model"},
        },
    )

    result = router.generate_result("prompt")

    assert len(requests) == 4
    assert [request.full_url for request in requests[:3]] == [
        "http://provider.test/primary",
        "http://provider.test/primary",
        "http://provider.test/primary",
    ]
    assert requests[-1].full_url == "http://provider.test/backup"
    assert result == {
        "output": "answer",
        "profile_id": "backup",
        "provider": "openai-chat",
        "model": "backup-model",
        "fallback_from": "primary",
        "fallback_reason": "HTTP 503",
    }
