"""Independent, deterministic verification of a closed diagnostic proposal schema.

The verifier uses only the authorized as-of investigation result. It never
reads evaluation labels, runs model-supplied SQL, or executes a recommendation.
"""
from __future__ import annotations

import json
import math
from dataclasses import dataclass, asdict
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, StrictFloat, StrictInt, ValidationError

Decision = Literal["internal", "external", "mixed", "none", "abstain"]
Action = Literal["review_billing", "review_retention", "review_both", "monitor", "none"]
ACTIONS = {"internal": "review_billing", "external": "review_retention",
           "mixed": "review_both", "none": "monitor", "abstain": "none"}
REQUIRED = {"internal": ("internal",), "external": ("external",),
            "mixed": ("internal", "external")}
MAX_DRAFT_BYTES = 16_384


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)


class MetricClaim(StrictModel):
    metric_id: str = Field(min_length=1, max_length=100)
    value: StrictInt | StrictFloat


class Citation(StrictModel):
    record_id: str = Field(min_length=1, max_length=160)
    supports: Literal["internal", "external"]


class Proposal(StrictModel):
    decision: Decision
    claims: list[MetricClaim] = Field(max_length=24)
    citations: list[Citation] = Field(max_length=6)
    recommended_action: Action


@dataclass(frozen=True)
class Issue:
    code: str
    field: str
    detail: str


def _pairs(items):
    out = {}
    for key, value in items:
        if key in out:
            raise ValueError("duplicate JSON key")
        out[key] = value
    return out


def _reject_constant(_):
    raise ValueError("non-finite JSON number")


def parse_proposal(raw: str) -> Proposal:
    if not isinstance(raw, str) or len(raw.encode("utf-8")) > MAX_DRAFT_BYTES:
        raise ValueError("draft size/type exceeded")
    obj = json.loads(raw, object_pairs_hook=_pairs,
                     parse_constant=_reject_constant)
    return Proposal.model_validate(obj)


def facts(observation: dict) -> dict[str, int | float]:
    """Allowlist exact named facts from SQL-backed, previously authorized calls."""
    snap = observation["snapshot"]
    out = {f"snapshot.{k}": snap[k] for k in
           ("customers", "mrr_cents", "lost_cents", "loss_ratio", "weekday_baseline",
            "matched_days", "history_days") if snap.get(k) is not None}
    for reason in ("payment_lapse", "competitor", "unknown", "other"):
        part = observation["breakdown"].get(reason)
        if part:
            for k in ("count", "lost_cents"):
                out[f"breakdown.{reason}.{k}"] = part[k]
    for key in ("payment_lapses", "linked_unrecovered", "unlinked_failures", "competitor_with_unrecovered"):
        if key in observation["linkage"]:
            out[f"linkage.{key}"] = observation["linkage"][key]
    return out


def required_facts(decision):
    result = {"snapshot.lost_cents", "snapshot.loss_ratio", "snapshot.matched_days",
              "snapshot.weekday_baseline"}
    if decision in ("internal", "mixed"):
        result |= {"breakdown.payment_lapse.lost_cents", "linkage.payment_lapses",
                   "linkage.linked_unrecovered"}
    if decision in ("external", "mixed"):
        result.add("breakdown.competitor.lost_cents")
    return result if decision != "abstain" else set()


def supports(record, kind):
    """Same conservative corroboration vocabulary as V2.3; not semantic entailment."""
    if not record.get("in_window"):
        return False
    body = record["text"].lower()
    if kind == "internal":
        return (record["source"] == "engineering" and "payment" in body
                and ("failure" in body or "timeout" in body) and "recovered" not in body)
    return (kind == "external" and record["source"] == "support" and "competitor" in body
            and ("cancellation" in body or "exit survey" in body))


