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

## Source domains and dependency direction
- `src/portraitune/contracts/` owns versioned public contracts and has no runtime
  dependencies on providers, orchestration, storage or image handling.
- `src/portraitune/providers/` owns provider adapters and may use configuration,
  contracts, image validation and shared HTTP helpers, but not orchestration or
  persistence.
- The package root holds single-module runtime components and orchestration;
  modules remain separate while each has one cohesive responsibility.
- Governance enforces the approved source directories, these dependency
  boundaries and acyclic imports in `scripts/check_repository.py`.
- Governance reports advisory exact-token duplicate blocks (64+ Python tokens);
  it ignores comments and whitespace and is not a pass/fail gate.

## Boundaries
- portraitune-web owns customer-facing presentation.
- portraitune-monitoring owns operational presentation.
- Neither frontend duplicates core business logic.
- Provider-specific behavior remains inside provider adapters.

## Data
Original photographs are immutable.
Private data resides outside Git repositories.
Structured execution and evaluation evidence resides in SQLite.
HTTP access logging is suppressed; local runtime state and artifacts remain in
the private data root.

## Contracts and runtime
- Pydantic models for the v1 contracts: `src/portraitune/contracts/v1.py`.
- Frontend-consumable JSON Schemas: `schemas/v1/*.schema.json`.
- Private runtime root defaults to `%LOCALAPPDATA%/Portraitune` or
  `~/.local/share/portraitune`; `PORTRAITUNE_DATA_DIR` overrides it.
- SQLite stores execution state, cache keys, artifact references and provenance.
- Originals are content-addressed and never overwritten. Derived artifacts
  expire according to `PORTRAITUNE_RETENTION_DAYS`.
- Provider adapters use documented direct APIs; no route or model is silently
  substituted. TextGenHub browser routes do not implement photo-byte analysis
  or image editing and are not used for those operations.
- Graphify is developer-only navigation tooling. Use incremental `graphify update .`
  and optional local `graphify hook install`; private inputs and generated graph
  data are excluded by `.graphifyignore` and `.gitignore`.

## Principles
Deterministic orchestration, bounded execution, explicit capabilities,
independent evaluation, reproducible experiments and minimal dependencies.

## Future hosted deployment constraints
This local, single-user design is not safe for public exposure. A hosted service
would require tenant-scoped authorization and storage, isolated credentials and
jobs, explicit consent and deletion, audited access, network-egress controls,
per-tenant concurrency and hard cost budgets, and defined backup, retention, and
data-residency policies. None of those hosted-service controls are implemented.
