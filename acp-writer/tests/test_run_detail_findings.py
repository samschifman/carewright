"""Run detail carries server-computed findings even when no care plan exists."""
from acp_writer.services.artifact_resolver import enrich_run_detail


def test_compose_error_without_brief_exposes_findings():
    detail = {"workflowData": {"composerData": {"error": "compose-error"}}}
    result = enrich_run_detail(detail, None, None)
    assert "workflowData" not in result
    assert result["reviewFindings"] == [{
        "id": result["reviewFindings"][0]["id"],
        "severity": "blocking",
        "source": "pipeline",
        "code": "step-failed",
        "message": "A pipeline step failed, so this run cannot be approved.",
        "subject": {"step": "composerData"},
        "detail": ["compose-error"],
    }]
    assert result["error"]["stepKey"] == "compose_plan"


def test_failed_guideline_step_is_visible_without_a_compose_step():
    detail = {"workflowData": {"guidelineData": {"error": "guideline-engine-unavailable"}}}
    result = enrich_run_detail(detail, None, None)
    assert [item["code"] for item in result["reviewFindings"]] == ["step-failed"]
    assert result["reviewFindings"][0]["subject"] == {"step": "guidelineData"}


def test_a_write_that_did_not_deliver_is_a_failed_run_with_its_code():
    detail = {"workflowData": {"writeResult": {
        "careplan_id": "",
        "delivery_status": "error",
        "delivery_error": "ehr-unreachable",
    }}}
    result = enrich_run_detail(detail, None, None)
    assert result["status"] == "failed"
    assert result["error"] == {"stepKey": "write_fhir", "message": "ehr-unreachable"}


def test_a_delivered_write_without_verification_is_a_failed_run():
    detail = {"workflowData": {"writeResult": {
        "careplan_id": "cp-1",
        "delivery_status": "delivered",
        "verification": {"status": "failed", "checked": 3, "unresolved": []},
    }}}
    result = enrich_run_detail(detail, None, None)
    assert result["status"] == "failed"
    assert result["error"] == {"stepKey": "write_fhir", "message": "ehr-write-unverified"}


def test_a_verified_write_is_not_reported_as_failed():
    detail = {"workflowData": {"writeResult": {
        "careplan_id": "cp-1",
        "delivery_status": "delivered",
        "verification": {"status": "verified", "checked": 3, "unresolved": []},
    }}}
    result = enrich_run_detail(detail, None, None)
    assert result.get("status") != "failed"
    assert "error" not in result


def test_a_no_action_skip_is_not_reported_as_failed():
    detail = {"workflowData": {"writeResult": {
        "careplan_id": "",
        "delivery_status": "skipped",
        "reason": "no-action",
    }}}
    result = enrich_run_detail(detail, None, None)
    assert result.get("status") != "failed"
    assert "error" not in result
