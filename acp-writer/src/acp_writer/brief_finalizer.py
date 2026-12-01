"""The one place that seals a planning brief before it is stored."""

from __future__ import annotations

from cpg_contracts.tracing import trace_safe

from acp_writer.citations import applied_cpg_ids, build_sources, citation_gaps
from acp_writer.planning_brief import allergy_gaps


@trace_safe
def finalize_brief(state: dict) -> dict:
    """Apply code-owned brief bookkeeping on the final draft.

    Holds whichever path produced the draft: the monolith graph, the split
    service's review loop, or its directive-enforcement recomposition.
    """
    brief = dict(state.get("planning_brief") or {})
    selection = state.get("guideline_selection") or {}
    brief["guideline_selection"] = selection
    addressed: list[dict] = []
    seen: set[str] = set()
    for entry in selection.get("applied", []) if isinstance(selection, dict) else []:
        match = entry.get("match") if isinstance(entry, dict) else None
        if not isinstance(match, dict):
            continue
        key = str(match.get("reference") or match.get("display") or "")
        if not key or key in seen:
            continue
        seen.add(key)
        addressed.append(match)
    brief["addressed_conditions"] = addressed

    selection_source = (
        selection if isinstance(selection, dict) and selection.get("applied")
        else state.get("applicable_cpgs") or []
    )
    recommendations = state.get("recommendations") or []
    brief["sources"] = build_sources(selection_source, recommendations, brief)
    citation_missing = citation_gaps(
        brief, recommendations, applied_cpg_ids(selection_source),
    )

    allergies = state.get("allergy_codes") or []
    brief["patient_allergies"] = [
        {
            "id": entry.get("id"),
            "display": entry.get("display"),
            "criticality": entry.get("criticality"),
            "reactions": entry.get("reactions") or [],
        }
        for entry in allergies
        if isinstance(entry, dict)
    ]
    if state.get("brief_recomposed_after_review"):
        brief["review_status"] = "flagged"
        brief["automated_review"] = {
            "status": "unverified",
            "reason": "recomposed-after-review",
        }
    elif (
        state.get("brief_review_feedback")
        or (brief.get("automated_review") or {}).get("status") == "unresolved"
    ):
        existing = brief.get("automated_review") or {}
        issues = existing.get("issues") if existing.get("status") == "unresolved" else []
        brief["review_status"] = "flagged"
        brief["automated_review"] = {"status": "unresolved", "issues": issues or []}

    allergy_missing = allergy_gaps(
        brief,
        [entry.get("id") for entry in allergies if isinstance(entry, dict)],
    )
    automated = dict(brief.get("automated_review") or {})
    if citation_missing:
        automated["citation_gaps"] = citation_missing
    if allergy_missing:
        automated["allergy_gaps"] = allergy_missing
    if citation_missing or allergy_missing:
        brief["automated_review"] = automated
    return {"planning_brief": brief, "brief_review_feedback": ""}
