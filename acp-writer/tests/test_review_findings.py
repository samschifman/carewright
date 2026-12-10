"""Server-computed review findings: codes, ids and the clean-bundle case."""
import copy

from acp_writer.planning_brief import (
    ActivityType,
    FHIRCode,
    PlanActivity,
    PlanGoal,
    PlanningBrief,
    ReviewStatus,
    TargetValue,
)
from acp_writer.review_findings import collect_findings, finding
from acp_writer.validators.fhir_bundle_builder import build_fhir_bundle


def _no_action_brief(**overrides) -> dict:
    brief = {
        "no_action_reason": "no-applicable-guideline",
        "guideline_selection": {
            "applied": [],
            "not_applied": [
                {"cpg_id": "SYN-TEST-001", "title": "T", "reason": "no-matching-condition"},
            ],
        },
    }
    brief.update(overrides)
    return brief


def _valid_bundle() -> dict:
    brief = PlanningBrief(
        patient_reference="Patient/p1",
        applicable_cpgs=["SYN-TEST-001"],
        goals=[PlanGoal(
            description="Goal",
            target_measure_code=FHIRCode(system="http://loinc.org", code="8480-6"),
            target_value=TargetValue(high=140, unit="mmHg"),
            source_cpg="SYN-TEST-001",
        )],
        activities=[PlanActivity(
            type=ActivityType.MEDICATION,
            description="Activity",
            code=FHIRCode(system="http://www.nlm.nih.gov/research/umls/rxnorm", code="29046"),
            dose="10 mg",
            source_recommendation_id="rec-1",
            source_cpg="SYN-TEST-001",
        )],
        review_status=ReviewStatus.APPROVED,
    )
    return build_fhir_bundle(brief, patient_demographics={
        "id": "p1",
        "identifiers": [{"system": "http://hospital.example/mrn", "value": "MRN-1"}],
    })


def _codes(findings):
    return [(item["source"], item["code"]) for item in findings]


def test_valid_builder_bundle_has_no_findings():
    findings = collect_findings(bundle=_valid_bundle(), brief=None, workflow_data={"fhirGenData": {}, "fhirReviewData": {"fhir_review_status": "approved"}})
    assert findings == []


def test_valid_bundle_without_generation_data_has_no_structure_finding():
    assert collect_findings(bundle=_valid_bundle(), brief=None, workflow_data={}) == []


def test_structure_invalid():
    bundle = _valid_bundle()
    bundle["type"] = "collection"
    findings = collect_findings(bundle=bundle, brief=None, workflow_data={"fhirGenData": {}, "fhirReviewData": {"fhir_review_status": "approved"}})
    assert _codes(findings) == [("structure", "invalid")]
    assert findings[0]["severity"] == "blocking"
    assert "transaction" in " ".join(findings[0]["detail"])


def test_structure_empty():
    findings = collect_findings(
        bundle={"resourceType": "Bundle", "type": "transaction", "entry": []},
        brief=None,
        workflow_data={"fhirGenData": {}, "fhirReviewData": {"fhir_review_status": "not-applicable"}},
    )
    assert _codes(findings) == [("structure", "empty")]
    assert findings[0]["severity"] == "blocking"


def test_empty_bundle_with_no_action_reason_is_not_a_structure_finding():
    findings = collect_findings(
        bundle={"resourceType": "Bundle", "type": "transaction", "entry": []},
        brief=_no_action_brief(),
        workflow_data={"fhirGenData": {}, "fhirReviewData": {"fhir_review_status": "not-applicable"}},
    )
    assert ("structure", "empty") not in _codes(findings)


def test_step_failed_one_per_failed_step():
    findings = collect_findings(
        bundle=None,
        brief=None,
        workflow_data={"dmnData": {"error": "decision-engine-unavailable"}, "recData": {"error": "x"}},
    )
    assert _codes(findings) == [("pipeline", "step-failed"), ("pipeline", "step-failed")]
    assert {item["subject"]["step"] for item in findings} == {"dmnData", "recData"}
    assert all(item["severity"] == "blocking" for item in findings)


def test_generation_error():
    findings = collect_findings(
        bundle=_valid_bundle(),
        brief=None,
        workflow_data={"fhirGenData": {"fhir_generation_error": "generation-error"}, "fhirReviewData": {"fhir_review_status": "approved"}},
    )
    assert _codes(findings) == [("pipeline", "generation-error")]


