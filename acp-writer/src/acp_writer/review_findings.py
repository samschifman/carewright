"""Server-computed review findings for the clinician review gate.

A finding is ``{id, severity, source, code, message, subject?, detail?}``.
Findings are derived here from the stored bundle, the stored brief and the
workflow callback data every time run detail is built. Nothing trusts a
finding list sent by the browser.
"""

from __future__ import annotations

import hashlib
import re
from typing import Any

from cpg_contracts.approvals import canonical_json
from cpg_contracts.tracing import trace_safe

from acp_writer.validators.fhir_syntax import safe_validate_fhir_bundle

SEVERITY_ORDER = {"blocking": 0, "advisory": 1, "info": 2}

_STEP_KEYS = (
    "patientData",
    "guidelineData",
    "dmnData",
    "recData",
    "composerData",
    "fhirGenData",
)
_STABLE_CODE = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")


@trace_safe
def finding(
    severity: str,
    source: str,
    code: str,
    message: str,
    *,
    subject: dict | None = None,
    detail: list[str] | None = None,
) -> dict:
    """Build one finding with a stable id derived from source, code and subject."""
    if severity not in SEVERITY_ORDER:
        raise ValueError("invalid finding severity")
    digest = hashlib.sha256(
        canonical_json({"source": source, "code": code, "subject": subject})
    ).hexdigest()[:16]
    item = {
        "id": digest,
        "severity": severity,
        "source": source,
        "code": code,
        "message": message,
    }
    if subject is not None:
        item["subject"] = subject
    if detail is not None:
        item["detail"] = [str(entry) for entry in detail]
    return item


def _stable_code(value: Any) -> str:
    """Reduce callback error data to a code-shaped token; never echo a message."""
    candidate = value if isinstance(value, str) else None
    if isinstance(value, dict):
        candidate = value.get("code") or value.get("error")
    if isinstance(candidate, str) and _STABLE_CODE.fullmatch(candidate):
        return candidate
    return "step-error"


def _has_entries(bundle: Any) -> bool:
    return isinstance(bundle, dict) and bool(bundle.get("entry"))


def _guideline_selection(brief: Any, workflow_data: dict) -> dict | None:
    if isinstance(brief, dict) and isinstance(brief.get("guideline_selection"), dict):
        if brief["guideline_selection"]:
            return brief["guideline_selection"]
    guideline_data = workflow_data.get("guidelineData")
    if isinstance(guideline_data, dict):
        selection = guideline_data.get("guideline_selection")
        if isinstance(selection, dict):
            return selection
    return None


def _applicability_resolved(selection: dict | None) -> bool:
    if selection is None:
        return False
    not_applied = selection.get("not_applied")
    if not isinstance(not_applied, list):
        return False
    return all(
        isinstance(entry, dict) and entry.get("reason") == "no-matching-condition"
        for entry in not_applied
    )


