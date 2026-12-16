"""Provider-neutral LLM router with retries, circuit breaker, and offline engine."""

from __future__ import annotations

import errno
import json
import math
import os
import re
import time
from dataclasses import dataclass
from typing import Any, Protocol
from urllib.error import HTTPError, URLError

from .providers import HTTPProvider


class Provider(Protocol):
    def generate(self, prompt: str, **options: Any) -> str: ...


class MockProvider:
    def generate(self, prompt: str, **options: Any) -> str:
        return json.dumps({"seed": options.get("seed", 0), "response": prompt}, sort_keys=True)


class LocalTextProvider:
    """Deterministic local text cleanup used by the no-key example workflow."""

    def generate(self, prompt: str, **options: Any) -> str:
        source_start = "----- BEGIN SOURCE DOCUMENT -----\n"
        source_end = "\n----- END SOURCE DOCUMENT -----"
        if source_start in prompt and source_end in prompt:
            text = prompt.split(source_start, 1)[1].rsplit(source_end, 1)[0].strip()
        else:
            text = prompt.split("待整理文本：", 1)[-1].strip()
        if "[[业务失败]]" in text:
            raise ValueError("示例工作流拒绝处理含有 [[业务失败]] 标记的文本")
        cleaned = re.sub(r"[ \t\u3000]+", " ", text)
        cleaned = re.sub(r"\n{3,}", "\n\n", cleaned).strip()
        if not cleaned:
            raise ValueError("待整理文本不能为空")
        sentences = [
            part.strip()
            for part in re.split(r"(?<=[。！？.!?])\s*", cleaned)
            if part.strip()
        ]
        output = f"# 文本整理结果\n\n## 摘要\n\n{sentences[0]}"
        if details := sentences[1:6]:
            output += "\n\n## 要点\n\n" + "\n".join(f"- {sentence}" for sentence in details)
        return output


@dataclass
class Circuit:
    failures: int = 0
    open_until: float = 0


class LLMRouter:
    def __init__(
        self,
        providers: dict[str, Provider],
        *,
        retries: int = 2,
        threshold: int = 3,
        cooldown: float = 10.0,
        backoff: float = 0.05,
        default_order: list[str] | None = None,
        profiles: dict[str, dict[str, Any]] | None = None,
    ):
        self.providers = providers
        self.retries, self.threshold, self.cooldown, self.backoff = (
            retries,
            threshold,
            cooldown,
            backoff,
        )
        self.circuits = {name: Circuit() for name in providers}
        self.default_order = list(default_order) if default_order is not None else list(providers)
        self.profiles = profiles or {}

    def generate(self, prompt: str, *, order: list[str] | None = None, **options: Any) -> str:
        result = self._generate_result(prompt, order or self.default_order, options)
        return result["output"]

    def generate_result(
        self, prompt: str, *, model_id: str | None = None, **options: Any
    ) -> dict[str, Any]:
        requested_order = options.pop("order", None)
        if requested_order is not None:
            order = list(requested_order)
        elif model_id is not None:
            if model_id not in self.profiles and model_id not in self.providers:
                raise ValueError("unknown model_id")
            order = [model_id] + [name for name in self.default_order if name != model_id]
        else:
            order = list(self.default_order)
        return self._generate_result(prompt, order, options)

    def _generate_result(
        self, prompt: str, order: list[str], options: dict[str, Any]
    ) -> dict[str, Any]:
        failures = []
        initial_profile_id = order[0] if order else None
        fallback_reason = None
        for name in order:
            if name not in self.providers:
                failures.append("provider unavailable")
                if name == initial_profile_id and fallback_reason is None:
                    fallback_reason = "unavailable"
                continue
            circuit = self.circuits[name]
            if circuit.open_until > time.monotonic():
                failures.append("circuit open")
                if name == initial_profile_id and fallback_reason is None:
                    fallback_reason = "circuit open"
                continue
            for attempt in range(self.retries + 1):
                try:
                    provider = self.providers[name]
                    output = provider.generate(prompt, **options)
                    circuit.failures = 0
                    circuit.open_until = 0
                    profile = self.profiles.get(name, {})
                    return {
                        "output": output,
                        "profile_id": name,
                        "provider": profile.get("provider", getattr(provider, "provider", name)),
                        "model": profile.get("model", getattr(provider, "model", None)),
                        "fallback_from": (
                            initial_profile_id if name != initial_profile_id else None
                        ),
                        "fallback_reason": (
                            fallback_reason if name != initial_profile_id else None
                        ),
                    }
                except Exception as exc:
                    summary = _error_summary(exc)
                    failures.append(summary)
                    circuit.failures += 1
                    if name == initial_profile_id and fallback_reason is None:
                        fallback_reason = _fallback_reason(exc)

                    if isinstance(provider, HTTPProvider):
                        if isinstance(exc, HTTPError) and not _is_http_retryable(exc):
                            raise RuntimeError(f"provider request failed: {summary}") from None
                        if circuit.failures >= self.threshold:
                            circuit.open_until = time.monotonic() + self.cooldown
                            break
                        if not _is_http_retryable(exc) or attempt >= self.retries:
                            break
                        time.sleep(self.backoff * (2**attempt))
                        continue

                    if circuit.failures >= self.threshold:
                        circuit.open_until = time.monotonic() + self.cooldown
                        break
                    if attempt < self.retries:
                        time.sleep(self.backoff * (2**attempt))
        raise RuntimeError("all providers failed: " + "; ".join(failures)) from None