def test_terminology_invalid_and_unverifiable():
    findings = collect_findings(
        bundle=_valid_bundle(),
        brief=None,
        workflow_data={"fhirGenData": {"terminology_issues": [
            {"status": "invalid", "system": "http://example.org/s", "code": "c1"},
            {"status": "unverifiable", "system": "http://example.org/s", "code": "c2"},
            {"status": "unverifiable", "system": "http://example.org/s", "code": "c3"},
        ]}, "fhirReviewData": {"fhir_review_status": "approved"}},
    )
    assert _codes(findings) == [("terminology", "invalid"), ("terminology", "unverifiable")]
    invalid = next(item for item in findings if item["code"] == "invalid")
    assert invalid["subject"] == {"system": "http://example.org/s", "code": "c1"}
    unverifiable = next(item for item in findings if item["code"] == "unverifiable")
    assert unverifiable["detail"] == ["2 code(s) unverifiable"]


def test_finding_ids_are_stable_and_subject_specific():
    first = finding("advisory", "terminology", "invalid", "message", subject={"code": "c1"})
    second = finding("advisory", "terminology", "invalid", "message", subject={"code": "c1"})
    other = finding("advisory", "terminology", "invalid", "message", subject={"code": "c2"})
    assert first["id"] == second["id"]
    assert first["id"] != other["id"]
    assert len(first["id"]) == 16


def test_findings_sorted_blocking_then_advisory():
    findings = collect_findings(
        bundle={"resourceType": "Bundle", "type": "transaction", "entry": []},
        brief=None,
        workflow_data={"fhirGenData": {"terminology_issues": [
            {"status": "invalid", "system": "s", "code": "c"},
        ]}, "fhirReviewData": {"fhir_review_status": "approved"}, "dmnData": {"error": "x"}},
    )
    assert [item["severity"] for item in findings] == ["blocking", "blocking", "advisory"]


def test_brief_unverified_and_status_missing():
    unverified = collect_findings(
        bundle=_valid_bundle(), brief={"automated_review": {"status": "unverified", "reason": "unparseable"}},
        workflow_data={"fhirGenData": {}, "fhirReviewData": {"fhir_review_status": "approved"}},
    )
    assert ("automated-review", "brief-unverified") in _codes(unverified)
    missing = collect_findings(
        bundle=_valid_bundle(), brief={"goals": [{"description": "g"}], "activities": []},
        workflow_data={"fhirGenData": {}, "fhirReviewData": {"fhir_review_status": "approved"}},
    )
    assert ("automated-review", "brief-unverified") in _codes(missing)
    assert missing[0]["detail"] == ["status-missing"]


def test_brief_unresolved_keeps_issue_descriptions():
    findings = collect_findings(
        bundle=_valid_bundle(),
        brief={"automated_review": {"status": "unresolved", "issues": [{"description": "tighten monitoring"}]}},
        workflow_data={"fhirGenData": {}, "fhirReviewData": {"fhir_review_status": "approved"}},
    )
    assert _codes(findings) == [("automated-review", "brief-unresolved")]
    assert findings[0]["detail"] == ["tighten monitoring"]


def test_fhir_review_findings():
    base = {"fhirGenData": {}}
    missing = collect_findings(bundle=_valid_bundle(), brief=None, workflow_data=base)
    assert _codes(missing) == [("automated-review", "fhir-unverified")]
    assert missing[0]["detail"] == ["status-missing"]

    failed = collect_findings(
        bundle=_valid_bundle(), brief=None,
        workflow_data={"fhirGenData": {}, "fhirReviewData": {"error": "llm-error"}},
    )
    assert _codes(failed) == [("automated-review", "fhir-failed")]

    unresolved = collect_findings(
        bundle=_valid_bundle(), brief=None,
        workflow_data={"fhirGenData": {}, "fhirReviewData": {
            "fhir_review_status": "revise",
            "fhir_review_issues": [{"description": "dose unclear"}],
        }},
    )
    assert _codes(unresolved) == [("automated-review", "fhir-unresolved")]
    assert unresolved[0]["detail"] == ["dose unclear"]


