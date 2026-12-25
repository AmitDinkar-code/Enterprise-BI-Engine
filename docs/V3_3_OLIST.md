# V3.3 — Olist real historical e-commerce data adapter

## Source and appropriate use

The official [Brazilian E-Commerce Public Dataset by Olist](https://www.kaggle.com/datasets/olistbr/brazilian-ecommerce)
was downloaded from the official Kaggle dataset endpoint. Olist and collaborators
provide this anonymized historical commercial dataset; the data card lists
CC BY-NC-SA 4.0. Use in this project is for non-commercial research/portfolio
experimentation. Do not redistribute the raw data, upload customer/review
records to this repository, or send review text to external models. The raw
archive, imported DuckDB and detailed incident traces are local under the
gitignored benchmark_runs directory. The committed aggregate report includes
source attribution, archive and six selected input-file SHA-256 checksums for
reproducibility. Access and reuse remain subject to the source terms.

Six tables are imported with explicit typed columns: orders, customers,
order items, payments, reviews and products. Geolocation, city, ZIP,
demographic details and unneeded fields are not imported. Currency amounts
are integer BRL cents. Stable buyer identity uses customer_unique_id, not
the order-level customer_id. One-to-many payments and order items are
aggregated independently to avoid inflated financial totals. The database
is read-only in analysis. Key/FK and numeric validity checks fail closed;
missing/chronologically inconsistent observations are counted, not imputed.

## Reproduce

Download the dataset through Kaggle (authenticate/accept its terms if required),
or use an existing source ZIP or extracted CSV directory. The following
original endpoint was successful in this environment:

```bash
mkdir -p benchmark_runs/olist-source
curl --fail --location --output benchmark_runs/olist-source/olist.zip \
  https://www.kaggle.com/api/v1/datasets/download/olistbr/brazilian-ecommerce

python -m domains.olist.import_data --source benchmark_runs/olist-source/olist.zip --output benchmark_runs/olist-real

python agents.py --olist scan --data benchmark_runs/olist-real \
  --start 2017-01-01 --end 2018-07-31 --output benchmark_runs/olist-analysis.json

python agents.py --olist investigate --data benchmark_runs/olist-real \
  --day 2018-03-21 --as-of 2018-03-29T00:00:00

python -m pytest tests/test_olist_v33.py -q
```

The import refuses an existing output and uses a temporary staging directory.
The CLI scans a date range and can investigate at most 20 ranked alert days
(default five); ranking is retrospective, not an online incident priority
queue. Investigate is a read-only single-day query. Source-local naive
timestamps are retained because a timezone and event ingestion log are not
provided.

## Actual source import

| Imported table | Rows |
|---|---:|
| Orders | 99,441 |
| Customers (order-level) | 99,441 |
| Order items | 112,650 |
| Payments | 103,886 |
| Reviews | 99,224 |
| Products | 32,951 |

96,096 unique buyers; 99,440 orders have payment records. No missing order,
customer or product joins, invalid amounts or invalid review scores in the selected
tables. There are 160 missing approval times, 2,965 missing delivery times,
166 carrier handoff timestamps earlier than purchase, 23 carrier timestamps
later than delivery, and 547 orders with multiple reviews. These issues are
recorded in the manifest. The full extract payment amount is R$16,008,872.12;
it is **not recognized revenue or a point-in-time cash-flow metric** because
payment records have no individual payment timestamps. Final order status
is likewise not used in historical alert detection.

## Historical operational anomaly detection

KPI: among orders approved before the end of their estimated delivery date,
the fraction with no observed delivery by that day's end. Approval and
purchase must precede the deadline and the delivery timestamp, when present,
must not predate purchase. Undelivered/canceled/unavailable orders can be in
the numerator; the dataset has no reliable historical cancellation timestamp.
Call this **missed due-day delivery observation**, not proven late delivery
or shipping failure.

Rule fixed prior to the run: use the previous 12 matched weekdays (minimum
six days with at least 50 eligible orders), pooling eligible and missed
counts. Flag a day with at least 50 eligible orders, at least 10 percentage
points of lift above baseline and at least 10 excess missed observations.
This is a business heuristic, not a calibrated statistical detector.
The estimated delivery day is assumed to be known at purchase; no version
history is provided. The scan uses event timestamps as proxies for
availability, so it cannot guarantee an exact reconstruction of what an
operator actually knew at the time. Period 2017-01-01–2018-07-31 was chosen
to examine the interior of the purchase history rather than incomplete
extract boundaries.

| Metric | Observed |
|---|---:|
| Calendar days scanned | 577 |
| Eligible approved orders due | 87,568 |
| Missed due-day delivery observations | 8,533 (9.74%) |
| Days with insufficient order volume | 232 |
| Days with insufficient matched history | 30 |
| Rule-evaluable days | 315 |
| Flagged days | 17 |
| Rule-evaluable non-flagged days | 298 |

The 17 flags are **alert days**, not independently confirmed distinct
business incidents. Consecutive days could be part of the same event.
No root-cause labels exist, so diagnostic precision, recall, accuracy and
business uplift cannot be reported.

## Example: 21 March 2018

- 472 eligible orders due; 130 lacked observed delivery by the end of the
  promised day (27.54%). Baseline: 408 of 3,827 eligible orders on 11 prior
  matched weekdays (10.66%), a 16.88 percentage-point elevation and about
  79.68 excess missed observations versus baseline expectation.
- Of 130 missed observations, 123 had a carrier handoff timestamp before
  the deadline and seven did not. This indicates where to investigate,
  not which actor caused the delay.
- Seven days after detection (29 March cutoff), 54 of the 130 had observed
  subsequent delivery and 76 still lacked an observed delivery. Missing
  delivery does not prove cancellation or non-delivery.
- Latest answered review as of the cutoff: low scores (1–2) for 81/117
  reviewed missed orders vs 41/334 reviewed on-time orders.
  The groups differ, reviews are optional, and the association is not
  causal. Six bounded low-score review references matched fixed
  Portuguese delivery-related lexical probes; no review text or
  individual customer/order identifier is emitted or committed.
- Recommended human review: fulfillment operations. **Root cause is not
  established.** Carrier/SLA history, support tickets and operational
  logs would be needed for a defensible root-cause explanation.

Review availability is approximated by answer timestamps, not survey creation
time, and latest available reviews are de-duplicated per order. The original
deadline snapshot remains frozen; follow-up uses only the explicit later
cutoff. This preserves the distinction between a detection time and a
retrospective investigation time. The aggregate report includes the five
highest excess-missed alert days and cohorts, no raw rows or evidence IDs.

## Scope and next step

The Olist path is integrated at agents.py --olist but uses domain-specific
deterministic tools and review-only output, not subscription MRR, payment
failure inference or the old three-scenario prompts. The V3.2 subscription
API/Streamlit workflow is unchanged and cannot accept this different schema
as a subscription warehouse. No external LLM was invoked. Tests cover exact
grain/cents, safe ZIP import, duplicate-key rejection, readonly access,
eligibility, rolling baseline, time bounds, future event mutation, limited
review retrieval and missing-data behavior. Next: add domain-specific claim
verification/model evaluation, chronological incident grouping and generic
API registration behind explicit e-commerce permissions and source contracts.

[Aggregate actual dataset results](v3_3_olist_results.json)
