"""Read-only observation interface. No labels, arbitrary SQL or future evidence."""
from __future__ import annotations

import re
from pathlib import Path

import duckdb

from rag.retrieval import EvidenceItem


class ObservationWarehouse:
    def __init__(self, path: Path):
        self._db = duckdb.connect(str(path), read_only=True)

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self._db.close()

    def incidents(self, split):
        if split not in ("dev", "test"):
            raise ValueError("Unknown split")
        return [r[0] for r in self._db.execute(
            "SELECT incident_id FROM incidents WHERE split=? ORDER BY cutoff", [split]).fetchall()]

    def snapshot(self, incident):
        result = self._db.execute("""
            SELECT i.cutoff, count(s.subscription_id), sum(s.monthly_cents),
                   coalesce(sum(s.monthly_cents) FILTER (WHERE c.subscription_id IS NOT NULL),0)
            FROM incidents i JOIN subscriptions s USING (incident_id)
            LEFT JOIN cancellations c ON c.incident_id=s.incident_id
              AND c.subscription_id=s.subscription_id AND c.event_at<=i.cutoff
            WHERE i.incident_id=? GROUP BY i.cutoff
        """, [incident]).fetchone()
        if result is None:
            raise ValueError("Unknown incident")
        cutoff, n, total, lost = result
        baseline, matched, history = self._db.execute("""
            SELECT median(h.loss_ratio) FILTER (WHERE dayofweek(h.day)=dayofweek(i.cutoff)),
                   count(*) FILTER (WHERE dayofweek(h.day)=dayofweek(i.cutoff)), count(*)
            FROM kpi_history h JOIN incidents i USING (incident_id)
            WHERE i.incident_id=? AND h.day<CAST(i.cutoff AS DATE)
        """, [incident]).fetchone()
        return {"cutoff": cutoff.isoformat(), "customers": n, "mrr_cents": int(total),
                "lost_cents": int(lost), "loss_ratio": lost / total,
                "weekday_baseline": baseline, "matched_days": matched, "history_days": history}

    def cancellation_breakdown(self, incident):
        rows = self._db.execute("""
            SELECT coalesce(c.reason,'unknown'), count(*), sum(s.monthly_cents)
            FROM cancellations c JOIN incidents i USING (incident_id)
            JOIN subscriptions s ON s.incident_id=c.incident_id AND s.subscription_id=c.subscription_id
            WHERE i.incident_id=? AND c.event_at<=i.cutoff GROUP BY 1
        """, [incident]).fetchall()
        return {reason: {"count": n, "lost_cents": int(cents)} for reason, n, cents in rows}

    def payment_linkage(self, incident):
        row = self._db.execute("""
            WITH failed AS (
                SELECT p.subscription_id, p.event_at
                FROM payment_transactions p JOIN incidents i USING (incident_id)
                WHERE p.incident_id=? AND p.status='failed' AND p.event_at<=i.cutoff
                  AND NOT EXISTS (
                    SELECT 1 FROM payment_recoveries r
                    WHERE r.incident_id=p.incident_id AND r.transaction_id=p.transaction_id
                      AND r.recovered_at<=i.cutoff AND r.recovered_at>=p.event_at)
            ), linked AS (
                SELECT c.reason, EXISTS (
                    SELECT 1 FROM failed f WHERE f.subscription_id=c.subscription_id
                      AND f.event_at<=c.event_at
                ) AS has_failure
                FROM cancellations c JOIN incidents i USING (incident_id)
                WHERE i.incident_id=? AND c.event_at<=i.cutoff
            )
            SELECT count(*) FILTER (WHERE reason='payment_lapse'),
                   count(*) FILTER (WHERE reason='payment_lapse' AND has_failure),
                   (SELECT count(*) FROM failed WHERE subscription_id IS NULL),
                   count(*) FILTER (WHERE reason='competitor' AND has_failure)
            FROM linked
        """, [incident, incident]).fetchone()
        return dict(zip(("payment_lapses", "linked_unrecovered", "unlinked_failures",
                         "competitor_with_unrecovered"), row))

    def retrieve(self, incident, query, *, limit=2, exclude=()):
        if not 1 <= limit <= 12 or not query.strip() or len(query) > 240:
            raise ValueError("Retrieval bounds exceeded")
        tokens = set(re.findall(r"[a-z0-9]+", query.lower()))
        rows = self._db.execute("""
            SELECT record_id, source, body, event_at
            FROM support_records s JOIN incidents i USING (incident_id)
            WHERE i.incident_id=? AND s.event_at<=i.cutoff AND s.available_at<=i.cutoff
              AND s.event_at>=i.cutoff-INTERVAL '6 hours'
        """, [incident]).fetchall()
        candidates = []
        for rid, source, body, at in rows:
            if rid in exclude:
                continue
            score = len(tokens & set(re.findall(r"[a-z0-9]+", body.lower())))
            if score:
                candidates.append((score, rid, source, body, at))
        candidates.sort(key=lambda r: (-r[0], r[1]))
        return [EvidenceItem(rid, body, source, "unknown", at.isoformat(),
                             "support_records", 1 - score / len(tokens), True)
                for score, rid, source, body, at in candidates[:limit]]
