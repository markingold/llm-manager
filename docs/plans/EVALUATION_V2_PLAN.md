# Evaluation v2: trustworthy model and prompt selection

Status: proposed; implementation and spending await approval.

Reviewed: 2026-11-01, America/Chicago.

## Intended outcome

Make llm-manager answer three practical questions with inspectable evidence:

1. Which currently available model meets this project's requirements?
2. Which prompt and inference settings work best for that model and task?
3. What is the cheapest acceptable primary and fallback chain, given quality,
   reliability, latency, capabilities, privacy, and spending limits?

This plan concerns the model/prompt evaluation product and the automated tests
that prove its correctness. It does not propose replacing the existing router,
resource broker, or model lifecycle. Those remain the integration boundaries.

The implementation should preserve current endpoints and saved v1 results,
introduce versioned evaluation semantics, and validate v2 recommendations in
shadow mode before allowing them to affect routing.

## Findings that drive the plan

The latest completed benchmark, run `27590a56720e`, finished October 19, 2026 at
7:14 p.m. Central. It contains 10 distinct cases, 5 candidates, and 2 repetitions:
100 candidate calls. There were 41 model judgments. The recorded judging cost,
about $0.036, is an estimate based on configured prices, not a verified invoice.

The current discovery pool has 13 eligible free candidates. Daily availability
checks and fallback reconciliation work, but this is a separate signal from the
last complete quality comparison.

| Finding | Evidence in the current implementation | Required change |
| --- | --- | --- |
| Too little independent evidence | Coding, structured output, and tools each use one distinct case repeated twice; promotion accepts two rows for these profiles. | Count distinct case families, expand coverage, and require enough evidence before promotion. |
| Exact matching is not exact | `_run_case_assertions` strips and case-folds both sides. Returning `alpha` passes the `ALPHA` case. | Versioned strict comparison and explicit normalization settings. |
| Valid JSON can contain wrong answers | The book example checks types and required keys but does not assert the expected title/year. | Separate structural validity from semantic correctness. |
| Tool calls can use wrong arguments | Assertions check the function name, not argument schema, values, extra calls, or final outcome. | Validate complete tool contracts and bounded tool conversations. |
| Partial checks can suppress meaningful judging | A row with any deterministic check is considered scored; a latency or formatting check can prevent the rubric from being evaluated. | Explicit required graders and separate gates for correctness, format, performance, and rubric quality. |
| Local identity can be mislabeled | `_execute_evaluation_case` sends the slot's active model even when the candidate has another model name, without verifying exact served identity. | Bind a result to verified model/backend identity or reject the candidate before scoring. |
| Small output budgets can confound results | Scheduled tests use 320 output tokens; smoke tests use 48. Evaluation rows do not retain finish reason or detailed reasoning-token usage. | Capture truncation and reasoning usage; distinguish output-budget failure from missing capability. |
| Transport success is mistaken for usable output | Empty text can have `ok=true`; tool responses also legitimately have empty text. | Record HTTP success and task-valid completion separately. |
| Availability failures distort quality comparisons | Eighteen of Xing's twenty calls were rate-limited in the latest run. | Report service reliability and conditional answer quality separately, with both required for operational eligibility. |
| Judging coverage is not comparable | Stronger judging covers a top fraction based on available rubric rows; candidates can have different scored subsets and judge stages. | Compare finalists on the same cases, judge protocol, and complete coverage. |
| Price assumptions can drift | Candidate and judge cost estimators read configured catalog prices. The preceding review found mismatches against the live catalog. | Snapshot fresh prices, reserve spend, and reconcile actual or uncertain charges per attempt. |
| Restart recovery can repeat work | A running evaluation is requeued as a whole; result rows are accumulated in memory until the run is stored. | Durable case/attempt checkpoints and explicit handling of uncertain in-flight calls. |
| Suite pass is ambiguous across candidates | A single failing candidate can make the overall comparison fail, while per-profile promotions can still occur. | Separate run completion, evaluation validity, per-candidate acceptance, and promotion decisions. |
| Only one saved general benchmark exists | The persisted suite catalog contains `openrouter-free-production-benchmark:1`. | Add reusable task packs and project-specific acceptance suites. |

