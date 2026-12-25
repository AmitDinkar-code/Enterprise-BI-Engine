import asyncio
import hashlib
import json
from pathlib import Path
import httpx
import pytest
from benchmark.simulator import generate
from benchmark.warehouse import ObservationWarehouse
from investigation.verified import EXECUTIVE
from service.app import Service

A="a"*40; B="b"*40; T="t"*40

def principal(token,tenant,persona=EXECUTIVE):
    return {"token_sha256":hashlib.sha256(token.encode()).hexdigest(),"tenant":tenant,"persona":persona}

@pytest.fixture(scope="module")
def fixture(tmp_path_factory):
    root=tmp_path_factory.mktemp("api")
    da,db=root/"a",root/"b"; generate(da,seed=1,per_family=2);generate(db,seed=2,per_family=2)
    cfg={"tenants":{"a":{"data_dir":str(da)},"b":{"data_dir":str(db)}},
         "principals":[principal(A,"a"),principal(B,"b"),principal(T,"a","Director of Engineering (Technical)")]}
    with ObservationWarehouse(da/"observed/observations.duckdb") as s: ia=s.incidents("test")[0]
    with ObservationWarehouse(db/"observed/observations.duckdb") as s: ib=s.incidents("test")[0]
    return cfg,ia,ib

def request(app,path="/v1/diagnose",token=A,body=None,method="POST",raw=None):
    async def go():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url="http://test") as c:
            headers={"Authorization":"Bearer "+token} if token else {}
            return await c.request(method,path,headers=headers,**({"content":raw} if raw is not None else {"json":body}))
    return asyncio.run(go())

def test_tenant_auth_and_audit_redaction(fixture):
    cfg,ia,ib=fixture; app=Service(cfg)
    out=request(app,body={"incident_id":ia})
    assert out.status_code==200 and out.json()["result"]["incident_id"]==ia
    assert "audit" not in out.json()["result"] and out.headers["cache-control"]=="no-store"
    assert request(app,body={"incident_id":ib}).status_code==404
    assert request(app,body={"incident_id":ib},token=B).status_code==200
    assert request(app,body={"incident_id":ia},token=B).status_code==404
    assert request(app,body={"incident_id":ia},token=T).status_code==403
    assert request(app,body={"incident_id":ia},token=None).status_code==401
    assert request(app,body={"incident_id":ia},token="x"*40).status_code==401

def test_strict_request_and_health(fixture):
    cfg,ia,_=fixture;app=Service(cfg)
    assert request(app,path="/healthz",token=None,method="GET").json()["status"]=="ok"
    assert request(app,body={"incident_id":ia,"tenant":"b"}).status_code==400
    assert request(app,body={"incident_id":ia,"provider":"groq"}).status_code==400
    assert request(app,raw=b"x"*2049).status_code==413
    assert request(app,raw=b'{"incident_id":"one","incident_id":"two"}').status_code==400
    assert request(app,method="GET").status_code==405
    assert request(app,body={"incident_id":"../../secrets"}).status_code==400

def test_backpressure_and_error_redaction(fixture,monkeypatch):
    cfg,ia,_=fixture; cfg={**cfg,"max_concurrent":1};app=Service(cfg)
    assert app.slots.acquire(blocking=False)
    try: assert request(app,body={"incident_id":ia}).status_code==503
    finally: app.slots.release()
    def fail(*args): raise RuntimeError("secret-database-path")
    monkeypatch.setattr(app,"diagnose",fail)
    out=request(app,body={"incident_id":ia})
    assert out.status_code==503 and "secret-database-path" not in out.text
    assert app.slots.acquire(blocking=False);app.slots.release()

def test_config_rejects_cross_tenant_storage_alias(fixture):
    cfg,*_=fixture
    with pytest.raises(ValueError):
        Service({**cfg,"tenants":{"a":cfg["tenants"]["a"],"b":cfg["tenants"]["a"]}})
    with pytest.raises(ValueError):
        Service({**cfg,"principals":[principal(A,"a"),principal(A,"b")]})
