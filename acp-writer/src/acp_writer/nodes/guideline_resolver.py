"""Guideline Resolver — match patient conditions to registered CPGs and DMN models.

Matches patient condition codes against CPG scope text, identifies
applicable DMN models, and builds a dependency graph from
DecisionModelSummary.modifies for topological execution order.
"""

import logging
import os
import re
from typing import Any, Callable

import requests
from acp_writer.state import CarePlanComposerState
from cpg_contracts.tracing import trace_safe

logger = logging.getLogger(__name__)

SNOMED_SYSTEM = "http://snomed.info/sct"
ICD10_SYSTEM = "http://hl7.org/fhir/sid/icd-10-cm"
DECISION_ENGINE_URL = os.environ.get("DECISION_ENGINE_URL", "")

FUNCTION_WORDS = frozenset({
    "a", "an", "and", "at", "by", "due", "for", "from", "in", "of", "on",
    "or", "the", "to", "with", "without",
})
EXCLUSION_MARKERS = (
    "other than", "without", "excluding", "except", "not", "no", "unless",
)
_SEMANTIC_TAG = re.compile(r"\s*\([^()]*\)\s*$")
_TOKEN = re.compile(r"[A-Za-z0-9]+")


def _tokens(text: str | None) -> list[str]:
    return [token.lower() for token in _TOKEN.findall(text or "")]


def _significant_display_tokens(display: str) -> list[str]:
    without_tag = _SEMANTIC_TAG.sub("", display or "")
    return [token for token in _tokens(without_tag) if token not in FUNCTION_WORDS]


def _scope_has_exclusion(scope: str) -> bool:
    tokens = _tokens(scope)
    normalised = " ".join(tokens)
    for marker in EXCLUSION_MARKERS:
        if " " in marker:
            if marker in normalised:
                return True
        elif marker in tokens:
            return True
    return False


@trace_safe(name="match_condition_to_scope")
def match_condition_to_scope(condition_codes: list[dict], scope: str | None) -> dict | None:
    """Return the first coding whose display tokens all appear in the scope text."""
    if not scope or not scope.strip():
        return None
    scope_tokens = set(_tokens(scope))
    excluded = _scope_has_exclusion(scope)
    for code_entry in condition_codes or []:
        display = code_entry.get("display") or ""
        significant = _significant_display_tokens(display)
        if not significant:
            continue
        if all(token in scope_tokens for token in significant):
            match = {
                "basis": "display-tokens",
                "display": display,
                "system": code_entry.get("system", ""),
                "code": code_entry.get("code", ""),
                "reference": code_entry.get("reference"),
            }
            if excluded:
                match["excluded"] = True
            return match
    return None


def _condition_matches_scope(condition_codes: list[dict], scope: str | None) -> bool:
    """Thin boolean wrapper over :func:`match_condition_to_scope`."""
    return match_condition_to_scope(condition_codes, scope) is not None


def _build_dependency_graph(
    models: list[dict[str, Any]],
) -> list[list[str]]:
    """Build topological order from model dependency graph.

    Uses DecisionModelSummary.modifies to determine which models
    depend on others. Returns a list of lists — each inner list
    is a level that can run in parallel. Within each level,
    preserves the original model order.
    """
    model_ids = {m["id"] for m in models}
    model_order = {m["id"]: i for i, m in enumerate(models)}
    deps: dict[str, set[str]] = {m["id"]: set() for m in models}

    for model in models:
        modifies = model.get("modifies") or []
        for target_id in modifies:
            if target_id in model_ids:
                deps[target_id].add(model["id"])

    levels: list[list[str]] = []
    remaining = dict(deps)
    resolved: set[str] = set()

    while remaining:
        level = [
            mid for mid, dep_set in remaining.items()
            if dep_set.issubset(resolved)
        ]
        if not level:
            logger.warning("Circular dependency detected, breaking cycle with remaining: %s", list(remaining.keys()))
            level = list(remaining.keys())
        level.sort(key=lambda x: model_order.get(x, 0))
        levels.append(level)
        resolved.update(level)
        for mid in level:
            del remaining[mid]

    return levels


