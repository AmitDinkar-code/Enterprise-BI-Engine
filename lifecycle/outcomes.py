"""Human-approved review and observed outcome lifecycle; never executes actions."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from uuid import uuid4

from investigation.verification import verify
from lifecycle.memory import connect, identifier, scope, stamp, now

REVIEW_ACTIONS = ("review_billing", "review_retention", "review_both")


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def loss_ratio(pair):
    lost, total = pair
    if type(lost) is not int or type(total) is not int or not 0 <= lost <= total or total <= 0:
        raise ValueError("Require nonnegative lost cents and positive at-risk cents")
    return lost / total


class Outcomes:
    def __init__(self, path):
        self.path = Path(path)
        with connect(self.path) as db:
            db.execute("""CREATE TABLE IF NOT EXISTS review_actions (
                id TEXT PRIMARY KEY, tenant TEXT NOT NULL, persona TEXT NOT NULL,
                incident TEXT NOT NULL, incident_at TEXT NOT NULL, created_at TEXT NOT NULL,
                action TEXT NOT NULL, proposal_digest TEXT NOT NULL, analyst TEXT NOT NULL,
                state TEXT NOT NULL CHECK(state IN ('pending','approved','rejected','observed')),
                reviewer TEXT, reviewed_at TEXT, UNIQUE(tenant,persona,incident,action)
            )""")
            db.execute("""CREATE TABLE IF NOT EXISTS outcomes (
                action_id TEXT PRIMARY KEY REFERENCES review_actions(id),
                intervention_at TEXT NOT NULL, pre_start TEXT NOT NULL, pre_end TEXT NOT NULL,
                post_start TEXT NOT NULL, post_end TEXT NOT NULL, available_at TEXT NOT NULL,
                counts_json TEXT NOT NULL, source_ref TEXT NOT NULL,
                source_kind TEXT NOT NULL, recorded_by TEXT NOT NULL,
                treatment_change REAL NOT NULL, control_change REAL NOT NULL,
                adjusted_change REAL NOT NULL
            )""")

    def register(self, tenant, persona, result, analyst, *, created_at=None):
        scope(tenant, persona); identifier(analyst)
        if result.get("status") != "verified" or result.get("persona") != persona:
            raise ValueError("Only a verified, scoped review proposal may be registered")
        obs = result["audit"]["observation"]
        p = result["proposal"]
        if obs["incident_id"] != result["incident_id"] or verify(json.dumps(p), obs)[1]:
            raise ValueError("Proposal failed independent verification")
        if p["recommended_action"] not in REVIEW_ACTIONS:
            raise ValueError("No actionable review to register")
        incident = identifier(result["incident_id"])
        cutoff = stamp(obs["snapshot"]["cutoff"]); created = stamp(created_at or now())
        if created < cutoff:
            raise ValueError("Review cannot predate incident")
        key = uuid4().hex
        with connect(self.path) as db:
            db.execute("""INSERT INTO review_actions VALUES(?,?,?,?,?,?,?,?,?,'pending',NULL,NULL)""",
                       (key,tenant,persona,incident,cutoff,created,p["recommended_action"],digest(p),analyst))
        return key

    def review(self, tenant, persona, key, reviewer, approve, *, reviewed_at=None):
        scope(tenant,persona); identifier(key); identifier(reviewer)
        if type(approve) is not bool: raise ValueError("Explicit approval required")
        at = stamp(reviewed_at or now())
        with connect(self.path) as db:
            db.execute("BEGIN IMMEDIATE")
            row = self._action(db,tenant,persona,key)
            if row["state"]!="pending" or reviewer==row["analyst"] or at<row["created_at"]:
                raise ValueError("Invalid review transition")
            db.execute("UPDATE review_actions SET state=?,reviewer=?,reviewed_at=? WHERE id=?",
                       ("approved" if approve else "rejected",reviewer,at,key))

    @staticmethod
    def _action(db,tenant,persona,key):
        row=db.execute("SELECT * FROM review_actions WHERE tenant=? AND persona=? AND id=?",
                       (tenant,persona,key)).fetchone()
        if not row: raise KeyError("Action not found in scope")
        return row

    def observe(self, tenant, persona, key, *, intervention_at, pre_start, pre_end,
                post_start, post_end, available_at, counts, source_ref, source_kind, recorded_by):
        scope(tenant,persona); identifier(key); identifier(source_ref); identifier(recorded_by)
        if source_kind not in ("synthetic","analyst_observed"):
            raise ValueError("Explicit source kind required")
        times=list(map(stamp,(intervention_at,pre_start,pre_end,post_start,post_end,available_at)))
        intervention,ps,pe,qs,qe,available=times
        if not ps<pe<=intervention<=qs<qe<=available:
            raise ValueError("Require ordered nonoverlapping pre/post windows and observation availability")
        if set(counts)!={"treatment_pre","treatment_post","control_pre","control_post"}:
            raise ValueError("Require treatment and comparison denominators")
        treatment=loss_ratio(counts["treatment_post"])-loss_ratio(counts["treatment_pre"])
        control=loss_ratio(counts["control_post"])-loss_ratio(counts["control_pre"])
        adjusted=treatment-control
        with connect(self.path) as db:
            db.execute("BEGIN IMMEDIATE")
            row=self._action(db,tenant,persona,key)
            if row["state"]!="approved" or row["reviewed_at"]>intervention:
                raise ValueError("External intervention must follow approved review")
            db.execute("INSERT INTO outcomes VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                       (key,*times,json.dumps(counts,sort_keys=True),source_ref,source_kind,recorded_by,
                        treatment,control,adjusted))
            db.execute("UPDATE review_actions SET state='observed' WHERE id=?",(key,))
        return {"treatment_change":treatment,"control_change":control,"adjusted_change":adjusted,
                "source_kind":source_kind,"causal_claim":False}

    def available(self, tenant, persona, cutoff):
        scope(tenant,persona)
        at=stamp(cutoff)
        with connect(self.path) as db:
            rows=db.execute("""SELECT a.id,a.incident,a.action,o.available_at,o.source_kind,o.adjusted_change,
                o.source_ref FROM outcomes o JOIN review_actions a ON a.id=o.action_id
                WHERE a.tenant=? AND a.persona=? AND o.available_at<=? ORDER BY o.available_at,a.id""",
                (tenant,persona,at)).fetchall()
        return [dict(r) for r in rows]
