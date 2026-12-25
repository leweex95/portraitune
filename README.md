# Portraitune

Core photo optimization, evaluation and experimentation engine.

## Development

Read AGENTS.md before making changes.
See docs/ARCHITECTURE.md for repository boundaries.
See docs/EVALUATION.md for M3 evidence acceptance criteria and limitations.

Python 3.12+ and uv are required.

```powershell
uv sync --frozen --all-groups
uv run pytest -q
uv run ruff check .
uv run pyright
uv run python scripts/check_repository.py
uv run portraitune --help
```

Private originals, results, prompts and execution state are stored outside
the checkout. Paid inference is disabled unless explicitly authorized and
configured; see `docs/operations.md`.
