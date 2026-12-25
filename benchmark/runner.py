"""Offline comparison of two deterministic, observation-only investigation policies."""
from __future__ import annotations

import argparse
import json
import time
from collections import defaultdict
from pathlib import Path
from statistics import mean

from benchmark.warehouse import ObservationWarehouse

POLICIES = ("single_pass", "adaptive")
INITIAL_QUERY = "revenue churn incident customer"
PROBES = {"internal": "payment gateway timeout renewal recurring failure retry",
          "external": "competitor discount pricing cancellation exit survey"}
MAX_ROUNDS = 3
MAX_RECORDS = 6


def investigate(store, incident, policy, *, include_evidence=False, initial_probe=True):
    """Reference policy, not the existing LLM/Replay diagnosis implementation.

    Both variants share the same materiality, linkage and corroboration gates.
    Only retrieval scheduling and the decision to avoid unnecessary checks differ.
    """
    if policy not in POLICIES:
        raise ValueError("Unknown policy")
    start = time.perf_counter()
    snap = store.snapshot(incident)
    evidence = {}
    trace = []
    ops = ["snapshot"]
    def retrieve(query, round_number):
        new = store.retrieve(incident, query, limit=2, exclude=evidence)
        for item in new:
            if len(evidence) < MAX_RECORDS:
                evidence[item.id] = item
        trace.append({"round": round_number, "query": query, "new_records": [e.id for e in new]})
    if type(initial_probe) is not bool or (not initial_probe and policy != "adaptive"):
        raise ValueError("Invalid initial probe strategy")
    if initial_probe:
        retrieve(INITIAL_QUERY, 1)
    rounds = 1
    # Lack of a weekday baseline cannot justify a diagnosis of material churn.
    material = snap["loss_ratio"] > max(0.05, (snap["weekday_baseline"] or 0) + 0.04)
    sufficient_history = snap["matched_days"] >= 3
    breakdown, linkage = {}, {}
    # Fixed policy always performs both checks. Adaptive uses quantitative gaps.
    if policy == "single_pass" or (material and sufficient_history):
        breakdown = store.cancellation_breakdown(incident)
        ops.append("cancellation_breakdown")
    if policy == "single_pass" or (material and sufficient_history and "payment_lapse" in breakdown):
        linkage = store.payment_linkage(incident)
        ops.append("payment_linkage")
    candidate = "abstain"
    reason = "insufficient_history"
    if sufficient_history:
        if not material:
            candidate, reason = "none", "within_weekday_baseline"
        else:
            total = max(snap["lost_cents"], 1)
            internal_share = breakdown.get("payment_lapse", {}).get("lost_cents", 0) / total
            external_share = breakdown.get("competitor", {}).get("lost_cents", 0) / total
            unknown_share = breakdown.get("unknown", {}).get("lost_cents", 0) / total
            if unknown_share > 0.3:
                reason = "missing_cancellation_attribution"
            elif internal_share >= 0.2 and (
                not linkage or linkage["payment_lapses"] == 0 or
                linkage["linked_unrecovered"] / linkage["payment_lapses"] < 0.8
            ):
                reason = "insufficient_payment_linkage"
            elif internal_share + external_share < 0.6:
                reason = "insufficient_explained_loss"
            elif internal_share >= 0.2 and external_share >= 0.2:
                candidate, reason = "mixed", "linked_mixed_exposure"
            elif internal_share >= 0.6:
                candidate, reason = "internal", "linked_payment_exposure"
            elif external_share >= 0.6:
                candidate, reason = "external", "competitor_exit_exposure"
            else:
                reason = "unresolved_exposure"
    required = {"internal": ("internal",), "external": ("external",),
                "mixed": ("internal", "external")}.get(candidate, ())
    def corroborated(kind):
        for item in evidence.values():
            body = item.text.lower()
            if kind == "internal" and item.source == "engineering" and (
                "payment" in body and ("failure" in body or "timeout" in body)
                and "recovered" not in body
            ):
                return True
            if kind == "external" and item.source == "support" and (
                "competitor" in body and ("cancellation" in body or "exit survey" in body)
            ):
                return True
        return False
    # Give fixed one-pass policy the same two topical probes, but no second
    # attempt or evidence-conditioned query scheduling. Both use <= 6 docs.
    if policy == "single_pass":
        for query in PROBES.values():
            retrieve(query, 1)
    else:
        for kind in required:
            if not corroborated(kind) and rounds < MAX_ROUNDS:
                rounds += 1
                retrieve(PROBES[kind], rounds)
    if any(not corroborated(kind) for kind in required):
        prediction, reason = "abstain", "missing_text_corroboration"
    else:
        prediction = candidate
    result = {"incident_id": incident, "prediction": prediction, "reason": reason,
            "snapshot": snap, "breakdown": breakdown, "linkage": linkage,
            "records": list(evidence), "rounds": rounds, "operations": ops, "trace": trace,
            "latency_ms": round((time.perf_counter() - start) * 1000, 3)}
    if include_evidence:
        result["evidence"] = [e.to_dict() for e in evidence.values()]
    return result


