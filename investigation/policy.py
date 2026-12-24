"""State and routing for a bounded, evidence-driven diagnostic investigation.

All loop decisions live in Python. Retrieval queries are inert search strings,
not tools or executable code. Neither a retry nor model confidence can bypass
an unavailable-data constraint. The final recommendation gate remains separate.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Iterable

from rag.retrieval import EvidenceItem, SCENARIO_QUERIES

MAX_ROUNDS = 5
DEFAULT_ROUNDS = 3
MAX_EVIDENCE = 24
MAX_QUERIES = 4
MAX_QUERY_LENGTH = 240


@dataclass
class InvestigationState:
    scenario: int
    max_rounds: int = DEFAULT_ROUNDS
    evidence: list[EvidenceItem] = field(default_factory=list)
    rounds: list[dict] = field(default_factory=list)
    queries_seen: set[str] = field(default_factory=set)
    stop_reason: str = ""
    analytical_results: list[dict] = field(default_factory=list)
    analyses_seen: set[str] = field(default_factory=set)

    def __post_init__(self) -> None:
        if type(self.max_rounds) is not int or not 1 <= self.max_rounds <= MAX_ROUNDS:
            raise ValueError(f"max_rounds must be an integer in 1..{MAX_ROUNDS}")

    def merge(self, records: Iterable[EvidenceItem]) -> list[str]:
        """Keep only genuinely new, in-window evidence; never evict prior facts."""
        known = {(e.collection, e.id) for e in self.evidence}
        added = []
        for e in records:
            key = (e.collection, e.id)
            if key in known or not e.in_window or len(self.evidence) >= MAX_EVIDENCE:
                continue
            self.evidence.append(e)
            known.add(key)
            added.append(e.id)
        return added

    def plan(self, requested: Iterable[str]) -> list[str]:
        """Deduplicate and bound model-generated probes; deterministic fallback."""
        selected = []
        for probe in [*requested, *SCENARIO_QUERIES.get(self.scenario, ())]:
            if not isinstance(probe, str):
                continue
            probe = " ".join(probe.split())[:MAX_QUERY_LENGTH]
            key = probe.casefold()
            if not key or key in self.queries_seen:
                continue
            self.queries_seen.add(key)
            selected.append(probe)
            if len(selected) >= MAX_QUERIES:
                break
        return selected


def evidence_gap(evidence: list[EvidenceItem], winner: str) -> str:
    """Minimum provenance guard, not a causal inference algorithm."""
    if not evidence:
        return "No incident-window evidence was retrieved."
    if winner in {"internal", "external"}:
        sources = {e.source for e in evidence if e.hypothesis == winner}
        if not sources:
            return f"No retrieved evidence supports the {winner} hypothesis."
        if len(sources) < 2:
            return f"The {winner} hypothesis has evidence from only one source category; corroboration required."
    return ""
