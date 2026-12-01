"""Tests for FHIR syntax and terminology validators."""

from datetime import datetime, timezone

import pytest

from acp_writer.nodes.fhir_syntax_validator import fhir_syntax_validator
from acp_writer.nodes.terminology_validator import terminology_validator
from acp_writer.planning_brief import (
    ActivityType,
    DMNAuditEntry,
    FHIRCode,
    PlanActivity,
    PlanGoal,
    PlanningBrief,
    ReviewStatus,
    TargetValue,
)
from acp_writer.validators.fhir_bundle_builder import build_fhir_bundle
from acp_writer.validators.fhir_syntax import validate_fhir_bundle


def _valid_bundle() -> dict:
    brief = PlanningBrief(
        patient_reference="Patient/patient-1",
        applicable_cpgs=["SYN-HTN-2026-001"],
        goals=[
            PlanGoal(
                description="Lower BP",
                target_measure_code=FHIRCode(system="http://loinc.org", code="8480-6"),
                target_value=TargetValue(high=140, unit="mmHg"),
                source_cpg="SYN-HTN-2026-001",
            ),
        ],
        activities=[
            PlanActivity(
                type=ActivityType.MEDICATION,
                description="Lisinopril 10mg",
                code=FHIRCode(system="http://www.nlm.nih.gov/research/umls/rxnorm", code="29046", display="Lisinopril"),
                dose="10 mg",
                source_recommendation_id="rec-1",
                source_cpg="SYN-HTN-2026-001",
            ),
        ],
        review_status=ReviewStatus.APPROVED,
    )
    return build_fhir_bundle(
        brief,
        patient_demographics={
            "id": "patient-1",
            "identifiers": [
                {"system": "http://hospital.example/mrn", "value": "MRN-1"},
            ],
        },
    )


class TestFHIRSyntaxValidation:
    def test_valid_bundle_passes(self):
        errors = validate_fhir_bundle(_valid_bundle())
        assert errors == [], f"Unexpected errors: {errors}"

    def test_destination_mode_bundle_passes(self):
        brief = PlanningBrief(
            patient_reference="Patient/patient-1",
            applicable_cpgs=["SYN-HTN-2026-001"],
            goals=[
                PlanGoal(
                    description="Lower BP",
                    target_measure_code=FHIRCode(system="http://loinc.org", code="8480-6"),
                    target_value=TargetValue(high=140, unit="mmHg"),
                    source_cpg="SYN-HTN-2026-001",
                ),
            ],
            activities=[
                PlanActivity(
                    type=ActivityType.MEDICATION,
                    description="Lisinopril 10mg",
                    code=FHIRCode(system="http://www.nlm.nih.gov/research/umls/rxnorm", code="29046"),
                    dose="10 mg",
                    source_cpg="SYN-HTN-2026-001",
                ),
            ],
            addressed_conditions=[
                {"display": "Hypertension", "reference": "Condition/cond-1"},
            ],
        )
        bundle = build_fhir_bundle(
            brief,
            patient_demographics={"id": "patient-1"},
            patient_in_destination=True,
        )
        errors = validate_fhir_bundle(bundle)
        assert errors == [], f"Unexpected errors: {errors}"

    def test_condition_reference_outside_addresses_is_rejected(self):
        bundle = _valid_bundle()
        careplan = next(
            e["resource"] for e in bundle["entry"]
            if e["resource"]["resourceType"] == "CarePlan"
        )
        careplan["subject"] = {"reference": "Condition/cond-1"}
        errors = validate_fhir_bundle(bundle)
        assert any("Condition/cond-1" in e for e in errors)

    def test_missing_resource_type(self):
        errors = validate_fhir_bundle({"type": "transaction", "entry": []})
        assert any("resourceType" in e for e in errors)

    def test_missing_type(self):
        errors = validate_fhir_bundle({"resourceType": "Bundle", "entry": [{"resource": {"resourceType": "Patient", "id": "1"}}]})
        assert any("type" in e for e in errors)

    def test_empty_entries(self):
        errors = validate_fhir_bundle({"resourceType": "Bundle", "type": "transaction", "entry": []})
        assert any("no entries" in e.lower() for e in errors)

    def test_missing_id(self):
        bundle = _valid_bundle()
        del bundle["entry"][0]["resource"]["id"]
        errors = validate_fhir_bundle(bundle)
        assert any("missing id" in e.lower() for e in errors)

    def test_missing_transaction_request(self):
        bundle = _valid_bundle()
        del bundle["entry"][0]["request"]
        errors = validate_fhir_bundle(bundle)
        assert any("request" in e.lower() for e in errors)

    def test_missing_careplan_status(self):
        bundle = _valid_bundle()
        for entry in bundle["entry"]:
            if entry["resource"]["resourceType"] == "CarePlan":
                del entry["resource"]["status"]
                break
        errors = validate_fhir_bundle(bundle)
        assert any("status" in e.lower() for e in errors)

    def test_ai_transparency_checks(self):
        bundle = _valid_bundle()
        for entry in bundle["entry"]:
            if entry["resource"]["resourceType"] == "Device":
                bundle["entry"].remove(entry)
                break
        errors = validate_fhir_bundle(bundle)
        assert any("AI-Device" in e for e in errors)

    def test_missing_aiast_tag(self):
        bundle = _valid_bundle()
        bundle["entry"][0]["resource"]["meta"]["security"] = []
        errors = validate_fhir_bundle(bundle)
        assert any("AIAST" in e for e in errors)

    def test_unresolved_reference(self):
        bundle = _valid_bundle()
        for entry in bundle["entry"]:
            if entry["resource"]["resourceType"] == "CarePlan":
                entry["resource"]["goal"] = [{"reference": "urn:uuid:nonexistent"}]
                break
        errors = validate_fhir_bundle(bundle)
        assert any("Unresolved" in e for e in errors)


