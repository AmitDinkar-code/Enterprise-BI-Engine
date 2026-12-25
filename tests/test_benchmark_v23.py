"""Contract tests for the V2.3 simulator and observation-only reference evaluator."""
import json

import duckdb
import pytest

from benchmark.runner import MAX_RECORDS, MAX_ROUNDS, evaluate, investigate, score
from benchmark.simulator import FAMILIES, SCHEMA, generate
from benchmark.warehouse import ObservationWarehouse


@pytest.fixture(scope="module")
def dataset(tmp_path_factory):
    path = tmp_path_factory.mktemp("benchmark") / "data"
    generate(path, seed=42, per_family=4)
    return path


def labels(path):
    return json.loads((path / "evaluator" / "ground_truth.json").read_text())


def dbpath(path):
    return path / "observed" / "observations.duckdb"


def test_deterministic_generation_and_separation(dataset, tmp_path):
    second = tmp_path / "same"
    generate(second, seed=42, per_family=4)
    assert labels(dataset) == labels(second)
    with duckdb.connect(str(dbpath(dataset)), read_only=True) as a, duckdb.connect(str(dbpath(second)), read_only=True) as b:
        assert {x[0] for x in a.execute("SHOW TABLES").fetchall()} == set(SCHEMA)
        for table in SCHEMA:
            assert a.execute(f"SELECT * FROM {table} ORDER BY ALL").fetchall() == b.execute(f"SELECT * FROM {table} ORDER BY ALL").fetchall()
        dev_end, test_start = a.execute("""
            SELECT max(cutoff) FILTER(WHERE split='dev'), min(cutoff) FILTER(WHERE split='test') FROM incidents
        """).fetchone()
        assert dev_end < test_start
        assert a.execute("SELECT count(DISTINCT incident_id) FROM incidents").fetchone()[0] == 32
        with pytest.raises(duckdb.Error):
            a.execute("DELETE FROM incidents")
    with pytest.raises(FileExistsError):
        generate(dataset, seed=42, per_family=4)


def test_scope_cutoff_and_exclusion(dataset):
    truth = labels(dataset)
    internal = next(r for r in truth if r["family"] == "payment_defect")
    other = next(r for r in truth if r["family"] == "competitor")
    with ObservationWarehouse(dbpath(dataset)) as store:
        iid = internal["incident_id"]
        evidence = store.retrieve(iid, "payment gateway competitor churn final incident review", limit=12)
        assert evidence
        assert all(r.id.startswith(iid) and r.source != "postmortem" for r in evidence)
        assert set(r.id for r in evidence).isdisjoint(other["relevant_records"])
        assert store.retrieve(iid, "payment gateway competitor churn final incident review", limit=12,
                              exclude={r.id for r in evidence}) == []
        assert store.payment_linkage(iid)["linked_unrecovered"] == store.payment_linkage(iid)["payment_lapses"] > 0
        assert store.payment_linkage(other["incident_id"])["linked_unrecovered"] == 0
        with pytest.raises(ValueError):
            store.snapshot("not-a-real-incident")
        with pytest.raises(ValueError):
            store.retrieve(iid, "payment", limit=13)


def test_no_future_or_late_failure_link(tmp_path):
    path = tmp_path / "dates"
    generate(path, per_family=2, seed=8)
    iid = next(r["incident_id"] for r in labels(path) if r["family"] == "payment_defect")
    with duckdb.connect(str(dbpath(path))) as db:
        # Move failures after cancellation (but before the investigation cutoff).
        db.execute("""UPDATE payment_transactions p SET event_at=c.event_at+INTERVAL '1 second'
                   FROM cancellations c WHERE p.incident_id=c.incident_id
                     AND p.subscription_id=c.subscription_id AND p.incident_id=?""", [iid])
    with ObservationWarehouse(dbpath(path)) as store:
        assert store.payment_linkage(iid)["linked_unrecovered"] == 0
        assert investigate(store, iid, "adaptive")["prediction"] == "abstain"


def test_families_and_budget(dataset):
    truth = labels(dataset)
    with ObservationWarehouse(dbpath(dataset)) as store:
        for r in truth:
            a = investigate(store, r["incident_id"], "adaptive")
            f = investigate(store, r["incident_id"], "single_pass")
            assert a["rounds"] <= MAX_ROUNDS and len(a["records"]) <= MAX_RECORDS
            assert f["rounds"] == 1 and len(f["records"]) <= MAX_RECORDS
            assert len(set(a["records"])) == len(a["records"])
            assert a["snapshot"] == f["snapshot"]
            assert a["prediction"] == f["prediction"]
            if r["family"] in ("missing_linkage", "sparse_history"):
                assert a["prediction"] == "abstain"
            if r["family"] == "recovered_payment_distractor":
                assert a["prediction"] == "external"
            if r["family"] == "mixed":
                assert a["prediction"] == "mixed"
            if r["family"] == "normal":
                assert a["prediction"] == "none"
                assert a["operations"] == ["snapshot"]
        assert len(store.incidents("dev")) == len(store.incidents("test")) == 2 * len(FAMILIES)


def test_evaluation_and_scoring(dataset):
    result = evaluate(dataset, "test")
    assert result["metrics"]["adaptive"]["incidents"] == 16
    assert result["metrics"]["adaptive"]["mean_retrieval_queries"] < result["metrics"]["single_pass"]["mean_retrieval_queries"]
    assert result["metrics"]["adaptive"]["mean_warehouse_operations"] < result["metrics"]["single_pass"]["mean_warehouse_operations"]
    assert all(p["incident_id"] in {r["incident_id"] for r in labels(dataset) if r["split"] == "test"}
               for p in result["predictions"]["adaptive"])
    base = {"rounds": 1, "operations": ["snapshot"], "trace": [], "records": [], "latency_ms": 1}
    preds = [dict(base, incident_id="a", prediction="external"), dict(base, incident_id="b", prediction="abstain")]
    gold = [{"incident_id": "a", "expected": "internal", "family": "a", "relevant_records": []},
            {"incident_id": "b", "expected": "abstain", "family": "b", "relevant_records": []}]
    m = score(preds, gold)
    assert m["exact_match"] == m["coverage"] == 0.5
    assert m["wrong_decisive_calls"] == 1 and m["decisive_accuracy"] == 0 and m["abstention_recall"] == 1
    assert m["retrieval_recall_micro"] is None
    with pytest.raises(ValueError):
        score(preds[:1], gold)


def test_missing_corroboration_abstains_despite_linked_loss(tmp_path):
    path = tmp_path / "missing"
    generate(path, per_family=2, seed=42)
    iid = next(r["incident_id"] for r in labels(path) if r["family"] == "payment_defect")
    # An engineering record can predate the cutoff but be unavailable until later.
    with duckdb.connect(str(dbpath(path))) as db:
        db.execute("""UPDATE support_records s SET available_at=i.cutoff+INTERVAL '1 hour'
                   FROM incidents i WHERE s.incident_id=i.incident_id AND s.incident_id=?
                     AND s.source='engineering'""", [iid])
    with ObservationWarehouse(dbpath(path)) as store:
        assert store.payment_linkage(iid)["linked_unrecovered"] > 0
        for policy in ("single_pass", "adaptive"):
            result = investigate(store, iid, policy)
            assert result["prediction"] == "abstain"
            assert result["reason"] == "missing_text_corroboration"
