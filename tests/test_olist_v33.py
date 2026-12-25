"""Contract tests for the Olist adapter with small generated CSV fixtures."""
import csv
import json
import zipfile
from datetime import date, datetime, timedelta

import duckdb
import pytest

from domains.olist.import_data import FILES, import_data
from domains.olist.run import analyze
from domains.olist.warehouse import OlistWarehouse


DAY=date(2018,4,2)
HEADERS={
    "customers":["customer_id","customer_unique_id","customer_state"],
    "orders":["order_id","customer_id","order_status","order_purchase_timestamp","order_approved_at",
              "order_delivered_carrier_date","order_delivered_customer_date","order_estimated_delivery_date"],
    "items":["order_id","order_item_id","product_id","seller_id","price","freight_value"],
    "payments":["order_id","payment_sequential","payment_type","payment_installments","payment_value"],
    "reviews":["review_id","order_id","review_score","review_comment_message","review_creation_date","review_answer_timestamp"],
    "products":["product_id","product_category_name"],
}


def seed(source):
    source.mkdir()
    rows={k:[] for k in FILES}
    rows["products"].append(["product","category"])
    # Seven matched Mondays with known 10% missed rate; alert day is 50%.
    days=[DAY-timedelta(days=7*i) for i in range(7,0,-1)]+[DAY]
    for d in days:
        for j in range(50):
            oid=f"order-{d}-{j}"; cid=f"customer-{d}-{j}"
            missed=j<(25 if d==DAY else 5)
            purchase=str(d-timedelta(days=5))+" 10:00:00"
            delivered="" if missed else str(d)+" 12:00:00"
            if d==DAY and j==0: delivered=str(d+timedelta(days=2))+" 13:00:00"
            handed="" if d==DAY and j==1 else str(d-timedelta(days=2))+" 09:00:00"
            # Real dataset customer_id is per order, stable customer_unique_id repeats.
            rows["customers"].append([cid,f"buyer-{j}","SP"])
            rows["orders"].append([oid,cid,"delivered",purchase,purchase,handed,delivered,str(d)+" 00:00:00"])
            rows["items"].append([oid,1,"product","seller","10.00","2.00"])
            rows["payments"].append([oid,1,"credit_card",1,"12.00"])
            if d==DAY and j==0:
                # Ensure one-to-many tables cannot multiply monetary totals.
                rows["items"].append([oid,2,"product","seller","5.00","1.00"])
                rows["payments"].append([oid,2,"voucher",1,"6.00"])
                rows["reviews"].append(["oldreview",oid,5,"bom",str(d),str(d)+" 20:00:00"])
                rows["reviews"].append(["late-review",oid,1,"entrega atrasada PRIVATE_FIXTURE",str(d),str(d+timedelta(days=3))+" 00:00:00"])
            if d==DAY and j==1:
                rows["reviews"].append(["future",oid,1,"não recebi PRIVATE_FIXTURE",str(d),str(d+timedelta(days=10))+" 00:00:00"])
    # A missing approval row is imported but must not enter the due cohort.
    rows["customers"].append(["c-excluded","buyer-ex","SP"])
    rows["orders"].append(["excluded","c-excluded","canceled",str(DAY),None,None,None,str(DAY)])
    for k,data in rows.items():
        with (source/FILES[k]).open("w",newline="",encoding="utf8") as fh:
            writer=csv.writer(fh);writer.writerow(HEADERS[k]);writer.writerows(data)
    return source


@pytest.fixture(scope="module")
def dataset(tmp_path_factory):
    root=tmp_path_factory.mktemp("olist")
    source=seed(root/"input")
    out=root/"output"; import_data(source,out)
    return source,out


def test_typed_import_and_exact_grain(dataset):
    src,out=dataset
    manifest=json.loads((out/"manifest.json").read_text())
    assert manifest["rows"]["orders"]==401 and manifest["rows"]["payments"]==401
    assert not any(manifest["integrity"].values()) and manifest["data_quality"]["missing_approval"]==1
    assert len(manifest["source_file_sha256"])==6
    with OlistWarehouse(out/"observations.duckdb") as store:
        summary=store.extract_summary()
        assert summary["unique_buyers"]==51
        assert summary["payment_extract_total_cents"]==400*1200+600
        assert summary["item_extract_total_cents"]==400*1000+500
        assert summary["freight_extract_total_cents"]==400*200+100
        with pytest.raises(duckdb.Error): store.db.execute("DELETE FROM orders")
    with pytest.raises(FileExistsError): import_data(src,out)


