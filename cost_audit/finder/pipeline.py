"""One transaction in, cited interchange sections out: route, select the tables in force, judge."""

from __future__ import annotations

from dataclasses import asdict

from cost_audit.finder.judge import judge
from cost_audit.finder.llm import LLMClient
from cost_audit.finder.models import Section, SourcesResponse, Transaction
from cost_audit.finder.routing import Plan, Rules, find_candidates


def _filters(plans: list[Plan]) -> list[dict]:
    return [
        {"role": plan.role, **{k: list(v) if isinstance(v, tuple) else v for k, v in asdict(plan.filters).items() if v}}
        for plan in plans
    ]


def sources_for(txn: Transaction, *, con, embedder, client: LLMClient, rules: Rules | None = None) -> SourcesResponse:
    result = find_candidates(con, embedder, txn, rules)
    common = {
        "transaction_id": txn.transaction_id, "geography_class": result.geography_class.value,
        "filters": _filters(result.plans), "candidates_considered": len(result.candidates),
    }
    warnings = list(result.warnings)
    if result.reason:
        return SourcesResponse(status="no_source", reason=result.reason, sections=[], warnings=warnings, **common)

    judged = judge(txn, result.geography_class, result.candidates, client)
    if judged.status == "no_source":
        return SourcesResponse(status="no_source", reason=judged.reason, sections=[], warnings=warnings, **common)

    by_chunk = {c.selected.hit.chunk_id: c for c in result.candidates}
    sections = []
    for choice in judged.sections:
        candidate = by_chunk[choice.chunk_id]
        hit, selected = candidate.selected.hit, candidate.selected
        if selected.version_basis == "undated":
            warnings.append(f"{hit.title}: validity date unknown ({hit.heading or 'no heading'})")
        sections.append(Section(
            role=candidate.role, source_id=hit.source_id, title=hit.title, publisher=hit.publisher, scheme=hit.scheme,
            citation_url=hit.citation_url, page_start=hit.page_start, page_end=hit.page_end, heading=hit.heading,
            valid_from=selected.valid_from, version_basis=selected.version_basis, quoted_rows=choice.quoted_rows,
            rationale=choice.rationale,
        ))
    return SourcesResponse(status="found", reason=None, sections=sections, warnings=warnings, **common)
