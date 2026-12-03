"""Policy-gated outbound TCP connections for cooperative tool adapters.

Subprocesses launched by :class:`SubprocessRunner` run in a network namespace
with no external interfaces. Adapters that need networking should be given a
``CapabilityNetwork`` instance and use it instead of opening sockets directly.
Each connection is authorized against the canonical host and port before DNS
resolution or socket creation.
"""

from __future__ import annotations

import ipaddress
import re
import socket
from collections.abc import Callable
from typing import TYPE_CHECKING

from .policy import CapabilityKind, PolicyRequest

if TYPE_CHECKING:
    from .policy import Decision, Policy

_MAX_TIMEOUT_SECONDS = 60.0
_DNS_LABEL = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")


class NetworkDeniedError(PermissionError):
    """A policy denial raised before any name lookup or network activity."""

    def __init__(self, host: str, port: int, decision: Decision) -> None:
        self.host = host
        self.port = port
        self.decision = decision
        super().__init__(decision.reason or f"network connect denied: {host}:{port}")


class CapabilityNetwork:
    """Open TCP connections only when an explicit network rule allows them.

    A policy resource is ``hostname:port`` or ``[ipv6]:port``. Hostnames are
    lowercased and IDNA-normalized before the decision, so equivalent spellings
    share one grant. This facade is intended to be injected into adapters; it
    does not make raw sockets safe inside arbitrary Python code.
    """

    def __init__(
        self,
        policy: Policy,
        *,
        invocation_id: str = "",
        on_decision: Callable[[Decision], None] | None = None,
    ) -> None:
        from .policy import Policy

        if not isinstance(policy, Policy):
            raise TypeError("policy must be a Policy")
        if (
            not isinstance(invocation_id, str)
            or len(invocation_id) > 256
            or "\x00" in invocation_id
        ):
            raise ValueError("invocation_id must be a string of at most 256 characters")
        if on_decision is not None and not callable(on_decision):
            raise TypeError("on_decision must be callable")
        self._policy = policy
        self._invocation_id = invocation_id
        self._on_decision = on_decision

    @staticmethod
    def _endpoint(host: str, port: int) -> tuple[str, str]:
        if not isinstance(host, str) or not host or len(host) > 253 or "\x00" in host:
            raise ValueError("host must be a nonempty hostname or IP address")
        if type(port) is not int or not 1 <= port <= 65535:
            raise ValueError("port must be an integer from 1 to 65535")
        if host.startswith("[") and host.endswith("]"):
            host = host[1:-1]
        if any(char.isspace() for char in host) or "/" in host or "\\" in host or "%" in host:
            raise ValueError("host contains an invalid character")
        try:
            address = ipaddress.ip_address(host)
        except ValueError:
            if ":" in host:
                raise ValueError("invalid IP address") from None
            try:
                canonical = host.rstrip(".").encode("idna").decode("ascii").lower()
            except UnicodeError as exc:
                raise ValueError("host is not a valid IDNA name") from exc
            if (
                not canonical
                or len(canonical) > 253
                or any(not _DNS_LABEL.fullmatch(label) for label in canonical.split("."))
            ):
                raise ValueError("host is not a valid DNS name") from None
            return canonical, f"{canonical}:{port}"
        canonical = address.compressed.lower()
        resource_host = f"[{canonical}]" if address.version == 6 else canonical
        return canonical, f"{resource_host}:{port}"

    def connect(
        self,
        host: str,
        port: int,
        *,
        timeout_seconds: float = 5.0,
    ) -> socket.socket:
        """Connect to an explicitly permitted TCP endpoint.

        The caller owns the returned socket and must close it. DNS resolution
        happens only after an allow decision; grants should name the exact
        hostname and port when DNS is used, or the exact IP and port otherwise.
        """
        import math

        if isinstance(timeout_seconds, bool) or not isinstance(timeout_seconds, (int, float)):
            raise ValueError(f"timeout_seconds must be in (0, {_MAX_TIMEOUT_SECONDS}]")
        try:
            timeout = float(timeout_seconds)
        except OverflowError:
            timeout = float("inf")
        if not math.isfinite(timeout) or not 0 < timeout <= _MAX_TIMEOUT_SECONDS:
            raise ValueError(f"timeout_seconds must be in (0, {_MAX_TIMEOUT_SECONDS}]")
        canonical_host, resource = self._endpoint(host, port)
        decision = self._policy.evaluate(
            PolicyRequest(
                action="connect",
                kind=CapabilityKind.NETWORK,
                resource=resource,
                invocation_id=self._invocation_id,
            )
        )
        if self._on_decision is not None:
            self._on_decision(decision)
        if not decision.allowed:
            raise NetworkDeniedError(host, port, decision)
        return socket.create_connection((canonical_host, port), timeout=timeout)
