"""Controlled offline policy adaptation, evaluation, approval and rollback."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from uuid import uuid4

from benchmark.runner import investigate, score
from benchmark.warehouse import ObservationWarehouse
from lifecycle.memory import connect, identifier, scope, stamp, now

STRATEGY = "targeted_only"


def fingerprint(path):
    h=hashlib.sha256()
    with Path(path).open("rb") as fh:
        for chunk in iter(lambda:fh.read(1024*1024),b""): h.update(chunk)
    return h.hexdigest()


def compare_candidate(data):
    """New synthetic seed, same incident-family generator. Labels evaluator-only."""
    data=Path(data)
    manifest=json.loads((data/"manifest.json").read_text())
    if manifest["seed"]==42:
        raise ValueError("Use a new synthetic seed, not the V2.3 benchmark")
    dbpath=data/"observed/observations.duckdb"; labels=data/"evaluator/ground_truth.json"
    before=(fingerprint(dbpath),fingerprint(labels))
    with ObservationWarehouse(dbpath) as store:
        ids=store.incidents("test")
        predictions={name:[investigate(store,i,"adaptive",initial_probe=name=="baseline") for i in ids]
                     for name in ("baseline",STRATEGY)}
    truth=[x for x in json.loads(labels.read_text()) if x["split"]=="test"]
    if before!=(fingerprint(dbpath),fingerprint(labels)):
        raise ValueError("Evaluation data changed")
    baseline=score(predictions["baseline"],truth); candidate=score(predictions[STRATEGY],truth)
    checks={"at_least_32":len(truth)>=32,
            "accuracy_not_worse":candidate["exact_match"]>=baseline["exact_match"],
            "wrong_decisions_not_worse":candidate["wrong_decisive_calls"]<=baseline["wrong_decisive_calls"],
            "required_abstention_not_worse":candidate["abstention_recall"] is not None and baseline["abstention_recall"] is not None and candidate["abstention_recall"]>=baseline["abstention_recall"],
            "coverage_not_worse":candidate["coverage"]>=baseline["coverage"],
            "recall_not_worse":candidate["retrieval_recall_micro"] is not None and baseline["retrieval_recall_micro"] is not None and candidate["retrieval_recall_micro"]>=baseline["retrieval_recall_micro"],
            "fewer_retrieval_queries":candidate["mean_retrieval_queries"]<baseline["mean_retrieval_queries"],
            "warehouse_not_worse":candidate["mean_warehouse_operations"]<=baseline["mean_warehouse_operations"]}
    return {"seed":manifest["seed"],"data_sha256":before[0],"labels_sha256":before[1],
            "baseline":baseline,"candidate":candidate,"checks":checks,"eligible":all(checks.values())}


class PolicyRegistry:
    def __init__(self,path):
        self.path=Path(path)
        with connect(self.path) as db:
            db.execute("""CREATE TABLE IF NOT EXISTS candidates (
                id TEXT PRIMARY KEY, tenant TEXT NOT NULL, persona TEXT NOT NULL,
                strategy TEXT NOT NULL, proposer TEXT NOT NULL, proposed_at TEXT NOT NULL,
                signals_json TEXT NOT NULL, state TEXT NOT NULL,
                evaluation_json TEXT, evaluated_at TEXT, reviewer TEXT, reviewed_at TEXT
            )""")
            db.execute("""CREATE TABLE IF NOT EXISTS active (
                tenant TEXT NOT NULL, persona TEXT NOT NULL, candidate_id TEXT NOT NULL,
                PRIMARY KEY(tenant,persona), FOREIGN KEY(candidate_id) REFERENCES candidates(id)
            )""")
            db.execute("""CREATE TABLE IF NOT EXISTS evaluation_usage (
                tenant TEXT NOT NULL, persona TEXT NOT NULL, seed INTEGER NOT NULL,
                candidate_id TEXT NOT NULL, PRIMARY KEY(tenant,persona,seed)
            )""")
            db.execute("""CREATE TABLE IF NOT EXISTS policy_events (
                id INTEGER PRIMARY KEY, tenant TEXT, persona TEXT, candidate_id TEXT,
                actor TEXT, event TEXT, at TEXT
            )""")

    def propose(self,tenant,persona,memory,outcomes,proposer,*,cutoff=None):
        scope(tenant,persona);identifier(proposer)
        at=stamp(cutoff or now())
        counts=memory.approved_counts(tenant,persona,at)
        if counts.get("prefer_targeted_retrieval",0)<2:
            raise ValueError("Require two distinct reviewed historical incident signals")
        # Outcomes are context only; observational outcome changes do not prove
        # retrieval policy effectiveness. Independent benchmark decides eligibility.
        observed=outcomes.available(tenant,persona,at)
        signals={"reviewed_hint_counts":counts,"available_outcomes":len(observed),
                 "synthetic_outcomes":sum(r["source_kind"]=="synthetic" for r in observed)}
        key=uuid4().hex
        with connect(self.path) as db:
            db.execute("INSERT INTO candidates VALUES(?,?,?,?,?,?,?,'proposed',NULL,NULL,NULL,NULL)",
                       (key,tenant,persona,STRATEGY,proposer,at,json.dumps(signals,sort_keys=True)))
        return key

    @staticmethod
    def _candidate(db,tenant,persona,key):
        row=db.execute("SELECT * FROM candidates WHERE tenant=? AND persona=? AND id=?",
                       (tenant,persona,key)).fetchone()
        if not row: raise KeyError("Candidate not found in scope")
        return row

    def evaluate(self,tenant,persona,key,data,*,evaluated_at=None):
        scope(tenant,persona);identifier(key)
        at=stamp(evaluated_at or now())
        with connect(self.path) as db:
            row=self._candidate(db,tenant,persona,key)
            if row["state"]!="proposed" or at<row["proposed_at"]: raise ValueError("Invalid evaluation transition")
        report=compare_candidate(data)
        with connect(self.path) as db:
            db.execute("BEGIN IMMEDIATE")
            row=self._candidate(db,tenant,persona,key)
            if row["state"]!="proposed": raise ValueError("Candidate already evaluated")
            if db.execute("SELECT 1 FROM evaluation_usage WHERE tenant=? AND persona=? AND seed=?",
                          (tenant,persona,report["seed"])).fetchone():
                raise ValueError("Evaluation seed already consumed in this scope")
            db.execute("INSERT INTO evaluation_usage VALUES(?,?,?,?)",(tenant,persona,report["seed"],key))
            db.execute("UPDATE candidates SET state='evaluated',evaluation_json=?,evaluated_at=? WHERE id=?",
                       (json.dumps(report,sort_keys=True),at,key))
        return report

    def promote(self,tenant,persona,key,reviewer,*,reviewed_at=None):
        scope(tenant,persona);identifier(key);identifier(reviewer)
        at=stamp(reviewed_at or now())
        with connect(self.path) as db:
            db.execute("BEGIN IMMEDIATE")
            row=self._candidate(db,tenant,persona,key)
            if row["state"]!="evaluated" or reviewer==row["proposer"] or at<row["evaluated_at"]:
                raise ValueError("Require evaluated candidate and independent reviewer")
            if not json.loads(row["evaluation_json"])["eligible"]: raise ValueError("Candidate failed evaluation")
            db.execute("UPDATE candidates SET state='promoted',reviewer=?,reviewed_at=? WHERE id=?",(reviewer,at,key))
            db.execute("INSERT INTO active VALUES(?,?,?) ON CONFLICT(tenant,persona) DO UPDATE SET candidate_id=excluded.candidate_id",
                       (tenant,persona,key))
            db.execute("INSERT INTO policy_events(tenant,persona,candidate_id,actor,event,at) VALUES(?,?,?,?,?,?)",
                       (tenant,persona,key,reviewer,"promote",at))

    def active_strategy(self,tenant,persona):
        scope(tenant,persona)
        with connect(self.path) as db:
            row=db.execute("""SELECT c.strategy FROM active a JOIN candidates c ON c.id=a.candidate_id
                WHERE a.tenant=? AND a.persona=? AND c.state='promoted'""",(tenant,persona)).fetchone()
        return row["strategy"] if row else "baseline"

    def rollback(self,tenant,persona,actor,*,at=None):
        scope(tenant,persona);identifier(actor)
        at=stamp(at or now())
        with connect(self.path) as db:
            db.execute("BEGIN IMMEDIATE")
            row=db.execute("""SELECT c.id,c.reviewed_at FROM active a JOIN candidates c ON c.id=a.candidate_id
                WHERE a.tenant=? AND a.persona=?""",(tenant,persona)).fetchone()
            if not row or at<row["reviewed_at"]: raise ValueError("No active policy or invalid rollback time")
            db.execute("DELETE FROM active WHERE tenant=? AND persona=?",(tenant,persona))
            db.execute("UPDATE candidates SET state='rolled_back' WHERE id=?",(row["id"],))
            db.execute("INSERT INTO policy_events(tenant,persona,candidate_id,actor,event,at) VALUES(?,?,?,?,?,?)",
                       (tenant,persona,row["id"],actor,"rollback",at))
