"""D13 expected-selection matrix over every repository patient fixture (C6)."""

import json
from pathlib import Path

import pytest

from acp_writer import api
from acp_writer.nodes.condition_scanner import condition_scanner
from acp_writer.nodes.guideline_resolver import guideline_resolver
from acp_writer.store.embedding import FakeEmbeddingProvider
from cpg_contracts import CPGMetadata

PROJECT_ROOT = Path(__file__).parent.parent.parent
DATA_DIR = PROJECT_ROOT / "mock-EHR" / "data"
HTN_CPG = "SYN-HTN-2026-001"
DM2_CPG = "SYN-DM2-2026-001"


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


@pytest.fixture(autouse=True)
def registered_guidelines():
    api.init_stores(FakeEmbeddingProvider(dimensions=8))
    api._guidelines_store.register(_htn_metadata())
    api._guidelines_store.register(_dm2_metadata())
    yield
    api.init_stores(FakeEmbeddingProvider(dimensions=8))


EXPECTED = [
    ("patient-bundle-comprehensive.json", {HTN_CPG, DM2_CPG}),
    ("patient-bundle-medication.json", {HTN_CPG, DM2_CPG}),
    ("patient-bundle-lifestyle.json", {HTN_CPG}),
    ("synthea/Lenard338_Bernier607_30344ea4-c7f8-bf0c-6a17-6a8ba622a49e.json", {HTN_CPG}),
    ("synthea/Terrence276_Ankunding277_181b3945-b1a7-546e-1367-bbe9d0e5f0aa.json", {DM2_CPG}),
    ("synthea/Bette450_Karry11_Mayert710_7eab891f-79f0-d62d-1997-4c9f1a68fb7c.json", set()),
    ("synthea/Eduardo902_Reyna401_4d81266f-2fa3-d8c9-d2c2-00946251b0d3.json", set()),
    ("synthea/Kizzy275_Nery414_Bins636_b1d3bab6-c24b-57ba-fa38-9fb469fa3582.json", set()),
    ("synthea/Rod343_Gutmann970_9e52fa14-bc64-5a05-fe56-50d140b275e3.json", set()),
]


@pytest.mark.parametrize(("relative_path", "expected"), EXPECTED)
def test_expected_guideline_selection(relative_path, expected):
    bundle = json.loads((DATA_DIR / relative_path).read_text())
    scanned = condition_scanner({"ips_bundle": bundle})
    result = guideline_resolver(
        {"condition_codes": scanned["condition_codes"]},
        guidelines_store=api._guidelines_store,
        decision_models_provider=lambda: [],
    )

    applied = {
        entry["cpg_id"] for entry in result["guideline_selection"]["applied"]
    }
    assert applied == expected
    assert all(
        entry["reason"] == "no-matching-condition"
        for entry in result["guideline_selection"]["not_applied"]
    )
