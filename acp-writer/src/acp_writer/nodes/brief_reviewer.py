"""Brief Reviewer — adversarial review of the Planning Brief.

Uses a clinical pharmacist persona distinct from Plan Composer.
APPROVE/REVISE protocol reviewed within MAX_BRIEF_REVIEWS rounds.
"""

import json
import logging
import time

from acp_writer.llm import get_llm
from acp_writer.limits import MAX_BRIEF_REVIEWS
from acp_writer.citations import applied_cpg_ids, check_citations
from acp_writer.review_verdict import run_review
from acp_writer.output import write_artifact
from acp_writer.planning_brief import (
    PlanningBrief,
    ReviewStatus,
    allergy_bookkeeping_errors,
)
from acp_writer.prompts.brief_reviewer import (
    BRIEF_REVIEWER_REVISION_NOTE,
    BRIEF_REVIEWER_SYSTEM,
    BRIEF_REVIEWER_USER,
)
from acp_writer.state import CarePlanComposerState
from cpg_contracts import content_to_text
from cpg_contracts.tracing import trace_safe

logger = logging.getLogger(__name__)

def _format_code_list(codes: list[dict]) -> str:
    if not codes:
        return "None"
    rendered = []
    for code in codes:
        label = code.get("display", code.get("code", "?"))
        extras = []
        if code.get("criticality"):
            extras.append(f"criticality: {code['criticality']}")
        reactions = code.get("reactions") or []
        if reactions:
            extras.append("reactions: " + ", ".join(reactions))
        rendered.append(f"{label} ({'; '.join(extras)})" if extras else label)
    return ", ".join(rendered)


def _schema_validate(
    brief_dict: dict,
    allergy_codes: list[dict] | None = None,
    recommendations: list[dict] | None = None,
    applied_cpgs: list[str] | None = None,
) -> list[str]:
    """Deterministic schema validation gate — free before spending LLM tokens."""
    errors = []
    try:
        PlanningBrief.model_validate(brief_dict)
    except Exception as e:
        errors.append(f"Schema validation failed: {e}")
        return errors

    if not brief_dict.get("goals") and not brief_dict.get("activities"):
        errors.append("Brief has no goals and no activities — nothing to generate.")

    for i, act in enumerate(brief_dict.get("activities", [])):
        if not act.get("source_cpg"):
            errors.append(f"Activity {i} missing source_cpg — provenance required.")
        if act.get("type") == "medication" and not act.get("dose"):
            errors.append(f"Activity {i} is medication type but missing dose.")
        if act.get("type") == "medication" and not act.get("code"):
            errors.append(f"Activity {i} is medication type but missing a coded medication concept.")

    allergy_ids = [
        allergy.get("id")
        for allergy in allergy_codes or []
        if isinstance(allergy, dict) and allergy.get("id")
    ]
    errors.extend(allergy_bookkeeping_errors(brief_dict, allergy_ids))

    if recommendations is not None:
        errors.extend(check_citations(brief_dict, recommendations, applied_cpgs))

    return errors


