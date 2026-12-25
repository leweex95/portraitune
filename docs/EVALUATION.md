# Evaluation, Experiments, and Evidence Limits

This document is the acceptance and evidence boundary for M3 evaluation features.
The core owns canonical contracts, calculations, private persistence, and
promotion gates. Web and monitoring repositories present those contracts.

## Evidence status

| Evidence | Meaning | Permitted use |
| --- | --- | --- |
| `fixture` / `provisional` | Deterministic test fixtures or fewer than 20 independent subject groups | Validate contracts, storage, and calculation mechanics only |
| `estimated` | Explicitly estimated provider cost or other estimated value | Planning only; never represented as measured |
| `measured` | Recorded runtime evidence with the metric's required denominator and coverage | Descriptive reporting within its stated definition and limitations |
| `unavailable` | No qualifying observations exist | No inference about quality or safety |
| `blocked` calibration | Identity threshold evidence or class/subject coverage is insufficient, or fixture evidence is present | Keep the existing fail-closed runtime identity gate; no empirical threshold |

Any fixture generation keeps dashboard metrics provisional and blocks empirical
calibration. Fixture results are not human judgments, quality evidence,
independent live executions, or grounds for experiment promotion.

## Evaluation acceptance criteria

| Area | Acceptance condition | Current M3 evidence |
| --- | --- | --- |
| Immutable manifests | Pin original artifact hashes, prompt versions, configuration identities, subject groups, and non-overlapping partitions | Contract, service, and API fixture tests |
| Generation provenance | Persist execution, cache/replicate status, model identity, and fixture/live origin | Contract and fixture integration tests; no live provider validation |
| Human judgments | Persist explicit reviewer input against manifest provenance; reject duplicate reviewer labels and reload reviewer-specific status | UI request-flow mocks and API contract tests; no empirical labels supplied |
| Blinded preferences | Randomize candidate side, keep task identifiers opaque, expire tasks, and bind submissions to the task reviewer | Store/API and browser mechanics tests using fixtures |
| Metrics | Publish definitions, units, denominators, subject counts, status, and uncertainty where available | Deterministic calculation tests; fixture values remain provisional |
| Identity calibration | At least 20 reviewed calibration subject groups, at least 5 in each identity class, then at least 20 reviewed held-out groups with 5 in each class and usable embedding scores | Blocked: live evidence, embedding weights, and reviewed references are unavailable |
| Experiments | Compare paired subject groups on predefined identity, authenticity, quality, adherence, reliability, and cost gates | Deterministic gate tests; no empirical champion/challenger result |
| Promotion | Every gate passes on eligible evidence and a named human explicitly approves; rollback is also explicit | Core enforces the gate and records events; no promotion is authorized by fixture evidence |
| Monitoring | Consume the canonical dashboard and manifest API; label provisional, estimated, unavailable, and blocked states | Static build and browser/contract-compatibility tests |
| Scheduled execution | Run recurring benchmark or drift jobs with bounded budgets and auditable execution records | Not implemented or verified |

## Calibration and promotion boundaries

Identity thresholds are selected only from the calibration partition and
reported on a separate held-out partition. Related photos and variants must
remain in one subject group and cannot cross partitions. Ambiguous, conflicting,
missing, or unavailable identity evidence continues to require human review;
benchmark results do not silently change the runtime identity threshold.

Experiments require paired evidence and predefined gates. Insufficient evidence
stays `insufficient_evidence`; a passing comparison becomes
`awaiting_human_approval`, never an automatic promotion. The monitoring
dashboard is read-only and has no promotion or rollback controls.

## External blockers and non-claims

- Live provider validation was not run; paid inference was not authorized.
- Facial embedding weights and empirical similarity calibration were not
  available.
- No empirical human labels or quality conclusions were created.
- No scheduled execution or production promotion was run.
- Browser/API fixtures verify interface mechanics only; they do not establish
  identity preservation, visual quality, provider reliability, cost, or model
  drift in production.

Revisit these blockers only with authorized provider access, appropriate
embedding assets, actual reviewed references, and a separately approved
evaluation plan. Do not weaken the fail-closed checks to make the dashboard
appear complete.
