"""Destination facts confirmed against a real Medplum 5.1.27.

The ``network`` tests run only when ``ACP_TEST_FHIR_URL``, ``ACP_TEST_FHIR_CLIENT_ID``
and ``ACP_TEST_FHIR_CLIENT_SECRET`` name a throwaway instance (optionally with
``ACP_TEST_FHIR_TOKEN`` for a pre-issued bearer token). They are the release
plan's Medplum evidence; the in-process fake does not replace them.

Recorded on 2026-11-24 against the isolated Track B instance (5.1.27):
``Patient/{id}/$summary`` includes Condition and AllergyIntolerance resources;
a transaction-response carries one relative ``location`` per request entry in
request order, without ``/_history``; Medplum accepts a transaction whose
literal reference names a resource that does not exist; a destination-mode
bundle for the loaded patient read back ``verified``; a verifier
``Practitioner/...`` that does not exist read back ``failed`` at ``agent.who``.
"""

import json
import os
from pathlib import Path

import pytest
import requests

from acp_writer.nodes.fhir_server_writer import _parse_server_ids
from acp_writer.planning_brief import ActivityType, PlanActivity, PlanningBrief
from acp_writer.services.reviewer import ReviewerContext
from acp_writer.services.write_verification import verify_written_references
from acp_writer.validators.fhir_bundle_builder import build_fhir_bundle
from acp_writer.services.ai_transparency import apply_approval_transition

FIXTURE = Path(__file__).parent / "fixtures" / "medplum" / "transaction-response.json"


def _bundle(full_urls: list[str]) -> dict:
    return {
        "resourceType": "Bundle",
        "type": "transaction",
        "entry": [
            {"fullUrl": full_url, "resource": {"resourceType": "Patient"}}
            for full_url in full_urls
        ],
    }


def test_the_sanitised_medplum_response_maps_every_entry():
    response = json.loads(FIXTURE.read_text())
    full_urls = [
        "urn:uuid:patient", "urn:uuid:request", "urn:uuid:careplan",
        "urn:uuid:device", "urn:uuid:provenance",
    ]
    ids = _parse_server_ids(_bundle(full_urls), response)
    assert ids == {
        "urn:uuid:patient": "Patient/synthetic-patient",
        "urn:uuid:request": "ServiceRequest/synthetic-request-1",
        "urn:uuid:careplan": "CarePlan/synthetic-careplan-1",
        "urn:uuid:device": "Device/synthetic-device-1",
        "urn:uuid:provenance": "Provenance/synthetic-provenance-1",
    }


def test_a_response_with_a_different_entry_count_is_refused():
    response = json.loads(FIXTURE.read_text())
    assert _parse_server_ids(_bundle(["urn:uuid:patient"]), response) is None


BASE_URL = os.environ.get("ACP_TEST_FHIR_URL", "").rstrip("/")
CLIENT_ID = os.environ.get("ACP_TEST_FHIR_CLIENT_ID", "")
CLIENT_SECRET = os.environ.get("ACP_TEST_FHIR_CLIENT_SECRET", "")



def _skip_without_target():
    if not (BASE_URL and CLIENT_ID and CLIENT_SECRET):
        pytest.skip("ACP_TEST_FHIR_URL/ACP_TEST_FHIR_CLIENT_ID/ACP_TEST_FHIR_CLIENT_SECRET are not set")


def _token() -> str:
    _skip_without_target()
    header = os.environ.get("ACP_TEST_FHIR_TOKEN")
    if header:
        return header
    response = requests.post(
        f"{BASE_URL}/oauth2/token",
        data={"grant_type": "client_credentials"},
        auth=(CLIENT_ID, CLIENT_SECRET),
        timeout=30,
    )
    if response.status_code != 200:
        pytest.skip("the configured test client could not obtain a token")
    return response.json()["access_token"]


def _headers(token: str, content: bool = False) -> dict:
    headers = {"Authorization": f"Bearer {token}"}
    if content:
        headers["Content-Type"] = "application/fhir+json"
    return headers


def _patient(token: str) -> dict:
    response = requests.get(
        f"{BASE_URL}/Patient", headers=_headers(token), params={"_count": 1}, timeout=30,
    )
    response.raise_for_status()
    entries = response.json().get("entry") or []
    if not entries:
        pytest.skip("the target instance has no synthetic patient loaded")
    return entries[0]["resource"]


def _brief(patient_id: str) -> PlanningBrief:
    return PlanningBrief(
        patient_reference=f"Patient/{patient_id}",
        applicable_cpgs=["SYNTHETIC-MEDPLUM"],
        goals=[],
        activities=[PlanActivity(
            type=ActivityType.MONITORING,
            description="Synthetic destination probe",
            source_cpg="SYNTHETIC-MEDPLUM",
        )],
    )


def _demographics(patient: dict) -> dict:
    return {
        "id": patient["id"],
        "reference": f"Patient/{patient['id']}",
        "name": "Synthetic Patient",
        "identifiers": patient.get("identifier") or [],
    }


@pytest.mark.network
def test_a_builder_transaction_response_maps_every_entry_on_medplum():
    token = _token()
    patient = _patient(token)
    bundle = build_fhir_bundle(
        _brief(patient["id"]),
        patient_demographics=_demographics(patient),
        careplan_id="medplum-standalone-shape",
    )
    response = requests.post(
        f"{BASE_URL}", headers=_headers(token, True), json=bundle, timeout=60,
    )
    assert response.status_code in {200, 201}, response.status_code
    body = response.json()
    assert body.get("type") == "transaction-response"
    ids = _parse_server_ids(bundle, body)
    assert ids is not None
    assert set(ids) == {entry["fullUrl"] for entry in bundle["entry"]}
    assert all(not value.startswith("http") for value in ids.values())


@pytest.mark.network
def test_a_destination_bundle_reads_back_verified_on_medplum():
    token = _token()
    patient = _patient(token)
    bundle = build_fhir_bundle(
        _brief(patient["id"]),
        patient_demographics=_demographics(patient),
        careplan_id="medplum-destination",
        patient_in_destination=True,
    )
    assert not any(
        (entry.get("resource") or {}).get("resourceType") == "Patient"
        for entry in bundle["entry"]
    )
    response = requests.post(
        f"{BASE_URL}", headers=_headers(token, True), json=bundle, timeout=60,
    )
    assert response.status_code in {200, 201}, response.status_code
    ids = _parse_server_ids(bundle, response.json())
    assert ids is not None
    result = verify_written_references(
        bundle, ids, base_url=BASE_URL, headers=_headers(token),
    )
    assert result["status"] == "verified", result["unresolved"]


@pytest.mark.network
def test_a_missing_verifier_is_reported_failed_by_medplum_readback():
    token = _token()
    patient = _patient(token)
    bundle = build_fhir_bundle(
        _brief(patient["id"]),
        patient_demographics=_demographics(patient),
        careplan_id="medplum-missing-verifier",
        patient_in_destination=True,
    )
    apply_approval_transition(
        bundle,
        ReviewerContext(display="Synthetic Missing Reviewer", reference="Practitioner/medplum-missing"),
    )
    response = requests.post(
        f"{BASE_URL}", headers=_headers(token, True), json=bundle, timeout=60,
    )
    assert response.status_code in {200, 201}, response.status_code
    ids = _parse_server_ids(bundle, response.json())
    assert ids is not None
    result = verify_written_references(
        bundle, ids, base_url=BASE_URL, headers=_headers(token),
    )
    assert result["status"] == "failed"
    assert any(
        item["path"] == "agent.who"
        and item["reference"] == "Practitioner/medplum-missing"
        for item in result["unresolved"]
    )