def test_safe_zip_and_invalid_key(tmp_path):
    src=seed(tmp_path/"source"); zip_path=tmp_path/"source.zip"
    with zipfile.ZipFile(zip_path,"w") as z:
        for name in FILES.values(): z.write(src/name,name)
        z.writestr("../escape.txt","ignored")
    out=tmp_path/"out";import_data(zip_path,out)
    assert not (tmp_path/"escape.txt").exists()
    path=src/FILES["orders"]
    with path.open("r",encoding="utf8",newline="") as fh: duplicate=fh.readlines()[1]
    with path.open("a",encoding="utf8",newline="") as fh:fh.write(duplicate)
    with pytest.raises(ValueError,match="duplicate key"): import_data(src,tmp_path/"bad")
    assert not (tmp_path/"bad").exists()


def test_detection_matched_baseline_and_time_cutoff(dataset):
    _,out=dataset
    with OlistWarehouse(out/"observations.duckdb") as store:
        a=store.scan(DAY,DAY)[0]
        assert a["eligible"]==50 and a["missed"]==25
        assert a["matched_days"]==7 and a["baseline_rate"]==pytest.approx(.1)
        assert a["status"]=="flagged" and a["rate_lift"]==pytest.approx(.4)
        earlier=store.investigate(DAY,as_of="2018-04-03T00:00:00")
        later=store.investigate(DAY,as_of="2018-04-07T00:00:00")
        assert earlier["alert"]==later["alert"]
        assert earlier["delivery_observed_after_deadline_by_cutoff"]==0
        assert later["delivery_observed_after_deadline_by_cutoff"]==1
        assert earlier["review_counts"]["missed"]["low_scores"]==0
        assert later["review_counts"]["missed"]["low_scores"]==1
        assert len(later["evidence"])==1
        assert len(earlier["evidence"])==0
        assert later["handoff_observations"]=={"handoff_not_observed_by_deadline":1,"handoff_observed_by_deadline":24}
        assert "PRIVATE_FIXTURE" not in json.dumps(later) and "order-2018" not in json.dumps(later)
        assert later["diagnosis"]=="not_established"
        assert later["recommended_review"]=="review_fulfillment_operations"
        with pytest.raises(ValueError):store.investigate(DAY,as_of="2018-04-02T23:00:00")
        with pytest.raises(ValueError):store.investigate(DAY,as_of="2018-04-20T00:00:00")


def test_future_mutation_does_not_change_historical_alert(dataset,tmp_path):
    import shutil
    _,out=dataset; copy=tmp_path/"copy.duckdb";shutil.copy2(out/"observations.duckdb",copy)
    with OlistWarehouse(copy) as s: before=s.investigate(DAY,as_of="2018-04-03T00:00:00")
    with duckdb.connect(str(copy)) as db:
        # Future information must not change the historical deadline snapshot.
        db.execute("UPDATE orders SET delivered_at=TIMESTAMP '2018-04-15' WHERE order_id='order-2018-04-02-0'")
        db.execute("UPDATE reviews SET body='other', score=5 WHERE review_id='future'")
        db.execute("UPDATE orders SET order_status='canceled' WHERE due_day=DATE '2018-04-02'")
        db.execute("UPDATE payments SET payment_cents=99999")
    with OlistWarehouse(copy) as s:
        after=s.investigate(DAY,as_of="2018-04-03T00:00:00")
        assert before==after


def test_independent_real_data_report_contract(dataset):
    _,out=dataset
    r=analyze(out,DAY.isoformat(),DAY.isoformat())
    assert r["scan_summary"]["statuses"]=={"flagged":1}
    assert r["ground_truth_available"] is False and len(r["investigations"])==1
    with OlistWarehouse(out/"observations.duckdb") as s:
        assert s.scan(DAY-timedelta(days=49),DAY-timedelta(days=49))[0]["status"]=="insufficient_history"
        assert s.scan(DAY+timedelta(days=1),DAY+timedelta(days=1))[0]["status"]=="insufficient_cohort"
