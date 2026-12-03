# Capability-scoped tool execution

This package gives orchestration a deny-by-default policy boundary for tool
operations. A policy grants a typed capability for one resource and a finite
set of operations. Matching denies override allows; otherwise the most
specific matching grant wins, with a stable rule identifier breaking ties.
Decisions include the policy fingerprint, request, winning rule, and reason so
they can be recorded with an agent run.

`CapabilityFilesystem` accepts only relative POSIX paths beneath a pinned root
directory. It rejects `..`, absolute paths, and symlinks, uses descriptor-
relative `O_NOFOLLOW` traversal, checks policy before each operation, and
atomically replaces regular files on writes. `CapabilityNetwork` checks the
canonical host and port before resolving a name or opening a TCP socket; adapters
should receive this facade instead of raw network access.

`SubprocessRunner` authorizes the canonical executable path and applies strict
argument, environment, timeout, and output bounds. On Linux it uses bubblewrap
by default and fails closed if bubblewrap is unavailable. The child receives a
private PID and network namespace, a read-only runtime and declared
`read_only_roots`, plus only its invocation workspace as a writable host mount.
The granted executable is the only runtime executable exposed to the child;
the runner kills the process group and discovered descendants on timeout or
output overflow. `isolate=False` is available only for trusted local commands.

The policy facade protects operations that adapters perform through it. Python
code running in the orchestrator process can still bypass a facade by calling
`open()` or `socket` directly. Run semi-trusted code through the isolated
subprocess runner and pass only the specific roots and facades it needs.

Run the behavioral suite with:

```sh
python -m pytest omniagent/capability_sandbox
```

Run the deterministic limit and cleanup verification with:

```sh
python -m omniagent.capability_sandbox.cli verify --seed 61
```