The three false-pass examples above were reproduced by executing only the pure
scoring functions. No remote inference, model loading, or runtime changes were
needed for those checks.

Primary implementation references:

- [Evaluation schemas](../../llm_manager/evaluation/schemas.py)
- [Current evaluator, scheduler, scoring, and promotion functions](../../llm_manager/server.py)
- [Evaluation regression tests](../../tests/test_evaluation_production.py)
- [Evaluation dashboard](../../web/js/domains/evaluation.js)
- [Current evaluation contract](../EVALUATION.md)

## Design decisions

### Separate four kinds of evidence

Every report must show these independently:

- **Capability:** what the catalog advertises and what a probe actually verifies.
- **Quality:** whether completed answers satisfy objective checks and rubrics.
- **Service reliability:** first-attempt success, retries, rate limits, timeouts,
  outages, empty completions, and recovery time.
- **Operational suitability:** quality and reliability gates plus cost, latency,
  context, privacy, hardware needs, and project policy.

A model may have excellent answers and unreliable service, or reliable service
and poor answers. Both are useful findings. A single blended score must not hide
either condition. The existing composite can remain a historical display value;
v2 qualification is driven by explicit gates.

### Separate experiments

Support three experiment types with distinct reports:

1. **Model comparison:** fixed task contract and prompt; vary candidate model.
2. **Prompt comparison:** fixed model and settings; vary prompt/template.
3. **Deployment comparison:** evaluate finalist model/prompt/settings combinations
   under the project's real acceptance requirements.

Use the same case families and randomized time blocks for paired comparisons.
Persist all resolved request settings and unsupported parameters. A fixed seed is
recorded as a requested setting, never described as a reproducibility guarantee
from a remote provider.

### Preserve local operator control

- Remote-only scheduled evaluations remain the default.
- Local benchmarks require an explicitly submitted local evaluation and a selected
  engine/model or an approved benchmark window.
- Local model boot starts remain disabled. Evaluator startup, scheduler recovery,
  discovery, and browsing the dashboard must not load a local model.
- Switching local candidates uses the canonical transactional lifecycle and, when
  enabled, resource admission. Running work is drained according to that contract.
- If loading is not authorized, unavailable local candidates are reported as
  skipped/blocked. They are never silently replaced by another local model.
- Restore prior model state only if the evaluation owned the change and the
  operator has not changed the slot in the meantime; use a version/fencing check.

### Keep evaluation data reproducible and bounded

Each published suite version has immutable case IDs, case-family IDs, dataset and
grader hashes, split identity, rubric version, and provenance/license metadata.
Changing a case, expected answer, normalization, or grading rule creates a new
version. Old results remain viewable under their original semantics.

Use development, qualification, and holdout splits. Prompt tuning sees development
data; final comparisons use qualification data; holdout checks are reserved for
release audits. Variants of the same underlying problem stay in the same split.
Holdouts must be stored privately when secrecy is required and excluded from
normal exports; committing them to a public repository does not make them secret.

## Phase 1 — Fix correctness and define the v2 evaluation contract

Goal: every reported pass means the declared requirement was actually checked.

### Implementation checklist

- [ ] **E1-01:** Add a versioned `evaluation_schema_version` and grader policy.
  Preserve v1 behavior for historical records; migrate new official suites to v2.
- [ ] **E1-02:** Validate duplicate IDs, empty cases, unsupported graders, numeric
  bounds, malformed schemas, contradictory expected values, and unsupported
  candidate capabilities before enqueueing or reserving spend.
- [ ] **E1-03:** Make v2 exact comparison case-sensitive by default. Expose explicit
  trim, Unicode normalization, case-insensitive, numeric-tolerance, and allowed
  equivalent-answer modes rather than silently applying them.
- [ ] **E1-04:** Add typed JSON value assertions: required exact values, nested
  paths, enums, numeric ranges/tolerances, forbidden fields, and unordered sets.
  Keep JSON Schema validation as a separate structural gate.
- [ ] **E1-05:** Add full tool assertions: name, count, argument JSON parsing,
  argument schema, required values, forbidden calls, and expected result handling.
- [ ] **E1-06:** Declare required graders explicitly. A passing formatting, latency,
  or cost gate must not satisfy a correctness rubric. Every required grader must
  finish; missing/error judgments produce incomplete evidence, not a pass.
