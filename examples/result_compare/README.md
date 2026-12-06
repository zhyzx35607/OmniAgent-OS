# Compare two saved task results

These two small tasks use the existing agent file-task engine. Both read the same public event
brief and produce `launch-brief.md` plus `preview.svg`. Their instructions request different
writing and visual treatments so the saved results contain a text change and two image previews.

Run both tasks into one output directory so the existing workspace saves both runs together.

```sh
python -m omniagent.cli file-tasks run \
  --file examples/result_compare/source.md \
  --instruction-file examples/result_compare/launch-a.md \
  --out .test-tmp/result-compare --execution agent

python -m omniagent.cli file-tasks run \
  --file examples/result_compare/source.md \
  --instruction-file examples/result_compare/launch-b.md \
  --out .test-tmp/result-compare --execution agent
```

Copy the two `run_id` values printed by the commands. Compare and export a portable report using
the saved workspace data.

```sh
python -m omniagent.cli compare RUN_A RUN_B \
  --data-dir .test-tmp/result-compare/.runtime \
  --html .test-tmp/result-comparison.html --prefer RUN_B \
  --notes "I prefer the more legible event card."
```

Open the actual saved-run workspace to choose between the runs, inspect the text diff and SVG
previews, save notes, and download the preferred run's artifacts.

```sh
python -m omniagent.cli folder-tasks web \
  --data-dir .test-tmp/result-compare/.runtime
```

Open the printed folder-task workspace address and choose the two completed runs from Compare with
another run. The HTML summary embeds its supported text and image artifacts, so it can be opened
without the workspace server.