def _model_defaults() -> dict[str, str]:
    return {
        "openai-responses": "gpt-4.1-mini",
        "openai-chat": "gpt-4.1-mini",
        "anthropic": "claude-3-5-haiku-latest",
        "gemini": "gemini-2.0-flash",
        "local-text": "local-text",
    }


def _key_names() -> dict[str, str]:
    return {
        "openai-responses": "OPENAI_API_KEY",
        "openai-chat": "OPENAI_API_KEY",
        "anthropic": "ANTHROPIC_API_KEY",
        "gemini": "GEMINI_API_KEY",
    }


def _supported_provider(provider: str) -> bool:
    return provider in _model_defaults()


def _profile_available(provider: str) -> bool:
    if provider == "local-text":
        return True
    key_name = _key_names()[provider]
    return bool(os.environ.get("OMNIAGENT_API_KEY") or os.environ.get(key_name))


def _profile_endpoint(
    provider: str,
    model: str,
    explicit_endpoint: str | None = None,
    *,
    use_environment_endpoint: bool = False,
) -> str | None:
    if provider == "local-text":
        return None
    if explicit_endpoint is not None:
        endpoint = explicit_endpoint.strip()
        if not endpoint:
            raise ValueError("fallback endpoint must not be empty")
        return endpoint
    if use_environment_endpoint:
        endpoint = os.environ.get("OMNIAGENT_ENDPOINT")
        if endpoint:
            return endpoint
    if provider in {"openai-responses", "openai-chat"}:
        base = os.environ.get("OPENAI_BASE_URL", "https://api.openai.com/v1").rstrip("/")
        suffix = "/responses" if provider == "openai-responses" else "/chat/completions"
        return base if base.endswith(suffix) else base + suffix
    if provider == "anthropic":
        return "https://api.anthropic.com/v1/messages"
    return (
        "https://generativelanguage.googleapis.com/v1beta/models/"
        f"{model}:generateContent"
    )


def _environment_profiles() -> list[dict[str, Any]]:
    provider_name = os.environ.get("OMNIAGENT_PROVIDER", "openai-responses").strip().lower()
    model_defaults = _model_defaults()
    if not _supported_provider(provider_name):
        raise ValueError(
            "OMNIAGENT_PROVIDER 可选 local-text、openai-responses、openai-chat、anthropic 或 gemini"
        )
    model = os.environ.get("OMNIAGENT_MODEL", model_defaults[provider_name]).strip()
    if not model:
        raise ValueError("OMNIAGENT_MODEL must not be empty")
    primary = {
        "id": f"{provider_name}:{model}",
        "provider": provider_name,
        "model": model,
        "available": _profile_available(provider_name),
        "endpoint": _profile_endpoint(provider_name, model, use_environment_endpoint=True),
    }
    profiles = [primary]
    raw_fallbacks = os.environ.get("OMNIAGENT_MODEL_FALLBACKS", "[]")
    try:
        fallbacks = json.loads(raw_fallbacks)
    except (TypeError, json.JSONDecodeError):
        raise ValueError("OMNIAGENT_MODEL_FALLBACKS must be a JSON list") from None
    if not isinstance(fallbacks, list):
        raise ValueError("OMNIAGENT_MODEL_FALLBACKS must be a JSON list")
    known_ids = {primary["id"]}
    for entry in fallbacks:
        if isinstance(entry, str):
            entry = {"model": entry}
        if not isinstance(entry, dict):
            raise ValueError("each OMNIAGENT_MODEL_FALLBACKS entry must be an object")
        fallback_provider = str(entry.get("provider", provider_name)).strip().lower()
        if not _supported_provider(fallback_provider):
            raise ValueError("fallback provider is unsupported")
        fallback_model = str(entry.get("model", model_defaults[fallback_provider])).strip()
        if not fallback_model:
            raise ValueError("fallback model must not be empty")
        explicit_endpoint = entry.get("endpoint")
        if explicit_endpoint is not None and not isinstance(explicit_endpoint, str):
            raise ValueError("fallback endpoint must be a string")
        profile_id = f"{fallback_provider}:{fallback_model}"
        if profile_id in known_ids:
            continue
        known_ids.add(profile_id)
        profiles.append({
            "id": profile_id,
            "provider": fallback_provider,
            "model": fallback_model,
            "available": _profile_available(fallback_provider),
            "endpoint": _profile_endpoint(fallback_provider, fallback_model, explicit_endpoint),
        })
    return profiles


