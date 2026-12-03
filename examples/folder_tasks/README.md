# Folder task example

This example applies one instruction independently to the three synthetic meeting notes in `notes/`. Each source gets its own result while preserving its relative path. For real documents, their contents are sent to the configured model.

## Provider configuration

The default provider is OpenAI Responses with model `gpt-4.1-mini`. Configure `OPENAI_API_KEY` through a secret manager or another local environment-loading method before running the task. The application also accepts `OMNIAGENT_API_KEY`, which takes precedence over the provider-specific key. The credential is never written to the run manifest or result files.

```sh
export OMNIAGENT_PROVIDER=openai-responses
export OMNIAGENT_MODEL=gpt-4.1-mini
# Load OPENAI_API_KEY through your secret manager or local environment.
test -n "${OPENAI_API_KEY:-}${OMNIAGENT_API_KEY:-}" \
  && echo "OpenAI credential is configured"
```

`OPENAI_BASE_URL` optionally sets the OpenAI API base URL and defaults to `https://api.openai.com/v1`. `OMNIAGENT_ENDPOINT` overrides the complete request URL. For OpenAI Responses the default endpoint is `/responses` appended to the base URL. `OMNIAGENT_MAX_OUTPUT_TOKENS` defaults to `2048`. The other supported providers are `openai-chat`, `anthropic`, and `gemini`. Their credentials are `OPENAI_API_KEY`, `ANTHROPIC_API_KEY`, and `GEMINI_API_KEY`, with `OMNIAGENT_API_KEY` available for any provider. `OMNIAGENT_MODEL` selects the model.

`OMNIAGENT_POLICY` or `--policy` loads an existing OmniAgent policy. A matching `require_review` rule adds a pending item to the approval inbox and prevents the provider call until a person approves it. The web page provides approve and reject actions. The same items are available through the approval-inbox CLI, using `.smoke/web-folder-tasks/approvals.json` as its `--store` path when following the web example.

## Run from the command line

Use Python 3.12 or newer in an activated virtual environment, then install the local package:

```sh
python -m pip install -e '.[dev]'
```

From the repository root:

```sh
python -m omniagent.folder_tasks run \
  --input examples/folder_tasks/notes \
  --instruction-file examples/folder_tasks/action-items.md \
  --out .smoke/folder-tasks
```

With no policy requiring review, a successful run reports three completed documents and zero failures. It writes one `.result.md` file per source, a `manifest.json`, and `results.zip`. `.smoke/` is ignored by Git.

When the policy requires review, the command waits for decisions. In a second terminal, use the approval file printed by the command:

```sh
omniagent approval-inbox list --store .smoke/folder-tasks/.runtime/approvals.json
omniagent approval-inbox show ITEM_ID --store .smoke/folder-tasks/.runtime/approvals.json
omniagent approval-inbox approve ITEM_ID --store .smoke/folder-tasks/.runtime/approvals.json
```

The run resumes after approval. Rejecting an item leaves that document failed with the decision recorded in the run ledger.

## Run from the web application

Start the local application with the same provider configuration:

```sh
python -m omniagent.folder_tasks web \
  --host 127.0.0.1 \
  --port 8765 \
  --data-dir .smoke/web-folder-tasks
```

Open <http://127.0.0.1:8765/>, then choose **Folder tasks** in the application navigation. Select `examples/folder_tasks/notes`, paste the contents of `action-items.md`, and select **Run on folder**. The task page shows one status and result per source. Run state and results remain under `.smoke/web-folder-tasks`.

Add `--policy path/to/policy.json` to either command to use a policy file. Set `OMNIAGENT_POLICY` to load the same policy from the environment. Approval decisions in the web page are recorded in the folder run's event ledger and the local approval inbox.

Live requests may incur provider usage charges. A missing or unauthorized credential produces failed documents. The folder task never substitutes a mock response.
