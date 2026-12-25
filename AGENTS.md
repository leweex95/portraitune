# Agent Instructions

## Precedence
Security and privacy > authorized scope and cost > correctness > architectural integrity > complexity and style.

## Commands
- Governance runtime: Python 3.12.
- Governance: `python scripts/check_repository.py`
- CI: `.github/workflows/ci.yml`
- Developer install/sync: `uv sync --frozen --all-groups`
- Runtime install/sync: `uv sync --frozen --no-dev`
- Tests: `uv run pytest -q`
- Lint: `uv run ruff check .`
- Type check: `uv run pyright`
- CLI: `uv run portraitune --help`
- Schemas: `uv run python scripts/export_schemas.py`
- Product data stays outside the checkout in `%LOCALAPPDATA%/Portraitune` (or `~/.local/share/portraitune`); override with `PORTRAITUNE_DATA_DIR`.
- Tests and behavioral checks run in CI; governance alone is insufficient.
- Update this section whenever setup, test, lint or build commands change.

## Code navigation
- Graphify is the only project-mandated agentic skill. Check that the harness
  provides the skill and `graphify --version` is available; do not assume or
  install optional skills. If unavailable, use targeted source searches.
- Prefer scoped graph queries over exhaustive repository scans.
- Refresh the local graph incrementally with `graphify update .`; verify findings
  against relevant source files.
- `graphify hook install` enables local post-change graph updates;
  `graphify hook status` checks installation. Hooks and graph output are local,
  optional developer tooling, not product runtime or CI requirements.
- Never load full graphs/reports unnecessarily or commit generated graph artifacts.
- `.graphifyignore` and `.gitignore` exclude private prompts, credentials, photos,
  runtime state and generated graph artifacts from scans and version control.

## Architecture and context
- Read `docs/ARCHITECTURE.md` before implementation.
- Use targeted searches; load only task-relevant context.
- `leweex95/portraitune` owns business logic and versioned contracts; `portraitune-web` owns user-facing presentation; `portraitune-monitoring` owns operational presentation.
- Frontends consume core contracts without duplicating core logic.
- `leweex95/portraitune/docs/ARCHITECTURE.md` is authoritative for shared architecture, contract ownership and cross-repository interfaces.
- The first core contract implementation establishes canonical schema paths, versioning and compatibility tests; frontend docs reference, but do not duplicate, those contracts.

## Source organization
- Organize by cohesive business domain and canonical dependency boundaries; extend existing modules and search for equivalent functionality first.
- Keep one implementation per responsibility; avoid generic dumping grounds, speculative/empty packages, and artificial fragmentation.
- Source domains are enforced by `scripts/check_repository.py`: package root for
  single-file runtime components, `contracts/` for versioned contracts, and
  `providers/` for adapters. The same check enforces dependency direction and
  rejects circular imports.
- Never commit one-time debugging/migration scripts; keep temporary diagnostics outside the repo and remove superseded code/instrumentation.

## Security and privacy
- Never commit credentials, private photos or personal data; keep runtime/private outputs outside Git and never log raw images, base64, prompts or sensitive payloads.
- Preserve immutable originals; strip sensitive metadata from derivatives without losing required authenticity/content credentials; clean temporary media on success and failure.
- Store provenance in private structured records, independent of embedded metadata. Validate external/model inputs; never execute unvalidated generated commands, SQL or file writes.
- Tests use fixtures/mocks by default. Paid inference stays disabled unless explicitly authorized, `PORTRAITUNE_ALLOW_PAID_INFERENCE=1`, and expenditure limits are configured.
- Agents must not enable paid inference or raise limits without authorization. Missing authorization/capability stops the operation explicitly; never silently substitute providers or results.

## Implementation and execution
- Implement only requested functionality; prefer existing/standard-library code and avoid speculative abstractions, dependencies and compatibility layers.
- Remove superseded code unless compatibility is required. Keep orchestration deterministic and bounded; enforce retries, timeouts and cost limits programmatically.
- During development, allow two retries per operation and three diagnostic cycles per unresolved failure. Require new evidence before retrying; stop and report blockers.

## Repository hygiene
- Commit only necessary source, tests, configuration and docs; never commit temporary debugging scripts/reports or instrumentation.
- Track outstanding work in GitHub Issues and evidence in PRs. Update canonical docs instead of creating competing documents.

## Verification and delivery
- Test changed behavior/integration boundaries. Reuse evidence only when revision, inputs and environment are known and affected code/config/dependencies are unchanged.
- Require all mandatory CI checks on the exact PR head; runtime changes need behavioral CI tests. Governance-only CI is insufficient.
- Report skipped/unavailable/unverified checks explicitly. Never weaken tests/governance. CI owns complexity/documentation budgets; justify complexity warnings in the PR, and never fragment cohesive code just to meet LOC targets.
- Report verification commands/results, commit SHA and blockers.
- Never merge without explicit authorization.
