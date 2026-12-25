# Enterprise BI Engine 2.0 — phased implementation

The original Round 2 prototype is preserved on `main`. Each phase should extend
rather than replace the deterministic metric contract, and pass the regression
suite before being promoted. A phase branch is a reviewable version, not a claim
of production readiness.

## Phase 1 — bounded adaptive investigation (implemented)

```
Watcher (immutable KPI snapshot)
  -> retrieve incident evidence -> debate -> arbitrate
                                      ^          |
                                      |          v
                                      +-- new evidence? -- Python router
                                                 |
                             no material gap / exhausted / blocked
                                                 v
                                        final safety gate
                                      /                  \\
                                 Storyteller             abstain
```

- Arbitration may return up to four bounded follow-up search probes. The router
  retries only for low confidence, no winner, insufficient supporting source
  categories, or explicitly requested material evidence. It stops for a fixed
  schema gap, invalid arbitration, round budget, no new probes, no new evidence,
  or retrieval failure. It never loops merely to raise confidence.
- Evidence is cumulative, deduplicated by collection and ID, capped at 24 records,
  and filtered to the configured incident window. Follow-up retrieval excludes
  already-seen records and uses a bounded larger candidate pool.
- The debate receives the prior review and newly retrieved document IDs. It must
  reassess the hypothesis rather than assume confidence increases. Final
  recommendations remain behind the independent Python gates; a material gap,
  missing winner or non-separable warehouse data still blocks action. Requiring
  two supporting source categories is an explicit conservative heuristic, **not**
  proof of source independence or causal identification.
- The sparse-history confidence cap (72) now also applies in the live path.
  The arbitration distribution must be internally consistent. Narrative text
  uses actual retrieved IDs and labels instead of fixed causal statements.
- The UI shows the round budget, initial evidence limit and an investigation
  trace. `max_rounds=1` provides a single-round baseline under the new policy.
  The original prototype is the historical baseline on `main`.

### Reproducible offline demonstration

```bash
python setup_db.py
# PowerShell/cmd users: clear GROQ_API_KEY in the shell first.
GROQ_API_KEY= python agents.py 1 "VP of Revenue (Executive)" 1 1
GROQ_API_KEY= python agents.py 1 "VP of Revenue (Executive)" 3 1
GROQ_API_KEY= python -m pytest tests/ -q
```

The two extra CLI arguments are maximum rounds and initial evidence limit.
With one initial evidence record, the first command abstains; the second can
retrieve corroborating records from the real local Chroma corpus and reassess.
Replay reasoning/confidence is scripted, not live AI performance. In Streamlit,
select Replay, scenario 1, change the initial evidence limit to 1, and compare
round budgets 1 and 3. Keep the defaults (3 rounds, 24 initial records) for the
regular demonstration. Note the unchanged SQL KPI snapshot in both runs.

The regression suite includes tests using actual seeded DuckDB/Chroma stores
and scripted model responses: additional evidence, negative confidence updates,
no-progress termination, cutoffs, invalid arbitration, RBAC, the sparse-history
cap, schema gaps and unchanged Replay journeys. Tests are engineering behaviour
checks, not a benchmark of causal accuracy.

## Phase 2 — controlled quantitative investigations (implemented for existing data)

Adds a bounded analytical-tool route inside the Phase 1 investigation loop.
The arbitrator may request up to three material operations in its verdict; the
router invokes each unique operation at most once, using the incident timestamp
and persona supplied by the application, not by the model. Successful aggregate
results (including source table, time scope and caveat) become extra context in
the next debate, arbitration and final action. New SQL results alone count as
investigative progress; the system does not have to retrieve another document.

| Operation | Result | Required entitlement |
|---|---|---|
| `gateway_incident_profile` | Counts, totals and peak errors before/at/after incident (retrospective window) | Gateway errors |
| `latency_history_summary` | Observed hourly p99 summary, sample/day counts | P99 latency |
| `billing_exposure_summary` | Incident and historical failed-payment/churn exposure aggregates | MRR |
| `customer_churn_breakdown` | Explicitly unavailable: absent customer-level reasons/linkage | Churn + MRR |

The model sees permitted/supported operation names. SQL is fixed and
parameterised; connections are read-only. A denied, unknown or unavailable
material request fails closed, and a repeated operation cannot sustain a loop.
No raw SQL or restricted data is handed to the model. The original churn
separability gate remains intact. Customer-level fixtures, dynamic separability
and true causal identification are **not implemented**; those require a separate
schema/data design and independent validation.

### Demonstrate Phase 2 without a provider key

```bash
GROQ_API_KEY= python agents.py 1 "VP of Revenue (Executive)" 3 24 --replay-analytics
```

