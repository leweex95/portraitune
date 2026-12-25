# Portraitune

Core photo optimization, evaluation and experimentation engine.

## Development

Read AGENTS.md before making changes.
See docs/ARCHITECTURE.md for repository boundaries.

Python 3.12+ and uv are required.

```powershell
uv sync --frozen
uv run python -m unittest discover -s tests -v
uv run portraitune --help
```

Private originals, results, prompts and execution state are stored outside
the checkout. Paid inference is disabled unless explicitly authorized and
configured; see `docs/operations.md`.