@trace_safe(name="guideline_resolver")
def guideline_resolver(
    state: CarePlanComposerState,
    *,
    guidelines_store: Any,
    decision_models_provider: Callable[[], list[dict[str, Any]]],
) -> dict:
    """Match patient conditions to registered CPGs and DMN models."""
    logger.info("── Guideline Resolver ──")
    condition_codes = state.get("condition_codes", [])
    if not condition_codes:
        logger.warning("No condition codes to match")

    all_guidelines = guidelines_store.list_all()
    applicable_cpgs: list[dict] = []
    not_applied: list[dict] = []
    applicable_cpg_ids: set[str] = set()

    for guideline in all_guidelines:
        scope = guideline.scope
        if not scope or not str(scope).strip():
            not_applied.append({
                "cpg_id": guideline.cpg_id,
                "title": guideline.title,
                "reason": "no-applicability-metadata",
            })
            logger.info("CPG has no applicability metadata: %s", guideline.cpg_id)
            continue
        match = match_condition_to_scope(condition_codes, scope)
        if match and match.get("excluded"):
            not_applied.append({
                "cpg_id": guideline.cpg_id,
                "title": guideline.title,
                "reason": "scope-has-exclusions",
                "scope": scope,
            })
            logger.info("CPG scope contains exclusions, not applied: %s", guideline.cpg_id)
            continue
        if match:
            applicable_cpgs.append({**guideline.model_dump(mode="json"), "match": match})
            applicable_cpg_ids.add(guideline.cpg_id)
            logger.info("Matched CPG: %s (%s)", guideline.title, guideline.cpg_id)
        else:
            not_applied.append({
                "cpg_id": guideline.cpg_id,
                "title": guideline.title,
                "reason": "no-matching-condition",
            })

    guideline_selection = {
        "applied": [
            {
                "cpg_id": cpg["cpg_id"],
                "title": cpg.get("title"),
                "version": cpg.get("version"),
                "effective_date": cpg.get("effective_date"),
                "publication_date": cpg.get("publication_date"),
                "scope": cpg.get("scope"),
                "match": cpg["match"],
            }
            for cpg in applicable_cpgs
        ],
        "not_applied": [
            {key: entry[key] for key in ("cpg_id", "title", "reason", "scope") if key in entry}
            for entry in not_applied
        ],
    }

    if not applicable_cpgs:
        logger.info("No CPGs matched patient conditions")
        return {
            "applicable_cpgs": [],
            "applicable_dmn_models": [],
            "dmn_dependency_graph": [],
            "guideline_selection": guideline_selection,
            "not_applied": not_applied,
        }

    if DECISION_ENGINE_URL:
        resp = requests.get(f"{DECISION_ENGINE_URL}/api/v1/decisions/models", timeout=10)
        resp.raise_for_status()
        all_models = resp.json()
    else:
        all_models = decision_models_provider()

    applicable_models = []
    for model in all_models:
        source_cpg = model.get("source_cpg")
        if source_cpg in applicable_cpg_ids:
            applicable_models.append(model)
        else:
            logger.info(
                "Skipping decision model outside the applicable guidelines model_id=%s",
                model.get("id"),
            )

    dependency_graph = _build_dependency_graph(applicable_models)

    logger.info(
        "Resolved: %d CPGs, %d DMN models, %d execution levels",
        len(applicable_cpgs),
        len(applicable_models),
        len(dependency_graph),
    )

    return {
        "applicable_cpgs": applicable_cpgs,
        "applicable_dmn_models": applicable_models,
        "dmn_dependency_graph": dependency_graph,
        "guideline_selection": guideline_selection,
        "not_applied": not_applied,
    }