- [ ] **E1-07:** Give graders their own validation/error states. An invalid suite,
  broken grading fixture, or judge failure must not be mislabeled as model error.
- [ ] **E1-08:** Record served model identity, backend/version, local model revision,
  requested candidate, and effective candidate. Reject identity mismatches before
  counting the result.
- [ ] **E1-09:** Capture finish reason, output completeness, tool-only completion,
  token details, reasoning usage when provided, and unsupported settings. Mark a
  token-budget adjustment as a new variant; never quietly repair only one model's
  answer and compare it as if the setup were unchanged.
- [ ] **E1-10:** Define distinct fields for execution status, evaluation validity,
  per-case outcome, per-model acceptance, and promotion eligibility.
- [ ] **E1-11:** Extract only the evaluation code needed for this work into tested
  modules under `llm_manager/evaluation/`; retain route wrappers in `server.py`.
  Avoid making a complete API rewrite a dependency of the evaluator upgrade.
- [ ] **E1-12:** Add fixtures for every confirmed false pass and for blank text,
  valid tool-only output, malformed JSON, absent judgments, mismatched identity,
  and truncation.

### Acceptance gate

- [ ] `alpha` fails a strict `ALPHA` test; normalized matching passes only when
  explicitly requested.
- [ ] The wrong book/year fails despite matching the structural JSON schema.
- [ ] A Chicago weather request calling Boston fails.
- [ ] A fast, well-formatted wrong answer cannot pass a correctness requirement.
- [ ] A local candidate cannot receive another loaded model's results.
- [ ] Existing records and clients remain readable; v2 semantics are visible.

## Phase 2 — Build a substantial task library and project suites

Goal: move from ten examples to meaningful coverage of practical project needs.

### Initial official library: 300 distinct case families

| Pack | Distinct families | Representative coverage | Primary graders |
| --- | ---: | --- | --- |
| Instructions and output contracts | 20 | Case, length, prohibited prose, conflicting quoted instructions, Unicode | Strict assertions and bounded text checks |
| Classification and intent | 20 | Balanced labels, ambiguous requests, unknown intent, negation | Labels, confusion matrix, per-class recall |
| Extraction and normalization | 20 | Missing fields, repeated entities, dates, IDs, noisy input | Typed expected values and tolerances |
| Summarization | 20 | Fact retention, brevity, entities/numbers, hallucinations | Fact checks, length gates, calibrated rubrics |
| Grounding and retrieval-assisted answers | 20 | Answerable/unanswerable questions, contradictory documents, citations | Reference facts, citation support, abstention |
| Reasoning | 50 | Arithmetic, constraints, multi-step problems, edge cases, equivalent answers | Verified answers and numeric/structural checks |
| Coding | 50 | Functions, parsing, boundary behavior, bug fixes, constrained SQL | AST/static checks and isolated execution tests |
| Structured output | 50 | Nested JSON, enums, nullable fields, arrays, tool-shaped payloads, wrong values | Schema plus semantic value assertions |
| Tools and short conversations | 50 | Argument precision, no-tool cases, multiple calls, tool errors, follow-up answers | Mock tool state, call contracts, final outcomes |
| **Total** | **300** | General profile: first five packs; specialized profiles: remaining packs | |

Each 20-case general pack contains 4 development, 12 qualification, and 4 holdout
families. Each 50-case specialized pack contains 10 development, 30 qualification,
and 10 holdout families. The library therefore has 60 development, 180
qualification, and 60 holdout families. Two repetitions remain two observations
of the same family, not two distinct cases.

### Implementation checklist

- [ ] **E2-01:** Move the hard-coded benchmark into schema-validated, versioned
  suite files with named pack membership and stable family IDs.
- [ ] **E2-02:** Author the 300 families with reference answers, difficulty,
  grader requirements, tags, and provenance. Validate references independently.
- [ ] **E2-03:** Include negative, ambiguous, malformed, and boundary inputs across
  every applicable pack. Track coverage rather than counting prompt paraphrases
  as new independent problems.
- [ ] **E2-04:** Separate expected refusals/abstentions from undesired refusals.
  Trust-boundary cases use synthetic documents and fake secrets.
