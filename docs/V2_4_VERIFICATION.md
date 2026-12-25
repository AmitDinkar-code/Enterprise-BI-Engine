# V2.4 — independent claim verification and bounded repair

## Why

V2.1–2.3 refine investigation by gathering more evidence and performing
quantitative checks. Even with correct data, a language model can misquote a
number, cite a nonexistent record, overstate attribution or propose an action
outside its permission scope. V2.4 separates drafting from verification and
correction. The model never has the final word.

## General incident architecture

```text
Application-supplied persona --> MRR/churn entitlement gate (before DB access)
  -> V2.3 adaptive observation (scoped SQL + as-of retrieval)
  -> deterministic decision gate
       | insufficient evidence/history -> abstain, no writer call
       v
     proposal writer (reference or explicit Groq)
       v
     independent deterministic verifier
       | valid -> publish typed proposal (review only)
       | invalid -> structured issue codes --> one repair writer request
       |                                   --> same verifier
       v
     if still invalid / repeated / provider error -> abstain
```

All decisions are based on observations. The investigator does not access the
evaluator ground-truth file. No arbitrary SQL, action execution, confidence
score or free-form recommendation is accepted. Model responses cannot alter
the original snapshot; only read-only review action IDs may be returned.
A valid model abstention is final. The observation gate's abstention cannot
be overridden; it prevents model invocation entirely.

The generic orchestration route is available via the existing `agents.py` CLI
and separately as `python -m investigation.verified`. It does **not** replace
the legacy scenario-based AutoGen debate or Streamlit app.

## Verification contract

The draft must be one strict JSON object:

| Field | Condition |
|---|---|
| `decision` | internal / external / mixed / none / abstain; decisive draft must agree with the observation gate |
| `claims` | allowlisted metric IDs, exact counts and cents; fractional ratios within 0.0000005 of SQL values; required facts present and no duplicates |
| `citations` | retrieved current-incident IDs, no duplicates, source/text corroboration of each required hypothesis; mixed requires both |
| `recommended_action` | review_billing / review_retention / review_both / monitor / none, mapped to the supported decision |

The verifier rejects unknown fields, invalid JSON, duplicate JSON keys,
non-finite numbers, overlong responses, unsupported decisions, missing claims,
false metrics, fabricated/cross-incident citations, mismatched evidence and
unapproved actions. Explicit abstentions require empty claims and citations
and action none. There is a hard cap of two writer requests per incident
(initial + one repair); the repair receives the same immutable observations
and structured issue codes, not the original untrusted free-text draft.

Current authorization conservatively requires both MRR and churn permission.
The executive persona is authorized, the technical and unknown personas are
denied before any warehouse query. This is a trusted local CLI/contract check,
not authentication or multi-tenant security. By default, only the final
typed proposal and traces are emitted. The explicit `--audit` flag adds
quarantined draft and observations for trusted local debugging/evaluation;
never use the audit draft as the served recommendation.

The verifier is independent of the model, but it relies on the existing
V2.3 deterministic attribution gate and lexical corroboration heuristics.
It does not establish real-world causation, prove semantic entailment or
authenticate text sources.

## Reproduce

From the repository root, with requirements installed and a fresh output
directory (skip generation if the exact V2.3 dataset already exists):

```bash
python -m benchmark.simulator --output benchmark_runs/v2.3 --seed 42 --per-family 20
python -m benchmark.verification_eval --data benchmark_runs/v2.3 --split dev --output benchmark_runs/v2.4-dev.json
python -m benchmark.verification_eval --data benchmark_runs/v2.3 --split test --output benchmark_runs/v2.4-test.json
python -m pytest tests/test_verified_v24.py -q
```

Use an opaque ID from the observed warehouse, not from evaluator labels:

```bash
IID=$(python -c 'import duckdb; c=duckdb.connect("benchmark_runs/v2.3/observed/observations.duckdb",read_only=True); print(c.execute("select incident_id from incidents where split=\x27test\x27 order by cutoff limit 1").fetchone()[0])')
python agents.py --verified-incident --data benchmark_runs/v2.3 --incident "$IID" --provider reference
```

