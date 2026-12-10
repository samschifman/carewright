"""The split FHIR-review route escalates unreadable responses, never approves."""
from unittest.mock import MagicMock

from acp_writer.nodes import fhir_semantic_reviewer as reviewer_mod
from acp_writer.services import llm_reasoning
from fastapi.testclient import TestClient

BUNDLE = {"resourceType": "Bundle", "type": "transaction", "entry": [
    {"fullUrl": "urn:uuid:00000000-0000-4000-8000-000000000001",
     "resource": {"resourceType": "CarePlan", "id": "cp", "status": "draft", "intent": "plan",
                  "subject": {"reference": "Patient/p1"}},
     "request": {"method": "POST", "url": "CarePlan"}},
]}


def test_review_fhir_unreadable_response_is_unverified(monkeypatch):
    llm = MagicMock()
    response = MagicMock()
    response.content = "This bundle looks clinically sound."
    llm.invoke.return_value = response
    monkeypatch.setattr(reviewer_mod, "get_llm", lambda _state: llm)
    client = TestClient(llm_reasoning.app)
    result = client.post("/api/v1/review-fhir", json={
        "fhir_bundle": BUNDLE, "terminology_issues": [], "syntax_errors": [], "fhir_review_count": 0,
    })
    assert result.status_code == 200
    body = result.json()
    assert body["fhir_review_status"] == "unverified"
    assert body["fhir_review_reason"] == "unparseable"
    assert body["fhir_review_feedback"] == ""
    assert llm.invoke.call_count == 3
