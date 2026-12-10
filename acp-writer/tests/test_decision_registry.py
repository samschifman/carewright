"""The deploy policy holds at the monolith route, the pod route and both MCP tools."""

import json
import logging

import pytest
from fastapi.testclient import TestClient

from acp_writer import api, decision_registry, mcp_proxy, mcp_server
from acp_writer.services import decision_engine
from acp_writer.services.decision_engine import app as decision_engine_app

api_client = TestClient(api.app)
pod_client = TestClient(decision_engine_app)

VALID = {"valid": True, "messages": []}
DMN = (
    '<?xml version="1.0"?>'
    '<definitions xmlns="https://www.omg.org/spec/DMN/20211108/MODEL/"'
    ' id="root-id" name="Some Display Name" namespace="urn:test:root">'
    '<decision id="d" name="Decision"><variable name="Decision" typeRef="string"/>'
    '<literalExpression><text>"ok"</text></literalExpression></decision>'
    "</definitions>"
)
CHANGED_DMN = DMN.replace('"ok"', '"changed"')


@pytest.fixture(autouse=True)
def registry(monkeypatch):
    models: dict = {}
    monkeypatch.setattr(api, "_dynamic_models", models)
    monkeypatch.setattr(decision_engine, "_dynamic_models", models)
    monkeypatch.setattr(mcp_server, "_dynamic_models", models)
    monkeypatch.setattr(mcp_proxy, "_dynamic_models", models)
    monkeypatch.setattr(api, "_validate_dmn_with_engine", lambda _xml: VALID)
    monkeypatch.setattr(
        decision_engine, "_validate_dmn_with_engine", lambda _xml: VALID)
    monkeypatch.setattr(decision_registry, "ALLOW_UNVALIDATED_DMN", False)
    return models


def deploy(client, query="source_cpg=CPG-A", body=DMN):
    return client.post(f"/api/v1/decisions/models?{query}", content=body)


class TestBothApps:
    @pytest.mark.parametrize("client,module", [
        (api_client, "acp_writer.api"),
        (pod_client, "acp_writer.services.decision_engine"),
    ])
    def test_engine_unavailable_is_503_and_stores_nothing(
            self, client, module, registry, monkeypatch):
        monkeypatch.setattr(f"{module}._validate_dmn_with_engine", lambda _xml: None)

        response = deploy(client)

        assert response.status_code == 503
        assert response.json() == {"error": "decision-engine-unavailable"}
        assert registry == {}

    @pytest.mark.parametrize("client", [api_client, pod_client])
    def test_flag_allows_unvalidated_storage_and_records_it(
            self, client, registry, monkeypatch):
        monkeypatch.setattr(decision_registry, "ALLOW_UNVALIDATED_DMN", True)
        monkeypatch.setattr(api, "_validate_dmn_with_engine", lambda _xml: None)
        monkeypatch.setattr(
            decision_engine, "_validate_dmn_with_engine", lambda _xml: None)

        response = deploy(client)

        assert response.status_code == 201
        assert response.json()["engine_validated"] is False
        assert registry["root-id"]["engine_validated"] is False
        listed = client.get("/api/v1/decisions/models").json()
        assert listed[0]["engine_validated"] is False
        assert listed[0]["content_digest"] == response.json()["content_digest"]

    @pytest.mark.parametrize("client", [api_client, pod_client])
    def test_missing_source_cpg_is_refused(self, client, registry):
        response = client.post("/api/v1/decisions/models", content=DMN)

        assert response.status_code == 400
        assert response.json() == {"error": "source-cpg-required"}
        assert registry == {}

    @pytest.mark.parametrize("client", [api_client, pod_client])
    def test_malformed_xml_is_400(self, client, registry):
        response = deploy(client, body="not xml")

        assert response.status_code == 400
        assert response.json() == {"error": "invalid-dmn"}
        assert registry == {}

    @pytest.mark.parametrize("client", [api_client, pod_client])
    def test_validate_only_needs_no_owner_and_stores_nothing(self, client, registry):
        response = client.post("/api/v1/decisions/models?validate_only=true", content=DMN)

        assert response.status_code == 200
        assert response.json() == VALID
        assert registry == {}

    @pytest.mark.parametrize("client", [api_client, pod_client])
    @pytest.mark.parametrize("bypass_enabled", [False, True])
    def test_validate_only_reports_unavailable_engine(self, client, registry, monkeypatch, bypass_enabled):
        module = "acp_writer.api" if client is api_client else "acp_writer.services.decision_engine"
        monkeypatch.setattr(f"{module}._validate_dmn_with_engine", lambda _xml: None)
        monkeypatch.setattr(decision_registry, "ALLOW_UNVALIDATED_DMN", bypass_enabled)

        response = client.post("/api/v1/decisions/models?validate_only=true", content=DMN)

        assert response.status_code == 503
        assert response.json() == {"error": "decision-engine-unavailable"}
        assert registry == {}