The reference writer produces a deterministic proposal, not live inference.
The optional Groq provider uses the SDK with JSON mode, explicit model name,
20-second request timeout, zero SDK retries and bounded output tokens.
Use only authorized synthetic data with an externally hosted provider:

```bash
# Configure GROQ_API_KEY in the environment or local .env first.
python agents.py --verified-incident --data benchmark_runs/v2.3 --incident "$IID" --provider groq --model YOUR_GROQ_MODEL
python -m benchmark.verification_eval --data benchmark_runs/v2.3 --split test --output benchmark_runs/live-verification.json --provider groq --model YOUR_GROQ_MODEL
```

The live evaluator performs up to two provider requests on each gate-eligible
incident; running it consumes provider quota. There is no fallback that
silently substitutes a reference answer after a live API error.

## Paired fault-injection evaluation (seed 42)

All 64 held-out V2.3 incidents were evaluated. The observation gate abstained
on 16, leaving 48 eligible cases. The offline writer deterministically cycles
eight fault categories across eligible incidents (six each): clean, wrong
amount, unknown metric, foreign citation, wrong decision, unsafe action,
extra schema field, and persistent wrong amount. Correctable faults produce
a correct reference draft on repair; the persistent fault never does.
No label is used by the writer. The evaluation reads labels after inference.

The shadow baseline uses the initial parseable draft decision without serving
it; a malformed draft is counted as abstention. Gate-only is the counterfactual
from **the exact same initial draft**, returning abstention if invalid. Repair
is the actual bounded verifier output. Label agreement alone does not measure
numeric/citation validity: an incorrect metric can coexist with a correct
decision label.

| Metric | Shadow draft (never served) | Verify only | Verify + repair |
|---|---:|---:|---:|
| Exact label agreement | 46/64 (71.88%) | 22/64 (34.38%) | 58/64 (90.63%) |
| Decisive coverage | 56.25% | 9.38% | 65.63% |
| Wrong decisive labels | 6 | 0 | 0 |
| Required abstentions | 16/16 | 16/16 | 16/16 |
| Mean writer calls | 0.75 (initial calls) | 0.75 | 1.40625 |

- Initial verifier rejections: **42/48 eligible drafts**. All six clean drafts
  were accepted. Of 42 repair attempts, 36 were verified; six persistent
  faults safely abstained. No invalid final proposal survived the same verifier.
- On the separate 96-incident development split, 62 initial drafts were rejected,
  54 repaired, and eight persistent faults abstained. Verify + repair matched
  87/96 labels; the underlying observation gate abstained on the same extra
  seasonal draw as V2.3.
- [Aggregate results](v2_4_verification_results.json) preserve the unrounded
  counts and per-fault breakdown. Raw observations/detailed traces are ignored
  by Git under benchmark_runs/.

**These are deliberately injected engineering faults, not naturally observed
LLM errors.** The reference repair is deliberately correct for recoverable
faults. The benchmark demonstrates detection, bounded repair, and safe
degradation. It does not estimate real model accuracy, risk reduction,
hallucination rates, calibration or production savings. The actual Groq
provider path has mocked SDK coverage only; no live key or call was used.

## Tests and next

The regression suite preserves V2.1–2.3 behavior. New tests cover schema
and numerical boundaries, citation support and missing metrics, wrong labels,
permission denial before access, provider failure without leaking exceptions,
frozen observations, sticky abstention, retry budget, mock provider with
adversarial document text and the paired evaluator.

V2.5 will introduce reviewed, scoped organisational memory: store analyst
corrections separately from model drafts and observations, preserve version
and provenance, retrieve only relevant past approved information, and test
temporal isolation. Do not automatically promote unverified suggestions or
learn from faulty drafts. The generic UI and real-model evaluation remain
follow-up work before any production pilot.
