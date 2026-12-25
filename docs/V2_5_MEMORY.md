# V2.5: reviewed organisational memory

The generic CLI accepts --memory PATH --tenant TENANT. The new transactional
SQLite ledger has separate pending and reviewed records, structured hint IDs,
source reference, incident/record/review times, author and distinct reviewer,
tenant/persona scope. No past hint can override the present observation gate or
become an admissible citation. Recall is capped at five, time-scoped, excludes
the current incident and returns only approved relevant hint types. The provider
sees a clearly distinguished historical-hints field.

Trusted local Python administration:
```python
from lifecycle.memory import Memory
m = Memory("runtime_data/memory.db")
# Use real incident/source IDs; timestamps below are from the operator's record.
key = m.submit("example", "VP of Revenue (Executive)", "incident-1",
               "2025-01-01T00:00:00Z", "check_payment_linkage",
               "analyst-1", "ticket-123")
m.review("example", "VP of Revenue (Executive)", key, "reviewer-2", True)
```

This is a new authoritative local review ledger, not automatic ingestion of
legacy Neo4j/journal feedback. Legacy records lack tenant, independent review
and sufficient provenance; do not silently promote them as memories. The
existing feedback UI remains functional. Identity strings and optional clock
overrides are trusted local administration/test inputs, not authentication.
Actual benefit from memory requires real analyst feedback and independent eval.
