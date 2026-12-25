"""Scoped, transactional reviewed memory. Local trusted analyst interface."""
from __future__ import annotations

import re
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

HINTS = ("check_payment_linkage", "check_competitor_exits", "check_weekday_baseline",
         "check_missing_attribution", "prefer_targeted_retrieval")
MAX_HINTS = 5
PERSONA = "VP of Revenue (Executive)"
IDENT = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_.:-]{0,127}$")


def identifier(value):
    if not isinstance(value, str) or not IDENT.fullmatch(value):
        raise ValueError("Invalid identifier")
    return value


def stamp(value):
    """Normalize ISO timestamps to UTC; naive synthetic warehouse cutoffs are UTC."""
    dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).isoformat(timespec="microseconds")


def now():
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def scope(tenant, persona):
    from watcher.deterministic import check_access, AccessDenied
    identifier(tenant)
    for key in ("mrr", "churn_rate"):
        if not check_access(key, persona)[0]:
            raise AccessDenied("Memory requires the revenue entitlement")
    return tenant, persona


@contextmanager
def connect(path: Path):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path, timeout=5)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys=ON")
    try:
        with db:
            yield db
    finally:
        db.close()


class Memory:
    def __init__(self, path):
        self.path = Path(path)
        with connect(self.path) as db:
            db.execute("""CREATE TABLE IF NOT EXISTS memory (
                id TEXT PRIMARY KEY, tenant TEXT NOT NULL, persona TEXT NOT NULL,
                incident TEXT NOT NULL, incident_at TEXT NOT NULL, recorded_at TEXT NOT NULL,
                hint TEXT NOT NULL, author TEXT NOT NULL, source_ref TEXT NOT NULL,
                state TEXT NOT NULL CHECK(state IN ('pending','approved','rejected')),
                reviewer TEXT, reviewed_at TEXT, version TEXT NOT NULL
            )""")
            db.execute("CREATE INDEX IF NOT EXISTS memory_scope ON memory(tenant,persona,state,reviewed_at)")

    def submit(self, tenant, persona, incident, incident_at, hint, author, source_ref, *, recorded_at=None):
        scope(tenant, persona)
        identifier(incident); identifier(author); identifier(source_ref)
        if hint not in HINTS:
            raise ValueError("Unknown structured hint")
        at, recorded = stamp(incident_at), stamp(recorded_at or now())
        if recorded < at:
            raise ValueError("Feedback cannot precede incident")
        key = uuid4().hex
        with connect(self.path) as db:
            db.execute("""INSERT INTO memory VALUES(?,?,?,?,?,?,?,?,?,'pending',NULL,NULL,'2.5')""",
                       (key, tenant, persona, incident, at, recorded, hint, author, source_ref))
        return key

    def review(self, tenant, persona, key, reviewer, approve, *, reviewed_at=None):
        scope(tenant, persona); identifier(key); identifier(reviewer)
        if type(approve) is not bool:
            raise ValueError("Review must be explicit boolean")
        at = stamp(reviewed_at or now())
        with connect(self.path) as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT * FROM memory WHERE id=? AND tenant=? AND persona=?",
                             (key, tenant, persona)).fetchone()
            if not row:
                raise KeyError("Memory not found in scope")
            if row["state"] != "pending" or row["author"] == reviewer or at < row["recorded_at"]:
                raise ValueError("Review requires a pending record, distinct reviewer and valid time")
            db.execute("UPDATE memory SET state=?, reviewer=?, reviewed_at=? WHERE id=?",
                       ("approved" if approve else "rejected", reviewer, at, key))

    def recall(self, tenant, persona, incident, cutoff, *, hints=HINTS, limit=MAX_HINTS):
        scope(tenant, persona); identifier(incident)
        if type(limit) is not int or not 1 <= limit <= MAX_HINTS or not hints or any(h not in HINTS for h in hints):
            raise ValueError("Invalid recall bounds")
        at = stamp(cutoff)
        with connect(self.path) as db:
            rows = db.execute(f"""SELECT id, incident, hint, reviewed_at, source_ref, version
                FROM memory WHERE tenant=? AND persona=? AND state='approved' AND incident<>?
                AND incident_at<? AND recorded_at<=? AND reviewed_at<=?
                AND hint IN ({','.join('?' for _ in hints)})
                ORDER BY reviewed_at DESC,id LIMIT ?""",
                (tenant, persona, incident, at, at, at, *hints, limit)).fetchall()
        return [dict(r) for r in rows]

    def approved_counts(self, tenant, persona, cutoff):
        """Aggregate reviewed historical signals; never free-form content."""
        scope(tenant, persona)
        at = stamp(cutoff)
        with connect(self.path) as db:
            rows = db.execute("""SELECT hint,count(DISTINCT incident) n FROM memory WHERE tenant=? AND persona=?
                AND state='approved' AND reviewed_at<=? AND incident_at<? GROUP BY hint""",
                (tenant, persona, at, at)).fetchall()
        return {r["hint"]: r["n"] for r in rows}


def relevant_hints(observation):
    if observation["prediction"] == "none":
        return ("check_weekday_baseline", "prefer_targeted_retrieval")
    if observation["prediction"] == "abstain":
        return ("check_weekday_baseline", "check_missing_attribution")
    return HINTS