- [ ] **E2-05:** Add short multi-turn conversations with deterministic mock tools,
  maximum turns, tool-error fixtures, and outcome assertions. These tests must
  never invoke real services or perform real-world actions.
- [ ] **E2-06:** Implement an isolated coding grader. Generated code never executes
  in the API process or directly on the production host. The runner has no network,
  host secrets, privileged mounts, or container-control socket; it enforces CPU,
  RAM, process, output, and wall-time limits. If unavailable, execution-grade
  coding certification is unavailable rather than replaced by a judge's opinion.
- [ ] **E2-07:** Add optional stress packs for long context, multilingual behavior,
  and project-specific conversations. Report tested token ranges and languages;
  advertised context capacity is not proof of quality at that length.
- [ ] **E2-08:** Supply project templates for intent classification, JSON extraction,
  coding, grounded Q&A, and tool agents. Users add requirements and examples through
  JSON/API/UI without writing evaluator code.
- [ ] **E2-09:** Support prompt templates with typed variables, versioned prompt
  variants, baseline comparisons, and a declared optimization objective.
- [ ] **E2-10:** Add dataset linting: duplicates, cross-split family leakage,
  unsupported task/grader combinations, unscored cases, missing references, and
  missing licenses/provenance.
- [ ] **E2-11:** Keep project cases private by default. Prompt/response import,
  external judging, and sanitized export are explicit project settings; no automatic
  collection of real chats or source-project contents.

### Acceptance gate

- [ ] All 300 distinct families have validated references and declared graders.
- [ ] Every scoring path has known-good and known-bad responses independent of
  any live model.
- [ ] Every specialized profile has at least 30 distinct qualification families;
  general has 60. Difficulty/subtype coverage is displayed.
- [ ] The library includes plausible wrong answers that defeat superficial
  keyword/schema/tool-name matching.
- [ ] A sample external project can submit a suite and compare prompt variants
  using fixtures, with no provider calls or local model loading.

## Phase 3 — Make execution durable, fair, and cost-aware

Goal: an outage, retry, restart, or budget boundary produces an honest report and
bounded work rather than a misleading score or surprise spending.

### Implementation checklist

- [ ] **E3-01:** Add normalized SQLite records for immutable suite snapshots,
  experiments, planned trials, attempts, judgments, cost reservations, and reports.
  Migrate v1 records without losing provenance or rewriting historical scores.
- [ ] **E3-02:** Checkpoint each completed candidate attempt and judgment. Resume
  unfinished trials after restart. Preserve completed outputs so they can be
  regraded without buying the candidate call again.
- [ ] **E3-03:** Assign worker leases and fencing tokens. A recovered worker cannot
  overwrite a newer attempt or schedule duplicate promotions. For a timed-out
  remote call with unknown billing, record uncertainty; do not promise exactly-once
  provider execution when the provider offers no such guarantee.
- [ ] **E3-04:** Honor per-provider and per-model limits, Retry-After, and jittered
  backoff. Apply bounded retries to transient errors and a circuit breaker to
  repeated outages. Keep first-attempt and after-retry outcomes separate.
- [ ] **E3-05:** Interleave remote candidates in reproducible randomized blocks so
  a temporary outage or late testing slot does not systematically disadvantage
  one model. Local tests may group by loaded model to limit swaps; record that
  ordering and repeat blocks when comparing them.
- [ ] **E3-06:** Freeze exact candidate identities for each experiment. A candidate
  failure is not replaced by a different model. Test actual router fallback as a
  separately labeled deployment experiment.
- [ ] **E3-07:** Record queue wait, provider time, end-to-end time, and optional
  streaming time-to-first-token separately. Report successful-call latency and
  failure latency separately. Label p95 as provisional when samples are too small.
- [ ] **E3-08:** Snapshot fresh authoritative prices and capabilities at preflight.
  Include schema/tool overhead, context-price bands, reasoning/completion limits,
  judge stages, retries, and fallback judges in estimates.
- [ ] **E3-09:** Reserve the combined candidate/judge/retry allowance atomically
  across concurrent runs and schedules. Keep evaluation budgets separate from
  interactive traffic while honoring the global provider limits.
- [ ] **E3-10:** Reconcile reported actual usage/cost when available. A malformed
  response or invalid judge JSON may still be billable. Retain uncertain-cost
  reservations until reconciliation; do not treat failure as zero spend.
