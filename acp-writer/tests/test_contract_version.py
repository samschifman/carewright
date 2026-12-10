"""Contract-version refusal at every writer ingestion point (C4 / D11)."""

import hashlib
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from acp_writer import api as api_module
from acp_writer import mcp_proxy, mcp_server
from acp_writer.services.llm_reasoning import app as reasoning_app
from acp_writer.store.embedding import FakeEmbeddingProvider
from cpg_contracts.approvals import canonical_json

FIXTURES = Path(__file__).parent.parent.parent / "shared" / "tests" / "fixtures"


def _sample() -> dict:
    return json.loads((FIXTURES / "sample-recommendations.json").read_text())


@pytest.fixture(params=["monolith", "reasoning"])
def client(request):
    api_module.init_stores(FakeEmbeddingProvider(dimensions=8))
    app = api_module.app if request.param == "monolith" else reasoning_app
    return TestClient(app)


def _metadata(version: str | None) -> dict:
    payload = dict(_sample()["metadata"])
    if version is None:
        payload.pop("contract_version", None)
    else:
        payload["contract_version"] = version
    return payload


def _bundle(version: str | None) -> dict:
    payload = json.loads(json.dumps(_sample()["recommendation_bundle"]))
    if version is None:
        payload.pop("contract_version", None)
    else:
        payload["contract_version"] = version
    return payload


@pytest.mark.parametrize("version", ["1.0", "1.1"])
def test_supported_versions_are_accepted_by_both_apps(client, version):
    r = client.post("/api/v1/guidelines", json=_metadata(version))
    assert r.status_code == 201
    r = client.post("/api/v1/knowledge/recommendations/batch", json=_bundle(version))
    assert r.status_code == 201


def test_unsupported_version_is_refused_and_nothing_is_registered(client):
    metadata = _metadata("2.0")
    metadata["cpg_id"] = "C4-UNSUPPORTED-GUIDELINE"
    r = client.post("/api/v1/guidelines", json=metadata)
    assert r.status_code == 422
    assert r.json() == {
        "error": "unsupported-contract-version", "supported": ["1.0", "1.1"],
    }
    assert api_module._guidelines_store.get("C4-UNSUPPORTED-GUIDELINE") is None

    bundle = _bundle("2.0")
    r = client.post("/api/v1/knowledge/recommendations/batch", json=bundle)
    assert r.status_code == 422
    assert r.json()["error"] == "unsupported-contract-version"
    assert api_module._vector_store.list_all(source_cpg=bundle["source_cpg"]) == []


def test_missing_version_is_refused(client):
    r = client.post("/api/v1/guidelines", json=_metadata(None))
    assert r.status_code == 422
    assert r.json() == {
        "error": "contract-version-required", "supported": ["1.0", "1.1"],
    }
    r = client.post("/api/v1/knowledge/recommendations/batch", json=_bundle(None))
    assert r.status_code == 422
    assert r.json()["error"] == "contract-version-required"


def test_invalid_payload_with_a_supported_version_is_400(client):
    r = client.post(
        "/api/v1/guidelines", json={"contract_version": "1.1", "not": "valid"},
    )
    assert r.status_code == 400
    assert r.json() == {"error": "invalid-payload"}
    r = client.post(
        "/api/v1/knowledge/recommendations/batch",
        json={"contract_version": "1.1", "not": "valid"},
    )
    assert r.status_code == 400
    assert r.json() == {"error": "invalid-payload"}


def test_published_bundle_replaces_search_results_and_digest_together(monkeypatch):
    provider = FakeEmbeddingProvider(dimensions=8)
    api_module.init_stores(provider)
    client = TestClient(reasoning_app, raise_server_exceptions=False)
    batch_path = "/api/v1/knowledge/recommendations/batch"
    digest_path = "/api/v1/knowledge/recommendations/digests"
    bundle = _bundle("1.1")
    cpg_id = bundle["source_cpg"]
    retained, removed = bundle["recommendations"][:2]
    bundle["recommendations"] = [retained, removed]
    replacement = {**bundle, "recommendations": [retained]}
    other_cpg = "another-guideline"
    other_rec = {**retained, "source_cpg": other_cpg, "id": "other-guideline-recommendation"}

    def search(cpg):
        response = client.post(
            "/api/v1/knowledge/search", json={"query": removed["title"], "source_cpg": cpg},
        )
        assert response.status_code == 200
        return {item["recommendation"]["id"] for item in response.json()["results"]}

    def digest(expected_bundle):
        return {
            "source_cpg": cpg_id,
            "count": len(expected_bundle["recommendations"]),
            "digest": hashlib.sha256(canonical_json(expected_bundle)).hexdigest(),
        }

    assert client.post(batch_path, json=bundle).status_code == 201
    assert client.post(batch_path, json={
        **bundle, "source_cpg": other_cpg, "recommendations": [other_rec],
    }).status_code == 201

    def unavailable(_texts):
        raise RuntimeError("embedding unavailable")

    with monkeypatch.context() as failing:
        failing.setattr(provider, "embed", unavailable)
        assert client.post(batch_path, json=replacement).status_code == 500
    assert search(cpg_id) == {retained["id"], removed["id"]}
    assert digest(bundle) in client.get(digest_path).json()

    assert client.post(batch_path, json=replacement).status_code == 201
    assert search(cpg_id) == {retained["id"]}
    assert digest(replacement) in client.get(digest_path).json()

    empty = {**bundle, "recommendations": []}
    assert client.post(batch_path, json=empty).status_code == 201
    assert search(cpg_id) == set()
    assert search(other_cpg) == {other_rec["id"]}
    assert digest(empty) in client.get(digest_path).json()


@pytest.mark.parametrize("module", [mcp_server, mcp_proxy])
def test_mcp_tools_refuse_an_unsupported_version(module):
    with pytest.raises(ValueError) as exc:
        module.register_guideline(_metadata("2.0"))
    assert str(exc.value) == "unsupported-contract-version"
    with pytest.raises(ValueError) as exc:
        module.ingest_recommendation_batch(_bundle("2.0"))
    assert str(exc.value) == "unsupported-contract-version"


@pytest.mark.parametrize("module", [mcp_server, mcp_proxy])
def test_mcp_tools_require_a_version(module):
    with pytest.raises(ValueError) as exc:
        module.register_guideline(_metadata(None))
    assert str(exc.value) == "contract-version-required"
