"""Reproducible synthetic subscription incidents; labels are evaluator-only."""
from __future__ import annotations

import argparse
import json
import random
from datetime import datetime, timedelta
from pathlib import Path

import duckdb

FAMILIES = {
    "payment_defect": "internal",
    "competitor": "external",
    "mixed": "mixed",
    "recovered_payment_distractor": "external",
    "missing_linkage": "abstain",
    "sparse_history": "abstain",
    "normal": "none",
    "seasonal": "none",
}
SCHEMA = {
    "incidents": "incident_id VARCHAR PRIMARY KEY, cutoff TIMESTAMP, split VARCHAR",
    "subscriptions": "incident_id VARCHAR, subscription_id VARCHAR, customer_id VARCHAR, monthly_cents BIGINT, PRIMARY KEY(incident_id, subscription_id)",
    "payment_transactions": "incident_id VARCHAR, transaction_id VARCHAR, subscription_id VARCHAR, status VARCHAR, event_at TIMESTAMP, PRIMARY KEY(incident_id, transaction_id)",
    "payment_recoveries": "incident_id VARCHAR, transaction_id VARCHAR, recovered_at TIMESTAMP",
    "cancellations": "incident_id VARCHAR, subscription_id VARCHAR, reason VARCHAR, event_at TIMESTAMP, PRIMARY KEY(incident_id, subscription_id)",
    "kpi_history": "incident_id VARCHAR, day DATE, loss_ratio DOUBLE, PRIMARY KEY(incident_id, day)",
    "support_records": "incident_id VARCHAR, record_id VARCHAR, source VARCHAR, body VARCHAR, event_at TIMESTAMP, available_at TIMESTAMP, PRIMARY KEY(incident_id, record_id)",
}