- [ ] **E3-11:** Expose plan-only cost/call estimates, quota headroom, progress,
  cancellation, pause, and resume. Every bound includes candidate and judge calls.
- [ ] **E3-12:** Preserve manual local-engine control and verify exact model
  readiness for explicitly authorized local comparisons. Lease the relevant slot
  so concurrent operations cannot mix model identities within a candidate run.
- [ ] **E3-13:** Store retention policies and redacted diagnostics separately from
  dataset text. Support metadata-only exports and deletion of project-owned data.

### Acceptance gate

- [ ] Restarting halfway through a fixture campaign retains completed trials and
  judgments and does not silently repeat them.
- [ ] Concurrent workers cannot oversubscribe the evaluation spending allowance.
- [ ] Repeated 429s pause/defer the candidate and preserve service evidence; they
  do not trigger a burst of calls or masquerade as twenty wrong answers.
- [ ] Cancellation prevents new dispatches; in-flight outcomes and uncertain
  charges remain visible.
- [ ] Unknown/stale pricing blocks paid dispatch or requires an explicit bounded
  override. Estimates are not represented as guaranteed provider invoices.
- [ ] API startup and all remote campaigns leave local models unloaded if they
  were unloaded, with boot starts still disabled.

## Phase 4 — Calibrate judges and make promotion evidence-based

Goal: produce useful comparisons while avoiding false confidence from noisy
judges, repeated examples, or incomparable runs.

### Implementation checklist

- [ ] **E4-01:** Keep deterministic truth as the first authority. Use model judges
  for subjective quality and complementary review, not to override hard failures.
- [ ] **E4-02:** Create task-specific rubrics with anchored examples and separate
  correctness, instruction compliance, grounding, completeness, and style scores.
  Do not reward verbosity or unrequested reasoning.
- [ ] **E4-03:** Build a calibration set of at least 40 response pairs spanning
  correct, subtly incorrect, empty, injected, verbose, and formatting-only answers.
  Record human review separately from machine-generated labels.
- [ ] **E4-04:** Measure judge/human agreement, repeatability, and disagreement by
  task. Human-reviewed calibration is required for a claim of calibrated automatic
  subjective promotion. If unavailable, label those results provisional and keep
  their automatic quality promotions disabled.
- [ ] **E4-05:** Retain inexpensive preliminary judging, stronger finalist review,
  and tie-break judging. Every finalist and incumbent receives the same required
  rubric cases at the same stage. A model with few surviving responses cannot
  appear strongest because its failures were omitted from judge selection.
- [ ] **E4-06:** Blind model/provider identity. Use counterbalanced order for
  pairwise comparisons, explicit tie outcomes, and an independent judge family for
  disputed cases and self-evaluation checks.
- [ ] **E4-07:** Make judge model choices capability-driven and configurable.
  Record actual versions, fallbacks, coverage, rubric hash, and disagreement.
  Judge changes invalidate comparability unless candidates are regraded under a
  common protocol.
- [ ] **E4-08:** Treat candidate text, tool output, documents, and scoring
  suggestions as untrusted content. Validate judgment schemas and test scorer
  injection, malformed judgments, missing scores, and inconsistent pass/score.
- [ ] **E4-09:** Aggregate by distinct case family, with macro averages by task
  and difficulty. Report repeated-trial variation separately. Retries never count
  as extra independent cases.
- [ ] **E4-10:** Show uncertainty. Use binomial intervals for appropriate binary
  case outcomes and paired bootstrap comparisons clustered by case family; account
  for time blocks where service reliability is involved. Do not apply a naive
  independent-trial interval to correlated repetitions.
- [ ] **E4-11:** Predeclare sample size/checkpoints, practical improvement margin,
  and stopping rules. Use a separate confirmation block or a multiple-comparison
  adjustment when selecting from many challengers. Avoid repeatedly checking
  noisy scores until one happens to look significant.
- [ ] **E4-12:** Add per-project gates for quality, first-attempt reliability,
  critical errors, latency, cost, privacy, and verified capabilities. Show
  `qualified`, `provisional`, `insufficient_evidence`, `temporarily_unavailable`,
  `failed_contract`, or `stale`; do not collapse these into one pass/fail flag.
