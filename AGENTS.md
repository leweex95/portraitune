# Agent Instructions

## Precedence
Security and privacy > authorized scope and cost > correctness >
architectural integrity > complexity and style.

## Commands
- Governance runtime: Python 3.12.
- Governance: `python scripts/check_repository.py`
- CI: `.github/workflows/ci.yml`
- Product tooling is not initialized.
- The first implementation PR must establish executable tests and wire
  them into CI. Governance checks alone do not verify product behavior.
- Update this section whenever setup, test, lint or build commands change.

## Architecture and context
- Read `docs/ARCHITECTURE.md` before implementation.
- Use targeted searches; load only task-relevant context.
- `leweex95/portraitune` owns business logic and versioned contracts.
- `leweex95/portraitune-web` owns user-facing presentation.
- `leweex95/portraitune-monitoring` owns operational presentation.
- Frontends consume core contracts without duplicating core logic.
- `leweex95/portraitune/docs/ARCHITECTURE.md` is authoritative for
  shared architecture, contract ownership and cross-repository interfaces.
- The first contract implementation must establish canonical schema paths,
  versioning and compatibility tests in the core repository.
- Frontend architecture documents reference these contracts without
  duplicating their definitions.

## Security and privacy
- Never commit credentials, private photographs or personal data.
- Keep private data, runtime outputs and temporary files outside Git.
- Never log raw images, base64 media, private prompts or sensitive payloads.
- Preserve immutable originals and strip sensitive metadata from derivatives.
- Clean up temporary media on success and failure.
- Store generation and editing provenance in private structured records,
  independently of embedded image metadata.
- Preserve required authenticity and content credentials.
- Validate external and model-generated inputs before use.
- Never execute unvalidated model-generated commands, SQL or file writes.
- Tests use fixtures or mocks by default.
- Paid inference is disabled by default.
- Enable it only with explicit user authorization in the task or a
  subsequent approval, `PORTRAITUNE_ALLOW_PAID_INFERENCE=1` and
  configured expenditure limits.
- Agents must not enable paid inference or increase expenditure limits
  without user authorization.
- Missing authorization or capabilities must stop the affected operation
  with an explicit error. Never silently substitute providers or results.

## Implementation and execution
- Implement only requested functionality.
- Prefer existing code and standard-library functionality.
- Avoid speculative abstractions, dependencies and compatibility layers.
- Remove superseded code unless compatibility is required.
- Prefer deterministic orchestration and bounded execution.
- Enforce runtime retries, timeouts and cost limits programmatically.
- During development, allow two retries per operation and three
  diagnostic cycles per unresolved failure.
- Require new evidence before retrying; stop and report blockers.

## Repository hygiene
- Commit only necessary source, tests, configuration and documentation.
- Never commit temporary debugging scripts or generated reports.
- Remove temporary instrumentation before committing.
- Track outstanding work in GitHub Issues and evidence in PRs.
- Update canonical documentation instead of creating competing documents.

## Verification and delivery
- Test changed behavior and relevant integration boundaries.
- Reuse evidence only when its revision, inputs and environment are known
  and affected code, configuration and dependencies remain unchanged.
- Require all mandatory CI checks to pass on the exact PR head.
- Runtime changes require executable behavioral tests in CI.
- Governance-only CI is insufficient evidence of runtime correctness.
- Report skipped, unavailable or unverified checks explicitly.
- Never weaken tests or governance to obtain passing results.
- CI owns complexity measurement and documentation budgets.
- Justify complexity warnings in the PR; human review accepts exceptions.
- Never fragment cohesive code solely to satisfy LOC targets.
- Report verification commands, results, commit SHA and blockers.
- Never merge without explicit authorization.
