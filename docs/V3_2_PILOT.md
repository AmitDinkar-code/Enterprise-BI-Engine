# V3.2 — shadow-pilot harness and real-pilot readiness gate

## Local synthetic shadow pilot

The harness generates independent tenant populations, routes their held-out
incidents through the actual read-only ASGI service with ephemeral tokens and
a four-request client concurrency cap, then independently scores against
evaluator-only labels. It also checks cross-tenant isolation in both directions,
missing/invalid tokens, denied role, tenant override and oversized body.
It checks HTTP success, decision-label agreement, decisive recall, required
abstention, zero incorrect decisive decisions and no audit-draft exposure.

```bash
python -m benchmark.simulator --output benchmark_runs/pilot-a --seed 101 --per-family 10
python -m benchmark.simulator --output benchmark_runs/pilot-b --seed 202 --per-family 10
python -m benchmark.pilot --data-a benchmark_runs/pilot-a --data-b benchmark_runs/pilot-b --output benchmark_runs/v3.2-pilot.json
```

The observed run used 32 test incidents per tenant (64 total), with reference
writer and baseline policy. All 64 HTTP calls succeeded and matched the synthetic
expected label, all 16 required abstentions were preserved, and all seven
security probes passed. Local in-process p50 was 21.13 ms and p95 was 73.82 ms;
these timings include the ASGI transport and local DuckDB, not networking,
TLS, real data scale, live model inference or deployed capacity. The precise
one-run results are in [v3_2_pilot_results.json](v3_2_pilot_results.json).
This is a small synthetic engineering smoke test, not a penetration test or
production latency SLA.

## External pilot — gate remains BLOCKED

| Evidence required | Owner / check | Status |
|---|---|---|
| Approved real data, tenant mappings, lineage, independent labels | Data owner, privacy review | Not supplied |
| Real identity, secret rotation, TLS and network restrictions | Security / platform owners | Not deployed |
| Real connectors, availability, latency, scale and fault tests | Engineering / SRE | Not validated |
| Live-model quality, cost and data-egress approval if used | AI owner, evaluation team | No live calls |
| Named analysts and signed scope of read-only pilot | Customer / product owner | Not supplied |
| Outcome monitoring definitions and authorized comparison cohort | Business owner | No real observations |

Before any external exposure: verify authentication and tenant boundaries,
retention and audit policies, deploy behind approved TLS infrastructure,
set error/latency budgets jointly with the operator, run a dedicated security
review and validate recovery. Start in read-only shadow mode; never execute an
action based solely on engine output. Analyst records must distinguish
observations, corrections, approvals and externally observed outcomes. Measure
coverage, supported claims, incorrect diagnoses, abstention, analyst time,
cost and approved outcome metrics against an independently assessed baseline.

Stop the pilot on any cross-tenant disclosure, unauthorized action, unhandled
sensitive-data exposure or policy bypass; quarantine the failing run, suspend
access, notify authorized owners and roll back the policy to baseline. An
operator must explicitly approve reopening after remediation. Versioned
evaluation and approval are required before enabling a candidate strategy.
Do not count the simulated outcome ledger as business uplift. The harness
always reports the real pilot as blocked pending external evidence.
