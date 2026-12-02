# Capability-scoped tool sandbox

The crate accepts one JSON request per input line and emits one JSON audit record per line. Policy version `1` requires a stable `run_id`, explicit filesystem grants (`read` and `write`), a canonical executable allowlist, a network policy, and resource limits.

Filesystem paths and executable paths must exist when validation runs. The requested working directory must be covered by a read grant. Bubblewrap creates a fresh mount and network namespace. Only granted filesystem paths are mounted into the child namespace, so runtime directories needed by a dynamically linked executable, such as `/usr`, must appear as read grants. The inherited environment is cleared. On Unix, `memory_bytes` is applied as `RLIMIT_AS` before Bubblewrap launches. Write-only grants fail closed because the mount boundary cannot provide write access without read access.

Network `deny` is enforced with an isolated network namespace. Network `allow` records destination rules in the versioned policy. The current executor fails closed for non-empty destination lists because it has no destination-filtering network proxy. Empty destination lists run with the network namespace isolated.

Standard output and error are continuously drained and capped independently. The execution deadline kills the sandbox process. Audit records include the run ID, policy version, a stable FNV-1a policy fingerprint, a decision, a termination classification, truncation flags, and elapsed time. The fingerprint is for provenance correlation and is not a cryptographic signature.

The Python `SandboxInvocation` requires the policy run ID to match its invocation run ID. `invoke` checks that the emitted record retains that identity. Build and verify the JSONL fixture with:

```sh
cargo test --manifest-path omniagent/tool_sandbox/Cargo.toml
cargo clippy --manifest-path omniagent/tool_sandbox/Cargo.toml --all-targets -- -D warnings
cargo build --manifest-path omniagent/tool_sandbox/Cargo.toml
python omniagent/tool_sandbox/fixtures/verify.py target/debug/omniagent-tool-sandbox
```
