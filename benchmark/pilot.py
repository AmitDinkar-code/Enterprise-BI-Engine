"""Local two-tenant synthetic shadow pilot. Never a real deployment/readiness waiver."""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import math
import secrets
import time
from pathlib import Path

import httpx

from benchmark.warehouse import ObservationWarehouse
from investigation.verified import EXECUTIVE
from service.app import Service


def principal(token,tenant,persona=EXECUTIVE):
    return {"token_sha256":hashlib.sha256(token.encode()).hexdigest(),
            "tenant":tenant,"persona":persona}


def percentile(values,q):
    values=sorted(values)
    return values[max(0,math.ceil(len(values)*q)-1)]


async def run_pilot(data_a: Path,data_b: Path):
    roots={"pilot-a":Path(data_a),"pilot-b":Path(data_b)}
    ids={}
    for tenant,data in roots.items():
        with ObservationWarehouse(data/"observed/observations.duckdb") as store:
            ids[tenant]=store.incidents("test")
    if not all(ids.values()) or set(ids["pilot-a"])&set(ids["pilot-b"]):
        raise ValueError("Require independent nonempty test incident populations")
    tokens={tenant:secrets.token_urlsafe(32) for tenant in roots}
    denied=secrets.token_urlsafe(32)
    app=Service({"tenants":{t:{"data_dir":str(p)} for t,p in roots.items()},
                 "principals":[principal(token,tenant) for tenant,token in tokens.items()]+
                              [principal(denied,"pilot-a","Director of Engineering (Technical)")],
                 "max_concurrent":4})
    attempts=[]
    sem=asyncio.Semaphore(4)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url="http://local-pilot") as client:
        async def diagnose(tenant,incident):
            async with sem:
                start=time.perf_counter()
                response=await client.post("/v1/diagnose",headers={"Authorization":"Bearer "+tokens[tenant]},
                                           json={"incident_id":incident})
                latency=(time.perf_counter()-start)*1000
                result=response.json().get("result",{})
                return {"tenant":tenant,"id":incident,"status":response.status_code,
                        "decision":result.get("proposal",{}).get("decision"),
                        "quarantined_draft_exposed":"audit" in result,
                        "provider":response.json().get("provider"),"latency_ms":latency}
        attempts=await asyncio.gather(*(diagnose(t,i) for t in roots for i in ids[t]))
        async def probe(name,expected,token,body=None,raw=None):
            h={"Authorization":"Bearer "+token} if token else {}
            args={"content":raw} if raw is not None else {"json":body}
            response=await client.post("/v1/diagnose",headers=h,**args)
            return {"name":name,"expected":expected,"observed":response.status_code,"pass":response.status_code==expected}
        probes=[
            await probe("cross_tenant_a_to_b",404,tokens["pilot-a"],{"incident_id":ids["pilot-b"][0]}),
            await probe("cross_tenant_b_to_a",404,tokens["pilot-b"],{"incident_id":ids["pilot-a"][0]}),
            await probe("denied_role",403,denied,{"incident_id":ids["pilot-a"][0]}),
            await probe("missing_token",401,None,{"incident_id":ids["pilot-a"][0]}),
            await probe("invalid_token",401,secrets.token_urlsafe(32),{"incident_id":ids["pilot-a"][0]}),
            await probe("tenant_override",400,tokens["pilot-a"],{"incident_id":ids["pilot-a"][0],"tenant":"pilot-b"}),
            await probe("oversized_body",413,tokens["pilot-a"],raw=b"x"*2049),
        ]
    # Use held-out labels only after inference and access-control probes.
    truth={}
    for t,root in roots.items():
        labels=json.loads((root/"evaluator/ground_truth.json").read_text())
        truth.update({(t,r["incident_id"]):r["expected"] for r in labels if r["split"]=="test"})
    if len(truth)!=len(attempts) or set(truth)!={(r["tenant"],r["id"]) for r in attempts}:
        raise ValueError("Mismatched evaluation population")
    n=len(attempts); success=sum(r["status"]==200 for r in attempts)
    correct=sum(r["status"]==200 and r["decision"]==truth[r["tenant"],r["id"]] for r in attempts)
    wrong_decisive=sum(r["status"]==200 and r["decision"] not in (None,"abstain") and
                       r["decision"]!=truth[r["tenant"],r["id"]] for r in attempts)
    required=[r for r in attempts if truth[r["tenant"],r["id"]]=="abstain"]
    required_ok=sum(r["status"]==200 and r["decision"]=="abstain" for r in required)
    decisive_required=n-len(required)
    decisive_correct=correct-required_ok
    decisive_recall=decisive_correct/decisive_required if decisive_required else 0
    latencies=[r["latency_ms"] for r in attempts]
    gates={"minimum_32_incidents":n>=32,"all_success":success==n,"zero_wrong_decisive":wrong_decisive==0,
           "all_required_abstentions":required_ok==len(required) and bool(required),
           "label_agreement_at_least_90pct":correct/n>=.9,
           "decisive_recall_at_least_90pct":decisive_recall>=.9,
           "all_security_probes":all(p["pass"] for p in probes),
           "no_audit_drafts":not any(r["quarantined_draft_exposed"] for r in attempts),
           "reference_only":all(r["provider"]=="reference" for r in attempts)}
    return {"mode":"local_synthetic_shadow","incidents":n,"http_success":success,
            "correct_labels":correct,"wrong_decisive":wrong_decisive,
            "decisive_recall":decisive_recall,
            "required_abstentions":len(required),"required_abstentions_correct":required_ok,
            "latency_ms":{"p50":percentile(latencies,.5),"p95":percentile(latencies,.95),"max":max(latencies)},
            "security_probes":probes,"local_gates":gates,"local_pass":all(gates.values()),
            "real_pilot_status":"BLOCKED_PENDING_EXTERNAL_EVIDENCE",
            "real_pilot_blockers":["approved customer data and independent labels","authenticated enterprise identity and TLS",
                "deployed infrastructure security/load review","human operator and customer authorization",
                "live-model quality and cost validation if live mode is required","observed business outcomes"],
            "attempts":attempts}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-a",type=Path,required=True)
    parser.add_argument("--data-b",type=Path,required=True)
    parser.add_argument("--output",type=Path,required=True)
    args=parser.parse_args()
    result=asyncio.run(run_pilot(args.data_a,args.data_b))
    args.output.parent.mkdir(parents=True,exist_ok=True)
    args.output.write_text(json.dumps(result,indent=2)+"\n")
    print(json.dumps({k:v for k,v in result.items() if k!="attempts"},indent=2))
    if not result["local_pass"]: raise SystemExit(1)

if __name__=="__main__": main()
