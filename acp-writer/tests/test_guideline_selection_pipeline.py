"""C6: guideline selection end-to-end through the monolith graph.

Runs the real pipeline (condition scanner → resolver → retriever → composer)
with the two shared fixture guidelines plus a decoy and an unscoped guideline
registered, over ``mock-EHR/data/patient-bundle-comprehensive.json``.
"""

import json
from pathlib import Path
from unittest.mock import patch

import pytest

import acp_writer.api as api_module
from acp_writer.review_findings import collect_findings
from acp_writer.store.embedding import FakeEmbeddingProvider
from cpg_contracts import CPGMetadata, RecommendationBundle
from tests.pipeline_helpers import build_pipeline
from tests.test_revision_flow import APPROVE, ScriptedLLM, _analyst_json

PROJECT_ROOT = Path(__file__).parent.parent.parent
DATA_DIR = PROJECT_ROOT / "mock-EHR" / "data"
GUIDELINE_FIXTURES = Path(__file__).parent / "fixtures" / "guidelines"

HTN_CPG = "SYN-HTN-2026-001"
DM2_CPG = "SYN-DM2-2026-001"
DECOY_CPG = "SYN-DECOY-2026-001"
NOSCOPE_CPG = "SYN-NOSCOPE-2026-001"
EXCLUSION_CPG = "SYN-EXCLUSION-2026-001"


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


def _fixture_metadata(name: str) -> CPGMetadata:
    return CPGMetadata.model_validate(
        json.loads((GUIDELINE_FIXTURES / name).read_text())
    )


def _ingest_recommendations() -> None:
    for path in (
        PROJECT_ROOT / "shared" / "tests" / "fixtures" / "sample-recommendations.json",
        PROJECT_ROOT / "tests" / "integration" / "fixtures" / "diabetes-cpg.json",
    ):
        data = json.loads(path.read_text())
        bundle = RecommendationBundle.model_validate(data["recommendation_bundle"])
        api_module._vector_store.add_batch(bundle.recommendations)


EMPTY_BRIEF = json.dumps({
    "patient_reference": "Patient/comprehensive",
    "applicable_cpgs": [],
    "dmn_audit_trail": [],
    "goals": [],
    "activities": [],
    "conflicts": [],
    "review_status": "pending",
})


@pytest.fixture(autouse=True)
def reset_stores():
    api_module._dynamic_models.clear()
    api_module.init_stores(FakeEmbeddingProvider(dimensions=8))
    yield
    api_module._dynamic_models.clear()
    api_module.init_stores(FakeEmbeddingProvider(dimensions=8))


def _run(bundle):
    composer = ScriptedLLM(EMPTY_BRIEF)
    reviewer = ScriptedLLM(APPROVE)
    analyst = ScriptedLLM(_analyst_json([]))
    with patch("acp_writer.nodes.plan_composer.get_llm", return_value=composer), \
         patch("acp_writer.nodes.brief_reviewer.get_llm", return_value=reviewer), \
         patch("acp_writer.nodes.conflict_analyst.get_llm", return_value=analyst), \
         patch("acp_writer.nodes.fhir_semantic_reviewer.get_llm",
               return_value=ScriptedLLM(APPROVE)):
        compiled = build_pipeline().compile()
        return compiled.invoke({"ips_bundle": bundle})


def test_pipeline_records_selection_and_reports_unscoped_guideline():
    """Exit test: fixture run for guideline selection."""
    api_module._guidelines_store.register(_htn_metadata())
    api_module._guidelines_store.register(_dm2_metadata())
    api_module._guidelines_store.register(_fixture_metadata("decoy-metadata.json"))
    api_module._guidelines_store.register(_fixture_metadata("no-scope-metadata.json"))
    _ingest_recommendations()

    bundle = json.loads((DATA_DIR / "patient-bundle-comprehensive.json").read_text())
    result = _run(bundle)
    brief = result["planning_brief"]

    selection = brief["guideline_selection"]
    applied = {entry["cpg_id"] for entry in selection["applied"]}
    assert applied == {HTN_CPG, DM2_CPG}
    reasons = {
        entry["cpg_id"]: entry["reason"] for entry in selection["not_applied"]
    }
    assert reasons[DECOY_CPG] == "no-matching-condition"
    assert reasons[NOSCOPE_CPG] == "no-applicability-metadata"

    findings = collect_findings(
        bundle=result.get("fhir_bundle"), brief=brief, workflow_data={},
    )
    codes = {(f["source"], f["code"]) for f in findings}
    assert ("guideline", "no-applicability-metadata") in codes
    assert ("guideline", "text-match") in codes
    text_match_subject = {
        f["subject"]["cpg_id"] for f in findings
        if f["code"] == "text-match"
    }
    assert text_match_subject == {HTN_CPG, DM2_CPG}

    # Every applied guideline records where its match came from.
    for entry in selection["applied"]:
        assert entry["match"]["basis"] == "display-tokens"
        assert entry["match"]["display"]
    # The decoy is absent from the applied list and the addressed conditions.
    assert DECOY_CPG not in applied
    assert all(
        condition["display"] != "Essential tremor"
        for condition in brief["addressed_conditions"]
    )


def test_patient_with_no_matching_condition_yields_no_action():
    api_module._guidelines_store.register(_htn_metadata())
    api_module._guidelines_store.register(_dm2_metadata())
    _ingest_recommendations()

    bundle = json.loads(
        (DATA_DIR / "synthea" /
         "Bette450_Karry11_Mayert710_7eab891f-79f0-d62d-1997-4c9f1a68fb7c.json").read_text()
    )
    result = _run(bundle)

    brief = result["planning_brief"]
    assert result["recommendations"] == []
    assert brief["no_action_reason"] == "no-applicable-guideline"
    assert brief["guideline_selection"]["applied"] == []
    assert {
        entry["reason"] for entry in brief["guideline_selection"]["not_applied"]
    } == {"no-matching-condition"}

    findings = collect_findings(
        bundle=result.get("fhir_bundle"), brief=brief,
        workflow_data={"fhirGenData": {}},
    )
    assert ("outcome", "no-action") in {(f["source"], f["code"]) for f in findings}
    assert all(f["severity"] == "advisory" for f in findings
               if f["code"] in ("no-action", "text-match"))


def test_exclusion_guideline_is_not_applied_and_reported():
    api_module._guidelines_store.register(_fixture_metadata("exclusion-metadata.json"))
    bundle = json.loads(
        (DATA_DIR / "patient-bundle-medication.json").read_text()
    )
    result = _run(bundle)

    brief = result["planning_brief"]
    assert brief["guideline_selection"]["applied"] == []
    assert brief["guideline_selection"]["not_applied"][0]["reason"] == (
        "scope-has-exclusions"
    )
    findings = collect_findings(bundle=result.get("fhir_bundle"), brief=brief,
                                workflow_data={})
    scope_finding = next(
        f for f in findings if f["code"] == "scope-has-exclusions"
    )
    assert scope_finding["detail"] == ["Adults without essential hypertension"]