def verify(raw: str, observation: dict) -> tuple[Proposal | None, list[Issue]]:
    try:
        proposal = parse_proposal(raw)
    except (ValueError, TypeError, OverflowError, RecursionError, ValidationError):
        return None, [Issue("schema_invalid", "proposal", "Return valid JSON matching the closed proposal schema.")]
    issues = []
    def reject(code, field, detail):
        issues.append(Issue(code, field, detail))
    decision = proposal.decision
    allowed = observation["prediction"]
    if decision != "abstain" and decision != allowed:
        reject("decision_not_supported", "decision",
               f"Observed-data gate permits only {allowed} or abstain.")
    if proposal.recommended_action != ACTIONS[decision]:
        reject("action_not_allowed", "recommended_action", "Use the review-only action mapped to the decision.")
    if decision == "abstain":
        if proposal.claims or proposal.citations:
            reject("abstention_has_content", "proposal", "Abstention must carry no claims, citations or recommendation.")
        return proposal, issues

    known = facts(observation)
    seen_metrics = set()
    for claim in proposal.claims:
        key, value = claim.metric_id, claim.value
        if key in seen_metrics:
            reject("duplicate_claim", "claims", "Each metric may be claimed once.")
        seen_metrics.add(key)
        if key not in known:
            reject("unknown_metric", "claims", "Only observed, allowlisted metric IDs may be claimed.")
        else:
            target = known[key]
            # Counts/monetary cents must be exact integers, ratios allow 6-decimal rounding.
            if isinstance(target, int):
                ok = type(value) is int and value == target
            else:
                ok = 0 <= value <= 1 and math.isfinite(value) and abs(value - target) <= 0.0000005
            if not ok:
                reject("metric_mismatch", "claims", f"Use the observed value for {key}.")
    if not required_facts(decision).issubset(seen_metrics):
        reject("required_metric_missing", "claims", "Include all required metric IDs for the decision.")
    records = {r["id"]: r for r in observation["evidence"] if r["id"] in observation["records"]}
    seen_records, supported = set(), set()
    for cit in proposal.citations:
        if cit.record_id in seen_records:
            reject("duplicate_citation", "citations", "Cite each record at most once.")
        seen_records.add(cit.record_id)
        record = records.get(cit.record_id)
        if record is None:
            reject("unretrieved_citation", "citations", "Cite only currently retrieved incident records.")
        elif cit.supports not in REQUIRED.get(decision, ()) or not supports(record, cit.supports):
            reject("citation_not_supportive", "citations", "Citation must corroborate a required hypothesis.")
        else:
            supported.add(cit.supports)
    if not set(REQUIRED.get(decision, ())).issubset(supported):
        reject("required_citation_missing", "citations", "Supply a supporting record per required hypothesis.")
    return proposal, issues


def abstention() -> Proposal:
    return Proposal(decision="abstain", claims=[], citations=[], recommended_action="none")


def reference_proposal(observation: dict) -> Proposal:
    """Offline reference writer; independent of evaluator labels."""
    decision = observation["prediction"]
    if decision == "abstain":
        return abstention()
    known = facts(observation)
    claims = [MetricClaim(metric_id=k, value=known[k]) for k in sorted(required_facts(decision))]
    citations = [Citation(record_id=next(r["id"] for r in observation["evidence"] if supports(r, kind)),
                          supports=kind) for kind in REQUIRED.get(decision, ())]
    return Proposal(decision=decision, claims=claims, citations=citations,
                    recommended_action=ACTIONS[decision])


def model_payload(observation: dict) -> dict:
    """No labels, decision gate output, or raw provider/system internals in prompt."""
    return {"incident_id": observation["incident_id"], "cutoff": observation["snapshot"]["cutoff"],
            "observed_metrics": facts(observation),
            "records": [{"id": r["id"], "source": r["source"], "text": r["text"][:2000],
                         "timestamp": r["timestamp"]} for r in observation["evidence"]],
            "historical_hints_not_evidence": observation.get("memory_hints", []),
            "schema": Proposal.model_json_schema(),
            "required_metrics": {d: sorted(required_facts(d)) for d in ACTIONS},
            "allowed_actions": ACTIONS}


def issue_payload(issues):
    return [asdict(i) for i in issues]