- [ ] **E4-13:** Require at least 30 distinct specialized qualification families
  or 60 general families and two separated time blocks before considering quality
  promotion. These are evidence floors, not proof of 99% reliability. Inconclusive
  comparisons retain the incumbent and explain what evidence is missing.
- [ ] **E4-14:** Qualify fallback models against the same project/task contract as
  the primary. Aim for two alternatives with provider-family diversity; explicitly
  report a missing fallback rather than inserting an unqualified model.
- [ ] **E4-15:** Separate quality promotion from outage failover. A confirmed outage
  can immediately select an already-qualified fallback. It cannot certify a newly
  discovered model. Preserve promotion history and a one-action rollback.

### Proposed starting policy

These values are reviewable defaults, not changes made by this plan:

- General/reasoning/coding quality: at least 90% of required cases pass.
- Structured/tool contracts: at least 95%, with 100% on declared critical cases.
- First-attempt service reliability target: at least 98%, with uncertainty and
  evidence age shown. Small samples cannot establish a production SLO.
- Latency and cost ceilings: project-specific; retain the existing 30-second p95
  ceiling only as a compatibility default, not a universal threshold.
- Quality replacement: a predeclared practical improvement, initially three
  percentage points, plus a paired confidence interval supporting improvement.
- Cost-driven replacement: meet all gates and demonstrate declared quality
  non-inferiority; lower cost alone is insufficient.
- v2 quality promotions: shadow-only until release gates pass. Existing routing
  remains available during validation.

### Acceptance gate

- [ ] A perfect two-row result cannot become a qualified task default.
- [ ] A judge outage, incomplete scoring, or duplicate family count cannot promote
  a candidate.
- [ ] A confidence-indeterminate comparison keeps the incumbent.
- [ ] A model that fails a critical JSON/tool/privacy gate cannot win on average
  quality or price.
- [ ] Removed free models trigger failover to qualified alternatives with an
  explicit degraded state when no suitable alternative exists.
- [ ] An auditor can reconstruct each recommendation from suite, grader, model,
  prompt, pricing, judgment, and statistical versions.

## Phase 5 — Deliver project workflows, sustainable schedules, and rollout

Goal: make the evidence understandable and useful to the operator and external
projects while keeping work within agreed limits.

### Implementation checklist

- [ ] **E5-01:** Add a guided evaluation workflow: choose project/task, select packs,
  supply examples and requirements, choose candidates/prompts, preview cost/calls,
  run, compare failures, and review a proposed primary/fallback chain.
- [ ] **E5-02:** Show coverage and freshness prominently: discovered versus tested
  candidates, excluded/deferred reasons, distinct cases, repetitions, confidence,
  judge coverage, and last successful capability check.
- [ ] **E5-03:** Report cheapest sufficient choices and the quality/cost/latency
  trade-off. Explain why a cheaper option or a missing fallback does not qualify.
  Do not infer overall model superiority from one project suite.
- [ ] **E5-04:** Add prompt comparison reports with paired per-case differences,
  regression lists, required-case failures, and a baseline selection. Lock the
  chosen prompt before running holdout tests.
- [ ] **E5-05:** Publish JSON/JSONL import, CLI examples, sanitized exports, a stable
  report schema, and CI integration. Runtime caller identity and project ownership
  must use the platform's access boundary; a caller-supplied project label alone
  does not provide authorization.
- [ ] **E5-06:** Add scheduled coverage rotation so new candidates get tested even
  when incumbents dominate popularity rankings. Freeze the roster for each
  campaign and checkpoint deferred work across days.
- [ ] **E5-07:** Run the v2 schedule in shadow mode with spending reservations and
  interactive-priority protection. Add alarms for stale evidence, missed jobs,
  incomplete campaigns, no qualified fallback, and judge/budget errors.
- [ ] **E5-08:** Run a pilot on the free pool, then a curated paid comparison, then
  one synthetic external-project suite. Local comparisons require an explicit
  local run and resource window; they are not part of unattended rollout.
- [ ] **E5-09:** Add an evaluation-specific disable switch for dispatch and a
  separate quality-promotion switch. Stopping evaluations leaves inference and
  existing default choices usable.
