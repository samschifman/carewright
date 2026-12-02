"""Session-authenticated reviews bind one immutable artifact and current round."""
import copy
from unittest.mock import AsyncMock

import pytest
from acp_writer.planning_brief import (
    ActivityType,
    FHIRCode,
    PlanActivity,
    PlanGoal,
    PlanningBrief,
    ReviewStatus,
    TargetValue,
)
from acp_writer.services import bff
from acp_writer.validators.fhir_bundle_builder import build_fhir_bundle
from cpg_contracts.approvals import artifact_revision, verify_record
from fastapi.testclient import TestClient

from tests.test_validators import _invalid_shapes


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


BUNDLE = _valid_bundle()
INVALID_BUNDLE = {'resourceType': 'Bundle', 'type': 'transaction', 'entry': []}


class Store:
    def __init__(self): self.records = {'run-1/fhir_bundle.json': BUNDLE}
    def get(self, ref): return copy.deepcopy(self.records[ref.removeprefix('cpg-phi:')])
    def put(self, key, value): self.records[key] = copy.deepcopy(value); return 'cpg-phi:' + key


class FakeSonataFlow:
    def __init__(self):
        self.instance = {'id': 'sf-1', 'status': 'ACTIVE', 'workflowdata': {
            'fhirGenData': {'fhir_bundle_ref': 'cpg-phi:run-1/fhir_bundle.json'},
            'fhirReviewData': {'completed_at': '2026-01-01T01:00:00Z', 'fhir_review_status': 'approved'}, 'careplanReviewCount': 0,
        }}
        self.send_review = AsyncMock()
    async def get_instance(self, sf_id): return copy.deepcopy(self.instance)
    async def get_instance_by_business_key(self, run_id): return copy.deepcopy(self.instance)


@pytest.fixture
def client(monkeypatch):
    fake, store = FakeSonataFlow(), Store()
    monkeypatch.setattr(bff, '_sonataflow', fake)
    monkeypatch.setattr(bff, '_phi_store', store)
    monkeypatch.setattr(bff, '_pending_runs', {})
    monkeypatch.setattr(bff, '_review_locks', bff.AsyncKeyedLocks())
    monkeypatch.setattr(bff, 'APPROVAL_SIGNING_KEY', 'test-signing-key')
    tc = TestClient(bff.app)
    tc.fake, tc.store = fake, store
    return tc


def review(client, **overrides):
    return client.post('/api/v1/runs/run-1/review/careplan', json={
        'decision': 'approve', 'reviewRound': 0, 'artifactRevision': artifact_revision(BUNDLE), **overrides,
    })


def _advisory_id(client) -> str:
    findings = client.get('/api/v1/runs/run-1').json()['reviewFindings']
    return next(f['id'] for f in findings if f['severity'] == 'advisory')


def _add_terminology_issue(client):
    client.fake.instance['workflowdata']['fhirGenData']['terminology_issues'] = [
        {'status': 'invalid', 'system': 'http://example.org/system', 'code': 'x'},
    ]


def test_matching_review_records_then_sends_one_event(client):
    assert review(client, clinician='forged', reviewer={'display': 'forged'}, completed_at='forged').status_code == 202
    record = client.store.records['run-1/approvals/0.json']
    assert verify_record(record, 'test-signing-key')
    assert record['workflowInstanceId'] == 'sf-1'
    assert record['fhirBundleRef'] == 'cpg-phi:run-1/fhir_bundle.json'
    assert record['sessionSubject'] == 'p1'
    assert record['issuer'] == ''
    assert record['reviewer']['display'] != 'forged'
    assert record['findings'] == []
    assert record['acknowledgedFindings'] == []
    assert record['outcome'] == 'write'
    event = client.fake.send_review.await_args.args[2]
    assert event['approvalRef'] == 'cpg-phi:run-1/approvals/0.json'
    assert event['completed_at'] != 'forged'
    assert 'clinician' not in event
    assert review(client).status_code == 200
    assert review(client).json()['duplicate'] is True
    assert client.fake.send_review.await_count == 1


