"""Fixed, read-only Olist domain queries.

Historical KPI: approved orders due on a source-local calendar day that lacked
an observed delivery before the next midnight. This is NOT the final order
status, a payment failure metric, recognized revenue or a causal attribution.
"""
from __future__ import annotations

import hashlib
from datetime import date, datetime, timedelta
from pathlib import Path

import duckdb

RULE="approved_due_day_missed_v1"
MIN_DUE=50
MIN_MATCHES=6
LOOKBACK_DAYS=84
RATE_LIFT=0.10
MIN_EXCESS=10
MAX_EVIDENCE=6
# Bound scope; Portuguese lexical leads, not semantic entailment.
DELAY_REGEX=r"atras|prazo|demor|não chegou|nao chegou|não recebi|nao recebi|entreg"

COHORT="""SELECT *,
    due_day + INTERVAL '1 day' AS deadline,
    delivered_at IS NOT NULL AND delivered_at < due_day + INTERVAL '1 day' AS on_time
    FROM orders WHERE due_day BETWEEN ? AND ?
    AND approved_at IS NOT NULL AND approved_at>=purchased_at
    AND purchased_at < due_day + INTERVAL '1 day'
    AND approved_at < due_day + INTERVAL '1 day'
    AND (delivered_at IS NULL OR delivered_at>=purchased_at)"""


def parse_day(value):
    return date.fromisoformat(value) if isinstance(value,str) else value


