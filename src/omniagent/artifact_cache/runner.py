"""Cache-aware tool invocation with run and provenance event reporting."""

from __future__ import annotations

import inspect
from collections.abc import Callable
from typing import Any

from .cache import ArtifactCache, ArtifactKey, Cacheability, CacheEvent


class CachedToolRunner:
    def __init__(self, cache: ArtifactCache, *, event_sink: Callable[[dict[str, Any]], None]):
        self.cache = cache
        self.event_sink = event_sink

    async def run(
        self,
        handler: Callable[[Any], Any],
        inputs: Any,
        *,
        key: ArtifactKey,
        cacheability: Cacheability,
        run_id: str,
        invocation_id: str,
        tool_provenance: dict[str, Any],
    ) -> Any:
        if not cacheability.reusable:
            self._emit(CacheEvent("bypass", key.digest, run_id, invocation_id,
                                  cacheability.bypass_reason, tool_provenance=tool_provenance))
            return await self._invoke(handler, inputs)

        decision = self.cache.lookup(key)
        if decision.reusable:
            provenance = decision.provenance or {}
            self._emit(CacheEvent("hit", key.digest, run_id, invocation_id, "cache_hit",
                                  provenance.get("run_id"),
                                  provenance.get("tool_provenance")))
            return decision.value
        self._emit(CacheEvent(
            "integrity_failure" if decision.reason == "integrity_failure" else "miss",
            key.digest, run_id, invocation_id, decision.reason,
            tool_provenance=tool_provenance,
        ))
        result = await self._invoke(handler, inputs)
        self.cache.put(key, result, provenance={
            "run_id": run_id,
            "invocation_id": invocation_id,
            "tool_provenance": tool_provenance,
        })
        return result

    def _emit(self, event: CacheEvent) -> None:
        self.event_sink(event.to_dict())

    @staticmethod
    async def _invoke(handler: Callable[[Any], Any], inputs: Any) -> Any:
        result = handler(inputs)
        return await result if inspect.isawaitable(result) else result
