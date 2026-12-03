# Selective reexecution

This package plans from completed step manifests and a verified artifact inventory. A manifest
records a canonical input digest, artifact read set, output digests, tool identity, policy
fingerprint, and determinism class. The planner follows artifact reads to build a dependency
graph, reports missing or changed artifacts and cycles, and returns a deterministic execution
order with direct changes, propagated reasons, the invalidation frontier, and reusable steps.

Use `omniagent-selective-reexecution plan trace.json` with a document containing `manifests`,
`external_artifacts`, optional `available_artifacts`, and optional change maps under `changes`.
The Python API is `plan_reexecution(manifests, external_artifacts=..., input_digests=...,
tool_identities=..., policy_fingerprints=...)`. Trace and capability-decision adapters are
read-only; they attach manifest evidence without invoking tools.

`omniagent-selective-reexecution execute` runs a deterministic synthetic workflow to demonstrate
selective cache reuse. It does not invoke real tools. A host agent runner can consume
`reexecute_steps` and execute those steps in the returned topological order. Nondeterministic or
side-effecting steps are not reusable without a non-empty explicit `replay_contract`.

From this directory, `python -m selective_reexecution.verify --seed 41 --graphs 200
--compare-full-reexecution` checks selective results against the independent full-run oracle.
`python -m selective_reexecution.bench --steps 10000 --change-fraction 0.01
--assert-identical-outputs --report-json` runs the benchmark used in CI.