class OlistWarehouse:
    def __init__(self,path):
        self.db=duckdb.connect(str(Path(path)),read_only=True)

    def __enter__(self): return self
    def __exit__(self,*args): self.db.close()

    def extract_summary(self):
        """Final-file descriptive totals; untimed payments not PIT metrics."""
        row=self.db.execute("""SELECT
            (SELECT count(*) FROM orders),
            (SELECT count(DISTINCT c.customer_unique_id) FROM orders o JOIN customers c USING(customer_id)),
            (SELECT count(DISTINCT order_id) FROM payments),
            (SELECT sum(payment_cents) FROM payments),
            (SELECT sum(price_cents) FROM items),
            (SELECT sum(freight_cents) FROM items),
            (SELECT count(DISTINCT order_id) FROM reviews)""").fetchone()
        return dict(zip(("orders","unique_buyers","orders_with_payment_records","payment_extract_total_cents",
                         "item_extract_total_cents","freight_extract_total_cents","orders_with_reviews"),map(int,row)))

    def daily(self,start,end):
        start,end=parse_day(start),parse_day(end)
        if start>end or (end-start).days>900: raise ValueError("Invalid daily scan window")
        rows=self.db.execute(f"""WITH cohort AS ({COHORT})
            SELECT due_day,count(*) n,count(*) FILTER(WHERE NOT on_time) missed
            FROM cohort GROUP BY due_day ORDER BY due_day""",[start,end]).fetchall()
        return {day:{"eligible":n,"missed":missed} for day,n,missed in rows}

    def scan(self,start,end):
        """Rolling matched-weekday baseline, no later cohorts consulted."""
        start,end=parse_day(start),parse_day(end)
        if start>end or (end-start).days>730: raise ValueError("Invalid scan window")
        daily=self.daily(start-timedelta(days=LOOKBACK_DAYS),end)
        result=[]
        for i in range((end-start).days+1):
            day=start+timedelta(days=i)
            item=daily.get(day,{"eligible":0,"missed":0})
            matches=[daily.get(day-timedelta(days=offset),{"eligible":0,"missed":0})
                     for offset in range(7,LOOKBACK_DAYS+1,7)]
            qualified=[r for r in matches if r["eligible"]>=MIN_DUE]
            baseline_n=sum(r["eligible"] for r in qualified); baseline_m=sum(r["missed"] for r in qualified)
            rate=item["missed"]/item["eligible"] if item["eligible"] else None
            baseline=baseline_m/baseline_n if baseline_n else None
            lift=rate-baseline if rate is not None and baseline is not None else None
            excess=item["missed"]-baseline*item["eligible"] if baseline is not None else None
            if item["eligible"]<MIN_DUE: status="insufficient_cohort"
            elif len(qualified)<MIN_MATCHES: status="insufficient_history"
            elif lift>=RATE_LIFT and excess>=MIN_EXCESS: status="flagged"
            else: status="not_flagged"
            result.append({"incident_id":f"olist-{day.isoformat()}-{RULE}",
                           "due_day":day.isoformat(),"detected_at":datetime.combine(day+timedelta(days=1),datetime.min.time()).isoformat(),
                           **item,"missed_rate":rate,"matched_days":len(qualified),
                           "baseline_eligible":baseline_n,"baseline_missed":baseline_m,"baseline_rate":baseline,
                           "rate_lift":lift,"excess_missed_vs_baseline":excess,"status":status})
        return result

    def investigate(self,day,*,as_of=None):
        day=parse_day(day)
        detection=datetime.combine(day+timedelta(days=1),datetime.min.time())
        cutoff=(datetime.fromisoformat(as_of) if isinstance(as_of,str) else as_of) or detection+timedelta(days=7)
        if cutoff.tzinfo is not None or not detection<=cutoff<=detection+timedelta(days=14):
            raise ValueError("Use a source-local cutoff within 14 days after detection")
        alert=self.scan(day,day)[0]
        # Describe the deadline cohort; timing differences are not a root cause.
        groups=self.db.execute(f"""WITH cohort AS ({COHORT}), missed AS(
            SELECT *,CASE WHEN handed_at<purchased_at THEN 'invalid_handoff_timestamp'
                WHEN handed_at IS NOT NULL AND handed_at<deadline THEN 'handoff_observed_by_deadline'
                ELSE 'handoff_not_observed_by_deadline' END AS handoff_group
            FROM cohort WHERE NOT on_time)
            SELECT handoff_group,count(*) FROM missed GROUP BY handoff_group ORDER BY handoff_group
            """,[day,day]).fetchall()
        states=self.db.execute(f"""WITH cohort AS ({COHORT})
            SELECT c.customer_state,count(*) eligible,count(*) FILTER(WHERE NOT on_time) missed
            FROM cohort JOIN customers c USING(customer_id) GROUP BY c.customer_state
            HAVING count(*)>=20 ORDER BY missed DESC,c.customer_state LIMIT 5""",[day,day]).fetchall()
        resolved=self.db.execute(f"""WITH cohort AS ({COHORT})
            SELECT count(*) FILTER(WHERE NOT on_time AND delivered_at IS NOT NULL AND delivered_at<?),
                   count(*) FILTER(WHERE NOT on_time AND (delivered_at IS NULL OR delivered_at>=?))
            FROM cohort""",[day,day,cutoff,cutoff]).fetchone()
        # One latest answered review per order at the investigation cutoff.
        # Later reviews cannot influence earlier decisions, and a survey date
        # alone is not proof that the customer's answer was then available.
        review_cte=f"""WITH cohort AS ({COHORT}), ranked_reviews AS(
            SELECT r.review_id,r.order_id,r.score,r.body,r.answered_at,c.on_time,
            row_number() OVER(PARTITION BY r.order_id ORDER BY r.answered_at DESC,r.review_id) AS rn
            FROM reviews r JOIN cohort c USING(order_id)
            WHERE r.answered_at<? AND r.answered_at>=c.purchased_at
              AND r.answered_at>=r.survey_created_at
            ), latest AS(SELECT * FROM ranked_reviews WHERE rn=1)"""
        review_rows=self.db.execute(review_cte+""" SELECT on_time,count(*) rated,
            count(*) FILTER(WHERE score<=2) low_scores,
            count(*) FILTER(WHERE body IS NOT NULL AND regexp_matches(lower(body),?)) lexical_matches
            FROM latest GROUP BY on_time""",[day,day,cutoff,DELAY_REGEX]).fetchall()
        counts={"missed":{"rated":0,"low_scores":0,"lexical_matches":0},
                "on_time":{"rated":0,"low_scores":0,"lexical_matches":0}}
        for on_time,n,low,lexical in review_rows:
            counts["on_time" if on_time else "missed"]={"rated":n,"low_scores":low,"lexical_matches":lexical}
        evidence=self.db.execute(review_cte+""" SELECT review_id,order_id,score,answered_at
            FROM latest WHERE NOT on_time AND score<=2 AND body IS NOT NULL
            AND regexp_matches(lower(body),?) ORDER BY answered_at,review_id,order_id LIMIT ?""",
            [day,day,cutoff,DELAY_REGEX,MAX_EVIDENCE]).fetchall()
        # Never return customer/order IDs or review text. Hash references to
        # support local audit; no snippet or model prompt is generated.
        refs=[{"evidence_ref":hashlib.sha256((rid+":"+oid).encode()).hexdigest(),
               "score":score,"answered_at":answered_at.isoformat(),"match":"delivery_related_lexical_lead"}
              for rid,oid,score,answered_at in evidence]
        handoff=dict(groups)
        if sum(handoff.values())!=alert["missed"] or sum(resolved)!=alert["missed"]:
            raise RuntimeError("Cohort reconciliation failed")
        if (counts["missed"]["rated"]>alert["missed"] or
            counts["on_time"]["rated"]>alert["eligible"]-alert["missed"]):
            raise RuntimeError("Review cohort reconciliation failed")
        return {"alert":alert,"investigation_as_of":cutoff.isoformat(),
                "handoff_observations":handoff,
                "delivery_observed_after_deadline_by_cutoff":resolved[0],
                "delivery_not_observed_by_cutoff":resolved[1],
                "region_concentrations":[{"state":s,"eligible":n,"missed":m} for s,n,m in states],
                "review_counts":counts,"evidence":refs,
                "diagnosis":"not_established",
                "recommended_review":"review_fulfillment_operations" if alert["status"]=="flagged" else "none",
                "limitations":["deadline metric includes cancellations/unresolved orders with missing delivery time",
                    "estimated delivery date assumed known at purchase; no version history",
                    "review answer timestamp is availability proxy; selection and backfill bias possible",
                    "handoff and lexical evidence are descriptive, not causal attribution"]}
