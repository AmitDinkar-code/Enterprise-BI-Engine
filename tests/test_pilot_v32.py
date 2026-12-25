import asyncio
import pytest
from benchmark.pilot import run_pilot
from benchmark.simulator import generate

def test_synthetic_shadow_pilot(tmp_path):
    a=tmp_path/"a";b=tmp_path/"b"
    generate(a,seed=101,per_family=4);generate(b,seed=202,per_family=4)
    report=asyncio.run(run_pilot(a,b))
    assert report["incidents"]==32 and report["http_success"]==32
    assert report["wrong_decisive"]==0
    assert all(p["pass"] for p in report["security_probes"])
    assert report["local_pass"]
    assert report["real_pilot_status"]=="BLOCKED_PENDING_EXTERNAL_EVIDENCE"

def test_refuse_same_incident_population(tmp_path):
    a=tmp_path/"a";b=tmp_path/"b"
    generate(a,seed=9,per_family=2);generate(b,seed=9,per_family=2)
    with pytest.raises(ValueError): asyncio.run(run_pilot(a,b))