def generate(output: Path, seed: int = 42, per_family: int = 20) -> dict:
    """Create fresh dataset. Development and test periods do not overlap."""
    if per_family < 2:
        raise ValueError("Need at least two incidents per family")
    output = Path(output)
    if output.exists() and any(output.iterdir()):
        raise FileExistsError(f"Refusing to overwrite non-empty dataset: {output}")
    observed, evaluator = output / "observed", output / "evaluator"
    observed.mkdir(parents=True, exist_ok=True)
    evaluator.mkdir()
    rng = random.Random(seed)
    n_dev = max(1, min(per_family - 1, int(per_family * 0.6)))
    dev = [f for f in FAMILIES for _ in range(n_dev)]
    test = [f for f in FAMILIES for _ in range(per_family - n_dev)]
    rng.shuffle(dev)
    rng.shuffle(test)
    rows = {table: [] for table in SCHEMA}
    truth = []
    for i, family in enumerate(dev + test):
        incident = f"{rng.getrandbits(96):024x}"
        cutoff = datetime(2025, 1, 1, 12) + timedelta(days=i * 35)
        split = "dev" if i < len(dev) else "test"
        rows["incidents"].append((incident, cutoff, split))
        n = rng.randint(90, 140)
        subs = [f"s{j:03}" for j in range(n)]
        for j, sid in enumerate(subs):
            rows["subscriptions"].append((incident, sid, f"c{j:03}", rng.choice([1900, 3900, 5900, 9900])))
        rng.shuffle(subs)
        high = rng.randint(18, 28)
        background = rng.randint(1, 3)
        if family == "mixed":
            payment, competitor, hidden = high // 2, high - high // 2, 0
        elif family in ("payment_defect", "sparse_history"):
            payment, competitor, hidden = high, 0, 0
        elif family in ("competitor", "recovered_payment_distractor"):
            payment, competitor, hidden = 0, high, 0
        elif family == "missing_linkage":
            payment, competitor, hidden = 0, 0, high
        else:
            payment = competitor = hidden = 0
            if family == "seasonal":
                background = rng.randint(11, 15)
        # IDs are disjoint; all joins must additionally scope by incident.
        cursor = 0
        for reason, count in (("payment_lapse", payment), ("competitor", competitor),
                              (None, hidden), ("other", background)):
            for sid in subs[cursor:cursor + count]:
                at = cutoff - timedelta(minutes=rng.randint(1, 240))
                rows["cancellations"].append((incident, sid, reason, at))
                if reason in ("payment_lapse", None):
                    tid = f"t{sid}"
                    rows["payment_transactions"].append(
                        (incident, tid, sid if reason else None, "failed", at - timedelta(minutes=30)))
                    # Post-cutoff recovery must not explain away the incident.
                    rows["payment_recoveries"].append((incident, tid, cutoff + timedelta(hours=1)))
            cursor += count
        # Distracting failed payments are from customers who did not cancel.
        dcount = high if family == "recovered_payment_distractor" else rng.randint(1, 4)
        for sid in subs[cursor:cursor + dcount]:
            tid = f"t{sid}"
            at = cutoff - timedelta(hours=3)
            rows["payment_transactions"].append((incident, tid, sid, "failed", at))
            rows["payment_recoveries"].append((incident, tid, at + timedelta(minutes=20)))
        for delta in range(1, 4 if family == "sparse_history" else 29):
            day = (cutoff - timedelta(days=delta)).date()
            base = 0.12 if family == "seasonal" and day.weekday() == cutoff.weekday() else 0.02
            rows["kpi_history"].append((incident, day, round(base + rng.uniform(-0.006, 0.006), 5)))
        gold = []
        def record(source, body, relevant=False, late=False):
            rid = f"{incident}-r{len(rows['support_records']):06}"
            at = cutoff - timedelta(minutes=rng.randint(10, 180))
            available = cutoff + timedelta(hours=2) if late else at
            rows["support_records"].append((incident, rid, source, body, at, available))
            if relevant and not late:
                gold.append(rid)
        # Varied, topical but nonspecific records challenge the initial search.
        record("support", rng.choice(["Subscription churn incident under investigation",
                                      "Revenue churn incident: customer reports received",
                                      "Customer churn incident review in progress"]))
        record("operations", "Revenue incident monitoring: churn dashboard refreshed")
        record("support", "Customer reported an unrelated password reset issue")
        if payment or hidden or family == "recovered_payment_distractor":
            if hidden:
                record("engineering", "Failed renewals observed; subscription identifiers unavailable")
            elif family == "recovered_payment_distractor":
                record("engineering", "Payment gateway timeout alerts cleared; retries recovered")
            else:
                record("engineering", rng.choice(["Payment gateway timeout: renewal retry failures",
                                                   "Recurring payment failure after billing deployment"]), True)
        if competitor:
            record("support", rng.choice(["Exit survey: competitor discount prompted cancellation",
                                          "Customers cited competitor pricing in cancellation interviews"]), True)
        # Later evidence deliberately cannot be retrieved by an as-of investigation.
        record("postmortem", "Payment gateway competitor churn final incident review", late=True)
        truth.append({"incident_id": incident, "split": split, "family": family,
                      "expected": FAMILIES[family], "relevant_records": sorted(gold)})
    with duckdb.connect(str(observed / "observations.duckdb")) as db:
        db.execute("BEGIN TRANSACTION")
        for table, schema in SCHEMA.items():
            db.execute(f"CREATE TABLE {table} ({schema})")
            data = rows[table]
            db.executemany(f"INSERT INTO {table} VALUES ({','.join(['?'] * len(data[0]))})", data)
        db.execute("COMMIT")
    (evaluator / "ground_truth.json").write_text(json.dumps(truth, indent=2) + "\n")
    manifest = {"version": "2.3", "seed": seed, "per_family": per_family,
                "incidents": len(truth), "dev": len(dev), "test": len(test),
                "rows": {table: len(data) for table, data in rows.items()}}
    (output / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
    return manifest


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--per-family", type=int, default=20)
    args = parser.parse_args()
    print(json.dumps(generate(args.output, args.seed, args.per_family), indent=2))


if __name__ == "__main__":
    main()
