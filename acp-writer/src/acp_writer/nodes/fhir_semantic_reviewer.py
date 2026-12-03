"""FHIR Semantic Reviewer — LLM review of FHIR Bundle for clinical coherence.

Checks goal-activity consistency, medication dose reasonableness,
AI Transparency completeness. APPROVE/REVISE protocol; unreadable responses escalate, never approve.
"""

import copy
import json
import logging
import time

from acp_writer.llm import get_llm
from acp_writer.review_verdict import run_review
from acp_writer.output import write_artifact
from acp_writer.prompts.fhir_semantic_reviewer import (
    FHIR_SEMANTIC_REVIEWER_SYSTEM,
    FHIR_SEMANTIC_REVIEWER_USER,
)
from acp_writer.state import CarePlanComposerState
from cpg_contracts import content_to_text
from cpg_contracts.tracing import trace_safe

logger = logging.getLogger(__name__)


def _bundle_for_review(bundle: dict) -> dict:
    """Copy of the bundle with DocumentReference attachment payloads stripped.

    The captured-prompt / model-card DocumentReferences carry base64
    ``attachment.data`` (whole prompts, model cards) that bloats the reviewer
    prompt and burns tokens without adding clinical signal (F10). We drop the
    payload on a shallow-then-targeted copy so the original bundle in state is
    untouched.
    """
    sanitized = copy.deepcopy(bundle)
    for entry in sanitized.get("entry", []):
        resource = entry.get("resource", {})
        if resource.get("resourceType") != "DocumentReference":
            continue
        for content in resource.get("content", []):
            attachment = content.get("attachment")
            if isinstance(attachment, dict) and "data" in attachment:
                size = len(attachment["data"]) if isinstance(attachment["data"], str) else 0
                attachment.pop("data", None)
                attachment["_dataOmitted"] = f"{size} base64 chars omitted for review"
    return sanitized


@trace_safe(name="fhir_semantic_reviewer")
def fhir_semantic_reviewer(state: CarePlanComposerState) -> dict:
    """Review the FHIR Bundle for clinical coherence."""
    bundle = state.get("fhir_bundle", {})
    review_count = state.get("fhir_review_count", 0)
    syntax_errors = state.get("syntax_errors", [])
    terminology_issues = state.get("terminology_issues", [])
    output_dir = state.get("output_dir", "")

    if not bundle.get("entry"):
        logger.info("Empty FHIR bundle — not applicable to semantic review")
        return {
            "fhir_review_feedback": "",
            "fhir_review_count": review_count + 1,
            "fhir_review_status": "not-applicable",
            "fhir_review_reason": None,
            "fhir_review_issues": [],
        }

    logger.info("── FHIR Semantic Reviewer (iteration %d) ──", review_count + 1)

    user_prompt = FHIR_SEMANTIC_REVIEWER_USER.format(
        fhir_bundle=json.dumps(_bundle_for_review(bundle), indent=2, default=str),
        syntax_errors=json.dumps(syntax_errors) if syntax_errors else "None",
        terminology_issues=json.dumps(terminology_issues) if terminology_issues else "None",
    )

    llm = get_llm(state)
    logger.info("Calling LLM...")
    t0 = time.time()

    outcome = run_review(llm, [
        {"role": "system", "content": FHIR_SEMANTIC_REVIEWER_SYSTEM},
        {"role": "user", "content": user_prompt},
    ])
    logger.info("FHIR reviewer outcome status=%s attempts=%d", outcome["status"], outcome["attempts"])
    written = {"verdict": outcome["status"].upper(), "reason": outcome["reason"], "issues": outcome["issues"]}
    if output_dir:
        write_artifact(output_dir, f"fhir-review-{review_count + 1}.json", written)

    feedback = ""
    if outcome["status"] == "revise":
        feedback_parts = []
        for i, issue in enumerate(outcome["issues"], 1):
            severity = issue.get("severity", "error")
            resource = issue.get("resource", "")
            desc = issue.get("description", "")
            fix = issue.get("fix", "")
            feedback_parts.append(f"{i}. [{severity}] {resource}: {desc} — Fix: {fix}")
        feedback = "\n".join(feedback_parts)

    return {
        "fhir_review_feedback": feedback,
        "fhir_review_count": review_count + 1,
        "fhir_review_status": outcome["status"],
        "fhir_review_reason": outcome["reason"],
        "fhir_review_issues": outcome["issues"],
    }