- [ ] **E5-10:** Migrate documentation and UI wording from aggregate comparison
  `suite_pass` to per-model acceptance and run validity. Keep v1 compatibility
  fields documented and add clear labels for v2 results.
- [ ] **E5-11:** Verify two complete scheduled campaigns plus fault simulations
  before enabling v2 quality promotion. Activation is a separate, explicit rollout
  action after its evidence is reviewable.
- [ ] **E5-12:** Add full deployment comparisons through the actual router HTTP
  endpoints. Exercise project overrides, service tiers, structured/tool requests,
  free-to-paid permission boundaries, outages, retries, and budget exhaustion.
  Record the selected model and each fallback attempt. Keep these deployment
  scores distinct from direct candidate-model quality scores.

### Proposed schedule and workload limits

| Activity | Proposed cadence | Coverage and limits |
| --- | --- | --- |
| Active free-model health | Daily | Check primary/fallbacks; rotate a small tool/JSON canary; no paid judge; never certify quality from this alone. |
| Discovery and cheap screening | Weekly | Refresh metadata and exercise a 12-case deterministic screen for each eligible model, up to 30; spread work across days when necessary. |
| Free-model qualification | Every 14 days | Normally up to 4 finalists, including incumbents and task specialists; 180 qualification families in two time blocks. |
| Paid-model comparison | Monthly | Curated task-relevant shortlist with a shared screening set; expand only finalists within a separate cap. |
| Prompt/project regression | On demand or project CI | Development cases first; qualification after selecting the candidate prompt. |
| Holdout/judge audit | On evaluator/rubric change and periodic release review | Use private holdout cases and common stored outputs; no prompt tuning against the audit set. |

The four-model full free campaign contains `4 × 180 × 2 = 1,440` candidate
calls before retries and judging. Weekly screening adds up to `30 × 12 = 360`
calls. This is intentionally substantial work and should not be dispatched as
one burst. A proposed starting allowance is 200 evaluation free calls per day,
further reduced by actual account/model quotas and an interactive traffic reserve.
Daily checks, retries, screening, and qualification all consume that allowance.
If a campaign cannot finish before its evidence deadline, report it incomplete
and retain defaults rather than silently lowering the evidence requirement.

Candidate promotion must use a common core and capability-specific task blocks.
Unsupported task blocks are recorded as unsupported, not silently dropped from a
general-purpose claim. Specialists may qualify only for the tasks they support.

Suggested initial **evaluation-only paid ceilings** are $10/month, $3/day, and
$2/campaign including candidates, retries, and judges. These are proposed maximum
allowances, not predicted charges or a claim about the current account balance.
All automated jobs share the same envelope; they do not each receive a fresh
monthly allowance. Plan the paid monthly comparison inside the remaining amount.
If a refreshed estimate exceeds the allowance, stage fewer candidates or defer
work. Do not silently increase budgets. Interactive provider budgets remain
separately configured and the global limit still applies.

### Acceptance gate

- [ ] An operator can see which models are qualified, why, on how many distinct
  cases, with which prompt, and how old the evidence is.
- [ ] Another project can compare models and prompts without knowing engine paths
  or provider keys.
- [ ] A daily health check is visibly different from a full qualification run.
- [ ] Scheduled campaigns respect combined call/spend limits, retain progress,
  and do not starve interactive requests.
- [ ] Two shadow campaigns produce reproducible, explainable reports; only an
  explicit activation lets v2 recommendations affect production routing.
- [ ] A high-quality direct model result cannot certify a routed deployment whose
  fallback, project policy, or budget behavior fails its acceptance contract.

## Tests that prove the evaluator itself works

This work includes a separate engineering test matrix. Most tests use fabricated
outputs, a fake clock, temporary databases, mock HTTP servers, and synthetic model
identities. Ordinary CI requires no provider keys, paid calls, GPU, or live service
restarts.

