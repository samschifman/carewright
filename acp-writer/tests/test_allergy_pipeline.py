"""C7: allergies reach the composer, the brief and run detail (fixture run)."""

import json
from pathlib import Path
from unittest.mock import patch

import pytest

import acp_writer.api as api_module
from acp_writer.review_findings import collect_findings
from acp_writer.services.artifact_resolver import enrich_run_detail
from acp_writer.store.embedding import FakeEmbeddingProvider
from cpg_contracts import CPGMetadata, RecommendationBundle
from tests.pipeline_helpers import build_pipeline
from tests.test_revision_flow import APPROVE, ScriptedLLM, _analyst_json

PROJECT_ROOT = Path(__file__).parent.parent.parent
DATA_DIR = PROJECT_ROOT / "mock-EHR" / "data"
HTN_CPG = "SYN-HTN-2026-001"
DM2_CPG = "SYN-DM2-2026-001"
# A retrieved recommendation id from the HTN fixture bundle (uuid-shaped).
HTN_REC = "a125021d-bb89-4288-96c8-519608f5e208"


def _htn_metadata() -> CPGMetadata:
    data = json.loads(
        (PROJECT_ROOT / "shared" / "tests" / "fixtures" /
         "sample-recommendations.json").read_text()
    )
    return CPGMetadata.model_validate(data["metadata"])


def _dm2_metadata() -> CPGMetadata:
    data = json.loads(
        (PROJECT_ROOT / "tests" / "integration" / "fixtures" /
         "diabetes-cpg.json").read_text()
    )
    return CPGMetadata.model_validate(data["metadata"])


def _ingest_recommendations() -> None:
    for path in (
        PROJECT_ROOT / "shared" / "tests" / "fixtures" / "sample-recommendations.json",
        PROJECT_ROOT / "tests" / "integration" / "fixtures" / "diabetes-cpg.json",
    ):
        data = json.loads(path.read_text())
        bundle = RecommendationBundle.model_validate(data["recommendation_bundle"])
        api_module._vector_store.add_batch(bundle.recommendations)


def _brief(assessments: list[dict], rec_id: str = HTN_REC) -> str:
    return json.dumps({
        "patient_reference": "Patient/comprehensive",
        "applicable_cpgs": [HTN_CPG, DM2_CPG],
        "dmn_audit_trail": [],
        "goals": [{
            "description": "Reach the source-defined target",
            "target_measure_code": {"system": "http://loinc.org", "code": "8480-6"},
            "target_value": {"high": 140, "unit": "mmHg"},
            "source_cpg": HTN_CPG,
            "source_recommendation_id": rec_id,
        }],
        "activities": [{
            "id": "act-1",
            "type": "lifestyle",
            "description": "Source-defined lifestyle activity",
            "source_cpg": HTN_CPG,
            "source_recommendation_id": rec_id,
        }],
        "conflicts": [],
        "allergy_assessments": assessments,
        "review_status": "pending",
    })


COMPLETE = [
    {"allergy_id": "allergy-1", "assessment": "conflict",
     "rationale": "Rationale A", "affected_activity_ids": ["act-1"]},
    {"allergy_id": "allergy-2", "assessment": "no-conflict",
     "rationale": "Rationale B", "affected_activity_ids": []},
]
INCOMPLETE = [COMPLETE[0]]


@pytest.fixture(autouse=True)
def reset_stores():
    api_module._dynamic_models.clear()
    api_module.init_stores(FakeEmbeddingProvider(dimensions=8))
    yield
    api_module._dynamic_models.clear()
    api_module.init_stores(FakeEmbeddingProvider(dimensions=8))


def _run(bundle, *briefs):
    composer = ScriptedLLM(*briefs)
    reviewer = ScriptedLLM(APPROVE)
    analyst = ScriptedLLM(_analyst_json([]))
    with patch("acp_writer.nodes.plan_composer.get_llm", return_value=composer), \
         patch("acp_writer.nodes.brief_reviewer.get_llm", return_value=reviewer), \
         patch("acp_writer.nodes.conflict_analyst.get_llm", return_value=analyst), \
         patch("acp_writer.nodes.fhir_semantic_reviewer.get_llm",
               return_value=ScriptedLLM(APPROVE)):
        result = build_pipeline().compile().invoke({"ips_bundle": bundle})
    return result, composer


def _workflow_data(result: dict, scanned: dict) -> dict:
    return {
        "patientData": {
            "patient_reference": result["patient_reference"],
            "patient_demographics": result["patient_demographics"],
            "condition_codes": scanned["condition_codes"],
            "medication_codes": scanned["medication_codes"],
            "allergy_codes": scanned["allergy_codes"],
        },
        "composerData": {"planning_brief": result["planning_brief"]},
        "fhirGenData": {
            "fhir_bundle": result.get("fhir_bundle"),
            "fhir_review_status": "approved",
        },
    }


