"""Provider-neutral LLM router with retries, circuit breaker, and offline engine."""

from __future__ import annotations

import json
import time
from dataclasses import dataclass
from typing import Any, Protocol


class Provider(Protocol):
    def generate(self, prompt: str, **options: Any) -> str: ...


class MockProvider:
    def generate(self, prompt: str, **options: Any) -> str:
        return json.dumps({"seed": options.get("seed", 0), "response": prompt}, sort_keys=True)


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
