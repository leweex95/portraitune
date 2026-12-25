# Architecture

## Responsibility
Own all product logic, provider integrations, prompts, photo optimization,
evaluation, experimentation, scheduling and persistence.

## Components
- Providers: TextGenHub and direct API adapters.
- Optimization: assessment, planning, editing and selection.
- Evaluation: identity, authenticity, quality and regression testing.
- Experiments: repeated sampling and champion-challenger evaluation.
- Storage: private artifacts, SQLite and execution provenance.
- Contracts: versioned interfaces consumed by frontend repositories.
- CLI: operational entry points.

## Boundaries
- portraitune-web owns customer-facing presentation.
- portraitune-monitoring owns operational presentation.
- Neither frontend duplicates core business logic.
- Provider-specific behavior remains inside provider adapters.

## Data
Original photographs are immutable.
Private data resides outside Git repositories.
Structured execution and evaluation evidence resides in SQLite.
Runtime logs are external and retained for seven days.

## Contracts and runtime
- Pydantic v1 definitions: `src/portraitune/contracts/v1.py`.
- Frontend-consumable JSON Schemas: `schemas/v1/*.schema.json`.
- Private runtime root defaults to `%LOCALAPPDATA%/Portraitune` or
  `~/.local/share/portraitune`; `PORTRAITUNE_DATA_DIR` overrides it.
- SQLite stores execution state, cache keys, artifact references and provenance.
- Originals are content-addressed and never overwritten. Derived artifacts
  expire according to `PORTRAITUNE_RETENTION_DAYS`.
- Provider adapters use documented direct APIs; no route or model is silently
  substituted. TextGenHub browser routes do not implement photo-byte analysis
  or image editing and are not used for those operations.

## Principles
Deterministic orchestration, bounded execution, explicit capabilities,
independent evaluation, reproducible experiments and minimal dependencies.
