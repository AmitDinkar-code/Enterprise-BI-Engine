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

## Phase 2 — controlled quantitative investigations (planned)

Expose an allowlisted, read-only analytical operation registry with validated
arguments, deterministic SQL, role-restricted results, provenance and explicit
unavailable-data responses. The arbitrator may request operations to answer an
unresolved question. Add customer-level synthetic transaction / cancellation
fixtures and compare cohorts only when the schema contains them. Revise the
separability policy based on verified field availability, not scenario labels.
Do not use unrestricted model-generated SQL.

## Phase 3 — independent verification and action repair (planned)

Verify factual claims against computed metric/evidence IDs, enforce persona
scope on action output, return structured validation errors and allow a bounded
repair only after the safety gate passes. Add adversarial document and schema
contract tests. Do not let repair increase confidence or override abstention.

## Phase 4 — scoped organisational memory (planned)

Retrieve prior feedback from both Neo4j and the journal using persona, incident
and provenance constraints. Store verified analyst corrections distinctly from
unverified observations; treat historical feedback as contextual leads, not
truth about the current incident. Test temporal isolation and recall quality.

## Phase 5 — outcome evaluation and production integration (planned)

Add an approved-action lifecycle, baseline and post-intervention monitoring,
reliable outcome attribution and empirical confidence calibration. Introduce real
data connectors, authenticated access and a labelled incident benchmark. Evaluate
single-pass vs iterative variants on accuracy, unsupported recommendations,
coverage, abstention, latency and cost. No projected uplift is a measured result.

## Constraints across all phases

- SQL/Python owns quantitative truth; no arbitrary SQL from the LLM.
- Permissions must be checked before data access; the persona dropdown is not
  production authentication.
- No action generated solely because confidence is high; no automatic external
  interventions.
- Bound rounds, candidate pool, documents, model timeouts and output repair.
- The six-document synthetic corpus and heuristic confidence are still prototype
  limitations. Real-world outcomes, semantic retrieval and calibration need a
  larger independently labelled dataset.
