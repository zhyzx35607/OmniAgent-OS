"""Async tool adapter that journals intent before any side effect."""

from __future__ import annotations

import asyncio
import hashlib
import inspect
import json
import uuid
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from omniagent.cancellation_runtime import (
    CancellationRequested,
    CancellationToken,
    await_or_cancel,
)
from omniagent.deadline_runtime import DeadlineContext

from .model import MAX_RESULT_BYTES, InvocationState, JournalEvent, payload_digest
from .store import JsonlJournal


def _now() -> str:
    return datetime.now(UTC).isoformat()


class JournalDispatcher:
    def __init__(self, journal: JsonlJournal) -> None:
        self.journal = journal

    async def invoke(
        self,
        tool: str,
        payload: Any,
        handler: Callable[..., Any],
        *,
        idempotency_key: str,
        invocation_id: str | None = None,
        at_most_once_supported: bool = False,
        deadline: DeadlineContext | None = None,
        transport_overhead_seconds: float = 0.0,
        cancellation: CancellationToken | None = None,
    ) -> Any:
        if cancellation is not None:
            await cancellation.checkpoint()
        # Reject stale work before journal state changes or invoking user code.
        if deadline is not None:
            child_deadline = deadline.child(transport_overhead_seconds=transport_overhead_seconds)
            remaining = child_deadline.ensure_live()
        else:
            child_deadline = None
            remaining = None
        digest = payload_digest(payload)
        existing = next(
            (
                item
                for item in self.journal.states().values()
                if item.idempotency_key == idempotency_key
            ),
            None,
        )
        if existing:
            if existing.tool != tool or existing.payload_digest != digest:
                raise ValueError("idempotency key conflicts with prior invocation")
            if existing.state == InvocationState.SUCCEEDED:
                return existing.result
            if existing.state == InvocationState.FAILED:
                raise RuntimeError(existing.error or "previous invocation failed")
            if existing.state == InvocationState.CANCELLED:
                raise asyncio.CancelledError
            if existing.state in (InvocationState.DISPATCHING, InvocationState.RETRYING) or (
                existing.state == InvocationState.UNCERTAIN and not at_most_once_supported
            ):
                raise RuntimeError("invocation outcome is uncertain; automatic redispatch refused")
            invocation_id = existing.invocation_id
            if existing.state == InvocationState.UNCERTAIN:
                self.journal.append(
                    JournalEvent(
                        invocation_id,
                        idempotency_key,
                        tool,
                        digest,
                        InvocationState.RETRYING,
                        _now(),
                        payload=payload,
                    )
                )
        invocation_id = invocation_id or str(uuid.uuid4())
        if existing is None:
            self.journal.append(
                JournalEvent(
                    invocation_id,
                    idempotency_key,
                    tool,
                    digest,
                    InvocationState.INTENDED,
                    _now(),
                    payload=payload,
                )
            )
            self.journal.append(
                JournalEvent(
                    invocation_id,
                    idempotency_key,
                    tool,
                    digest,
                    InvocationState.DISPATCHING,
                    _now(),
                    payload=payload,
                )
            )
        elif existing.state in (
            InvocationState.UNCERTAIN,
            InvocationState.RETRYING,
            InvocationState.INTENDED,
        ):
            self.journal.append(
                JournalEvent(
                    invocation_id,
                    idempotency_key,
                    tool,
                    digest,
                    InvocationState.DISPATCHING,
                    _now(),
                    payload=payload,
                )
            )
        try:
            kwargs: dict[str, Any] = {}
            if child_deadline is not None:
                remaining = child_deadline.ensure_live()
            try:
                signature = inspect.signature(handler)
                accepts_kwargs = any(
                    parameter.kind == inspect.Parameter.VAR_KEYWORD
                    for parameter in signature.parameters.values()
                )
                if at_most_once_supported:
                    kwargs["idempotency_key"] = idempotency_key
                if cancellation is not None and (
                    accepts_kwargs or "cancellation_token" in signature.parameters
                ):
                    kwargs["cancellation_token"] = cancellation
                if remaining is not None and (
                    accepts_kwargs or "deadline_remaining_seconds" in signature.parameters
                ):
                    assert child_deadline is not None
                    kwargs["deadline_remaining_seconds"] = child_deadline.remaining_seconds()
            except (TypeError, ValueError):
                if at_most_once_supported:
                    kwargs["idempotency_key"] = idempotency_key
            result = handler(payload, **kwargs)
            if inspect.isawaitable(result):
                result = (await await_or_cancel(result, cancellation)
                          if cancellation is not None else await result)
            elif cancellation is not None:
                await cancellation.checkpoint()
            if child_deadline is not None:
                # A response that arrives after expiry is unusable even if the
                # remote operation completed; journal recovery treats it as uncertain.
                child_deadline.ensure_live()
            try:
                encoded_result = json.dumps(
                    result,
                    sort_keys=True,
                    separators=(",", ":"),
                    ensure_ascii=False,
                    allow_nan=False,
                ).encode("utf-8")
            except (TypeError, ValueError) as exc:
                raise ValueError("tool result must be JSON serializable") from exc
            if len(encoded_result) > MAX_RESULT_BYTES:
                result = {
                    "truncated": True,
                    "sha256": hashlib.sha256(encoded_result).hexdigest(),
                    "bytes": len(encoded_result),
                }
            self.journal.append(
                JournalEvent(
                    invocation_id,
                    idempotency_key,
                    tool,
                    digest,
                    InvocationState.SUCCEEDED,
                    _now(),
                    result=result,
                )
            )
            return result
        except (asyncio.CancelledError, CancellationRequested) as exc:
            current = self.journal.states()[invocation_id]
            if current.state == InvocationState.DISPATCHING:
                reason = (
                    cancellation.cancellation.reason.value
                    if cancellation is not None and cancellation.cancellation
                    else getattr(getattr(exc, "reason", None), "value", "cancelled")
                )
                self.journal.append(
                    JournalEvent(
                        invocation_id,
                        idempotency_key,
                        tool,
                        digest,
                        InvocationState.CANCELLED,
                        _now(),
                        error=reason,
                    )
                )
            raise
        except BaseException as exc:
            current = self.journal.states()[invocation_id]
            if current.state == InvocationState.DISPATCHING:
                state = (
                    InvocationState.UNCERTAIN
                    if not isinstance(exc, ValueError)
                    else InvocationState.FAILED
                )
                detail = (
                    "tool outcome could not be confirmed"
                    if state == InvocationState.UNCERTAIN
                    else str(exc)
                )
                self.journal.append(
                    JournalEvent(
                        invocation_id,
                        idempotency_key,
                        tool,
                        digest,
                        state,
                        _now(),
                        error=f"{type(exc).__name__}: {detail}"[:512],
                    )
                )
            raise
