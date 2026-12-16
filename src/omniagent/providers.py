"""Small HTTP adapters for supported hosted LLM APIs."""

from __future__ import annotations

import json
import math
import urllib.request
from typing import Any


_TOKEN_LIMIT_OPTIONS = ("max_output_tokens", "max_tokens", "maxOutputTokens")
_PROVIDER_TOKEN_OPTION = {
    "openai-responses": "max_output_tokens",
    "openai-chat": "max_tokens",
    "anthropic": "max_tokens",
    "gemini": "maxOutputTokens",
}


def _provider_options(provider: str, options: dict[str, Any]) -> dict[str, Any]:
    normalized = dict(options)
    target = _PROVIDER_TOKEN_OPTION[provider]
    token_limit = next(
        (normalized[key] for key in (target, *_TOKEN_LIMIT_OPTIONS) if key in normalized),
        None,
    )
    if not any(key in normalized for key in _TOKEN_LIMIT_OPTIONS):
        return normalized
    for key in _TOKEN_LIMIT_OPTIONS:
        normalized.pop(key, None)
    normalized[target] = token_limit
    return normalized


class HTTPProvider:
    def __init__(
        self,
        endpoint: str,
        api_key: str,
        provider: str,
        model: str,
        timeout: float = 60.0,
    ):
        if not math.isfinite(timeout) or timeout <= 0:
            raise ValueError("timeout must be a positive number")
        self.endpoint, self.api_key, self.provider, self.model = endpoint, api_key, provider, model
        self.timeout = timeout

    def generate(self, prompt: str, **options: Any) -> str:
        options = _provider_options(self.provider, options)
        if self.provider == "openai-responses":
            body = {"model": self.model, "input": prompt, **options}
        elif self.provider == "openai-chat":
            body = {
                "model": self.model,
                "messages": [{"role": "user", "content": prompt}],
                **options,
            }
        elif self.provider == "anthropic":
            body = {
                "model": self.model,
                "max_tokens": options.pop("max_tokens", 1024),
                "messages": [{"role": "user", "content": prompt}],
                **options,
            }
        elif self.provider == "gemini":
            body = {"contents": [{"parts": [{"text": prompt}]}], "generationConfig": options}
        else:
            raise ValueError(f"unsupported provider: {self.provider}")
        # Identify this client to compatible gateways that reject urllib's default user agent.
        headers = {
            "Content-Type": "application/json",
            "User-Agent": "OmniAgent/0.1.0",
        }
        if self.provider == "anthropic":
            headers.update({"x-api-key": self.api_key, "anthropic-version": "2023-06-01"})
        elif self.provider == "gemini":
            headers["x-goog-api-key"] = self.api_key
        else:
            headers["Authorization"] = "Bearer " + self.api_key
        request = urllib.request.Request(
            self.endpoint, data=json.dumps(body).encode(), headers=headers
        )
        with urllib.request.urlopen(request, timeout=self.timeout) as response:
            data = json.loads(response.read())
        if self.provider == "openai-responses":
            return "".join(
                item.get("text", "")
                for block in data.get("output", [])
                for item in block.get("content", [])
                if item.get("type") == "output_text"
            )
        if self.provider == "openai-chat":
            return data["choices"][0]["message"]["content"]
        if self.provider == "anthropic":
            return "".join(block.get("text", "") for block in data.get("content", []))
        return "".join(
            part.get("text", "")
            for candidate in data.get("candidates", [])
            for part in candidate.get("content", {}).get("parts", [])
        )
