# Folder task example

This example applies one instruction independently to the three synthetic meeting notes in `notes/`. Each source gets its own result while preserving its relative path. The included notes are safe sample data; for real documents, remember that their text is sent to the provider you configure.

## Configure a provider

The default is OpenAI Responses with model `gpt-4.1-mini`. Set `OPENAI_API_KEY` in your environment using your usual secret manager or local secret-loading method. Do not put a key in this repository, a command that will be saved in shell history, or smoke output. You can check that the variable is set without displaying it:

```sh
test -n "${OPENAI_API_KEY:-}" && echo "OpenAI credential is configured"
```

To use another provider, set `OMNIAGENT_PROVIDER` to `openai-chat`, `anthropic`, or `gemini` and configure `OPENAI_API_KEY`, `ANTHROPIC_API_KEY`, or `GEMINI_API_KEY` as appropriate. `OMNIAGENT_API_KEY` can supply the credential instead. `OMNIAGENT_MODEL` selects a model; `OPENAI_BASE_URL` changes the OpenAI API base URL; `OMNIAGENT_ENDPOINT` overrides the complete API URL. The request uses the configured credential and sends one document at a time. The application does not fall back to a mock provider.

## Reproduce the CLI run

Use Python 3.12 or newer in an activated virtual environment, then install the local package:

```sh
python -m pip install -e '.[dev]'
```

From the repository root, run:

```sh
python -m omniagent.folder_tasks run \
  --input examples/folder_tasks/notes \
  --instruction-file examples/folder_tasks/action-items.md \
  --out .smoke/folder-tasks
```

The command should report three completed documents and zero failures. The output contains one `.result.md` file for every input, a `manifest.json`, and `results.zip`. `.smoke/` is ignored by Git; remove it when you are done with `rm -rf .smoke`.

## Reproduce the web application run

In one terminal, start the actual local web server with the same configured provider:

```sh
python -m omniagent.folder_tasks web \
  --host 127.0.0.1 \
  --port 8765 \
  --data-dir .smoke/web-folder-tasks
```

Open <http://127.0.0.1:8765/folder-tasks>, choose `examples/folder_tasks/notes`, and paste the instruction from `examples/folder_tasks/action-items.md`. Select **Run on folder**. The result view should show all three documents as complete and offer individual results plus a ZIP download. Run data stays under `.smoke/web-folder-tasks`; stop the server with Ctrl-C.

Both runs make live provider requests and may incur provider usage charges. A missing or unauthorized credential produces failed documents in the manifest or web run; it is not replaced with a simulated success.
