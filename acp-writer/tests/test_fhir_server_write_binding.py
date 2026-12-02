"""No write entry point may trust a token alone or an unsigned object."""
import copy
import importlib
import json
from unittest.mock import Mock

import pytest
from acp_writer.services.reviewer import default_reviewer
from cpg_contracts.approvals import artifact_revision, sign_record
from fastapi.testclient import TestClient

from tests.test_validators import _invalid_shapes

def _valid_bundle() -> dict:
    from acp_writer.planning_brief import (
        ActivityType,
        FHIRCode,
        PlanActivity,
        PlanGoal,
        PlanningBrief,
        ReviewStatus,
        TargetValue,
    )
    from acp_writer.validators.fhir_bundle_builder import build_fhir_bundle

    brief = PlanningBrief(
        patient_reference="Patient/synthetic",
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
        "id": "synthetic",
        "identifiers": [{"system": "http://hospital.example/mrn", "value": "MRN-1"}],
    })


BUNDLE = _valid_bundle()
INVALID_BUNDLE = {'resourceType': 'Bundle', 'type': 'transaction', 'entry': []}


class Store:
    def __init__(self, record): self.record = record; self.bundle = copy.deepcopy(BUNDLE)
    def get_raw_in_bucket(self, bucket, key):
        assert bucket == 'cpg-phi'
        if key == 'run-1/approvals/0.json':
            if self.record is None: raise KeyError(key)
            return json.dumps(self.record).encode()
        if key in {'run-1/fhir_bundle.json', 'other/equal_bundle.json'}:
            return json.dumps(self.bundle).encode()
        raise KeyError(key)


@pytest.fixture(params=['acp_writer.services.fhir_server', 'acp_writer.api'])
def context(request, monkeypatch):
    monkeypatch.setenv('APPROVAL_SIGNING_KEY', 'test-signing-key')
    record = sign_record({
        'runId': 'run-1', 'workflowInstanceId': 'workflow-1', 'reviewRound': 0,
        'fhirBundleRef': 'cpg-phi:run-1/fhir_bundle.json', 'artifactRevision': artifact_revision(BUNDLE),
        'decision': 'approve', 'reviewer': default_reviewer().model_dump(),
        'sessionSubject': 'ehr-patient-7', 'issuer': 'https://ehr.example/fhir/R4/',
        'destination': {
            'issuer': 'https://ehr.example/fhir/R4/',
            'patientId': 'ehr-patient-7',
            'mode': 'standalone',
            'patientIdentifierHashes': [],
        },
    }, 'test-signing-key')
    store = Store(record)
    module = importlib.import_module(request.param)
    writer = Mock(return_value={'delivery_status': 'delivered'})
    if request.param.endswith('.api'):
        monkeypatch.setattr('cpg_contracts.get_phi_store', lambda: store)
        monkeypatch.setattr('acp_writer.nodes.fhir_server_writer.fhir_server_writer', writer)
    else:
        monkeypatch.setattr(module, '_phi_store', store)
        monkeypatch.setattr(module, 'fhir_server_writer', writer)
    body = {'approval_ref': 'cpg-phi:run-1/approvals/0.json', 'careplan_id': 'workflow-1', 'fhir_bundle_ref': 'cpg-phi:run-1/fhir_bundle.json'}
    return TestClient(module.app), store, writer, body


def test_matching_approval_writes_exact_reviewed_artifact(context):
    client, store, writer, body = context
    response = client.post('/api/v1/write', json={**body, 'approved': False, 'reviewer': {'display': 'untrusted'}})
    assert response.status_code == 200
    state = writer.call_args.args[0]
    assert state['fhir_bundle'] == BUNDLE
    assert state['approved'] is True
    assert state['reviewer'] == default_reviewer().model_dump()
    # Ownership comes from the signed record, not from the bundle's subject.
    assert state['patient_reference'] == 'Patient/ehr-patient-7'
    assert state['issuer'] == 'https://ehr.example/fhir/R4/'
    assert state['approval_record']['destination']['mode'] == 'standalone'
    assert response.json()['artifactRevision'] == artifact_revision(BUNDLE)
    assert response.json()['reviewRound'] == 0


@pytest.mark.parametrize('case,status', [('hash',409),('reference',409),('workflow',409),('missing',403),('tampered',403),('wrong-key',403),('unconfigured',503),('outside',400),('malformed',400),('denied',403),('no-subject',403),('bad-subject',403),('bad-issuer',403),('invalid-bundle',409)])
def test_rejects_before_any_write(context, case, status, monkeypatch):
    client, store, writer, body = context
    if case == 'hash': store.bundle['entry'][0]['resource']['id'] = 'changed'
    if case == 'reference': body['fhir_bundle_ref'] = 'cpg-phi:other/equal_bundle.json'
    if case == 'workflow': body['careplan_id'] = 'another-workflow'
    if case == 'missing': store.record = None
    if case == 'tampered': store.record['artifactRevision'] = 'forged'
    if case == 'wrong-key': store.record = sign_record(store.record, 'another-key')
    if case == 'unconfigured': monkeypatch.delenv('APPROVAL_SIGNING_KEY')
    if case == 'outside': body['approval_ref'] = 'cpg-artifacts:run-1/approvals/0.json'
    if case == 'malformed': body['approval_ref'] = 'cpg-phi:run-1/approvals/../0.json'
    if case == 'denied': store.record = sign_record({**store.record, 'decision': 'request_changes'}, 'test-signing-key')
    if case == 'no-subject': store.record = sign_record({k: v for k, v in store.record.items() if k != 'sessionSubject'}, 'test-signing-key')
    if case == 'bad-subject': store.record = sign_record({**store.record, 'sessionSubject': 'a/../b'}, 'test-signing-key')
    if case == 'bad-issuer': store.record = sign_record({**store.record, 'issuer': ['https://ehr.example']}, 'test-signing-key')
    if case == 'invalid-bundle': store.bundle = copy.deepcopy(INVALID_BUNDLE)
    response = client.post('/api/v1/write', json=body)
    assert response.status_code == status, response.text
    writer.assert_not_called()