@trace_safe
def collect_findings(
    *,
    bundle: dict | None,
    brief: dict | None,
    workflow_data: dict,
    unavailable_artifacts: list[str] | None = None,
) -> list[dict]:
    """Return every finding for a run, sorted deterministically."""
    wd = workflow_data if isinstance(workflow_data, dict) else {}
    items: list[dict] = []
    unavailable = set(unavailable_artifacts or [])

    for artifact_name in unavailable_artifacts or []:
        items.append(finding(
            "blocking",
            "pipeline",
            "artifact-unavailable",
            "A stored artifact for this run could not be read, so this run cannot be approved.",
            subject={"artifact": artifact_name},
        ))

    for key in _STEP_KEYS:
        step = wd.get(key)
        if isinstance(step, dict) and "error" in step:
            items.append(finding(
                "blocking",
                "pipeline",
                "step-failed",
                "A pipeline step failed, so this run cannot be approved.",
                subject={"step": key},
                detail=[_stable_code(step.get("error"))],
            ))

    fhir_gen = wd.get("fhirGenData")
    if isinstance(fhir_gen, dict):
        if fhir_gen.get("fhir_generation_error"):
            items.append(finding(
                "blocking",
                "pipeline",
                "generation-error",
                "The care-plan bundle could not be generated, so this run cannot be approved.",
                detail=[_stable_code(fhir_gen.get("fhir_generation_error"))],
            ))

        if _has_entries(bundle):
            errors = safe_validate_fhir_bundle(bundle)
            if errors:
                items.append(finding(
                    "blocking",
                    "structure",
                    "invalid",
                    "The care-plan bundle has a structural problem and cannot be approved.",
                    detail=list(errors),
                ))
        elif isinstance(brief, dict) and brief.get("no_action_reason") == "no-applicable-guideline":
            selection = _guideline_selection(brief, wd)
            if _applicability_resolved(selection):
                items.append(finding(
                    "advisory",
                    "outcome",
                    "no-action",
                    "No guideline applies to this patient's recorded conditions. "
                    "Approving records that outcome; nothing is written to the EHR.",
                ))
            else:
                items.append(finding(
                    "blocking",
                    "outcome",
                    "applicability-unresolved",
                    "No guideline applies, but applicability could not be resolved "
                    "for every registered guideline.",
                ))
        elif "care-plan-bundle" not in unavailable:
            items.append(finding(
                "blocking",
                "structure",
                "empty",
                "The care-plan bundle is empty and no no-action outcome was recorded.",
            ))

        issues = fhir_gen.get("terminology_issues")
        if isinstance(issues, list):
            invalid = [
                issue for issue in issues
                if isinstance(issue, dict) and issue.get("status") == "invalid"
            ]
            for issue in invalid:
                subject = {
                    "system": str(issue.get("system") or ""),
                    "code": str(issue.get("code") or ""),
                }
                items.append(finding(
                    "advisory",
                    "terminology",
                    "invalid",
                    "A coded value was reported invalid by the terminology check.",
                    subject=subject,
                ))
            unverifiable = sum(
                1 for issue in issues
                if isinstance(issue, dict) and issue.get("status") == "unverifiable"
            )
            if unverifiable:
                items.append(finding(
                    "advisory",
                    "terminology",
                    "unverifiable",
                    "Some coded values could not be checked against a terminology service.",
                    detail=[f"{unverifiable} code(s) unverifiable"],
                ))

    if isinstance(brief, dict):
        automated = brief.get("automated_review")
        status = automated.get("status") if isinstance(automated, dict) else None
        if status == "unverified":
            items.append(finding(
                "advisory",
                "automated-review",
                "brief-unverified",
                "The automated review of the planning brief could not be read.",
                detail=[str(automated.get("reason") or "unverified")],
            ))
        elif status == "unresolved":
            issues = automated.get("issues") if isinstance(automated.get("issues"), list) else []
            items.append(finding(
                "advisory",
                "automated-review",
                "brief-unresolved",
                "The automated review of the planning brief ended with issues outstanding.",
                detail=[i.get("description", "") for i in issues if isinstance(i, dict)],
            ))
        elif status is None and (brief.get("goals") or brief.get("activities")):
            items.append(finding(
                "advisory",
                "automated-review",
                "brief-unverified",
                "The automated review of the planning brief could not be read.",
                detail=["status-missing"],
            ))

        dmn_audit = brief.get("dmn_audit_trail")
        if isinstance(dmn_audit, list):
            undeclared_units: list[str] = []
            for entry in dmn_audit:
                if not isinstance(entry, dict):
                    continue
                model_id = str(entry.get("model_id") or "")
                if entry.get("error"):
                    status = entry.get("error_status")
                    items.append(finding(
                        "advisory",
                        "decision",
                        "evaluation-failed",
                        "A decision model could not be evaluated for this patient.",
                        subject={"model_id": model_id},
                        detail=[
                            f"status:{status}" if status is not None else "status:unknown",
                            "evaluation-error",
                        ],
                    ))
                resolution = entry.get("input_resolution")
                if isinstance(resolution, dict):
                    for input_name, audit in resolution.items():
                        if (isinstance(audit, dict)
                                and audit.get("reason") == "ambiguous-prior-output"):
                            items.append(finding(
                                "advisory",
                                "decision-input",
                                "ambiguous-prior-output",
                                "A decision input was withheld because more than one "
                                "model of the same guideline offered a value.",
                                subject={
                                    "model_id": model_id,
                                    "input": str(input_name),
                                },
                            ))
                        if not isinstance(audit, dict):
                            continue
                        unit_status = audit.get("unit_status")
                        if unit_status in ("unsupported", "not-numeric"):
                            items.append(finding(
                                "advisory",
                                "decision-input",
                                "unit-unsupported",
                                "A decision input was withheld because its unit "
                                "could not be matched to the unit the decision declares.",
                                subject={
                                    "model_id": model_id,
                                    "input": str(input_name),
                                },
                                detail=[
                                    f"source:{audit.get('source_unit') or 'none'}",
                                    f"expected:{audit.get('expected_unit') or 'none'}",
                                ],
                            ))
                        elif (unit_status == "not-declared"
                              and audit.get("observation_backed")):
                            observed = audit.get("observed")
                            readings = "; ".join(str(v) for v in observed or [])
                            undeclared_units.append(
                                f"{input_name}={readings or audit.get('source_value')}"
                            )
            if undeclared_units:
                items.append(finding(
                    "advisory",
                    "decision-input",
                    "unit-undeclared",
                    f"{len(undeclared_units)} decision input(s) ran without a "
                    "declared unit; their values were used as recorded.",
                    detail=undeclared_units,
                ))

    selection = _guideline_selection(brief, wd)
    run_data = wd.get("runData") if isinstance(wd.get("runData"), dict) else {}
    if run_data.get("writeMode") == "blocked":
        items.append(finding(
            "blocking",
            "destination",
            "issuer-not-write-target",
            "This run was launched from an issuer that is not a configured write "
            "target, so its plan cannot be written to the destination.",
        ))
    if isinstance(selection, dict):
        for entry in selection.get("applied") or []:
            if not isinstance(entry, dict):
                continue
            match = entry.get("match") if isinstance(entry.get("match"), dict) else {}
            items.append(finding(
                "advisory",
                "guideline",
                "text-match",
                "Applied by matching condition text to the guideline's stated scope. "
                "Confirm the patient is within that scope.",
                subject={"cpg_id": str(entry.get("cpg_id") or "")},
                detail=[
                    str(entry.get("scope") or ""),
                    str(match.get("display") or ""),
                ],
            ))
        for entry in selection.get("not_applied") or []:
            if not isinstance(entry, dict):
                continue
            reason = entry.get("reason")
            subject = {"cpg_id": str(entry.get("cpg_id") or "")}
            if reason == "no-applicability-metadata":
                items.append(finding(
                    "advisory",
                    "guideline",
                    "no-applicability-metadata",
                    "A registered guideline has no applicability metadata and was not applied.",
                    subject=subject,
                ))
            elif reason == "scope-has-exclusions":
                items.append(finding(
                    "advisory",
                    "guideline",
                    "scope-has-exclusions",
                    "A guideline was not applied automatically because its scope contains exclusions.",
                    subject=subject,
                    detail=[str(entry.get("scope") or "")],
                ))

    if isinstance(brief, dict):
        automated = brief.get("automated_review")
        citation_gaps = (
            automated.get("citation_gaps")
            if isinstance(automated, dict) else None
        )
        for gap in citation_gaps or []:
            if not isinstance(gap, dict):
                continue
            items.append(finding(
                "advisory",
                "provenance",
                "unverified-citation",
                "A goal or activity cites a recommendation that could not be verified.",
                subject={
                    "kind": str(gap.get("kind") or ""),
                    "id": str(gap.get("id") if gap.get("id") is not None else ""),
                },
                detail=[str(gap.get("reason") or "")],
            ))

        allergies = [
            entry for entry in brief.get("patient_allergies") or []
            if isinstance(entry, dict)
        ]
        assessments = {
            entry.get("allergy_id"): entry
            for entry in brief.get("allergy_assessments") or []
            if isinstance(entry, dict)
        }
        for allergy in allergies:
            allergy_id = allergy.get("id")
            if allergy_id and allergy_id not in assessments:
                items.append(finding(
                    "advisory",
                    "safety",
                    "allergy-not-assessed",
                    "A recorded allergy has no safety assessment.",
                    subject={"allergy_id": str(allergy_id)},
                ))
        for allergy_id, entry in assessments.items():
            if entry.get("assessment") not in ("conflict", "uncertain"):
                continue
            items.append(finding(
                "advisory",
                "safety",
                "allergy-conflict",
                "An activity may conflict with a recorded allergy; review the assessment.",
                subject={"allergy_id": str(allergy_id or "")},
                detail=[
                    str(entry.get("rationale") or ""),
                    *[str(item) for item in entry.get("affected_activity_ids") or []],
                ],
            ))

    patient_raw = wd.get("patientData")
    demographics = (
        patient_raw.get("patient_demographics")
        if isinstance(patient_raw, dict) else None
    )
    if isinstance(demographics, dict) and demographics.get("allergy_status") == "unavailable":
        items.append(finding(
            "advisory",
            "safety",
            "allergy-data-unavailable",
            "Allergy information was not available in the patient summary.",
        ))

    if isinstance(fhir_gen, dict) and _has_entries(bundle):
        fhir_review = wd.get("fhirReviewData")
        review_dict = fhir_review if isinstance(fhir_review, dict) else {}
        status = review_dict.get("fhir_review_status")
        if review_dict.get("error"):
            items.append(finding(
                "advisory",
                "automated-review",
                "fhir-failed",
                "The automated review of the care-plan bundle failed.",
                detail=[_stable_code(review_dict.get("error"))],
            ))
        elif status in (None, "unverified"):
            detail = [str(review_dict.get("fhir_review_reason") or "status-missing")]
            items.append(finding(
                "advisory",
                "automated-review",
                "fhir-unverified",
                "The automated review of the care-plan bundle could not be read.",
                detail=detail,
            ))
        elif status == "revise" or review_dict.get("fhir_review_feedback"):
            issues = review_dict.get("fhir_review_issues")
            detail = [
                i.get("description", "")
                for i in issues if isinstance(i, dict)
            ] if isinstance(issues, list) else []
            items.append(finding(
                "advisory",
                "automated-review",
                "fhir-unresolved",
                "The automated review of the care-plan bundle ended with issues outstanding.",
                detail=detail,
            ))

    items.sort(key=lambda item: (SEVERITY_ORDER[item["severity"]], item["id"]))
    return items