class TestFHIRSyntaxValidatorNode:
    def test_valid_bundle(self):
        result = fhir_syntax_validator({"fhir_bundle": _valid_bundle()})
        assert result["syntax_errors"] == []

    def test_invalid_bundle(self):
        bundle = _valid_bundle()
        del bundle["entry"][0]["resource"]["id"]
        result = fhir_syntax_validator({"fhir_bundle": bundle})
        assert len(result["syntax_errors"]) > 0

    def test_empty_bundle(self):
        result = fhir_syntax_validator({"fhir_bundle": {"entry": []}})
        assert result["syntax_errors"] == []


class TestTerminologyValidatorNode:
    def test_empty_bundle(self):
        result = terminology_validator({"fhir_bundle": {"entry": []}})
        assert result["terminology_issues"] == []

    def test_with_valid_bundle(self):
        result = terminology_validator({"fhir_bundle": _valid_bundle()})
        assert isinstance(result["terminology_issues"], list)


def _invalid_shapes() -> list[tuple[str, dict]]:
    """One bundle per structural shape the approval and write gates must refuse."""
    import copy

    def base() -> dict:
        return _valid_bundle()

    def careplan_entry(bundle: dict) -> dict:
        return next(e for e in bundle["entry"] if e["resource"]["resourceType"] == "CarePlan")

    shapes: list[tuple[str, dict]] = []

    bundle = base(); bundle["type"] = "collection"; shapes.append(("collection", bundle))
    bundle = base(); extra = copy.deepcopy(careplan_entry(bundle)); extra["fullUrl"] = "urn:uuid:00000000-0000-4000-8000-000000000000"; extra["resource"]["id"] = "second"; bundle["entry"].append(extra); shapes.append(("two-careplans", bundle))
    shapes.append(("null-entry", {"resourceType": "Bundle", "type": "transaction", "entry": [None]}))
    shapes.append(("string-entry", {"resourceType": "Bundle", "type": "transaction", "entry": ["x"]}))

    bundle = base(); del bundle["entry"][0]["request"]; shapes.append(("no-request", bundle))
    bundle = base(); bundle["entry"][0]["request"]["method"] = "PUT"; shapes.append(("put-request", bundle))
    bundle = base(); bundle["entry"][0]["request"]["method"] = "DELETE"; shapes.append(("delete-request", bundle))
    bundle = base(); bundle["entry"][0]["request"]["url"] = "Observation"; shapes.append(("wrong-url", bundle))
    bundle = base(); bundle["entry"][0]["fullUrl"] = "https://example.org/bundle-entry"; shapes.append(("non-urn-fullurl", bundle))
    bundle = base(); bundle["entry"][0]["resource"]["resourceType"] = "Observation"; shapes.append(("unsupported-type", bundle))
    return shapes


class TestInvalidBundleShapes:
    @pytest.mark.parametrize("name,bundle", _invalid_shapes(), ids=lambda value: value if isinstance(value, str) else "")
    def test_each_shape_reports_an_error_and_never_raises(self, name, bundle):
        errors = validate_fhir_bundle(bundle)
        assert errors, name
