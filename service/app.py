"""Minimal bounded ASGI service for a controlled read-only pilot.

Run with: uvicorn service.app:create_from_env --factory
The service deliberately uses only the offline reference writer.
"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import os
import re
import threading
import time
from pathlib import Path
from uuid import uuid4

from investigation.verified import ReferenceProvider, authorize, run_incident
from lifecycle.learning import PolicyRegistry
from lifecycle.memory import Memory, identifier
from watcher.deterministic import AccessDenied

LOG=logging.getLogger("enterprise_bi.api")
MAX_BODY=2048
TOKEN_HASH=re.compile(r"^[a-f0-9]{64}$")


class RequestError(Exception):
    def __init__(self,status,code):
        self.status,self.code=status,code


def parse_config(config):
    if set(config)-{"tenants","principals","max_concurrent"}:
        raise ValueError("Unknown service configuration field")
    max_concurrent=config.get("max_concurrent",4)
    if type(max_concurrent) is not int or not 1<=max_concurrent<=8:
        raise ValueError("Invalid concurrency limit")
    tenants={}; identities=set()
    for tenant, spec in config["tenants"].items():
        identifier(tenant)
        if set(spec)-{"data_dir","memory_db","policy_db"}:
            raise ValueError("Unknown tenant configuration field")
        data=Path(spec["data_dir"]).resolve(strict=True)
        observed=(data/"observed/observations.duckdb").resolve(strict=True)
        if not observed.is_file(): raise ValueError("Missing observation warehouse")
        st=observed.stat()
        identity=(st.st_dev,st.st_ino)
        if identity in identities: raise ValueError("Tenant warehouses must be physically distinct")
        identities.add(identity)
        # Runtime databases can be scoped in a common file, but do not permit
        # sharing a configured observation warehouse for writable state.
        state={k:Path(spec[k]).resolve() if spec.get(k) else None for k in ("memory_db","policy_db")}
        tenants[tenant]={"data_dir":data,"observed":observed,**state}
    if not tenants: raise ValueError("Require at least one tenant")
    observation_paths={v["observed"] for v in tenants.values()}
    state_paths=set()
    for v in tenants.values():
        for k in ("memory_db","policy_db"):
            path=v[k]
            if path is not None:
                if path in observation_paths or path in state_paths: raise ValueError("State paths must be distinct")
                if path.exists():
                    st=path.stat()
                    if (st.st_dev,st.st_ino) in identities: raise ValueError("State aliases observation warehouse")
                state_paths.add(path)
    principals=[]
    for p in config["principals"]:
        if set(p)!={"token_sha256","tenant","persona"} or p["tenant"] not in tenants:
            raise ValueError("Invalid principal")
        if not isinstance(p["token_sha256"],str) or not TOKEN_HASH.fullmatch(p["token_sha256"]):
            raise ValueError("Require SHA-256 token hash")
        if any(p["token_sha256"]==old["token_sha256"] for old in principals):
            raise ValueError("Duplicate token hash")
        if not isinstance(p["persona"],str) or len(p["persona"])>128: raise ValueError("Invalid persona")
        principals.append(dict(p))
    if not principals: raise ValueError("Require principals")
    return tenants,principals,max_concurrent


class Service:
    def __init__(self,config):
        self.tenants,self.principals,limit=parse_config(config)
        self.slots=threading.BoundedSemaphore(limit)

    def authenticate(self,headers):
        values=[v for k,v in headers if k.lower()==b"authorization"]
        if len(values)!=1 or not values[0].startswith(b"Bearer "):
            raise RequestError(401,"unauthorized")
        token=values[0][7:]
        if not 32<=len(token)<=256: raise RequestError(401,"unauthorized")
        digest=hashlib.sha256(token).hexdigest()
        principal=None
        for p in self.principals:
            if hmac.compare_digest(digest,p["token_sha256"]): principal=p
        if principal is None: raise RequestError(401,"unauthorized")
        try: authorize(principal["persona"])
        except AccessDenied: raise RequestError(403,"forbidden") from None
        return principal

    async def read_request(self,receive):
        body=bytearray()
        async def collect():
            while True:
                msg=await receive()
                if msg["type"]!="http.request": raise RequestError(400,"invalid_request")
                body.extend(msg.get("body",b""))
                if len(body)>MAX_BODY: raise RequestError(413,"request_too_large")
                if not msg.get("more_body",False): break
        try: await asyncio.wait_for(collect(),timeout=5)
        except TimeoutError: raise RequestError(408,"request_timeout") from None
        try:
            def pairs(items):
                out={}
                for k,v in items:
                    if k in out: raise ValueError("duplicate key")
                    out[k]=v
                return out
            obj=json.loads(body,object_pairs_hook=pairs)
            if type(obj) is not dict or set(obj)!={"incident_id"}: raise ValueError("Invalid fields")
            return identifier(obj["incident_id"])
        except (ValueError,TypeError,RecursionError): raise RequestError(400,"invalid_request") from None

    def diagnose(self,principal,incident):
        tenant=principal["tenant"]; persona=principal["persona"]
        spec=self.tenants[tenant]
        # Server-owned tenant paths/role; no client-supplied database or model.
        memory=Memory(spec["memory_db"]) if spec["memory_db"] else None
        registry=PolicyRegistry(spec["policy_db"]) if spec["policy_db"] else None
        try:
            return run_incident(spec["data_dir"],incident,persona,ReferenceProvider(),
                                tenant=tenant,memory=memory,policy_registry=registry)
        except ValueError as e:
            if str(e)=="Unknown incident": raise RequestError(404,"incident_not_found") from None
            raise

    async def __call__(self,scope,receive,send):
        if scope["type"]=="lifespan":
            while True:
                msg=await receive()
                if msg["type"]=="lifespan.startup": await send({"type":"lifespan.startup.complete"})
                elif msg["type"]=="lifespan.shutdown":
                    await send({"type":"lifespan.shutdown.complete"}); return
        if scope["type"]!="http": return
        request_id=uuid4().hex
        start=time.perf_counter()
        status=200
        route=scope.get("path")
        try:
            if route=="/healthz" and scope.get("method")=="GET":
                payload={"status":"ok"}
            elif route=="/v1/diagnose":
                if scope.get("method")!="POST": raise RequestError(405,"method_not_allowed")
                principal=self.authenticate(scope.get("headers",[]))
                incident=await self.read_request(receive)
                if not self.slots.acquire(blocking=False): raise RequestError(503,"busy")
                # Worker owns semaphore for its entire lifetime, even if HTTP
                # caller disconnects or cancels its await.
                def work():
                    try: return self.diagnose(principal,incident)
                    finally: self.slots.release()
                try:
                    future=asyncio.get_running_loop().run_in_executor(None,work)
                except Exception:
                    self.slots.release()
                    raise
                result=await asyncio.shield(future)
                payload={"provider":"reference","result":result}
            else: raise RequestError(404,"not_found")
        except RequestError as exc:
            status,payload=exc.status,{"error":exc.code}
        except Exception:
            status,payload=503,{"error":"unavailable"}
        payload["request_id"]=request_id
        raw=json.dumps(payload,allow_nan=False,separators=(",",":")).encode()
        await send({"type":"http.response.start","status":status,
                    "headers":[(b"content-type",b"application/json"),(b"cache-control",b"no-store"),
                               (b"x-content-type-options",b"nosniff")]})
        await send({"type":"http.response.body","body":raw})
        LOG.info(json.dumps({"request_id":request_id,"route":"diagnose" if route=="/v1/diagnose" else "other",
                             "status":status,"latency_ms":round((time.perf_counter()-start)*1000,3)}))


def create_from_env():
    path=os.environ.get("BI_SERVICE_CONFIG")
    if not path: raise ValueError("BI_SERVICE_CONFIG must point to server configuration")
    return Service(json.loads(Path(path).read_text()))
