# Local operations

Install with `uv sync --frozen --all-groups` on Python 3.12+. The default
private data root is `%LOCALAPPDATA%/Portraitune` on Windows and
`~/.local/share/portraitune` elsewhere. Set `PORTRAITUNE_DATA_DIR` to use
another directory outside Git.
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

Start the core API from the core checkout:

```powershell
uv run portraitune serve
```

In another terminal, run `npm ci` once and `npm run dev` from the
`portraitune-web` checkout. Open `http://127.0.0.1:4173`. Add photographs to
the private inventory, start a bounded optimization, then accept or reject
candidates and select/reorder the portfolio. The web client does not store
photos or duplicate optimization and portfolio rules.

For operational evidence, run `npm ci` once and `npm run dev` from the
`portraitune-monitoring` checkout; open `http://127.0.0.1:4174`. The dashboard
is read-only and distinguishes provisional, estimated, unavailable, blocked,
and measured results. It does not expose photographs or promotion controls.

## Benchmarking and recovery

Register a pinned benchmark through `POST /api/v1/evaluation/manifests` using
the `benchmark-manifest-create` contract. Start a benchmark run in the web
client with its benchmark ID/version and configuration ID; use the reviewer
and blinded-comparison workflows to record actual human judgments. Create an
experiment with `POST /api/v1/evaluation/experiments`, evaluate it at
`POST /api/v1/evaluation/experiments/{id}/evaluate`, and promote or roll back
only through `POST /api/v1/evaluation/experiments/{id}/promote` or
`POST /api/v1/evaluation/experiments/{id}/rollback` with explicit named
approval. Monitoring reports
`cost_per_accepted_image` only when sufficient observations exist; otherwise it
shows unavailable. The monitoring client remains read-only. Fixture or
estimated values are not empirical quality or cost results.

Inspect provider capabilities with `portraitune providers`. After a failed or
interrupted execution, use `portraitune executions list` and `show ID`; resume
only a saved queued/interrupted execution with `portraitune executions resume ID`.
Uncertain provider requests are never replayed automatically. For a failed or
interrupted optimization, inspect its run state before starting a new run;
configured budgets still apply.

## Scheduling and private-data deletion

`.github/workflows/scheduled-execution.yml` targets a self-hosted Windows
runner, serializes jobs, and runs daily at 02:00 UTC or by manual dispatch.
Execution is disabled unless `PORTRAITUNE_SCHEDULED_EXECUTION_ENABLED=1`,
the private data root and in-root request file are configured, and the
provider credentials and explicit spend/inference limits are present. The
workflow uploads no private media or execution outputs.

`portraitune cleanup` deletes expired analysis/derived files and stale
temporary files; originals are intentionally retained. There is no per-photo
delete workflow. To erase all local Portraitune data, stop the core and both
frontends, then use PowerShell to verify and remove the entire configured
`PORTRAITUNE_DATA_DIR` (default `%LOCALAPPDATA%\\Portraitune`):

```powershell
$root = if ($env:PORTRAITUNE_DATA_DIR) { $env:PORTRAITUNE_DATA_DIR } else { Join-Path $env:LOCALAPPDATA 'Portraitune' }
if (Test-Path -LiteralPath $root) {
  $root = (Resolve-Path -LiteralPath $root).Path
  $confirm = Read-Host "Type the exact path to erase all Portraitune data: $root"
  if ($confirm -cne $root) { throw "Path did not match; nothing was deleted." }
  Remove-Item -LiteralPath $root -Recurse -Force
}
```

This removes the database, prompts, model files, and all photos. Move any model
files you want to reuse outside that directory before erasing.

For browser integration tests, run `uv run python -m tests.fixture_api_server`
from the core checkout. This temporary API uses deterministic fake providers,
an isolated temporary data directory and disabled paid inference; it never
calls a live provider and deletes its data when stopped.