@pytest.mark.parametrize('overrides,status', [({'reviewRound': 1},409),({'artifactRevision': '0'*64},409),({'reviewRound': None},400),({'artifactRevision': None},400)])
def test_stale_or_missing_binding_is_refused(client, overrides, status):
    assert review(client, **overrides).status_code == status
    client.fake.send_review.assert_not_awaited()
    assert 'run-1/approvals/0.json' not in client.store.records


def test_changed_decision_under_same_round_is_stale(client):
    assert review(client).status_code == 202
    assert review(client, decision='request_changes').status_code == 409
    assert client.fake.send_review.await_count == 1


def test_invalid_bundle_is_refused_and_nothing_is_recorded(client):
    client.store.records['run-1/fhir_bundle.json'] = copy.deepcopy(INVALID_BUNDLE)
    response = review(client, artifactRevision=artifact_revision(INVALID_BUNDLE))
    assert response.status_code == 409
    assert response.json()['detail'] == {'error': 'artifact-invalid'}
    client.fake.send_review.assert_not_awaited()
    assert 'run-1/approvals/0.json' not in client.store.records


def test_unreadable_planning_brief_blocks_approval(client):
    client.fake.instance['workflowdata']['composerData'] = {
        'planning_brief_ref': 'cpg-phi:run-1/missing_brief.json',
    }
    response = review(client)
    assert response.status_code == 409
    assert response.json()['detail'] == {'error': 'artifact-invalid'}
    client.fake.send_review.assert_not_awaited()
    assert 'run-1/approvals/0.json' not in client.store.records


def test_advisory_finding_requires_its_acknowledgement(client):
    _add_terminology_issue(client)
    finding_id = _advisory_id(client)
    assert review(client).status_code == 409
    assert review(client).json()['detail'] == {'error': 'findings-unacknowledged'}
    assert 'run-1/approvals/0.json' not in client.store.records
    assert review(client, acknowledgedFindings=[finding_id]).status_code == 202
    record = client.store.records['run-1/approvals/0.json']
    assert record['acknowledgedFindings'] == [finding_id]
    assert [f['id'] for f in record['findings']] == [finding_id]
    assert record['outcome'] == 'write'


def test_wrong_or_extra_acknowledgements_are_refused(client):
    _add_terminology_issue(client)
    finding_id = _advisory_id(client)
    assert review(client, acknowledgedFindings=['deadbeefdeadbeef']).status_code == 409
    assert review(client, acknowledgedFindings=[finding_id, 'deadbeefdeadbeef']).status_code == 409
    assert 'run-1/approvals/0.json' not in client.store.records


def test_duplicate_with_different_acknowledged_set_is_stale(client):
    _add_terminology_issue(client)
    finding_id = _advisory_id(client)
    assert review(client, acknowledgedFindings=[finding_id]).status_code == 202
    assert review(client, acknowledgedFindings=[]).status_code == 409
    assert review(client, acknowledgedFindings=[finding_id]).status_code == 200


def test_request_changes_needs_no_acknowledgement(client):
    _add_terminology_issue(client)
    assert review(client, decision='request_changes').status_code == 202
    record = client.store.records['run-1/approvals/0.json']
    assert [f['id'] for f in record['findings']] == [_advisory_id(client)]


def test_event_transport_failure_can_retry_identical_signed_event(client):
    client.fake.send_review.side_effect = RuntimeError('sensitive upstream failure')
    assert review(client).status_code == 503
    saved = copy.deepcopy(client.store.records['run-1/approvals/0.json'])
    first = client.fake.send_review.await_args
    client.fake.send_review.side_effect = None
    assert review(client).status_code == 202
    assert client.store.records['run-1/approvals/0.json'] == saved
    assert client.fake.send_review.await_args == first
    assert review(client).json()['duplicate'] is True
    assert client.fake.send_review.await_count == 2