def test_legacy_activation_cannot_bypass_approval(context):
    client, store, writer, body = context
    assert client.put('/api/v1/careplans/workflow-1/status', json={'status': 'active', 'reviewer': {'display': 'forged'}}).status_code == 403
    writer.assert_not_called()
    assert client.put('/api/v1/careplans/workflow-1/status', json={**body, 'status': 'active'}).status_code == 200
    writer.assert_called_once()


@pytest.mark.parametrize("name,bundle", _invalid_shapes(), ids=lambda value: value if isinstance(value, str) else "")
def test_every_invalid_shape_is_refused_at_the_write_gate(context, name, bundle):
    client, store, writer, body = context
    store.bundle = copy.deepcopy(bundle)
    store.record = sign_record(
        {**store.record, 'artifactRevision': artifact_revision(bundle)}, 'test-signing-key')
    response = client.post('/api/v1/write', json=body)
    assert response.status_code == 409, name
    assert response.json()['detail'] == {'error': 'artifact-invalid'}
    writer.assert_not_called()


def test_no_action_approval_is_skipped_without_a_writer_call(context):
    client, store, writer, body = context
    empty = {'resourceType': 'Bundle', 'type': 'transaction', 'entry': []}
    store.bundle = copy.deepcopy(empty)
    store.record = sign_record({
        **store.record,
        'artifactRevision': artifact_revision(empty),
        'outcome': 'no-action',
    }, 'test-signing-key')
    response = client.post('/api/v1/write', json=body)
    assert response.status_code == 200
    assert response.json()['delivery_status'] == 'skipped'
    assert response.json()['reason'] == 'no-action'
    writer.assert_not_called()


def _mismatched_approval_record():
    return {
        'issuer': 'https://ehr.example/fhir/R4/',
        'sessionSubject': 'ehr-patient-7',
        'destination': {
            'issuer': 'https://other.example/fhir/R4/',
            'patientId': 'ehr-patient-7',
            'mode': 'standalone',
            'patientIdentifierHashes': [],
        },
    }


def _node_state(record):
    from acp_writer.services.reviewer import default_reviewer

    return {
        'fhir_bundle': copy.deepcopy(BUNDLE),
        'careplan_id': 'workflow-9',
        'approved': True,
        'patient_reference': 'Patient/synthetic',
        'issuer': '',
        'reviewer': default_reviewer(),
        'approval_record': record,
    }


def _publisher(tmp_path, monkeypatch):
    from acp_writer.services.automation_publisher import AutomationPublisher
    from acp_writer.services.job_store import JobStore

    publisher = AutomationPublisher(
        JobStore(directory=tmp_path),
        fhir_url='http://fhir/fhir/R4',
        automation_url='',
        automation_token='',
    )
    monkeypatch.setattr(
        'acp_writer.services.automation_publisher.get_publisher', lambda: publisher,
    )
    return publisher


def test_a_refused_destination_persists_no_job_or_plan(tmp_path, monkeypatch):
    import acp_writer.nodes.fhir_server_writer as node
    from fastapi import HTTPException

    publisher = _publisher(tmp_path, monkeypatch)
    monkeypatch.setattr(node, '_get_auth_headers', lambda: {})

    def _refuse(*_args, **_kwargs):
        raise HTTPException(409, detail={'error': 'destination-mismatch'})

    monkeypatch.setattr(node, 'check_destination', _refuse)
    node._care_plans.clear()

    with pytest.raises(HTTPException):
        node.fhir_server_writer(_node_state(_mismatched_approval_record()))

    assert publisher.store.list() == []
    assert node._care_plans == {}


def test_an_unreachable_destination_is_persisted_for_startup_retry(tmp_path, monkeypatch):
    import acp_writer.nodes.fhir_server_writer as node
    from acp_writer.services.write_verification import DestinationUnreachable

    publisher = _publisher(tmp_path, monkeypatch)
    monkeypatch.setattr(node, '_get_auth_headers', lambda: {})

    def _unreachable(*_args, **_kwargs):
        raise DestinationUnreachable('ehr-unreachable')

    monkeypatch.setattr(node, 'check_destination', _unreachable)
    node._care_plans.clear()

    result = node.fhir_server_writer(_node_state(_mismatched_approval_record()))

    jobs = publisher.store.list()
    assert len(jobs) == 1
    assert jobs[0]['state'] == 'approving'
    assert result['delivery_error'] == 'ehr-unreachable'
    assert node._care_plans['workflow-9']['status'] == 'approved-undelivered'