class TestIdentityAndCollision:
    def test_identity_is_the_dmn_root_id_not_the_name_slug(self, registry):
        response = deploy(api_client)

        assert response.status_code == 201
        assert response.json()["id"] == "root-id"
        assert response.json()["name"] == "Some Display Name"

    def test_identity_falls_back_to_name_slug_when_the_root_id_is_not_safe(self, registry):
        dmn = DMN.replace('id="root-id"', 'id="Not A Safe Id"')

        response = deploy(api_client, body=dmn)

        assert response.status_code == 201
        assert response.json()["id"] == "some-display-name"

    def test_same_guideline_redeploy_replaces(self, registry):
        assert deploy(api_client).status_code == 201

        second = deploy(api_client, body=CHANGED_DMN)

        assert second.status_code == 201
        assert list(registry) == ["root-id"]

    def test_other_guideline_collides_then_replace_moves_ownership(self, registry):
        assert deploy(api_client, "source_cpg=CPG-A").status_code == 201

        collision = deploy(api_client, "source_cpg=CPG-B")

        assert collision.status_code == 409
        assert collision.json() == {
            "error": "decision-model-id-collision",
            "model_id": "root-id",
        }
        assert registry["root-id"]["summary"].source_cpg == "CPG-A"

        replaced = deploy(api_client, "source_cpg=CPG-B&replace=true")

        assert replaced.status_code == 201
        assert registry["root-id"]["summary"].source_cpg == "CPG-B"

    def test_expected_id_mismatch_is_422_and_stores_nothing(self, registry):
        response = deploy(api_client, "source_cpg=CPG-A&expected_id=another-id")

        assert response.status_code == 422
        assert response.json() == {"error": "decision-model-id-mismatch"}
        assert registry == {}

    def test_expected_id_match_is_accepted(self, registry):
        response = deploy(api_client, "source_cpg=CPG-A&expected_id=root-id")

        assert response.status_code == 201
        assert response.json()["id"] == "root-id"

    def test_content_digest_tracks_the_stored_xml(self, registry):
        first = deploy(api_client).json()["content_digest"]
        second = deploy(api_client, body=CHANGED_DMN).json()["content_digest"]

        assert first != second
        assert registry["root-id"]["content_digest"] == second


class TestMcpTools:
    @pytest.mark.parametrize("tool", [mcp_server.deploy_decision_model,
                                      mcp_proxy.deploy_decision_model])
    def test_tool_requires_source_cpg(self, tool, registry):
        result = json.loads(tool(DMN))

        assert result == {"error": "source-cpg-required"}
        assert registry == {}

    @pytest.mark.parametrize("tool", [mcp_server.deploy_decision_model,
                                      mcp_proxy.deploy_decision_model])
    def test_tool_refuses_a_cross_guideline_collision(self, tool, registry):
        first = json.loads(tool(DMN, source_cpg="CPG-A"))
        assert first["id"] == "root-id"

        collision = json.loads(tool(DMN, source_cpg="CPG-B"))

        assert collision == {
            "error": "decision-model-id-collision",
            "model_id": "root-id",
        }
        assert registry["root-id"]["summary"].source_cpg == "CPG-A"

    @pytest.mark.parametrize("tool", [mcp_server.deploy_decision_model,
                                      mcp_proxy.deploy_decision_model])
    def test_tool_stores_nothing_when_the_engine_is_unavailable(
            self, tool, registry, monkeypatch):
        monkeypatch.setattr(api, "_validate_dmn_with_engine", lambda _xml: None)

        result = json.loads(tool(DMN, source_cpg="CPG-A"))

        assert result == {"error": "decision-engine-unavailable"}
        assert registry == {}


def test_engine_policy_is_logged_when_the_flag_is_set(caplog, monkeypatch):
    monkeypatch.setattr(decision_registry, "ALLOW_UNVALIDATED_DMN", True)

    with caplog.at_level(logging.WARNING):
        decision_registry.log_engine_policy(logging.getLogger("policy-test"))

    assert "ACP_ALLOW_UNVALIDATED_DMN" in caplog.text
