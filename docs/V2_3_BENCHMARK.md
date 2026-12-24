# V2.3 — synthetic subscription incidents and reproducible evaluation

## Why this phase exists

The old demo has aggregate KPI rows and three hardcoded cases. A payment
failure appearing at the same time as revenue loss does not mean it caused
the loss: some failed charges are recovered, other customers leave for a
competitor. V2.3 creates synthetic customer-level evidence that exposes this
difference, and a reproducible test harness for future agent changes.

## Run locally

From the repository root, with the existing requirements installed:

```bash
python -m benchmark.simulator --output benchmark_runs/v2.3 --seed 42 --per-family 20
python -m benchmark.runner --data benchmark_runs/v2.3 --split dev --output benchmark_runs/dev.json
python -m benchmark.runner --data benchmark_runs/v2.3 --split test --output benchmark_runs/test.json
python -m pytest tests/test_benchmark_v23.py -q
```

Use a fresh output directory to regenerate; the simulator refuses to overwrite
existing datasets. No LLM API, live customer credentials or external database
is needed. Generated stores and detailed traces are gitignored. Only source
code, tests and aggregate benchmark results are versioned.

## Architecture and data

```text
Seeded simulator
  |-- observed/observations.duckdb --> read-only warehouse --> investigation
  |                                                        --> trace/prediction
  |-- evaluator/ground_truth.json ---------------------------> evaluator
                                                               |
                                                        metrics and failures
```

The observations contain 160 independently generated synthetic incidents with
opaque IDs and simulated chronological cutoffs (96 development, 64 later
test incidents; every family occurs in both). Prices are integer monthly cents.
Incident-scoped subscription IDs may repeat across incidents; joins include
the incident ID. The seven tables contain 18,675 subscriptions, 2,379 payment
transactions, 2,379 recovery events, 3,255 cancellations, 3,980 daily historical
KPI observations, 800 support records and 160 incident registry entries.
Previous daily loss rates are simulated aggregates, not a full historical
customer ledger. Each incident is a separate synthetic population.

| Family | Expected decision | Challenge |
|---|---|---|
| Payment defect | Internal | Failed renewal precedes cancellation and is unrecovered as of cutoff |
| Competitor | External | Explicit competitor exit reasons |
| Mixed | Mixed | Both exposures contribute materially |
| Recovered-payment distractor | External | Failed renewals recover; different customers cancel |
| Missing linkage | Abstain | Unknown reasons and missing transaction/subscription linkage |
| Sparse history | Abstain | Too few comparable historical weekdays |
| Normal | None | No material abnormal movement |
| Seasonal | None | Compare against matching weekdays rather than all days |

The warehouse computes a pre-cancellation MRR snapshot and realized cancellation
loss, a weekday-matched historical baseline, counts and lost MRR by reason,
and unresolved failed-payment linkage. All rows must be known at the cutoff;
post-cutoff recoveries and delayed support records are excluded. SQL is fixed
and parameterized, not model-generated. Support records are ranked using lexical
overlap inside the incident's six-hour window. This is an offline trusted
analyst interface, **not** production authentication/RBAC or a security sandbox.
The investigator receives no family, expected answer or relevance labels.

## Comparison design

Both policies share the same deterministic materiality and evidence gates:
material loss above 5% and four percentage points above the comparable
weekday baseline; at least three matched days; sufficiently attributed loss;
payment-linked cancellations when internal exposure is material; text
corroboration for any internal/external diagnosis. Thresholds are engineering
heuristics, not empirically calibrated probabilities.

- **Single pass:** generic search plus both topical searches, snapshot, reason
  breakdown and payment linkage. All are performed in one round.
- **Adaptive:** first obtains the snapshot and generic evidence, invokes the
  breakdown only when material with sufficient history, invokes payment linkage
  only when relevant, and then targets evidence gaps. Maximum three rounds,
  six records, three warehouse operations; repeated documents excluded.

This intentionally gives the fixed baseline the same potential search probes
and operation budget; it is not a comparison with an artificially starved
baseline. The investigator can abstain. The full trace records queries,
evidence IDs, quantitative checks, decisions and stopping reason. No actions
are executed.

## Observed results (seed 42, held-out synthetic split)

| Metric | Single pass | Adaptive |
|---|---:|---:|
| Exact label agreement | 64/64 | 64/64 |
| Decisive coverage (including no incident) | 75% | 75% |
| Incorrect decisive calls | 0 | 0 |
| Required abstentions correctly identified | 16/16 | 16/16 |
| Mean warehouse operations | 3.000 | 1.875 |
| Mean retrieval queries | 3.000 | 1.625 |
| Mean rounds | 1.000 | 1.625 |
| Micro evidence precision | 26.09% | 23.81% |
| Micro evidence recall | 100% | 83.33% |
| Mean local wall-clock latency | 12.95 ms | 7.71 ms |

Adaptive used 37.5% fewer warehouse operations and 45.83% fewer searches;
it did not improve label agreement. It skipped evidence for sparse-history
cases that must abstain, reducing overall recall; initial generic evidence
also lowers precision. Evidence metrics count every retrieved document and
every labeled relevant document, including those in abstention cases.
A warehouse operation is a named analytical call; the snapshot contains two
SQL statements. Latency is indicative of a single local run with fixed
execution order, not a controlled infrastructure or LLM latency measurement.

Both policies got 95/96 development labels correct: one seasonal draw exceeded
the heuristic threshold and resulted in abstention instead of "none." No
threshold was changed after observing the development or held-out metrics.
The complete [aggregate metrics](v2_3_benchmark_results.json) include per-family
counts and both splits.

## Limits and next steps

- The simulator encodes the same broad concepts the deterministic policy checks.
  Held-out incidents share the same family templates, not unseen root-cause
  mechanisms. Explicit cancellation reasons and simple text make classification
  relatively easy. Exact agreement is **not** evidence of real-world causal
  accuracy, LLM performance, or generalization. The temporal split separates
  incident populations, not longitudinal records from a real company.
- This phase does not modify the original Streamlit app, scripted Replay
  hypotheses or live AI workflow. The reference policy is an executable,
  observation-only evaluation baseline for adapting the real agent stack.
- Next: implement a generic orchestrator adapter, validate evidence/metric
  claims independently, add unseen families and ambiguous/noisy evidence,
  run live-agent tests on a frozen independent dataset, and carry control-plane
  access restrictions forward. Only then should we add approved learning from
  analyst feedback and post-intervention business outcomes.
