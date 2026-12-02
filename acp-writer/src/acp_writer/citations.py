"""Minimum traceability: every goal and activity cites a retrieved recommendation
from a guideline that was actually applied (D15).

Errors and gap records name the item kind, index and field only — never the
item's clinical text.
"""

from __future__ import annotations

from typing import Any

from cpg_contracts.tracing import trace_safe

NO_CITATION = "no-citation"
UNKNOWN_RECOMMENDATION = "unknown-recommendation"
GUIDELINE_MISMATCH = "guideline-mismatch"
GUIDELINE_NOT_APPLIED = "guideline-not-applied"

_PLURAL = {"goal": "goals", "activity": "activities"}

_FIELD_FOR_REASON = {
    NO_CITATION: "source_recommendation_id",
    UNKNOWN_RECOMMENDATION: "source_recommendation_id",
    GUIDELINE_MISMATCH: "source_cpg",
    GUIDELINE_NOT_APPLIED: "source_cpg",
}


def cited_ids(item: dict) -> list[str]:
    """The item's cited recommendation ids (singular then plural, de-duplicated)."""
    ids: list[str] = []
    if item.get("source_recommendation_id"):
        ids.append(str(item["source_recommendation_id"]))
    for value in item.get("source_recommendation_ids") or []:
        if value:
            ids.append(str(value))
    return list(dict.fromkeys(ids))


def _recommendation_index(recommendations: list[dict] | None) -> dict[str, dict]:
    index: dict[str, dict] = {}
    for entry in recommendations or []:
        if isinstance(entry, dict) and entry.get("id"):
            index[str(entry["id"])] = entry
        elif hasattr(entry, "id"):
            index[str(entry.id)] = entry.model_dump(mode="json")
    return index


def applied_cpg_ids(selection_or_cpgs: Any) -> list[str]:
    """Ids from a C6 selection record or the older applicable_cpgs list."""
    ids: list[str] = []
    if isinstance(selection_or_cpgs, dict):
        for entry in selection_or_cpgs.get("applied") or []:
            if isinstance(entry, dict) and entry.get("cpg_id"):
                ids.append(str(entry["cpg_id"]))
        return list(dict.fromkeys(ids))
    for entry in selection_or_cpgs or []:
        if isinstance(entry, dict) and entry.get("cpg_id"):
            ids.append(str(entry["cpg_id"]))
        elif isinstance(entry, str):
            ids.append(entry)
    return list(dict.fromkeys(ids))


def _item_id(kind: str, index: int, item: object) -> object:
    """The id a review card uses: the item's own id, else ``g<idx>``/``a<idx>``."""
    if isinstance(item, dict):
        value = item.get("id")
        if value:
            return value
    return f"g{index}" if kind == "goal" else f"a{index}"


@trace_safe(name="citation_gaps")
def citation_gaps(
    brief_data: dict,
    recommendations: list[dict] | None,
    applied: list[str] | None,
) -> list[dict]:
    """Structured citation problems: ``{kind, id, reason}`` per offending item."""
    by_id = _recommendation_index(recommendations)
    applied_ids = set(applied or [])
    gaps: list[dict] = []
    for kind, key in (("goal", "goals"), ("activity", "activities")):
        for index, item in enumerate(brief_data.get(key) or []):
            if not isinstance(item, dict):
                gaps.append({"kind": kind, "id": _item_id(kind, index, item), "reason": NO_CITATION})
                continue
            ids = cited_ids(item)
            item_id = _item_id(kind, index, item)
            if not ids:
                gaps.append({"kind": kind, "id": item_id, "reason": NO_CITATION})
                continue
            source_cpg = item.get("source_cpg") or ""
            for rec_id in ids:
                recommendation = by_id.get(rec_id)
                if recommendation is None:
                    gaps.append({
                        "kind": kind, "id": item_id,
                        "reason": UNKNOWN_RECOMMENDATION,
                    })
                    continue
                rec_cpg = recommendation.get("source_cpg") or ""
                if source_cpg != rec_cpg:
                    gaps.append({
                        "kind": kind, "id": item_id,
                        "reason": GUIDELINE_MISMATCH,
                    })
                if rec_cpg not in applied_ids:
                    gaps.append({
                        "kind": kind, "id": item_id,
                        "reason": GUIDELINE_NOT_APPLIED,
                    })
    return gaps


def check_citations(
    brief_data: dict,
    recommendations: list[dict] | None,
    applied: list[str] | None,
) -> list[str]:
    """Composer-feedback strings for :func:`citation_gaps` (index + field only)."""
    positions: dict[tuple[str, Any], int] = {}
    for kind, key in (("goal", "goals"), ("activity", "activities")):
        for index, item in enumerate(brief_data.get(key) or []):
            item_id = item.get("id") if isinstance(item, dict) else None
            if item_id is not None:
                positions.setdefault((kind, item_id), index)
            positions.setdefault((kind, _item_id(kind, index, item)), index)
    messages: list[str] = []
    for gap in citation_gaps(brief_data, recommendations, applied):
        kind = gap["kind"]
        index = positions.get((kind, gap["id"]), gap["id"])
        field = _FIELD_FOR_REASON[gap["reason"]]
        messages.append(f"{_PLURAL[kind]}[{index}].{field}: {gap['reason']}")
    return messages


@trace_safe(name="build_sources")
def build_sources(
    selection_or_cpgs: Any,
    recommendations: list[dict] | None,
    brief_data: dict,
) -> dict:
    """The brief's code-injected sources block (applied guidelines + cited recs)."""
    guidelines: list[dict] = []
    if isinstance(selection_or_cpgs, dict):
        for entry in selection_or_cpgs.get("applied") or []:
            if not isinstance(entry, dict):
                continue
            guidelines.append({
                "cpg_id": entry.get("cpg_id"),
                "title": entry.get("title"),
                "version": entry.get("version"),
                "effective_date": entry.get("effective_date"),
                "publication_date": entry.get("publication_date"),
            })
    else:
        for entry in selection_or_cpgs or []:
            if not isinstance(entry, dict):
                continue
            guidelines.append({
                "cpg_id": entry.get("cpg_id") or entry,
                "title": entry.get("title"),
                "version": entry.get("version"),
                "effective_date": entry.get("effective_date"),
                "publication_date": entry.get("publication_date"),
            })

    cited: list[str] = []
    for key in ("goals", "activities"):
        for item in brief_data.get(key) or []:
            if isinstance(item, dict):
                cited.extend(cited_ids(item))
    cited = list(dict.fromkeys(cited))

    by_id = _recommendation_index(recommendations)
    cited_recommendations: list[dict] = []
    for rec_id in cited:
        recommendation = by_id.get(rec_id)
        if recommendation is None:
            continue
        location = recommendation.get("source_location") or {}
        if not isinstance(location, dict):
            location = {}
        cited_recommendations.append({
            "id": rec_id,
            "source_cpg": recommendation.get("source_cpg"),
            "title": recommendation.get("title"),
            "section": recommendation.get("section"),
            "page_start": location.get("page_start"),
            "page_end": location.get("page_end"),
            "content": recommendation.get("content"),
        })
    return {"guidelines": guidelines, "recommendations": cited_recommendations}