def test_no_action_outcome_is_advisory_and_not_a_blocking_empty_bundle():
    findings = collect_findings(
        bundle={"resourceType": "Bundle", "type": "transaction", "entry": []},
        brief=_no_action_brief(),
        workflow_data={"fhirGenData": {}, "fhirReviewData": {"fhir_review_status": "not-applicable"}},
    )
    assert _codes(findings) == [("outcome", "no-action")]
    assert findings[0]["severity"] == "advisory"


def test_no_action_without_a_selection_is_blocking_unresolved():
    findings = collect_findings(
        bundle={"resourceType": "Bundle", "type": "transaction", "entry": []},
        brief={"no_action_reason": "no-applicable-guideline"},
        workflow_data={"fhirGenData": {}, "fhirReviewData": {"fhir_review_status": "not-applicable"}},
    )
    assert _codes(findings) == [("outcome", "applicability-unresolved")]
    assert findings[0]["severity"] == "blocking"


def test_no_action_with_unresolved_applicability_is_blocking():
    brief = _no_action_brief(guideline_selection={
        "applied": [],
        "not_applied": [
            {"cpg_id": "CPG-A", "title": "A", "reason": "no-matching-condition"},
            {"cpg_id": "CPG-B", "title": "B", "reason": "no-applicability-metadata"},
        ],
    })
    findings = collect_findings(
        bundle={"resourceType": "Bundle", "type": "transaction", "entry": []},
        brief=brief,
        workflow_data={"fhirGenData": {}, "fhirReviewData": {"fhir_review_status": "not-applicable"}},
    )
    assert ("outcome", "applicability-unresolved") in _codes(findings)


def test_selection_falls_back_to_workflow_data():
    findings = collect_findings(
        bundle={"resourceType": "Bundle", "type": "transaction", "entry": []},
        brief={"no_action_reason": "no-applicable-guideline"},
        workflow_data={
            "fhirGenData": {},
            "fhirReviewData": {"fhir_review_status": "not-applicable"},
            "guidelineData": {"guideline_selection": {
                "applied": [],
                "not_applied": [
                    {"cpg_id": "CPG-A", "title": "A", "reason": "no-matching-condition"},
                ],
            }},
        },
    )
    assert ("outcome", "no-action") in _codes(findings)


def test_applied_guideline_text_match_is_advisory_with_scope_and_display():
    findings = collect_findings(
        bundle=_valid_bundle(),
        brief={
            "guideline_selection": {
                "applied": [{
                    "cpg_id": "CPG-A",
                    "title": "A",
                    "scope": "Adults (age 18+) with condition X",
                    "match": {"basis": "display-tokens", "display": "Condition X"},
                }],
                "not_applied": [],
            },
        },
        workflow_data={"fhirGenData": {}, "fhirReviewData": {"fhir_review_status": "approved"}},
    )
    text_match = [f for f in findings if (f["source"], f["code"]) == ("guideline", "text-match")]
    assert len(text_match) == 1
    assert text_match[0]["severity"] == "advisory"
    assert text_match[0]["subject"] == {"cpg_id": "CPG-A"}
    assert text_match[0]["detail"] == [
        "Adults (age 18+) with condition X", "Condition X",
    ]


def test_missing_scope_and_exclusion_findings():
    findings = collect_findings(
        bundle=_valid_bundle(),
        brief={
            "guideline_selection": {
                "applied": [],
                "not_applied": [
                    {"cpg_id": "CPG-A", "title": "A", "reason": "no-applicability-metadata"},
                    {
                        "cpg_id": "CPG-B", "title": "B",
                        "reason": "scope-has-exclusions",
                        "scope": "Adults without condition X",
                    },
                ],
            },
        },
        workflow_data={"fhirGenData": {}, "fhirReviewData": {"fhir_review_status": "approved"}},
    )
    assert ("guideline", "no-applicability-metadata") in _codes(findings)
    exclusion = [
        f for f in findings
        if (f["source"], f["code"]) == ("guideline", "scope-has-exclusions")
    ]
    assert exclusion and exclusion[0]["detail"] == ["Adults without condition X"]


def test_decision_evaluation_failure_is_advisory_with_a_status_only_detail():
    findings = collect_findings(
        bundle=_valid_bundle(),
        brief={"dmn_audit_trail": [{
            "model_id": "monitoring-plan",
            "error": "patient value leaked here",
            "error_status": 422,
        }]},
        workflow_data={"fhirGenData": {}, "fhirReviewData": {"fhir_review_status": "approved"}},
    )

    decision = [item for item in findings if item["source"] == "decision"]
    assert _codes(decision) == [("decision", "evaluation-failed")]
    assert decision[0]["severity"] == "advisory"
    assert decision[0]["subject"] == {"model_id": "monitoring-plan"}
    assert decision[0]["detail"] == ["status:422", "evaluation-error"]
    assert "patient value" not in " ".join(decision[0]["detail"])


