"""Import official Olist CSVs or the Kaggle ZIP into a private typed DuckDB.

Only selected tables/columns are ingested, no city/zip/geolocation/demographics.
The raw archive and database must not be committed to a public repository.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import tempfile
import zipfile
from contextlib import contextmanager
from pathlib import Path

import duckdb

SOURCE = "https://www.kaggle.com/datasets/olistbr/brazilian-ecommerce"
LICENSE = "CC BY-NC-SA 4.0 (see source data card)"
FILES = {
    "customers": "olist_customers_dataset.csv",
    "orders": "olist_orders_dataset.csv",
    "items": "olist_order_items_dataset.csv",
    "payments": "olist_order_payments_dataset.csv",
    "reviews": "olist_order_reviews_dataset.csv",
    "products": "olist_products_dataset.csv",
}
MAX_SELECTED_BYTES = 150 * 1024 * 1024
# Fixed column selection. Retain date/status fields only where useful; status
# and un-timestamped payments are final extract data, not PIT evidence.
SQL = {
    "customers": """SELECT customer_id,customer_unique_id,customer_state FROM source_customers""",
    "orders": """SELECT order_id,customer_id,order_status,
        CAST(order_purchase_timestamp AS TIMESTAMP) AS purchased_at,
        CAST(order_approved_at AS TIMESTAMP) AS approved_at,
        CAST(order_delivered_carrier_date AS TIMESTAMP) AS handed_at,
        CAST(order_delivered_customer_date AS TIMESTAMP) AS delivered_at,
        CAST(order_estimated_delivery_date AS DATE) AS due_day FROM source_orders""",
    "items": """SELECT order_id,CAST(order_item_id AS INTEGER) item_id,product_id,seller_id,
        CAST(CAST(price AS DECIMAL(18,2))*100 AS BIGINT) price_cents,
        CAST(CAST(freight_value AS DECIMAL(18,2))*100 AS BIGINT) freight_cents FROM source_items""",
    "payments": """SELECT order_id,CAST(payment_sequential AS INTEGER) payment_sequence,
        payment_type,CAST(payment_installments AS INTEGER) installments,
        CAST(CAST(payment_value AS DECIMAL(18,2))*100 AS BIGINT) payment_cents FROM source_payments""",
    "reviews": """SELECT review_id,order_id,CAST(review_score AS INTEGER) score,
        review_comment_message AS body,CAST(review_creation_date AS TIMESTAMP) survey_created_at,
        CAST(review_answer_timestamp AS TIMESTAMP) AS answered_at FROM source_reviews""",
    "products": "SELECT product_id,product_category_name AS category FROM source_products",
}
KEYS = {"customers":"customer_id","orders":"order_id","items":"order_id,item_id",
        "payments":"order_id,payment_sequence","reviews":"review_id,order_id","products":"product_id"}


def sha256(path):
    h = hashlib.sha256()
    with Path(path).open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


@contextmanager
def selected_files(source):
    source = Path(source)
    if source.is_dir():
        paths = {key: source / name for key, name in FILES.items()}
        if not all(p.is_file() for p in paths.values()):
            raise ValueError("Missing one or more Olist CSV files")
        if sum(p.stat().st_size for p in paths.values()) > MAX_SELECTED_BYTES:
            raise ValueError("Input exceeds selected-file limit")
        yield paths
        return
    with tempfile.TemporaryDirectory(prefix="olist-input-") as temp:
        with zipfile.ZipFile(source) as archive:
            names = archive.namelist()
            if any(names.count(name) != 1 for name in FILES.values()):
                raise ValueError("Missing or duplicate requested CSV in archive")
            if sum(archive.getinfo(name).file_size for name in FILES.values()) > MAX_SELECTED_BYTES:
                raise ValueError("Selected ZIP members exceed size limit")
            paths = {}
            # Never use extractall or archive-supplied paths.
            for key, name in FILES.items():
                path = Path(temp) / name
                with archive.open(name) as src,path.open("wb") as dst:
                    shutil.copyfileobj(src,dst)
                paths[key] = path
            yield paths


def _scalar(db,sql):
    return db.execute(sql).fetchone()[0]


def import_data(source, output):
    """Create new private database, validate keys/joins and commit manifest atomically."""
    source,output = Path(source),Path(output)
    if output.exists():
        raise FileExistsError("Refusing to overwrite existing output")
    output.parent.mkdir(parents=True, exist_ok=True)
    stage=Path(tempfile.mkdtemp(prefix=".olist-",dir=output.parent))
    try:
        with selected_files(source) as files, duckdb.connect(str(stage/"observations.duckdb")) as db:
            hashes={FILES[key]:sha256(path) for key,path in files.items()}
            for key,path in files.items():
                db.execute(f"CREATE TEMP TABLE source_{key} AS SELECT * FROM read_csv(?,header=true,all_varchar=true,strict_mode=true)",[str(path)])
                db.execute(f"CREATE TABLE {key} AS {SQL[key]}")
                cols=KEYS[key]
                nulls=" OR ".join(f"{c} IS NULL" for c in cols.split(","))
                if _scalar(db,f"SELECT count(*) FROM {key} WHERE {nulls}") or _scalar(db,f"SELECT count(*) FROM (SELECT {cols} FROM {key} GROUP BY {cols} HAVING count(*)>1)"):
                    raise ValueError(f"Null or duplicate key in {key}")
                if _scalar(db,f"SELECT count(*) FROM {key}") != _scalar(db,f"SELECT count(*) FROM source_{key}"):
                    raise ValueError(f"Rows lost in {key}")
                db.execute(f"DROP TABLE source_{key}")
            # Key integrity is checked rather than silently dropping join rows.
            checks={
                "orders_without_customer": """SELECT count(*) FROM orders o LEFT JOIN customers c USING(customer_id) WHERE c.customer_id IS NULL""",
                "items_without_order": """SELECT count(*) FROM items i LEFT JOIN orders o USING(order_id) WHERE o.order_id IS NULL""",
                "items_without_product": """SELECT count(*) FROM items i LEFT JOIN products p USING(product_id) WHERE p.product_id IS NULL""",
                "payments_without_order": """SELECT count(*) FROM payments p LEFT JOIN orders o USING(order_id) WHERE o.order_id IS NULL""",
                "reviews_without_order": """SELECT count(*) FROM reviews r LEFT JOIN orders o USING(order_id) WHERE o.order_id IS NULL""",
                "invalid_amounts": """SELECT (SELECT count(*) FROM payments WHERE payment_cents IS NULL OR payment_cents<0)
                    +(SELECT count(*) FROM items WHERE price_cents IS NULL OR freight_cents IS NULL OR price_cents<0 OR freight_cents<0)""",
                "invalid_review_scores": "SELECT count(*) FROM reviews WHERE score IS NULL OR score NOT BETWEEN 1 AND 5",
                "missing_customer_identity": "SELECT count(*) FROM customers WHERE customer_unique_id IS NULL OR customer_state IS NULL",
                "missing_order_anchors": "SELECT count(*) FROM orders WHERE purchased_at IS NULL OR due_day IS NULL",
            }
            integrity={key:_scalar(db,sql) for key,sql in checks.items()}
            if any(integrity.values()):
                raise ValueError(f"Data integrity errors: {integrity}")
            quality={
                "missing_approval":_scalar(db,"SELECT count(*) FROM orders WHERE approved_at IS NULL"),
                "missing_delivery":_scalar(db,"SELECT count(*) FROM orders WHERE delivered_at IS NULL"),
                "missing_handoff":_scalar(db,"SELECT count(*) FROM orders WHERE handed_at IS NULL"),
                "approval_before_purchase":_scalar(db,"SELECT count(*) FROM orders WHERE approved_at<purchased_at"),
                "delivery_before_purchase":_scalar(db,"SELECT count(*) FROM orders WHERE delivered_at<purchased_at"),
                "handoff_before_purchase":_scalar(db,"SELECT count(*) FROM orders WHERE handed_at<purchased_at"),
                "handoff_after_delivery":_scalar(db,"SELECT count(*) FROM orders WHERE handed_at>delivered_at"),
                "due_before_purchase":_scalar(db,"SELECT count(*) FROM orders WHERE due_day<CAST(purchased_at AS DATE)"),
                "review_without_text":_scalar(db,"SELECT count(*) FROM reviews WHERE body IS NULL OR trim(body)=''"),
                "review_missing_answer_time":_scalar(db,"SELECT count(*) FROM reviews WHERE answered_at IS NULL"),
                "review_answer_before_survey":_scalar(db,"SELECT count(*) FROM reviews WHERE answered_at<survey_created_at"),
                "multiple_reviews_orders":_scalar(db,"SELECT count(*) FROM (SELECT order_id FROM reviews GROUP BY order_id HAVING count(*)>1)"),
            }
            start,end=db.execute("SELECT min(purchased_at),max(purchased_at) FROM orders").fetchone()
            manifest={"adapter":"olist-v3.3","source":SOURCE,"source_license":LICENSE,
                      "source_archive_sha256":sha256(source) if source.is_file() else None,
                      "source_file_sha256":hashes,"rows":{k:_scalar(db,f"SELECT count(*) FROM {k}") for k in FILES},
                      "purchase_range":[str(start),str(end)],"integrity":integrity,"data_quality":quality,
                      "currency":"BRL","clock":"source-local naive; timezone not supplied"}
        (stage/"manifest.json").write_text(json.dumps(manifest,indent=2)+"\n")
        # Do not replace an existing output (including concurrent readers).
        if output.exists(): raise FileExistsError("Output appeared during import")
        stage.rename(output)
        return manifest
    finally:
        if stage.exists(): shutil.rmtree(stage)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source",type=Path,required=True)
    parser.add_argument("--output",type=Path,required=True)
    args=parser.parse_args()
    print(json.dumps(import_data(args.source,args.output),indent=2))

if __name__=="__main__": main()
