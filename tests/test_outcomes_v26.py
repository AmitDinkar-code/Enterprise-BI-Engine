import json
from datetime import timedelta,datetime
import pytest
from benchmark.simulator import generate
from investigation.verified import run_incident, ReferenceProvider, EXECUTIVE
from lifecycle.outcomes import Outcomes

P=EXECUTIVE
@pytest.fixture
def draft(tmp_path):
    data=tmp_path/"data"; generate(data,per_family=2)
    labels=json.loads((data/"evaluator/ground_truth.json").read_text())
    iid=next(x["incident_id"] for x in labels if x["family"]=="mixed")
    r=run_incident(data,iid,P,ReferenceProvider(),include_audit=True)
    t=datetime.fromisoformat(r["audit"]["observation"]["snapshot"]["cutoff"])
    return r,t

def window(t):
    return dict(intervention_at=(t+timedelta(days=2)).isoformat(),
                pre_start=t.isoformat(),pre_end=(t+timedelta(days=1)).isoformat(),
                post_start=(t+timedelta(days=2)).isoformat(),post_end=(t+timedelta(days=9)).isoformat(),
                available_at=(t+timedelta(days=10)).isoformat(),
                counts={"treatment_pre":[200,1000],"treatment_post":[100,1000],
                        "control_pre":[180,1000],"control_post":[150,1000]},
                source_ref="synthetic-fixture",source_kind="synthetic",recorded_by="observer")

def test_lifecycle_and_temporal_scope(tmp_path,draft):
    r,t=draft; o=Outcomes(tmp_path/"o.db")
    key=o.register("a",P,r,"analyst",created_at=t.isoformat())
    with pytest.raises(ValueError): o.observe("a",P,key,**window(t))
    with pytest.raises(ValueError): o.review("a",P,key,"analyst",True,reviewed_at=t.isoformat())
    with pytest.raises(KeyError): o.review("b",P,key,"reviewer",True,reviewed_at=t.isoformat())
    o.review("a",P,key,"reviewer",True,reviewed_at=(t+timedelta(days=1)).isoformat())
    result=o.observe("a",P,key,**window(t))
    assert result["adjusted_change"]==pytest.approx(-.07) and not result["causal_claim"]
    assert not o.available("a",P,(t+timedelta(days=9)).isoformat())
    assert not o.available("b",P,(t+timedelta(days=11)).isoformat())
    assert len(Outcomes(tmp_path/"o.db").available("a",P,(t+timedelta(days=11)).isoformat()))==1
    with pytest.raises(ValueError): o.observe("a",P,key,**window(t))

def test_reject_tampering_and_bad_windows(tmp_path,draft):
    r,t=draft; o=Outcomes(tmp_path/"o.db")
    p=r["proposal"]["claims"][0]; p["value"]+=100
    with pytest.raises(ValueError): o.register("a",P,r,"analyst",created_at=t.isoformat())
    p["value"]-=100
    key=o.register("a",P,r,"analyst",created_at=t.isoformat())
    o.review("a",P,key,"reviewer",True,reviewed_at=(t+timedelta(days=1)).isoformat())
    w=window(t); w["post_start"]=t.isoformat()
    with pytest.raises(ValueError): o.observe("a",P,key,**w)
    w=window(t);w["counts"]["control_post"]=[100,0]
    with pytest.raises(ValueError): o.observe("a",P,key,**w)
    assert not o.available("a",P,(t+timedelta(days=11)).isoformat())
