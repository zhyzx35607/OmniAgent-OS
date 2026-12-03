# Selective reexecution

`selective_reexecution` plans reuse and reexecution from completed step manifests. Each manifest records canonical input and output SHA-256 digests, declared artifact reads, tool and policy identities, and a determinism classification. The planner reports changed steps, their dependency closure, the topological execution order, and any blocked or missing artifacts.

Run the seeded workflow verifier and 10,000-step benchmark from this directory.

```sh
python -m selective_reexecution.verify --seed 41 --graphs 200 --compare-full-reexecution
python -m selective_reexecution.bench --steps 10000 --change-fraction 0.01 --assert-identical-outputs --report-json
```

The CLI accepts a JSON object with a `steps` array of versioned manifests. Pass optional JSON files for changed inputs keyed by step ID, current tool versions keyed by tool name, current policy fingerprints keyed by step ID, and available artifact digests keyed by artifact key.

```sh
omniagent-selective-reexecution plan workflow.json --changed-inputs changed-inputs.json
omniagent-selective-reexecution execute workflow.json --changed-inputs changed-inputs.json
omniagent-selective-reexecution verify workflow.json --changed-inputs changed-inputs.json --strict
```

The CLI executor runs the package's pure synthetic step operation. Integrations with agent runtimes can call `plan_reexecution` and execute its ordered `execute` steps through their existing runner. Steps with undeclared reads are conservatively invalidated. Nondeterministic and side-effecting steps require a matching `replay_contract` allow-list entry before reuse or reexecution.