def score(predictions, truth):
    by_family = defaultdict(list)
    by_id = {r["incident_id"]: r for r in truth}
    if len(by_id) != len(truth) or set(by_id) != {r["incident_id"] for r in predictions} or len(predictions) != len(truth):
        raise ValueError("Mismatched or duplicate evaluation incidents")
    if not predictions:
        raise ValueError("No incidents to score")
    correct = decisive = wrong_decisive = abstain_expected = abstain_correct = 0
    retrieved = relevant = hits = 0
    for row in predictions:
        label = by_id[row["incident_id"]]
        expected, actual = label["expected"], row["prediction"]
        ok = actual == expected
        correct += ok
        decisive += actual != "abstain"
        wrong_decisive += actual != "abstain" and not ok
        abstain_expected += expected == "abstain"
        abstain_correct += expected == "abstain" and actual == "abstain"
        by_family[label["family"]].append(ok)
        docs, gold = set(row["records"]), set(label["relevant_records"])
        retrieved += len(docs)
        relevant += len(gold)
        hits += len(docs & gold)
    n = len(predictions)
    return {"incidents": n, "exact_match": correct / n, "coverage": decisive / n,
            "wrong_decisive_calls": wrong_decisive,
            "decisive_accuracy": (decisive - wrong_decisive) / decisive if decisive else None,
            "abstention_recall": abstain_correct / abstain_expected if abstain_expected else None,
            "retrieval_precision_micro": hits / retrieved if retrieved else None,
            "retrieval_recall_micro": hits / relevant if relevant else None,
            "mean_rounds": mean(r["rounds"] for r in predictions),
            "mean_warehouse_operations": mean(len(r["operations"]) for r in predictions),
            "mean_retrieval_queries": mean(len(r["trace"]) for r in predictions),
            "mean_latency_ms": mean(r["latency_ms"] for r in predictions),
            "per_family": {k: {"correct": sum(v), "n": len(v)} for k, v in sorted(by_family.items())}}


def evaluate(data, split):
    # Investigator never receives evaluator labels; scoring happens after both
    # policies have finished. This is an interface boundary, not a sandbox.
    with ObservationWarehouse(Path(data) / "observed" / "observations.duckdb") as store:
        ids = store.incidents(split)
        predictions = {p: [investigate(store, i, p) for i in ids] for p in POLICIES}
    truth = [r for r in json.loads((Path(data) / "evaluator" / "ground_truth.json").read_text())
             if r["split"] == split]
    return {"split": split, "manifest": json.loads((Path(data) / "manifest.json").read_text()),
            "metrics": {p: score(rows, truth) for p, rows in predictions.items()},
            "predictions": predictions}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data", type=Path, required=True)
    parser.add_argument("--split", choices=("dev", "test"), default="test")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    result = evaluate(args.data, args.split)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps(result["metrics"], indent=2))


if __name__ == "__main__":
    main()