def test_unresolvable_workflow_writes_nothing(client):
    client.fake.get_instance_by_business_key = AsyncMock(return_value=None)
    assert review(client).status_code == 503
    assert 'run-1/approvals/0.json' not in client.store.records


def test_other_run_cannot_be_reviewed(client, monkeypatch):
    monkeypatch.setattr(bff, '_run_metadata_cache', {'other-run': {'patientId': 'another-patient'}})
    assert client.post('/api/v1/runs/other-run/review/careplan', json={'decision':'approve'}).status_code == 403


def test_a_blocked_run_can_be_read_but_not_approved(client, monkeypatch):
    monkeypatch.setattr(bff, '_run_metadata_cache', {
        'run-1': {'runId': 'run-1', 'patientId': 'p1', 'iss': '', 'writeMode': 'blocked'},
    })
    assert client.get('/api/v1/runs/run-1').status_code == 200
    response = review(client)
    assert response.status_code == 409
    assert response.json()['detail'] == {'error': 'artifact-invalid'}
    client.fake.send_review.assert_not_awaited()
    assert 'run-1/approvals/0.json' not in client.store.records
    client.fake.send_review.assert_not_awaited()


def test_get_run_resolves_by_business_key(client):
    response = client.get('/api/v1/runs/run-1')
    assert response.status_code == 200
    assert response.json()['artifactRevision'] == artifact_revision(BUNDLE)
    assert response.json()['artifactRef'] == 'cpg-phi:run-1/fhir_bundle.json'
    assert response.json()['reviewFindings'] == []


def test_get_unknown_run_returns_404(client):
    assert client.get('/api/v1/runs/does-not-exist').status_code == 404


def test_approval_record_carries_the_session_issuer(client, monkeypatch):
    """The issuer of the approving session is signed into the record; it scopes later reads."""
    from cpg_contracts.web_session import MemorySessionStore, SessionManager

    manager = SessionManager(MemorySessionStore(), cookie_name='acp_session')
    session, cookie = manager.create('patient', 'p1', ['run-1'], meta={'iss': 'https://ehr.example/fhir/R4/'})
    monkeypatch.setattr(bff, '_sessions', manager)
    client.cookies.set('acp_session', cookie)
    client.headers['X-CSRF-Token'] = session.csrf_token

    assert review(client).status_code == 202
    record = client.store.records['run-1/approvals/0.json']
    assert verify_record(record, 'test-signing-key')
    assert (record['sessionSubject'], record['issuer']) == ('p1', 'https://ehr.example/fhir/R4/')


@pytest.mark.parametrize("name,bundle", _invalid_shapes(), ids=lambda value: value if isinstance(value, str) else "")
def test_every_invalid_shape_is_refused_at_the_approval_gate(client, name, bundle):
    client.store.records['run-1/fhir_bundle.json'] = copy.deepcopy(bundle)
    response = review(client, artifactRevision=artifact_revision(bundle))
    assert response.status_code == 409, name
    assert response.json()['detail'] == {'error': 'artifact-invalid'}
    client.fake.send_review.assert_not_awaited()
    assert 'run-1/approvals/0.json' not in client.store.records


def _make_no_action(client):
    empty = {'resourceType': 'Bundle', 'type': 'transaction', 'entry': []}
    client.store.records['run-1/fhir_bundle.json'] = empty
    wd = client.fake.instance['workflowdata']
    wd['composerData'] = {'planning_brief': {
        'patient_reference': 'Patient/p1', 'applicable_cpgs': [],
        'goals': [], 'activities': [], 'review_status': 'flagged',
        'no_action_reason': 'no-applicable-guideline',
        'guideline_selection': {
            'applied': [],
            'not_applied': [{'cpg_id': 'CPG-A', 'title': 'A', 'reason': 'no-matching-condition'}],
        },
        'automated_review': {'status': 'not-applicable'},
    }}
    wd['fhirReviewData'] = {'fhir_review_status': 'not-applicable'}
    return empty


