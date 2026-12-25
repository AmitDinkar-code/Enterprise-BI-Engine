# V3.1 — production hardening foundation

A read-only API runs the general verified incident workflow using the reference
writer only. POST /v1/diagnose accepts exactly one field, incident_id. Bearer
tokens are mapped server-side from SHA-256 hashes to tenant and persona.
A role without both revenue entitlements receives 403 before data access.
Unknown or cross-tenant incident IDs return 404; tenant databases use distinct
files, validated at startup. Client cannot select tenant, path, provider,
model, policy, arbitrary SQL, audit or action execution. The service has a 2 KiB
body limit, 5 second body timeout, bounded concurrent worker slots, 503
backpressure, no-store responses, sanitized errors and request/latency logs.
An optional scoped memory and policy database may be configured for each tenant.

## Local configuration
Generate a high-entropy bearer token locally (do not commit it); put only its
SHA-256 hash in a protected deployment configuration outside the repository.

```json
{
  "tenants": {"example": {"data_dir": "/data/tenant-example"}},
  "principals": [{"token_sha256": "REPLACE_WITH_64_HEX_DIGITS", "tenant": "example", "persona": "VP of Revenue (Executive)"}],
  "max_concurrent": 4
}
```

```bash
export BI_SERVICE_CONFIG=/path/to/protected/config.json
python -m uvicorn service.app:create_from_env --factory --host 127.0.0.1 --port 8000 --no-access-log
# Pass Authorization: Bearer YOUR_TOKEN and JSON {"incident_id":"..."} to POST /v1/diagnose
sh scripts/check.sh
```

The Dockerfile uses a non-root user and excludes secrets and local generated
data from its build context. The default service is intentionally offline;
the legacy Streamlit and live Groq CLI are not exposed over this API.
The Docker build requires registry access and was not built in this environment.
Local ASGI tests exercise real generated tenant warehouses, token/role isolation,
invalid requests, cross-tenant access, errors and backpressure. This is hardened
prototype infrastructure, not a claim of production readiness. A trusted
operator controls config and mounts; secret rotation, OIDC/SSO, TLS/reverse
proxy, network policy, external data connectors, durable centralized audit,
rate limiting across processes, load capacity and security review remain
required before external access. Reference writer only; no live LLM pilot.
