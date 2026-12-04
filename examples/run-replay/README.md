# Replay a saved run from a chosen step

This local example runs a deterministic three-step workflow through OmniAgent's existing
`ExecutionEngine`. Each step's inputs and outputs are saved in the artifact store. A replay reuses
saved results before the selected step, applies edited input there, and executes its downstream
steps into a new run with its own artifacts.

Install the project in editable mode, then create a saved source run:

```sh
python -m pip install -e '.[dev]'
omniagent run-replay create \
  --workflow examples/run-replay/workflow.json \
  --runs .run-replay/runs \
  --artifacts .run-replay/artifacts
```

The command prints a JSON record containing the source `run_id`. Copy that ID into the next
commands to inspect the replayable steps and their original inputs and outputs:

```sh
omniagent run-replay list SOURCE_RUN_ID \
  --runs .run-replay/runs
omniagent run-replay show SOURCE_RUN_ID \
  --runs .run-replay/runs \
  --artifacts .run-replay/artifacts
```

Inspect the proposed boundary and execution set, then replay from `research` after changing its
input:

```sh
omniagent run-replay plan SOURCE_RUN_ID \
  --step research \
  --input '"The launch moves to 25 June."' \
  --runs .run-replay/runs \
  --artifacts .run-replay/artifacts
omniagent run-replay replay SOURCE_RUN_ID \
  --step research \
  --input '"The launch moves to 25 June."' \
  --runs .run-replay/runs \
  --artifacts .run-replay/artifacts
```

The plan shows the saved input and output at `research`, the proposed replacement input, and the
steps to execute or reuse. The replay command compares source and replay outcomes and includes
artifact references for each changed output. Its JSON includes the new `replay_run_id`. Inspect the
saved replay record with the ID printed by that command:

```sh
omniagent run-replay show REPLAY_RUN_ID \
  --runs /tmp/run-replay/runs \
  --artifacts /tmp/run-replay/artifacts
```