def test_fixture_run_assesses_every_allergy_and_shows_it_in_run_detail():
    """Exit test: fixture run for allergies."""
    api_module._guidelines_store.register(_htn_metadata())
    api_module._guidelines_store.register(_dm2_metadata())
    _ingest_recommendations()
    bundle = json.loads(
        (DATA_DIR / "patient-bundle-comprehensive.json").read_text()
    )

    result, composer = _run(bundle, _brief(INCOMPLETE), _brief(COMPLETE))

    # The incomplete draft was sent back once, then the complete one accepted.
    assert len(composer.calls) == 2
    assert "no assessment" in composer.user_prompt(1)

    brief = result["planning_brief"]
    assert [a["display"] for a in brief["patient_allergies"]] == [
        "Penicillin", "Codeine",
    ]
    assert brief["patient_allergies"][0]["criticality"] == "high"
    assert brief["patient_allergies"][0]["reactions"] == ["Anaphylaxis"]
    assert [a["allergy_id"] for a in brief["allergy_assessments"]] == [
        "allergy-1", "allergy-2",
    ]
    assert "allergy_gaps" not in (brief.get("automated_review") or {})

    from acp_writer.nodes.condition_scanner import condition_scanner
    scanned = condition_scanner({"ips_bundle": bundle})
    detail = enrich_run_detail(
        {"workflowData": _workflow_data(result, scanned)}, None, None,
    )
    assert [a["display"] for a in detail["patient"]["allergies"]] == [
        "Penicillin", "Codeine",
    ]
    assert detail["patient"]["allergyStatus"] == "recorded"
    safety = detail["carePlan"]["safetyReview"]["allergies"]
    assert [entry["assessment"] for entry in safety] == ["conflict", "no-conflict"]
    assert safety[0]["rationale"] == "Rationale A"
    assert safety[0]["affectedActivityIds"] == ["act-1"]

    findings = collect_findings(
        bundle=result.get("fhir_bundle"), brief=brief,
        workflow_data=_workflow_data(result, scanned),
    )
    codes = {f["code"] for f in findings}
    assert "allergy-not-assessed" not in codes
    assert "allergy-conflict" in codes


def test_a_brief_that_never_assesses_is_flagged_with_an_advisory_finding():
    api_module._guidelines_store.register(_htn_metadata())
    api_module._guidelines_store.register(_dm2_metadata())
    _ingest_recommendations()
    bundle = json.loads(
        (DATA_DIR / "patient-bundle-comprehensive.json").read_text()
    )

    result, _ = _run(bundle, _brief(INCOMPLETE))

    brief = result["planning_brief"]
    assert brief["review_status"] == "flagged"
    assert brief["automated_review"]["allergy_gaps"] == ["allergy-2"]
    findings = collect_findings(bundle=None, brief=brief, workflow_data={})
    missing = [f for f in findings if f["code"] == "allergy-not-assessed"]
    assert len(missing) == 1
    assert missing[0]["severity"] == "advisory"
    assert missing[0]["subject"] == {"allergy_id": "allergy-2"}


def test_enforcement_retry_keeps_complete_assessments():
    from tests.test_revision_flow import (
        ANALYST_RESOLVED,
        ANALYST_STILL_DETECTED,
        REVISION_PAYLOAD,
        _run_pipeline,
    )

    payload = dict(REVISION_PAYLOAD)
    payload["allergy_codes"] = [
        {"id": "allergy-1", "display": "Penicillin", "criticality": "high",
         "reactions": ["Anaphylaxis"]},
        {"id": "allergy-2", "display": "Codeine", "criticality": "low",
         "reactions": ["Nausea"]},
    ]
    composer = ScriptedLLM(_brief(COMPLETE, "htn-rec-001"), _brief(COMPLETE, "htn-rec-001"))
    reviewer = ScriptedLLM(APPROVE)
    analyst = ScriptedLLM(ANALYST_STILL_DETECTED, ANALYST_RESOLVED)

    result = _run_pipeline(payload, composer, reviewer, analyst)

    brief = result["planning_brief"]
    assert brief["automated_review"]["reason"] == "recomposed-after-review"
    assert [a["allergy_id"] for a in brief["allergy_assessments"]] == [
        "allergy-1", "allergy-2",
    ]
    assert "allergy_gaps" not in brief["automated_review"]
    findings = collect_findings(bundle=None, brief=brief, workflow_data={})
    assert not [f for f in findings if f["code"] == "allergy-not-assessed"]
