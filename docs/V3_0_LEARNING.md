# V3.0: controlled policy learning, champion/challenger and rollback

A scoped policy registry aggregates independently reviewed hints. Two distinct
historical incidents with approved prefer_targeted_retrieval signals can propose
a targeted-only retrieval challenger. Available outcome counts are recorded
as context (not used as causal reward). Candidate changes only the generic
initial search: SQL gates and targeted corroboration remain, with the same
three-round, six-record bounds. No model weights, confidence or safety thresholds
are changed.

No automatic activation occurs. Evaluate on a new synthetic seed (not seed
42); compare the same held-out population using baseline and candidate.
Preserve data/label SHA-256 fingerprints, exact metrics and eligibility checks;
require at least 32 test incidents, no worse agreement, incorrect decisive
calls, abstention recall, coverage, evidence recall or warehouse operations,
and fewer retrieval queries. The registry consumes each seed once per scope.
A separate reviewer must promote an evaluated eligible candidate. An explicit
rollback returns to the baseline. A promoted policy is read by the general
incident route via --policy-registry PATH --tenant TENANT. Historical replay
should specify baseline explicitly unless testing a promoted policy.

## Reproduce the actual offline challenger experiment

```bash
python -m benchmark.simulator --output benchmark_runs/v3.0-challenge --seed 77 --per-family 20
python -m benchmark.learning_eval --data benchmark_runs/v3.0-challenge --output benchmark_runs/v3.0-results.json
```

The 64 held-out synthetic cases from seed 77 yielded:

| Metric | Baseline | Targeted-only challenger |
|---|---:|---:|
| Exact label agreement | 64/64 | 64/64 |
| Incorrect decisive decisions | 0 | 0 |
| Required abstention recall | 100% | 100% |
| Mean retrieval queries | 1.625 | 0.625 |
| Mean warehouse operations | 1.875 | 1.875 |
| Micro evidence precision | 23.81% | 100% |
| Micro evidence recall | 83.33% | 83.33% |

The challenger passed all engineering gates; it made one fewer query per
incident (61.54% reduction). [Aggregate results](v3_0_learning_results.json).
Both policies see simple same-family generated evidence; precision is easy to
maximize in this fixture. No natural LLM or real-world learning improvement
was measured. Tests use manufactured independently reviewed signals and
verify actual registry activation/rejection/rollback; no user production
policy was promoted. A new synthetic seed is not an independent real-world
root-cause family or guarantee against benchmark overfitting. Real independent
evaluation cohorts, analyst feedback, policy authorization and outcome validation
are prerequisites for operating this control loop at a customer.
