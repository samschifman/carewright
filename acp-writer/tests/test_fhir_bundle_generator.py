import json

from acp_writer.nodes.fhir_bundle_generator import fhir_bundle_generator
from acp_writer.planning_brief import ActivityType, PlanActivity, PlanningBrief

DEMOGRAPHICS = {
    "id": "patient-1",
    "reference": "Patient/patient-1",
    "identifiers": [{"system": "http://hospital.example/mrn", "value": "MRN-1"}],
}


def test_generator_writes_the_brief_and_bundle_for_local_artifact_export(tmp_path):
    brief = PlanningBrief(
        patient_reference="Patient/example",
        applicable_cpgs=["SYN-HTN-2026-002"],
        goals=[],
        activities=[PlanActivity(
            type=ActivityType.MONITORING,
            description="Monitor home blood pressure readings.",
            id="activity-home-bp",
            source_cpg="SYN-HTN-2026-002",
        )],
    )

    result = fhir_bundle_generator({
        "planning_brief": brief.model_dump(mode="json", exclude_none=True),
        "output_dir": str(tmp_path),
        "careplan_id": "slice-careplan",
        "patient_demographics": DEMOGRAPHICS,
    })

    saved_brief = json.loads((tmp_path / "planning-brief.json").read_text())
    saved_bundle = json.loads((tmp_path / "fhir-bundle.json").read_text())
    assert saved_brief["activities"][0]["id"] == "activity-home-bp"
    assert saved_bundle == result["fhir_bundle"]
    assert "fhir_generation_error" not in result


def _brief() -> PlanningBrief:
    return PlanningBrief(
        patient_reference="Patient/example",
        applicable_cpgs=["SYN-HTN-2026-002"],
        goals=[],
        activities=[PlanActivity(
            type=ActivityType.MONITORING,
            description="Monitor home blood pressure readings.",
            id="activity-home-bp",
            source_cpg="SYN-HTN-2026-002",
        )],
    )


def test_destination_flag_builds_a_literal_patient_bundle():
    result = fhir_bundle_generator({
        "planning_brief": _brief().model_dump(mode="json", exclude_none=True),
        "patient_demographics": DEMOGRAPHICS,
        "patient_in_destination": True,
    })
    resources = [e["resource"] for e in result["fhir_bundle"]["entry"]]
    assert not [r for r in resources if r["resourceType"] == "Patient"]
    careplan = next(r for r in resources if r["resourceType"] == "CarePlan")
    assert careplan["subject"]["reference"] == "Patient/patient-1"
    assert "fhir_generation_error" not in result


def test_destination_flag_without_a_usable_id_reports_missing_id():
    result = fhir_bundle_generator({
        "planning_brief": _brief().model_dump(mode="json", exclude_none=True),
        "patient_demographics": {
            "id": "bad/id",
            "identifiers": DEMOGRAPHICS["identifiers"],
        },
        "patient_in_destination": True,
    })
    assert result["fhir_generation_error"] == "patient-id-missing"
    patients = [
        r for r in (e["resource"] for e in result["fhir_bundle"]["entry"])
        if r["resourceType"] == "Patient"
    ]
    assert len(patients) == 1


def test_standalone_without_identifiers_builds_nothing_and_reports_it():
    result = fhir_bundle_generator({
        "planning_brief": _brief().model_dump(mode="json", exclude_none=True),
        "patient_demographics": {"id": "patient-1"},
    })
    assert result["fhir_generation_error"] == "patient-unidentifiable"
    assert result["fhir_bundle"]["entry"] == []