In Streamlit choose Replay and enable **Replay demo: request analytical check**.
The recorded gateway profile comes from real SQL against the synthetic store;
the decision to request it and the language/confidence assessment are scripted
in this demo. In live mode the arbitrator chooses among allowlisted operations.
The investigation expander shows each tool result and provenance. The new
regression tests exercise successful SQL, denied and unavailable operations,
no repeated calls, second-round context, and the Streamlit analytical trace.

## Phase 3 (V2.3) — customer-level data foundation and benchmark (implemented offline)

A separate synthetic subscription warehouse supports arbitrary opaque incident
IDs rather than the original three scenario numbers. It includes subscription
prices, customer IDs, failures, recoveries, cancellations, history and available
support records. Investigations use scoped read-only SQL and evidence as of the
incident cutoff. The evaluation process separately reads generated ground truth.

See [V2.3 benchmark](V2_3_BENCHMARK.md) for commands, data design, measured results
and limitations. Both compared policies are deterministic reference policies;
the existing Streamlit and live LLM paths still use the original three scenarios.
This benchmark is a foundation for later generalization, not a measurement of
live LLM accuracy or real customer outcomes.

## Phase 4 (V2.4) — independent verification and action repair (implemented in general incident CLI)

The general subscription incident path now runs through the existing
`agents.py --verified-incident` entry point (also available as a Python module).
It collects scoped as-of data using the V2.3 adaptive reference policy,
passes an authorized frozen snapshot to a proposal writer (offline reference
or opt-in Groq), checks closed-schema metric claims, citations and review-only
recommendations independently of the model, and allows one correction request.
The observation gate short-circuits model calls when abstention is required.
Malformed, repeated or unsupported proposals fail closed; rejected drafts are
quarantined in explicit local audit mode. No model confidence score or external
action execution is permitted.

See [V2.4 verification](V2_4_VERIFICATION.md) for reproducible fault-injection
results and CLI instructions. Live Groq integration is SDK-mock tested, not
evaluated with a provider key. The original Streamlit/three-scenario debate
remains unchanged; this is a separate general incident orchestration route,
not a replacement of that legacy debate. Before a pilot, integrate the generic
route into the UI, broaden evidence verification beyond lexical heuristics,
evaluate actual live models on independently labeled incidents, and implement
authenticated persona/tenant controls.

## Phase 5 (V2.5) — scoped reviewed memory (implemented locally)

See [V2.5 reviewed memory](V2_5_MEMORY.md). Approved structured historical
hints are time/scope-filtered and isolated from current evidence. Legacy
unscoped feedback is not promoted automatically; real identity and reviewed
data migration remain production tasks.

## Phase 6 (V2.6) — approved review and outcome tracking (implemented locally)

See [V2.6 outcomes](V2_6_OUTCOMES.md). Register, independently approve and log
externally observed pre/post outcomes with comparison counts and availability.
No action execution, causal attribution or empirical confidence calibration
is claimed.

## V3.0 — controlled policy adaptation (implemented locally)

See [V3.0 learning](V3_0_LEARNING.md). Reviewed hints can propose a bounded
retrieval policy challenger. Independent synthetic-seed evaluation, explicit
separate reviewer promotion and rollback are enforced. The baseline remains
the default; no autonomous training or production activation is claimed.

## V3.1 — production hardening foundation (implemented locally)

See [V3.1 service](V3_1_SERVICE.md). A bounded reference-only API enforces
server-owned token/tenant/role mapping, separate read-only warehouses,
request limits and fail-closed errors. Local container definition and
regression script are included. Real identity/connectors/security/deployment
review remain prerequisites.

## V3.2 — synthetic shadow-pilot and external-pilot readiness (implemented locally)

See [V3.2 pilot](V3_2_PILOT.md). Independent synthetic tenant populations
exercise the real read-only API; quantitative and access-control evidence is
recorded. A real customer pilot remains explicitly blocked pending external
approval, independent real labels, identity, deployment/security validation
and business outcome evidence.

## V3.3 — Olist real historical data integration (implemented)

See [V3.3 Olist adapter](V3_3_OLIST.md). Six original anonymized e-commerce
data tables imported with validity checks and a read-only, time-aware
missed-delivery scan plus bounded retrospective review investigation. Actual
aggregate results are versioned; original data stays local. This is a separate
e-commerce route, not a live deployment, an MRR dataset or causal ground truth.
Domain-specific model verification, chronological alert grouping, API/UI
registration and authorized live data remain next steps.

## Constraints across all phases

- SQL/Python owns quantitative truth; no arbitrary SQL from the LLM.
- Permissions must be checked before data access; the persona dropdown is not
  production authentication.
- No action generated solely because confidence is high; no automatic external
  interventions.
- Bound rounds, candidate pool, documents, model timeouts and output repair.
- The original three-scenario application and its heuristic confidence remain
  prototype limitations. The V2.3 synthetic benchmark is separate and requires
  independent real data, semantic retrieval evaluation and calibration.
