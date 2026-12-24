"""Phase 2: allowlisted analytical questions executed by read-only DuckDB.

The LLM can select an operation name; it cannot write SQL, set the incident
anchor, select a persona or access raw records. Each operation checks KPI
entitlements before opening the database and returns aggregate provenance.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Literal

from watcher import deterministic as watcher

OperationName = Literal[
    "gateway_incident_profile", "latency_history_summary",
    "billing_exposure_summary", "customer_churn_breakdown",
]

OPERATIONS: dict[str, tuple[tuple[str, ...], str]] = {
    "gateway_incident_profile": (("gateway_timeout_errors",), "platform_telemetry"),
    "latency_history_summary": (("p99_latency_ms",), "aws_cloudwatch_latency"),
    "billing_exposure_summary": (("mrr",), "billing_mrr"),
    "customer_churn_breakdown": (("churn_rate", "mrr"), "billing_mrr"),
}


def available_operations(persona: str) -> list[str]:
    """Show only operations supported by the current schema and entitlement."""
    return [name for name, (kpis, _) in OPERATIONS.items()
            if name != "customer_churn_breakdown" and all(watcher.check_access(k, persona)[0] for k in kpis)]


@dataclass
class AnalysisResult:
    operation: str
    status: str  # ok, denied, unavailable, failed
    source_table: str = ""
    scope: str = ""
    values: dict[str, Any] = field(default_factory=dict)
    note: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _anchor(value: str) -> datetime:
    ts = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return ts.astimezone(timezone.utc).replace(tzinfo=None) if ts.tzinfo else ts


def execute_operation(name: str, persona: str, incident_timestamp: str) -> AnalysisResult:
    if name not in OPERATIONS:
        return AnalysisResult(name, "denied", note="Operation is not allowlisted.")
    kpis, source = OPERATIONS[name]
    if any(not watcher.check_access(kpi, persona)[0] for kpi in kpis):
        return AnalysisResult(name, "denied", note="Semantic-contract access denied; no query executed.")
    if name == "customer_churn_breakdown":
        return AnalysisResult(name, "unavailable", source,
            note="Current warehouse has only aggregate churned MRR; customer cancellation reason and renewal linkage are absent.")
    try:
        anchor = _anchor(incident_timestamp)
        con = watcher._connect()  # local database, always read_only=True
        try:
            if name == "gateway_incident_profile":
                lo, hi = anchor - timedelta(hours=6), anchor + timedelta(hours=6)
                rows = con.execute("""
                    SELECT CASE WHEN ts < ? THEN 'before' WHEN ts = ? THEN 'incident' ELSE 'after' END AS period,
                           COUNT(*) AS minutes, SUM(gateway_timeout_errors) AS total,
                           MAX(gateway_timeout_errors) AS peak
                    FROM platform_telemetry WHERE ts BETWEEN ? AND ? GROUP BY period
                    """, [anchor, anchor, lo, hi]).fetchall()
                if not rows:
                    return AnalysisResult(name, "unavailable", source, note="No rows within incident window.")
                values = {period: {"observed_minutes": n, "total_timeout_errors": total, "peak_timeout_errors": peak}
                          for period, n, total, peak in rows}
                return AnalysisResult(name, "ok", source, f"{lo.isoformat()} to {hi.isoformat()} UTC (retrospective)",
                    values, "Counts describe observed telemetry, not payment recovery or causal effect.")
            if name == "latency_history_summary":
                lo = anchor - timedelta(days=14)
                row = con.execute("""
                    SELECT COUNT(*), COUNT(DISTINCT CAST(ts AS DATE)), AVG(p99_latency_ms), MAX(p99_latency_ms)
                    FROM aws_cloudwatch_latency WHERE ts BETWEEN ? AND ? AND service_name = ?
                    """, [lo, anchor, "payment-gateway-v2"]).fetchone()
                if row[0] == 0:
                    return AnalysisResult(name, "unavailable", source, note="No latency observations in lookback.")
                return AnalysisResult(name, "ok", source, f"{lo.isoformat()} to {anchor.isoformat()} UTC",
                    {"hourly_samples": row[0], "calendar_days": row[1],
                     "mean_hourly_p99_ms": round(float(row[2]), 2), "max_hourly_p99_ms": float(row[3])},
                    "Mean of hourly p99 observations is not the pooled p99; sparse-history restrictions still apply.")
            # Only an executive with the MRR entitlement can reach this query.
            d = anchor.date()
            row = con.execute("""
                SELECT COUNT(*) FILTER (WHERE record_date < ?),
                       AVG(failed_transactions_usd) FILTER (WHERE record_date < ?),
                       MAX(failed_transactions_usd) FILTER (WHERE record_date = ?),
                       AVG(churned_mrr) FILTER (WHERE record_date < ?),
                       MAX(churned_mrr) FILTER (WHERE record_date = ?)
                FROM billing_mrr WHERE record_date BETWEEN ? AND ?
                """, [d, d, d, d, d, d-timedelta(days=27), d]).fetchone()
            if not row[0] or any(x is None for x in row[1:]):
                return AnalysisResult(name, "unavailable", source, note="Incident-date or historical billing aggregates are missing.")
            return AnalysisResult(name, "ok", source, f"Daily snapshots through {d} (retrospective, not intraday)",
                {"baseline_days": row[0], "baseline_failed_usd": round(float(row[1]), 2),
                 "incident_failed_usd": float(row[2]), "baseline_churned_mrr_usd": round(float(row[3]), 2),
                 "incident_churned_mrr_usd": float(row[4])},
                "These are possibly overlapping exposure signals, not decomposed revenue loss.")
        finally:
            con.close()
    except Exception:
        # Do not surface local paths, raw SQL errors, or potentially restricted values.
        return AnalysisResult(name, "failed", source, note="Analytical query failed; manual review required.")
