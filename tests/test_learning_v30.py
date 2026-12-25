import pytest
from lifecycle.memory import Memory, PERSONA
from lifecycle.outcomes import Outcomes
from lifecycle.learning import PolicyRegistry
from benchmark.simulator import generate
from investigation.verified import ReferenceProvider, run_incident
from benchmark.warehouse import ObservationWarehouse

P=PERSONA
def test_policy_lifecycle_and_inference(tmp_path):
    m=Memory(tmp_path/"m.db"); o=Outcomes(tmp_path/"o.db"); r=PolicyRegistry(tmp_path/"p.db")
    with pytest.raises(ValueError): r.propose("a",P,m,o,"analyst")
    for i in range(2):
        key=m.submit("a",P,f"old-{i}","2024-01-01","prefer_targeted_retrieval","analyst","ticket",
                     recorded_at="2024-01-02")
        m.review("a",P,key,"reviewer",True,reviewed_at="2024-01-03")
    key=r.propose("a",P,m,o,"analyst",cutoff="2024-01-04")
    with pytest.raises(ValueError): r.promote("a",P,key,"reviewer")
    data=tmp_path/"challenge"; generate(data,seed=77,per_family=10)
    report=r.evaluate("a",P,key,data,evaluated_at="2024-01-06")
    assert report["eligible"]
    with pytest.raises(ValueError): r.promote("a",P,key,"analyst")
    with pytest.raises(KeyError): r.promote("b",P,key,"reviewer")
    assert r.active_strategy("a",P)=="baseline"
    r.promote("a",P,key,"reviewer",reviewed_at="2024-01-07")
    assert r.active_strategy("a",P)=="targeted_only" and r.active_strategy("b",P)=="baseline"
    with ObservationWarehouse(data/"observed/observations.duckdb") as store:
        iid=store.incidents("test")[0]
    result=run_incident(data,iid,P,ReferenceProvider(),tenant="a",policy_registry=r)
    assert result["policy_strategy"]=="targeted_only"
    assert all(x["query"]!="revenue churn incident customer" for x in result["investigation_trace"])
    r.rollback("a",P,"reviewer",at="2024-01-08")
    assert r.active_strategy("a",P)=="baseline"

def test_reject_original_seed(tmp_path):
    from lifecycle.learning import compare_candidate
    data=tmp_path/"data"; generate(data,seed=42,per_family=2)
    with pytest.raises(ValueError): compare_candidate(data)

def test_failed_evaluation_and_seed_reuse(tmp_path):
    m=Memory(tmp_path/"m.db"); o=Outcomes(tmp_path/"o.db"); r=PolicyRegistry(tmp_path/"p.db")
    for i in range(2):
        key=m.submit("a",P,f"old-{i}","2024-01-01","prefer_targeted_retrieval","analyst","ticket",recorded_at="2024-01-02")
        m.review("a",P,key,"reviewer",True,reviewed_at="2024-01-03")
    key=r.propose("a",P,m,o,"analyst",cutoff="2024-01-04")
    data=tmp_path/"small"; generate(data,seed=78,per_family=2)
    assert not r.evaluate("a",P,key,data,evaluated_at="2024-01-06")["eligible"]
    with pytest.raises(ValueError): r.promote("a",P,key,"reviewer",reviewed_at="2024-01-07")
    duplicate=r.propose("a",P,m,o,"analyst",cutoff="2024-01-04")
    with pytest.raises(ValueError): r.evaluate("a",P,duplicate,data,evaluated_at="2024-01-06")
    assert r.active_strategy("a",P)=="baseline"