def test_ambiguous_prior_output_finding_names_model_and_input():
    findings = collect_findings(
        bundle=_valid_bundle(),
        brief={"dmn_audit_trail": [{
            "model_id": "monitoring-plan",
            "input_resolution": {
                "Interval": {"match_basis": None, "degraded": True,
                             "reason": "ambiguous-prior-output"},
                "Dose": {"match_basis": "prior_dmn"},
            },
        }]},
        workflow_data={"fhirGenData": {}, "fhirReviewData": {"fhir_review_status": "approved"}},
    )

    assert _codes(findings) == [("decision-input", "ambiguous-prior-output")]
    assert findings[0]["severity"] == "advisory"
    assert findings[0]["subject"] == {"model_id": "monitoring-plan", "input": "Interval"}


# --- C7: allergy safety findings ---------------------------------------------

def _allergy_brief(**overrides) -> dict:
    brief = {
        "patient_allergies": [
            {"id": "allergy-1", "display": "Penicillin", "criticality": "high",
             "reactions": ["Anaphylaxis"]},
            {"id": "allergy-2", "display": "Codeine", "criticality": "low",
             "reactions": ["Nausea"]},
        ],
        "allergy_assessments": [
            {"allergy_id": "allergy-1", "assessment": "conflict",
             "rationale": "Rationale", "affected_activity_ids": ["act-1"]},
            {"allergy_id": "allergy-2", "assessment": "no-conflict",
             "rationale": "Rationale", "affected_activity_ids": []},
        ],
    }
    brief.update(overrides)
    return brief


def test_missing_allergy_assessment_is_advisory():
    brief = _allergy_brief()
    brief["allergy_assessments"].pop()
    findings = collect_findings(bundle=None, brief=brief, workflow_data={})
    finding_item = next(f for f in findings if f["code"] == "allergy-not-assessed")
    assert finding_item["severity"] == "advisory"
    assert finding_item["source"] == "safety"
    assert finding_item["subject"] == {"allergy_id": "allergy-2"}


def test_conflict_and_uncertain_are_advisory_with_rationale_and_activities():
    brief = _allergy_brief()
    brief["allergy_assessments"][1]["assessment"] = "uncertain"
    findings = collect_findings(bundle=None, brief=brief, workflow_data={})
    conflicts = [f for f in findings if f["code"] == "allergy-conflict"]
    assert len(conflicts) == 2
    assert all(f["severity"] == "advisory" for f in conflicts)
    assert conflicts[0]["detail"] == ["Rationale", "act-1"]
    assert conflicts[1]["detail"] == ["Rationale"]


def test_complete_no_conflict_assessments_have_no_safety_findings():
    brief = _allergy_brief()
    brief["allergy_assessments"][0]["assessment"] = "no-conflict"
    findings = collect_findings(bundle=None, brief=brief, workflow_data={})
    assert [f for f in findings if f["source"] == "safety"] == []


def test_allergy_data_unavailable_is_advisory():
    findings = collect_findings(
        bundle=None,
        brief={},
        workflow_data={"patientData": {"patient_demographics": {
            "allergy_status": "unavailable",
        }}},
    )
    item = next(f for f in findings if f["code"] == "allergy-data-unavailable")
    assert item["severity"] == "advisory"
    assert item["source"] == "safety"


def test_none_recorded_is_not_a_finding():
    findings = collect_findings(
        bundle=None,
        brief={},
        workflow_data={"patientData": {"patient_demographics": {
            "allergy_status": "none-recorded",
        }}},
    )
    assert [f for f in findings if f["source"] == "safety"] == []


def test_a_blocked_write_destination_is_a_blocking_finding():
    findings = collect_findings(
        bundle=_valid_bundle(),
        brief=None,
        workflow_data={"runData": {"writeMode": "blocked"}},
    )
    assert ("destination", "issuer-not-write-target") in _codes(findings)
    item = next(f for f in findings if f["source"] == "destination")
    assert item["severity"] == "blocking"
