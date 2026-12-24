"""Phase 1 regression tests: real seeded stores, controlled model transcripts.

No network or provider credentials are needed. Model answers in these tests
are scripted inputs to exercise orchestration, not measured AI accuracy.
"""
import json
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import agents
from investigation.policy import InvestigationState
from rag.retrieval import retrieve_unstructured_context

VP = "VP of Revenue (Executive)"
ENG = "Director of Engineering (Technical)"


def verdict(conf=80, winner="internal", probes=()):
    internal = conf if winner == "internal" else 100-conf if winner == "external" else 50
    return json.dumps({"winning_hypothesis": winner, "confidence": conf,
                       "internal_confidence": internal, "external_confidence": 100-internal,
                       "rationale": "Scripted evidence review", "followup_queries": list(probes)})


def setup_model(monkeypatch, responses):
    """Script arbitration and a valid action; capture prompts and call counts."""
    calls = []
    decisions = iter(responses)
    monkeypatch.setattr(agents, "_llm_available", lambda: True)
    monkeypatch.setattr(agents, "_run_groq_debate", lambda ctx, persona, meter, model:
                        ([{"agent": "Debate_Agent", "message": "Internal and external hypotheses"}], model))

    def model(name, prompt, meter, model_name, json_mode=False):
        calls.append((name, prompt))
        if name == "Arbitrator_Agent":
            return next(decisions)
        confidence = int(prompt.split("Arbitrator confidence (use exactly): ")[1].splitlines()[0])
        return json.dumps({"driver": "Payment failures", "controllable lever": "API version",
                           "action": "Investigate the integration", "expected impact": "Reduce timeout errors",
                           "owner": "Engineering", "confidence": confidence,
                           "monitoring plan": "Track error count"})
    monkeypatch.setattr(agents, "_run_single_agent", model)
    return calls


def shallow_retrieval(monkeypatch):
    """Intentionally limit the first pass; all follow-up searches use real Chroma."""
    def retrieval(*args, **kwargs):
        records = retrieve_unstructured_context(*args, **kwargs)
        return records[:1] if kwargs.get("queries") is None else records
    monkeypatch.setattr(agents, "retrieve_unstructured_context", retrieval)


def test_followup_investigation_adds_real_evidence_and_rearbitrates(monkeypatch):
    shallow_retrieval(monkeypatch)
    calls = setup_model(monkeypatch, [verdict(55, probes=["competitor discount voluntary cancellation"]), verdict(84)])
    result = agents.run_diagnostic_pipeline(VP, 1, max_rounds=3)
    assert result.status == "success"
    assert len(result.investigation_trace) == 2
    first, second = result.investigation_trace
    assert first["evidence_count"] == 1
    assert second["evidence_count"] > first["evidence_count"]
    assert second["new_evidence_ids"]
    assert "competitor discount voluntary cancellation" in second["queries"]
    assert result.investigation_stop == "evidence_sufficient_under_policy"
    assert sum(name == "Storyteller_Agent" for name, _ in calls) == 1
    assert "previous_round_review" in calls[1][1]
    assert result.watcher["kpis"]["mrr"]["value"] == 960000.0


def test_new_evidence_may_lower_confidence(monkeypatch):
    shallow_retrieval(monkeypatch)
    calls = setup_model(monkeypatch, [verdict(90, probes=["competitor discount cancellation"]), verdict(50, "none")])
    result = agents.run_diagnostic_pipeline(VP, 1, max_rounds=2)
    assert result.status == "abstain"
    assert [s["confidence"] for s in result.investigation_trace] == [90, 50]
    assert result.investigation_stop == "round_budget_exhausted"
    assert not any(name == "Storyteller_Agent" for name, _ in calls)


def test_high_confidence_does_not_bypass_unresolved_query(monkeypatch):
    calls = setup_model(monkeypatch, [verdict(95, probes=["missing renewal linkage"])])
    result = agents.run_diagnostic_pipeline(VP, 1, max_rounds=1)
    assert result.status == "abstain" and result.structured_action is None
    assert result.investigation_stop == "round_budget_exhausted"
    assert len(calls) == 1


