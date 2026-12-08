"""Cooperative pause and cancellation for a running agent task."""

from __future__ import annotations

import threading


class RunCancelled(Exception):
    """Raised at a run checkpoint after the user cancels a run."""


class RunControl:
    """Coordinate pause, resume, and cancellation at worker checkpoints."""

    def __init__(self) -> None:
        self._condition = threading.Condition()
        self._status = "running"

    @property
    def status(self) -> str:
        with self._condition:
            return self._status

    @property
    def is_paused(self) -> bool:
        return self.status == "paused"

    @property
    def is_cancelled(self) -> bool:
        return self.status == "cancelled"

    def pause(self) -> bool:
        """Pause at the next checkpoint. Return whether the state changed."""
        with self._condition:
            if self._status != "running":
                return False
            self._status = "paused"
            return True

    def resume(self) -> bool:
        """Resume a paused run and release workers waiting at checkpoints."""
        with self._condition:
            if self._status != "paused":
                return False
            self._status = "running"
            self._condition.notify_all()
            return True

    def cancel(self) -> bool:
        """Cancel the run and wake any workers waiting while it is paused."""
        with self._condition:
            if self._status == "cancelled":
                return False
            self._status = "cancelled"
            self._condition.notify_all()
            return True

    def checkpoint(self) -> None:
        """Wait while paused and raise when the run has been cancelled."""
        with self._condition:
            while self._status == "paused":
                self._condition.wait()
            if self._status == "cancelled":
                raise RunCancelled("run cancelled")