def model_catalog_from_environment() -> list[dict[str, Any]]:
    """Return configured model profiles without exposing credentials."""
    return [
        {key: profile[key] for key in ("id", "provider", "model", "available")}
        for profile in _environment_profiles()
    ]


def configured_router_from_environment(model_id: str | None = None) -> LLMRouter:
    """Build a router starting with a selected profile and its configured fallbacks."""
    profiles = _environment_profiles()
    profile_by_id = {profile["id"]: profile for profile in profiles}
    selected_id = model_id or profiles[0]["id"]
    if selected_id not in profile_by_id:
        raise ValueError("unknown model_id")
    ordered_profiles = [profile_by_id[selected_id]] + [
        profile for profile in profiles if profile["id"] != selected_id
    ]
    timeout_value = os.environ.get("OMNIAGENT_REQUEST_TIMEOUT", "60")
    try:
        request_timeout = float(timeout_value)
    except (TypeError, ValueError):
        raise ValueError("OMNIAGENT_REQUEST_TIMEOUT must be a positive number") from None
    if not math.isfinite(request_timeout) or request_timeout <= 0:
        raise ValueError("OMNIAGENT_REQUEST_TIMEOUT must be a positive number")

    providers: dict[str, Provider] = {}
    metadata: dict[str, dict[str, Any]] = {}
    for profile in profiles:
        profile_id = profile["id"]
        metadata[profile_id] = {
            "provider": profile["provider"],
            "model": profile["model"],
        }
        if not profile["available"]:
            continue
        if profile["provider"] == "local-text":
            providers[profile_id] = LocalTextProvider()
            continue
        key_name = _key_names()[profile["provider"]]
        api_key = os.environ.get("OMNIAGENT_API_KEY") or os.environ.get(key_name)
        providers[profile_id] = HTTPProvider(
            profile["endpoint"], api_key, profile["provider"], profile["model"],
            timeout=request_timeout,
        )
    return LLMRouter(
        providers,
        default_order=[profile["id"] for profile in ordered_profiles],
        profiles=metadata,
    )


def _is_timeout(exc: Exception) -> bool:
    if isinstance(exc, TimeoutError):
        return True
    if isinstance(exc, URLError):
        reason = exc.reason
        if isinstance(reason, TimeoutError):
            return True
        if isinstance(reason, OSError) and reason.errno == errno.ETIMEDOUT:
            return True
        return isinstance(reason, str) and reason.strip().lower() in {"timed out", "timeout"}
    return False


def _is_http_retryable(exc: Exception) -> bool:
    if isinstance(exc, HTTPError):
        return exc.code == 429 or 500 <= exc.code < 600
    return _is_timeout(exc)


def _error_summary(exc: Exception) -> str:
    if isinstance(exc, HTTPError):
        return f"HTTPError status={exc.code}"
    if _is_timeout(exc):
        return "timeout"
    return type(exc).__name__


def _fallback_reason(exc: Exception) -> str:
    if isinstance(exc, HTTPError):
        return f"HTTP {exc.code}"
    if _is_timeout(exc):
        return "timeout"
    return "provider error"
