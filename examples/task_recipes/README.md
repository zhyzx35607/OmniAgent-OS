# Summarize a local text file

This portable recipe asks for a UTF-8 text file each time it runs. Its saved definition contains the reusable instructions and an empty attachment field. `example-report.txt` is a sample input.

Import the recipe into a workspace library and preview the complete request with the sample file.

```sh
python3 -m omniagent.cli recipe import examples/task_recipes/summarize-local-text.json --store .folder_tasks/task-recipes
python3 -m omniagent.cli recipe preview summarize-local-text --file document=examples/task_recipes/example-report.txt --store .folder_tasks/task-recipes
```

Run it with the same file input and workspace paths.

```sh
python3 -m omniagent.cli recipe run summarize-local-text --file document=examples/task_recipes/example-report.txt --store .folder_tasks/task-recipes --trace .folder_tasks/runs.sqlite --scheduler .folder_tasks/scheduler.jsonl --artifacts .folder_tasks/artifacts
```

Recipe runs use the existing approval gate. If the command reports `approval_required`, repeat it with `--approve` to dispatch the task.