def test_no_action_bundle_is_approvable_only_with_its_acknowledgement(client):
    empty = _make_no_action(client)
    finding_id = _advisory_id(client)
    response = review(client, artifactRevision=artifact_revision(empty))
    assert response.status_code == 409
    assert response.json()['detail'] == {'error': 'findings-unacknowledged'}
    assert 'run-1/approvals/0.json' not in client.store.records
    assert review(client, artifactRevision=artifact_revision(empty), acknowledgedFindings=[finding_id]).status_code == 202
    record = client.store.records['run-1/approvals/0.json']
    assert record['outcome'] == 'no-action'
    assert record['acknowledgedFindings'] == [finding_id]


def test_empty_bundle_from_a_composer_failure_is_blocking(client):
    client.store.records['run-1/fhir_bundle.json'] = {'resourceType': 'Bundle', 'type': 'transaction', 'entry': []}
    client.fake.instance['workflowdata']['fhirReviewData'] = {'fhir_review_status': 'not-applicable'}
    response = review(client, artifactRevision=artifact_revision({'resourceType': 'Bundle', 'type': 'transaction', 'entry': []}))
    assert response.status_code == 409
    assert response.json()['detail'] == {'error': 'artifact-invalid'}
    client.fake.send_review.assert_not_awaited()


def _set_population_brief(client):
    client.fake.instance['workflowdata']['composerData'] = {'planning_brief': {
        'patient_reference': 'Patient/p1',
        'applicable_cpgs': ['SYN-POPULATION-2026-001'],
        'goals': [], 'activities': [], 'review_status': 'pending',
        'guideline_selection': {
            'applied': [{
                'cpg_id': 'SYN-POPULATION-2026-001',
                'title': 'Older Adult Hypertension',
                'version': '1.0',
                'scope': 'Adults (age 65+) with essential hypertension',
                'match': {
                    'basis': 'display-tokens', 'display': 'Essential hypertension',
                    'system': 'http://snomed.info/sct', 'code': '59621000',
                    'reference': 'Condition/cond-1',
                },
            }],
            'not_applied': [],
        },
    }}


def test_population_match_is_shown_and_refused_until_acknowledged(client):
    _set_population_brief(client)
    detail = client.get('/api/v1/runs/run-1').json()
    finding = next(f for f in detail['reviewFindings'] if f['code'] == 'text-match')
    assert finding['severity'] == 'advisory'
    assert finding['detail'] == [
        'Adults (age 65+) with essential hypertension',
        'Essential hypertension',
    ]
    assert detail['guidelineSelection']['applied'][0]['cpgId'] == (
        'SYN-POPULATION-2026-001'
    )

    assert review(client).status_code == 409
    assert review(client).json()['detail'] == {'error': 'findings-unacknowledged'}
    assert 'run-1/approvals/0.json' not in client.store.records
    assert review(client, acknowledgedFindings=[finding['id']]).status_code == 202


def test_no_action_is_refused_while_applicability_is_unresolved(client):
    empty = _make_no_action(client)
    selection = client.fake.instance['workflowdata']['composerData'][
        'planning_brief']['guideline_selection']
    selection['not_applied'][0]['reason'] = 'no-applicability-metadata'

    response = review(client, artifactRevision=artifact_revision(empty))
    assert response.status_code == 409
    assert response.json()['detail'] == {'error': 'artifact-invalid'}
    client.fake.send_review.assert_not_awaited()
    assert 'run-1/approvals/0.json' not in client.store.records

    selection['not_applied'][0]['reason'] = 'no-matching-condition'
    finding_id = _advisory_id(client)
    assert review(
        client, artifactRevision=artifact_revision(empty),
        acknowledgedFindings=[finding_id],
    ).status_code == 202
