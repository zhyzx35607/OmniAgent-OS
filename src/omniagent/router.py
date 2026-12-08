"""Provider-neutral LLM router with retries, circuit breaker, and offline engine."""

from __future__ import annotations

import json
import os
import re
import time
from dataclasses import dataclass
from typing import Any, Protocol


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
    ):
        self.providers = providers
        self.retries, self.threshold, self.cooldown, self.backoff = (
            retries,
            threshold,
            cooldown,
            backoff,
        )
        self.circuits = {name: Circuit() for name in providers}

    def generate(self, prompt: str, *, order: list[str] | None = None, **options: Any) -> str:
        failures = []
        for name in order or list(self.providers):
            if name not in self.providers:
                failures.append(f"{name}: unavailable")
                continue
            circuit = self.circuits[name]
            if circuit.open_until > time.monotonic():
                failures.append(f"{name}: circuit open")
                continue
            for attempt in range(self.retries + 1):
                try:
                    output = self.providers[name].generate(prompt, **options)
                    circuit.failures = 0
                    return output
                except Exception as exc:
                    failures.append(f"{name}: {exc}")
                    circuit.failures += 1
                    if circuit.failures >= self.threshold:
                        circuit.open_until = time.monotonic() + self.cooldown
                        break
                    if attempt < self.retries:
                        time.sleep(self.backoff * (2**attempt))
        raise RuntimeError("all providers failed: " + "; ".join(failures))


def configured_router_from_environment() -> LLMRouter:
    """Build an LLM router from the application's provider environment settings."""
    provider_name = os.environ.get("OMNIAGENT_PROVIDER", "openai-responses").strip().lower()
    if provider_name == "local-text":
        return LLMRouter({"local-text": LocalTextProvider()})
    model_defaults = {
        "openai-responses": "gpt-4.1-mini",
        "openai-chat": "gpt-4.1-mini",
        "anthropic": "claude-3-5-haiku-latest",
        "gemini": "gemini-2.0-flash",
    }
    if provider_name not in model_defaults:
        raise ValueError(
            "OMNIAGENT_PROVIDER 可选 local-text、openai-responses、openai-chat、anthropic 或 gemini"
        )
    model = os.environ.get("OMNIAGENT_MODEL", model_defaults[provider_name]).strip()
    if not model:
        raise ValueError("OMNIAGENT_MODEL must not be empty")
    key_names = {
        "openai-responses": "OPENAI_API_KEY",
        "openai-chat": "OPENAI_API_KEY",
        "anthropic": "ANTHROPIC_API_KEY",
        "gemini": "GEMINI_API_KEY",
    }
    api_key = os.environ.get("OMNIAGENT_API_KEY") or os.environ.get(key_names[provider_name])
    if not api_key:
        raise ValueError(
            f"No API credential found. Set OMNIAGENT_API_KEY or {key_names[provider_name]}"
        )
    endpoint = os.environ.get("OMNIAGENT_ENDPOINT")
    if not endpoint:
        if provider_name in {"openai-responses", "openai-chat"}:
            base = os.environ.get("OPENAI_BASE_URL", "https://api.openai.com/v1").rstrip("/")
            suffix = "/responses" if provider_name == "openai-responses" else "/chat/completions"
            endpoint = base if base.endswith(suffix) else base + suffix
        elif provider_name == "anthropic":
            endpoint = "https://api.anthropic.com/v1/messages"
        else:
            endpoint = (
                "https://generativelanguage.googleapis.com/v1beta/models/"
                f"{model}:generateContent"
            )

    from .providers import HTTPProvider

    return LLMRouter({provider_name: HTTPProvider(endpoint, api_key, provider_name, model)})