@trace_safe(name="brief_reviewer")
def brief_reviewer(state: CarePlanComposerState) -> dict:
    """Review the Planning Brief for clinical correctness."""
    brief_dict = state.get("planning_brief", {})
    review_count = state.get("brief_review_count", 0)
    output_dir = state.get("output_dir", "")

    selection = state.get("guideline_selection")
    applied = applied_cpg_ids(
        selection if isinstance(selection, dict) and selection.get("applied")
        else state.get("applicable_cpgs") or []
    )
    schema_errors = _schema_validate(
        brief_dict,
        state.get("allergy_codes") or [],
        state.get("recommendations") or [],
        applied,
    )
    if schema_errors:
        feedback = "Schema validation errors:\n" + "\n".join(f"- {e}" for e in schema_errors)
        logger.warning('Brief failed schema validation (details redacted)')
        return {
            "brief_review_feedback": feedback,
            "brief_review_count": review_count + 1,
        }

    logger.info("── Brief Reviewer (iteration %d) ──", review_count + 1)

    patient_ref = state.get("patient_reference", "unknown")
    condition_codes = state.get("condition_codes", [])
    medication_codes = state.get("medication_codes", [])
    allergy_codes = state.get("allergy_codes", [])
    recommendations = state.get("recommendations", [])

    # F17: on a request-changes revision the composer minimally revised an
    # already-approved base plan, so the reviewer should judge the changes for
    # safety rather than demand authoring-style completeness rewrites.
    prior_brief = state.get("prior_planning_brief") or {}
    is_revision = bool(prior_brief.get("goals") or prior_brief.get("activities"))
    revision_note = BRIEF_REVIEWER_REVISION_NOTE if is_revision else ""

    user_prompt = BRIEF_REVIEWER_USER.format(
        revision_note=revision_note,
        patient_reference=patient_ref,
        conditions=_format_code_list(condition_codes),
        medications=_format_code_list(medication_codes),
        allergies=_format_code_list(allergy_codes),
        planning_brief=json.dumps(brief_dict, indent=2, default=str),
        recommendations=json.dumps(
            [{"id": r.get("id"), "title": r.get("title"), "type": r.get("recommendation_type"),
              "strength": (r.get("certainty") or {}).get("strength", "ungraded"),
              "content": r.get("content"), "source_cpg": r.get("source_cpg")}
             for r in recommendations],
            indent=2,
        ),
    )

    llm = get_llm(state)
    logger.info("Calling LLM...")
    t0 = time.time()

    outcome = run_review(llm, [
        {"role": "system", "content": BRIEF_REVIEWER_SYSTEM},
        {"role": "user", "content": user_prompt},
    ])
    logger.info("Reviewer outcome status=%s attempts=%d", outcome["status"], outcome["attempts"])
    written = {"verdict": outcome["status"].upper(), "reason": outcome["reason"], "issues": outcome["issues"]}
    if output_dir:
        write_artifact(output_dir, f"brief-review-{review_count + 1}.json", written)

    round_number = review_count + 1
    if outcome["status"] == "revise" and round_number < MAX_BRIEF_REVIEWS:
        feedback_parts = []
        for i, issue in enumerate(outcome["issues"], 1):
            severity = issue.get("severity", "error")
            desc = issue.get("description", "")
            fix = issue.get("fix", "")
            feedback_parts.append(f"{i}. [{severity}] {desc} — Fix: {fix}")
        feedback = "\n".join(feedback_parts)
        logger.info("Brief REVISE: %d issues", len(outcome["issues"]))

        updated_brief = dict(brief_dict)
        updated_brief["review_status"] = ReviewStatus.REVISED.value

        return {
            "planning_brief": updated_brief,
            "brief_review_feedback": feedback,
            "brief_review_count": round_number,
        }

    updated_brief = dict(brief_dict)
    if outcome["status"] == "approved":
        logger.info("Brief APPROVED (iteration %d)", round_number)
        updated_brief["review_status"] = ReviewStatus.APPROVED.value
        updated_brief["automated_review"] = {
            "status": "approved",
            "issues": outcome["issues"],
            "round": round_number,
        }
        feedback = ""
    elif outcome["status"] == "revise":
        logger.info("Brief review unresolved at budget (iteration %d)", round_number)
        updated_brief["review_status"] = ReviewStatus.REVISED.value
        updated_brief["automated_review"] = {
            "status": "unresolved",
            "issues": outcome["issues"],
            "round": round_number,
        }
        feedback = ""
    else:
        logger.warning("Brief review unverified reason=%s (iteration %d)", outcome["reason"], round_number)
        updated_brief["review_status"] = "flagged"
        updated_brief["automated_review"] = {
            "status": "unverified",
            "reason": outcome["reason"],
            "round": round_number,
        }
        feedback = ""

    return {
        "planning_brief": updated_brief,
        "brief_review_feedback": feedback,
        "brief_review_count": round_number,
    }
