"""One strict, fail-closed parser for automated reviewer responses."""

from __future__ import annotations

import json
import logging
from typing import Any

from acp_writer.limits import REVIEW_PARSE_RETRIES
from acp_writer.llm_json import strip_code_fence
from cpg_contracts import content_to_text
from cpg_contracts.tracing import trace_safe

logger = logging.getLogger(__name__)

READ_AGAIN_MESSAGE = (
    "Your previous response could not be read as the required JSON object. "
    "Respond with only that JSON object."
)


def _outcome(status: str, reason: str | None = None, issues: list[dict] | None = None) -> dict:
    return {"status": status, "reason": reason, "issues": issues or []}


@trace_safe(name="review.parse_review")
def parse_review(text: Any) -> dict:
    """Parse a reviewer response. Never raises.

    Returns ``{"status": "approved"|"revise"|"unverified", "reason", "issues"}``.
    """
    if not isinstance(text, str):
        return _outcome("unverified", "unparseable")
    try:
        value = json.loads(strip_code_fence(text))
    except Exception:
        return _outcome("unverified", "unparseable")
    if not isinstance(value, dict):
        return _outcome("unverified", "not-an-object")
    if "verdict" not in value:
        return _outcome("unverified", "missing-verdict")
    verdict = value.get("verdict")
    if not isinstance(verdict, str):
        return _outcome("unverified", "unknown-verdict")
    normalised_verdict = verdict.strip().upper()
    if normalised_verdict not in {"APPROVE", "REVISE"}:
        return _outcome("unverified", "unknown-verdict")

    raw_issues = value.get("issues")
    if raw_issues is None:
        raw_issues = []
    if not isinstance(raw_issues, list):
        return _outcome("unverified", "malformed-issues")
    issues: list[dict[str, str]] = []
    for issue in raw_issues:
        if not isinstance(issue, dict):
            return _outcome("unverified", "malformed-issues")
        severity = issue.get("severity")
        description = issue.get("description")
        fix = issue.get("fix")
        resource = issue.get("resource")
        if severity not in {"error", "warning"}:
            return _outcome("unverified", "malformed-issues")
        if not isinstance(description, str) or not description.strip():
            return _outcome("unverified", "malformed-issues")
        if fix is not None and not isinstance(fix, str):
            return _outcome("unverified", "malformed-issues")
        if resource is not None and not isinstance(resource, str):
            return _outcome("unverified", "malformed-issues")
        record = {"severity": severity, "description": description, "fix": fix or ""}
        if isinstance(resource, str):
            record["resource"] = resource
        issues.append(record)

    if normalised_verdict == "REVISE":
        if not issues:
            return _outcome("unverified", "revise-without-issues")
        return _outcome("revise", issues=issues)

    error_issues = [issue for issue in issues if issue["severity"] == "error"]
    if error_issues:
        return _outcome("revise", issues=error_issues)
    return _outcome("approved", issues=issues)


@trace_safe(name="review.run_review")
def run_review(llm, messages: list[dict], *, retries: int = REVIEW_PARSE_RETRIES) -> dict:
    """Call the model, parse strictly, and re-ask only on an unreadable response."""
    conversation = list(messages)
    attempts = 0
    outcome: dict = _outcome("unverified", "llm-error")
    while attempts <= retries:
        attempts += 1
        try:
            response = llm.invoke(conversation)
            outcome = parse_review(content_to_text(response.content))
        except Exception as exc:
            logger.warning("Reviewer call failed exception_type=%s (details redacted)", type(exc).__name__)
            outcome = _outcome("unverified", "llm-error")
        if outcome["status"] != "unverified":
            break
        if attempts <= retries:
            conversation = conversation + [{"role": "user", "content": READ_AGAIN_MESSAGE}]
    return {**outcome, "attempts": attempts}
