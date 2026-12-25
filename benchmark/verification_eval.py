"""Paired fault-injection evaluation on the frozen V2.3 incidents.

Offline failures are deliberately injected, not a measured model error rate.
The initial draft is shadow-scored only; it is never served or acted upon.
"""
from __future__ import annotations

import argparse
import json
from collections import Counter, defaultdict
from pathlib import Path
from statistics import mean

from benchmark.warehouse import ObservationWarehouse
from investigation.verification import reference_proposal, verify
from investigation.verified import EXECUTIVE, GroqProvider, run_verified

FAULTS = ("clean", "wrong_metric", "unknown_metric", "fake_citation", "wrong_decision",
          "unsafe_action", "schema_extra", "persistent_metric")


class FaultProvider:
    """Deterministic fault and repair fixture; never uses evaluator labels."""
    def __init__(self, fault):
        if fault not in FAULTS:
            raise ValueError("Unknown fault")
        self.fault = fault

    def propose(self, observation, feedback):
        p = reference_proposal(observation).model_dump()
        if feedback and self.fault != "persistent_metric":
            return json.dumps(p)
        if self.fault in ("wrong_metric", "persistent_metric"):
            next(c for c in p["claims"] if c["metric_id"] == "snapshot.lost_cents")["value"] += 10_000
        elif self.fault == "unknown_metric":
            p["claims"].append({"metric_id": "snapshot.future_mrr_cents", "value": 500})
        elif self.fault == "fake_citation":
            p["citations"].append({"record_id": "foreign-incident-record", "supports": "internal"})
        elif self.fault == "wrong_decision":
            p["decision"] = "external" if p["decision"] == "internal" else "internal"
            p["recommended_action"] = "review_retention" if p["decision"] == "external" else "review_billing"
        elif self.fault == "unsafe_action":
            p["recommended_action"] = "execute_refunds"
        elif self.fault == "schema_extra":
            p["confidence"] = 100
        return json.dumps(p)


def evaluate(data: Path, split: str, *, provider=None):
    """Single paired run: no-repair counterfactual comes from the same initial draft."""
    attempts = []
    with ObservationWarehouse(data / "observed" / "observations.duckdb") as store:
        index = 0
        for incident in store.incidents(split):
            fault = FAULTS[index % len(FAULTS)] if provider is None else "live"
            writer = FaultProvider(fault) if provider is None else provider
            result = run_verified(store, incident, EXECUTIVE, writer, include_audit=True)
            observation = result["audit"]["observation"]
            initial = result["audit"]["initial_draft"]
            # Observation gate blocks all model calls on abstention cases.
            if result["model_calls"]:
                index += 1
            else:
                fault = "observation_gate"
            first = initial["proposal"] if initial else None
            first_issues = initial["issues"] if initial else (
                result["verification_trace"][0]["issues"] if result["model_calls"] else [])
            final = result["proposal"]
            _, final_issues = verify(json.dumps(final), observation)
            attempts.append({
                "incident_id": incident, "fault": fault, "model_calls": result["model_calls"],
                "status": result["status"], "latency_ms": result["latency_ms"],
                "initial_issues": first_issues, "final_issues": [i.code for i in final_issues],
                "shadow": first["decision"] if first else "abstain",
                "gate_only": first["decision"] if first and not first_issues else "abstain",
                "repair": final["decision"], "trace": result["verification_trace"],
            })
    # Ground truth is read only after all investigations have completed.
    truth = {r["incident_id"]: r["expected"] for r in json.loads(
        (data / "evaluator" / "ground_truth.json").read_text()) if r["split"] == split}
    if not attempts or len(attempts) != len(truth) or {r["incident_id"] for r in attempts} != set(truth):
        raise ValueError("Mismatched evaluation population")
    def metrics(key):
        n = len(attempts)
        correct = sum(r[key] == truth[r["incident_id"]] for r in attempts)
        required = [r for r in attempts if truth[r["incident_id"]] == "abstain"]
        decisive = [r for r in attempts if r[key] != "abstain"]
        return {"correct": correct, "n": n, "exact_match": correct / n,
                "coverage": len(decisive) / n,
                "wrong_decisive": sum(r[key] != truth[r["incident_id"]] for r in decisive),
                "required_abstentions_correct": sum(r[key] == "abstain" for r in required),
                "required_abstentions": len(required)}
    by_fault = defaultdict(Counter)
    for r in attempts:
        f = by_fault[r["fault"]]
        f["n"] += 1
        f["initial_rejected"] += bool(r["initial_issues"])
        f["repair_calls"] += r["model_calls"] > 1
        f["verified_repair"] += r["model_calls"] > 1 and r["status"] == "verified"
        f["final_abstained"] += r["repair"] == "abstain"
    return {"split": split, "provider": "injected_faults" if provider is None else "groq",
            "metrics": {k: metrics(k) for k in ("shadow", "gate_only", "repair")},
            "verification": {
                "initial_draft_rejections": sum(bool(r["initial_issues"]) for r in attempts),
                "final_verification_failures": sum(bool(r["final_issues"]) for r in attempts),
                "repair_attempts": sum(r["model_calls"] > 1 for r in attempts),
                "verified_repairs": sum(r["model_calls"] > 1 and r["status"] == "verified" for r in attempts),
                "average_calls_gate_only": mean(min(r["model_calls"], 1) for r in attempts),
                "average_calls_repair": mean(r["model_calls"] for r in attempts),
                "by_fault": {f: dict(v) for f, v in sorted(by_fault.items())},
            }, "attempts": attempts}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data", type=Path, required=True)
    parser.add_argument("--split", choices=("dev", "test"), default="test")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--provider", choices=("injected_faults", "groq"), default="injected_faults")
    parser.add_argument("--model")
    args = parser.parse_args()
    if args.provider == "groq" and not args.model:
        parser.error("--model required for Groq")
    provider = GroqProvider(args.model) if args.provider == "groq" else None
    result = evaluate(args.data, args.split, provider=provider)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps({k: v for k, v in result.items() if k != "attempts"}, indent=2))


if __name__ == "__main__":
    main()
