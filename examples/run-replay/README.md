# Replay a saved run with an edited input

This local example creates a saved three-step workflow, reviews a replay with a changed input,
then runs the saved configuration again. The replay is a new run linked to its source run, and its
steps produce fresh artifacts.

From the repository root, install the CLI and run the example:

```sh
python3 -m pip install -e '.[dev]'
RUNS=.run-replay/runs
ARTIFACTS=.run-replay/artifacts
SOURCE_JSON=$(omniagent run-replay create \
  --workflow examples/run-replay/workflow.json \
  --runs "$RUNS" --artifacts "$ARTIFACTS")
SOURCE_RUN_ID=$(printf '%s' "$SOURCE_JSON" | python3 -c 'import json, sys; print(json.load(sys.stdin)["run_id"])')

omniagent run-replay show "$SOURCE_RUN_ID" --runs "$RUNS" --artifacts "$ARTIFACTS"
omniagent run-replay plan "$SOURCE_RUN_ID" \
  --input 'research="The launch moves to 25 June."' \
  --runs "$RUNS" --artifacts "$ARTIFACTS"

REPLAY_JSON=$(omniagent run-replay replay "$SOURCE_RUN_ID" \
  --input 'research="The launch moves to 25 June."' \
  --runs "$RUNS" --artifacts "$ARTIFACTS")
printf '%s\n' "$REPLAY_JSON"
REPLAY_RUN_ID=$(printf '%s' "$REPLAY_JSON" | python3 -c 'import json, sys; print(json.load(sys.stdin)["run_id"])')
omniagent run-replay show "$REPLAY_RUN_ID" --runs "$RUNS" --artifacts "$ARTIFACTS"
```

The plan displays the saved launch configuration and the proposed `research` input before
execution. The replay's `run_id` identifies the new saved run, while `source_run_id` links it to
the original. The changed input flows into `draft` and `publish`; the replay's saved `draft` output
is `Launch update: The launch moves to 25 June.`

For a replay limited to one step and its downstream steps, the original boundary mode remains
available with `--step STEP --input JSON`:

```sh
omniagent run-replay replay "$SOURCE_RUN_ID" \
  --step research --input '"The launch moves to 25 June."' \
  --runs "$RUNS" --artifacts "$ARTIFACTS"
```