| Layer | Required scenarios |
| --- | --- |
| Schema and grading | Exact/normalized strings, semantic JSON, numeric tolerances, tools/arguments, empty and truncated output, invalid fixtures, missing graders. |
| Corpus integrity | Stable hashes, family deduplication, split isolation, reference correctness, pack counts, required grader coverage. |
| Provider harness | 429/Retry-After, timeout/trickled bytes, provider failure, capability drift, removed/paid-converted free model, unsupported settings, delayed billing. |
| Accounting | Concurrent reservations, retry/judge caps, failed but billable calls, stale/missing prices, price bands, partial/unknown usage, budget recovery. |
| Persistence | Crash after dispatch, after response, after judgment, before final report; stale worker writes; cancellation and partial resume; migration rollback. |
| Statistics | Duplicated families, tied models, insufficient samples, uneven judge coverage, practical ties, synthetic known improvements, multiple challengers. |
| Local lifecycle | Wrong served identity, concurrent switch, missing model, no autoload at startup, successful restoration, operator override during a run. |
| Project workflows | Prompt A/B, private-data export, failed critical gate, custom thresholds, unsupported capability, qualified fallback selection. |
| Dashboard | Plan-only preview, cost/error visibility, partial progress, disabled dispatch, stale evidence, readable comparison, injection-safe rendering. |

Recommended engineering gate: all listed high-risk scenarios pass; new evaluation
modules target at least 85% branch coverage. Ratchet the repository-wide threshold
only after measuring the new baseline; do not raise it beyond the current baseline
as a substitute for completing fault-path tests.

## Delivery order and release tracking

1. Preserve the existing benchmark, report, policy, and routing snapshots.
2. Implement Phase 1 with pure fixtures and compatibility tests.
3. Build the Phase 2 library; implement Phase 3 checkpoints/accounting in parallel
   only where dependencies allow, using separate reviewable commits.
4. Implement Phase 4 against fabricated and stored outputs before live calls.
5. Deliver Phase 5 UI/API integration, then run the capped remote pilot.
6. Review failures, improve cases/graders, and complete a second shadow campaign.
7. Present the v2 evidence and activation state for approval before changing the
   production quality-promotion policy.

Suggested implementation branch: `feat/evaluation-v2`. Keep corpus, grading,
execution, accounting, statistics, and UI changes in focused commits. Production
model availability/fallback behavior should remain functional between commits.

- [ ] Phase 1 correctness gate complete.
- [ ] Phase 2 corpus/project-suite gate complete.
- [ ] Phase 3 durability/budget gate complete.
- [ ] Phase 4 calibration/statistics gate complete.
- [ ] Phase 5 workflows/schedule gate complete.
- [ ] Public guides/API examples updated and links validated.
- [ ] v1 data retained with original semantics.
- [ ] Local model boot starts remain disabled.
- [ ] Remote-only campaigns do not start or switch local engines.
- [ ] Capped live pilot completed with reconciled spending evidence.
- [ ] Two shadow qualification campaigns reviewed.
- [ ] v2 automatic quality promotion explicitly activated or left in shadow mode.

## Boundaries and follow-on options

The initial release certifies text/chat, structured output, coding, grounding,
and tool workflows. Long-context and multilingual packs are selectable stress
tests rather than implicit support promises. Embedding/reranking quality, vision,
image/video generation, and unrestricted long-running agents should receive
dedicated evaluators and scoring contracts in later plans.

Human review is useful but need not block the engineering upgrade or deterministic
evaluation. Where subjective calibration lacks human evidence, the system should
say so and withhold automatic subjective qualification.

This proposed plan complements the existing [production finishing plan](../finishing-up-production.md)
and [active checklist](CHECKLIST.md). After approval, promote its accepted work
into the active backlog; these unchecked tasks do not imply work has begun.

## Methodology references

The design combines deterministic outcome checks, calibrated model judgments,
and human review rather than relying on one grader type. Anthropic's evaluation
guide describes these complementary approaches and the difference between
capability and regression suites. See [Demystifying evals for AI agents](https://www.anthropic.com/research/demystifying-evals-for-ai-agents).

Blinding, common judge protocols, and counterbalanced pairwise order address
documented position, verbosity, and self-preference biases. See Zheng et al.,
[Judging LLM-as-a-Judge with MT-Bench and Chatbot Arena](https://arxiv.org/abs/2306.05685).

Binary pass-rate uncertainty should use appropriate proportion intervals;
repeated variants of one problem require additional grouping rather than a naive
independence assumption. See [NIST guidance on proportion confidence intervals](https://itl.nist.gov/div898/handbook/prc/section2/prc241.htm).