def test_duplicate_retrieval_terminates_without_redebate(monkeypatch):
    initial = retrieve_unstructured_context(1, agents.ANOMALY_TIMESTAMP)
    monkeypatch.setattr(agents, "retrieve_unstructured_context", lambda *a, **kw: initial)
    calls = setup_model(monkeypatch, [verdict(85, probes=["more data"])])
    result = agents.run_diagnostic_pipeline(VP, 1, max_rounds=5)
    assert result.status == "abstain"
    assert result.investigation_stop == "no_new_evidence"
    assert len(result.investigation_trace) == 1 and len(calls) == 1


def test_nonseparable_schema_cannot_be_overridden(monkeypatch):
    calls = setup_model(monkeypatch, [verdict(90, probes=["cancellation reasons"])])
    result = agents.run_diagnostic_pipeline(VP, 2)
    assert result.status == "abstain" and result.investigation_stop == "non_separable_data"
    assert len(calls) == 1


def test_inconsistent_arbitration_fails_closed(monkeypatch):
    data = json.loads(verdict(80)); data["external_confidence"] = 80
    calls = setup_model(monkeypatch, [json.dumps(data)])
    result = agents.run_diagnostic_pipeline(VP, 1)
    assert result.status == "abstain" and result.confidence_score == 0
    assert result.investigation_stop == "invalid_arbitration" and len(calls) == 1


def test_refinement_keeps_rbac_and_time_window(monkeypatch):
    shallow_retrieval(monkeypatch)
    calls = setup_model(monkeypatch, [verdict(55, probes=["competitor campaign"]), verdict(85)])
    result = agents.run_diagnostic_pipeline(ENG, 1)
    assert result.status == "success"
    assert all(e["in_window"] for e in result.evidence)
    assert not result.watcher["kpis"]["mrr"]["access_granted"]
    for _, prompt in calls:
        assert '"mrr":' not in prompt and "960000" not in prompt


def test_sparse_history_cap_enforced_in_live_path(monkeypatch):
    setup_model(monkeypatch, [verdict(95)])
    result = agents.run_diagnostic_pipeline(ENG, 3)
    assert result.confidence_score == 72 and result.structured_action["confidence"] == 72


def test_empty_retrieval_cannot_pass_with_high_confidence(monkeypatch):
    monkeypatch.setattr(agents, "retrieve_unstructured_context", lambda *a, **kw: [])
    setup_model(monkeypatch, [verdict(99)])
    result = agents.run_diagnostic_pipeline(VP, 1)
    assert result.status == "abstain" and result.investigation_stop == "no_new_evidence"


def test_replay_remains_stable_without_credentials():
    for scenario, expected in [(1, "success"), (2, "abstain"), (3, "success")]:
        r = agents.run_diagnostic_pipeline(VP, scenario, use_live_mode=False)
        assert r.status == expected and len(r.investigation_trace) == 1


def test_round_bounds_and_duplicate_probes():
    with pytest.raises(ValueError):
        InvestigationState(1, 6)
    state = InvestigationState(1)
    proposed = state.plan(["retry   payment", "Retry payment", " "])
    assert proposed.count("retry payment") == 1
    assert not state.plan(["retry payment"])


def test_replay_shallow_context_refines_using_real_chroma():
    baseline = agents.run_diagnostic_pipeline(VP, 1, use_live_mode=False, max_rounds=1, initial_evidence_limit=1)
    adaptive = agents.run_diagnostic_pipeline(VP, 1, use_live_mode=False, max_rounds=3, initial_evidence_limit=1)
    assert baseline.status == "abstain"
    assert adaptive.status == "success" and len(adaptive.investigation_trace) == 2
    assert adaptive.investigation_trace[1]["evidence_count"] > 1
    assert adaptive.watcher == baseline.watcher
