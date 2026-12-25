# Local operations

Install with `uv sync --frozen` on Python 3.12+. The default private data root
is `%LOCALAPPDATA%/Portraitune` on Windows and `~/.local/share/portraitune`
elsewhere. Set `PORTRAITUNE_DATA_DIR` to use another directory outside Git.
`portraitune config validate` checks and initializes the private root.

Ingest 10–20 photographs with `portraitune ingest PHOTO...`. Identical
originals are deduplicated by SHA-256. Originals are immutable; execution
outputs, prompt text, the SQLite database and temporary media remain private.
Use `portraitune providers` to inspect evidence status.

For a manual execution, put the prompt in a file under the private root and
run:

```powershell
uv run portraitune execute --operation analyze --provider openai `
  --model MODEL --artifact ARTIFACT_ID --prompt-file "$env:LOCALAPPDATA\Portraitune\prompt.txt" `
  --prompt-version v1
```

Use `--operation edit` for editing. Repeat `--artifact` to target multiple
originals. Add `--independent` for an explicit replicate that bypasses both
cache reads and cache writes. `portraitune executions list|show ID|resume ID`
manages saved execution state. Completed task outputs are not repeated;
uncertain provider requests are retained as uncertain and never replayed
automatically. `portraitune cleanup` removes expired derived/analysis files;
originals are retained.

Paid inference is blocked unless all are configured: explicit
`PORTRAITUNE_ALLOW_PAID_INFERENCE=1`, `PORTRAITUNE_MAX_SPEND_USD`,
`PORTRAITUNE_REQUEST_COST_RESERVE_USD`, and per-run inference/generation limits.
The reserve must be positive and no larger than the total cap. API keys are
read from `OPENAI_API_KEY` and `GEMINI_API_KEY` (or `GOOGLE_API_KEY`). Do not
put these values in command arguments, files under Git, logs, or artifacts.

The scheduled workflow targets the documented `self-hosted, Windows` runner
labels and serializes runs. It validates Python/uv and the private root. Actual
execution remains disabled until `PORTRAITUNE_SCHEDULED_EXECUTION_ENABLED=1`
is configured, and the private request file and provider secrets are supplied.
The request file must be inside the private data root. No photos or outputs
are uploaded as workflow artifacts.

## Local web review

Start the loopback API with `uv run portraitune serve` and the separate web
client with `npm run dev` from the `portraitune-web` checkout. The client is
served at `http://127.0.0.1:4173`; it consumes the versioned API at
`http://127.0.0.1:8765/api/v1`. Keep both services on loopback. The web client
does not store photos or duplicate optimization and portfolio rules.

For browser integration tests, run `uv run python -m tests.fixture_api_server`
from the core checkout. This temporary API uses deterministic fake providers,
an isolated temporary data directory and disabled paid inference; it never
calls a live provider and deletes its data when stopped.
