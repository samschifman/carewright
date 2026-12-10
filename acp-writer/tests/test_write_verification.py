"""Destination binding: the signed record and the bundle must name one patient."""

import copy
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

import acp_writer.nodes.fhir_server_writer as writer_module
from acp_writer.nodes.fhir_server_writer import fhir_server_writer
from acp_writer.planning_brief import FHIRCode, PlanGoal, PlanningBrief, TargetValue
from acp_writer.services.write_verification import (
    MAX_REFERENCES,
    DestinationUnreachable,
    check_destination,
    identifier_hash,
    verify_written_references,
)
from acp_writer.validators.fhir_bundle_builder import build_fhir_bundle
from tests.test_fhir_automation_shapes import _automation, _brief as _brief_with_automation

ISSUER = 'https://ehr.example/fhir/R4/'
OTHER_ISSUER = 'https://other.example/fhir/R4/'
PATIENT = 'ehr-patient-7'
IDENTIFIERS = [{'system': 'http://hospital.example/mrn', 'value': 'MRN-1'}]


def _brief() -> PlanningBrief:
    return PlanningBrief(
        patient_reference='Patient/' + PATIENT,
        applicable_cpgs=['SYN-CPG-1'],
        goals=[PlanGoal(
            description='Synthetic goal',
            target_measure_code=FHIRCode(system='http://loinc.org', code='8480-6'),
            target_value=TargetValue(high=140, unit='mmHg'),
            source_cpg='SYN-CPG-1',
        )],
        activities=[],
        addressed_conditions=[
            {'display': 'Hypertension', 'reference': 'Condition/condition-1'},
        ],
    )


def _destination_bundle(*, patient: str = PATIENT) -> dict:
    return build_fhir_bundle(
        _brief(),
        patient_demographics={'id': patient, 'identifiers': IDENTIFIERS},
        careplan_id='workflow-7',
        patient_in_destination=True,
    )


def _standalone_bundle() -> dict:
    return build_fhir_bundle(
        _brief(),
        patient_demographics={'id': PATIENT, 'identifiers': IDENTIFIERS},
        careplan_id='workflow-7',
    )


def _record(*, mode: str = 'destination', issuer: str = ISSUER, patient: str = PATIENT,
            hashes: list[str] | None = None) -> dict:
    return {
        'sessionSubject': patient,
        'issuer': issuer,
        'destination': {
            'issuer': issuer,
            'patientId': patient,
            'mode': mode,
            'patientIdentifierHashes': (
                [identifier_hash('http://hospital.example/mrn', 'MRN-1')]
                if hashes is None else hashes
            ),
        },
    }


class FakeGet:
    def __init__(self, status: int = 200, body: dict | None = None, error: Exception | None = None):
        self.status = status
        self.body = body if body is not None else {
            'resourceType': 'Patient', 'id': PATIENT, 'identifier': IDENTIFIERS,
        }
        self.error = error
        self.calls: list[str] = []

    def __call__(self, url, **_kwargs):
        self.calls.append(url)
        if self.error:
            raise self.error
        return SimpleNamespace(status_code=self.status, json=lambda: self.body)


@pytest.fixture(autouse=True)
def _write_targets(monkeypatch):
    monkeypatch.setenv('ACP_WRITE_TARGET_ISSUERS', ISSUER)
    monkeypatch.delenv('ACP_ALLOW_PATIENT_IMPORT', raising=False)


def _check(record, bundle, get):
    return check_destination(
        record, bundle, base_url='https://ehr.example/fhir/R4', headers={}, get=get,
    )


@pytest.mark.parametrize('mutate', [
    lambda record: record.pop('destination'),
    lambda record: record['destination'].update(issuer=OTHER_ISSUER),
    lambda record: record['destination'].update(patientId='other-patient'),
])
def test_a_record_that_does_not_bind_the_destination_is_refused(mutate):
    record = _record()
    mutate(record)
    get = FakeGet()
    with pytest.raises(HTTPException) as exc:
        _check(record, _destination_bundle(), get)
    assert exc.value.status_code == 409
    assert exc.value.detail == {'error': 'destination-mismatch'}
    assert get.calls == []


def test_a_literal_bundle_needs_destination_mode_and_a_listed_issuer():
    get = FakeGet()
    with pytest.raises(HTTPException) as exc:
        _check(_record(mode='standalone'), _destination_bundle(), get)
    assert exc.value.status_code == 409
    assert get.calls == []

    with pytest.raises(HTTPException) as exc:
        _check(_record(issuer=OTHER_ISSUER), _destination_bundle(), get)
    assert exc.value.detail == {'error': 'destination-mismatch'}
    assert get.calls == []


def test_a_literal_bundle_must_name_the_record_patient_everywhere():
    bundle = _destination_bundle(patient='another-patient')
    get = FakeGet()
    with pytest.raises(HTTPException) as exc:
        _check(_record(), bundle, get)
    assert exc.value.detail == {'error': 'destination-mismatch'}
    assert get.calls == []


def test_a_missing_destination_patient_is_refused_before_any_transaction():
    get = FakeGet(status=404)
    with pytest.raises(HTTPException) as exc:
        _check(_record(), _destination_bundle(), get)
    assert exc.value.status_code == 409
    assert exc.value.detail == {'error': 'destination-patient-missing'}
    assert get.calls == ['https://ehr.example/fhir/R4/Patient/ehr-patient-7']


def test_disjoint_identifiers_are_refused():
    get = FakeGet(body={
        'resourceType': 'Patient', 'id': PATIENT,
        'identifier': [{'system': 'urn:other', 'value': 'X'}],
    })
    with pytest.raises(HTTPException) as exc:
        _check(_record(), _destination_bundle(), get)
    assert exc.value.detail == {'error': 'destination-patient-mismatch'}


def test_matching_identifiers_pass_and_the_read_uses_the_configured_base():
    get = FakeGet()
    _check(_record(), _destination_bundle(), get)
    assert get.calls == ['https://ehr.example/fhir/R4/Patient/ehr-patient-7']


def test_an_unreachable_target_is_not_an_http_error():
    get = FakeGet(error=writer_module.requests.ConnectionError('down'))
    with pytest.raises(DestinationUnreachable) as exc:
        _check(_record(), _destination_bundle(), get)
    assert exc.value.code == 'ehr-unreachable'


def test_standalone_bundle_passes_without_reading_the_patient():
    get = FakeGet()
    assert _check(_record(mode='standalone', issuer=''), _standalone_bundle(), get) == {
        'identity_check': 'checked',
    }
    assert get.calls == []


def test_import_mode_needs_the_import_flag(monkeypatch):
    record = _record(mode='import', issuer=OTHER_ISSUER)
    with pytest.raises(HTTPException):
        _check(record, _standalone_bundle(), FakeGet())
    monkeypatch.setenv('ACP_ALLOW_PATIENT_IMPORT', 'true')
    _check(record, _standalone_bundle(), FakeGet())


@pytest.mark.parametrize('mode', ['standalone', 'import'])
@pytest.mark.parametrize('mismatch', ['missing-hashes', 'different-identifier', 'different-criterion'])
def test_conditional_patient_create_requires_signed_identity(monkeypatch, mode, mismatch):
    monkeypatch.setenv('ACP_ALLOW_PATIENT_IMPORT', 'true')
    bundle = _standalone_bundle()
    patient = next(entry for entry in bundle['entry'] if entry['resource']['resourceType'] == 'Patient')
    if mismatch == 'different-identifier':
        patient['resource']['identifier'][0]['value'] = 'different'
    if mismatch == 'different-criterion':
        patient['request']['ifNoneExist'] = 'identifier=http://hospital.example/mrn|different'
    record = _record(
        mode=mode, issuer=OTHER_ISSUER if mode == 'import' else '',
        hashes=[] if mismatch == 'missing-hashes' else None,
    )
    get = FakeGet()
    with pytest.raises(HTTPException) as exc:
        _check(record, bundle, get)
    assert exc.value.status_code == 409
    assert exc.value.detail == {'error': 'destination-patient-mismatch'}
    assert get.calls == []


def test_conditional_create_escapes_identifier_as_one_fhir_token():
    system, value = 'http://hospital.example/mrn', 'a,b|c&d+e'
    bundle = build_fhir_bundle(
        _brief(), patient_demographics={'id': PATIENT, 'identifiers': [{'system': system, 'value': value}]},
        careplan_id='workflow-7',
    )
    patient = next(entry for entry in bundle['entry'] if entry['resource']['resourceType'] == 'Patient')
    assert patient['request']['ifNoneExist'] == 'identifier=http://hospital.example/mrn|a%5C%2Cb%5C%7Cc%26d%2Be'
    assert _check(_record(mode='standalone', issuer='', hashes=[identifier_hash(system, value)]),
                  bundle, FakeGet()) == {'identity_check': 'checked'}


def test_a_standalone_bundle_must_have_one_conditional_patient_entry():
    bundle = _standalone_bundle()
    patient_entry = next(
        entry for entry in bundle['entry']
        if entry['resource']['resourceType'] == 'Patient'
    )
    duplicate = copy.deepcopy(patient_entry)
    duplicate['fullUrl'] = 'urn:uuid:another'
    bundle['entry'].append(duplicate)
    with pytest.raises(HTTPException):
        _check(_record(mode='standalone', hashes=[]), bundle, FakeGet())

    unguarded = _standalone_bundle()
    next(
        entry for entry in unguarded['entry']
        if entry['resource']['resourceType'] == 'Patient'
    )['request'].pop('ifNoneExist')
    with pytest.raises(HTTPException):
        _check(_record(mode='standalone', hashes=[]), unguarded, FakeGet())


def test_writer_refuses_an_unlisted_issuer_without_any_ehr_request(monkeypatch):
    posted: list[str] = []
    read: list[str] = []
    monkeypatch.setattr(writer_module, '_start_approval_job',
                        lambda *args, **kwargs: ({'state': 'approving'}, False))
    monkeypatch.setattr(writer_module.requests, 'post',
                        lambda url, **kwargs: posted.append(url))
    monkeypatch.setattr(writer_module.requests, 'get',
                        lambda url, **kwargs: read.append(url))
    writer_module._care_plans.clear()
    with pytest.raises(HTTPException) as exc:
        fhir_server_writer({
            'fhir_bundle': _destination_bundle(),
            'careplan_id': 'workflow-7',
            'approved': True,
            'patient_reference': 'Patient/' + PATIENT,
            'issuer': OTHER_ISSUER,
            'approval_record': _record(issuer=OTHER_ISSUER),
        })
    assert exc.value.detail == {'error': 'destination-mismatch'}
    assert posted == []
    assert read == []


def test_writer_refuses_an_unbound_patient_before_starting_a_write(monkeypatch):
    posted = []
    jobs = []
    monkeypatch.setattr(writer_module, '_get_auth_headers', lambda: {})
    monkeypatch.setattr(writer_module, '_start_approval_job', lambda *args, **kwargs: jobs.append(args))
    monkeypatch.setattr(writer_module.requests, 'post', lambda *args, **kwargs: posted.append(args))
    with pytest.raises(HTTPException) as exc:
        fhir_server_writer({
            'fhir_bundle': _standalone_bundle(),
            'careplan_id': 'workflow-unbound',
            'approved': True,
            'patient_reference': 'Patient/' + PATIENT,
            'approval_record': _record(mode='standalone', issuer='', hashes=[]),
        })
    assert exc.value.detail == {'error': 'destination-patient-mismatch'}
    assert jobs == posted == []
    assert 'workflow-unbound' not in writer_module._care_plans


def _rewrite_refs(value, mapping):
    if isinstance(value, dict):
        return {key: _rewrite_refs(item, mapping) for key, item in value.items()}
    if isinstance(value, list):
        return [_rewrite_refs(item, mapping) for item in value]
    if isinstance(value, str) and value in mapping:
        return mapping[value]
    return value


class FakeReadback:
    def __init__(self, bundle: dict, *, status_overrides: dict[str, int] | None = None):
        self.ids: dict[str, str] = {}
        self.resources: dict[str, dict] = {}
        for index, entry in enumerate(bundle["entry"], start=1):
            resource_type = entry["resource"]["resourceType"]
            self.ids[entry["fullUrl"]] = f"{resource_type}/server-{index}"
        for entry in bundle["entry"]:
            reference = self.ids[entry["fullUrl"]]
            resource = copy.deepcopy(entry["resource"])
            resource["id"] = reference.split("/", 1)[1]
            self.resources[reference] = _rewrite_refs(resource, self.ids)
        self.status_overrides = status_overrides or {}
        self.calls: list[str] = []

    def add(self, reference: str, resource: dict) -> None:
        self.resources[reference] = resource

    def __call__(self, url, **_kwargs):
        self.calls.append(url)
        reference = "/".join(url.rstrip("/").split("/")[-2:])
        if reference in self.status_overrides:
            return SimpleNamespace(
                status_code=self.status_overrides[reference], json=lambda: {},
            )
        resource = self.resources.get(reference)
        if resource is None:
            return SimpleNamespace(status_code=404, json=lambda: {})
        return SimpleNamespace(status_code=200, json=lambda: copy.deepcopy(resource))


def _readback_bundle() -> dict:
    return build_fhir_bundle(
        _brief(),
        patient_demographics={'id': PATIENT, 'identifiers': IDENTIFIERS},
        careplan_id='workflow-7',
        patient_in_destination=True,
    )


def _careplan_resource(bundle: dict) -> dict:
    return next(
        entry['resource'] for entry in bundle['entry']
        if entry['resource']['resourceType'] == 'CarePlan'
    )


def test_readback_verifies_a_resolvable_plan():
    bundle = _readback_bundle()
    server = FakeReadback(bundle)
    server.add('Patient/' + PATIENT, {'resourceType': 'Patient', 'id': PATIENT})
    server.add('Condition/condition-1', {'resourceType': 'Condition', 'id': 'condition-1'})
    result = verify_written_references(
        bundle, server.ids, base_url='https://ehr.example/fhir/R4', get=server,
    )
    assert result['status'] == 'verified', result
    assert result['unresolved'] == []
    assert result['checked'] > 0


def test_a_missing_address_reference_is_a_failed_readback():
    bundle = _readback_bundle()
    server = FakeReadback(bundle)
    server.add('Patient/' + PATIENT, {'resourceType': 'Patient', 'id': PATIENT})
    result = verify_written_references(
        bundle, server.ids, base_url='https://ehr.example/fhir/R4', get=server,
    )
    assert result['status'] == 'failed'
    assert [item['reason'] for item in result['unresolved']] == ['not-found']
    assert result['unresolved'][0]['path'] == 'addresses'


def test_a_dangling_verifier_is_a_failed_readback_with_its_path():
    bundle = _readback_bundle()
    provenance = next(
        entry['resource'] for entry in bundle['entry']
        if entry['resource']['resourceType'] == 'Provenance'
    )
    provenance['agent'][0]['who'] = {'reference': 'Practitioner/missing'}
    server = FakeReadback(bundle)
    server.add('Patient/' + PATIENT, {'resourceType': 'Patient', 'id': PATIENT})
    server.add('Condition/condition-1', {'resourceType': 'Condition', 'id': 'condition-1'})
    result = verify_written_references(
        bundle, server.ids, base_url='https://ehr.example/fhir/R4', get=server,
    )
    assert result['status'] == 'failed'
    assert any(
        item['reference'] == 'Practitioner/missing' and item['path'] == 'agent.who'
        for item in result['unresolved']
    )


def test_a_server_error_makes_the_readback_unavailable():
    bundle = _readback_bundle()
    server = FakeReadback(bundle)
    server.add('Condition/condition-1', {'resourceType': 'Condition', 'id': 'condition-1'})
    goal_ref = next(
        reference for reference in server.resources if reference.startswith('Goal/')
    )
    server.status_overrides[goal_ref] = 500
    result = verify_written_references(
        bundle, server.ids, base_url='https://ehr.example/fhir/R4', get=server,
    )
    assert result['status'] == 'unavailable'


def test_a_reference_to_another_host_is_never_requested():
    bundle = _readback_bundle()
    _careplan_resource(bundle)['addresses'].append(
        {'reference': 'https://other.example/fhir/Condition/9'}
    )
    server = FakeReadback(bundle)
    server.add('Condition/condition-1', {'resourceType': 'Condition', 'id': 'condition-1'})
    result = verify_written_references(
        bundle, server.ids, base_url='https://ehr.example/fhir/R4', get=server,
    )
    assert result['status'] == 'failed'
    assert all('other.example' not in url for url in server.calls)
    assert any(
        item['reference'] == 'https://other.example/fhir/Condition/9'
        and item['reason'] == 'foreign-reference'
        for item in result['unresolved']
    )


def test_more_than_two_hundred_references_is_unavailable():
    bundle = _readback_bundle()
    careplan = _careplan_resource(bundle)
    careplan['addresses'] = [
        {'reference': f'Condition/extra-{index}'} for index in range(MAX_REFERENCES + 1)
    ]
    server = FakeReadback(bundle)
    result = verify_written_references(
        bundle, server.ids, base_url='https://ehr.example/fhir/R4', get=server,
    )
    assert result['status'] == 'unavailable'
    assert result['unresolved'][0]['reason'] == 'too-many-references'


def test_an_incomplete_id_map_is_unavailable():
    bundle = _readback_bundle()
    server = FakeReadback(bundle)
    provenance_ref = next(
        entry['fullUrl'] for entry in bundle['entry']
        if entry['resource']['resourceType'] == 'Provenance'
    )
    ids = {key: value for key, value in server.ids.items() if key != provenance_ref}
    result = verify_written_references(
        bundle, ids, base_url='https://ehr.example/fhir/R4', get=server,
    )
    assert result['status'] == 'unavailable'
    assert result['unresolved'][0]['reason'] == 'id-map-incomplete'


def test_a_dropped_reference_in_the_server_copy_is_missing():
    bundle = _readback_bundle()
    server = FakeReadback(bundle)
    server.add('Condition/condition-1', {'resourceType': 'Condition', 'id': 'condition-1'})
    careplan_ref = next(ref for ref in server.resources if ref.startswith('CarePlan/'))
    server.resources[careplan_ref]['addresses'] = []
    result = verify_written_references(
        bundle, server.ids, base_url='https://ehr.example/fhir/R4', get=server,
    )
    assert result['status'] == 'failed'
    assert any(
        item['reason'] == 'missing-reference' and item['path'] == 'addresses'
        for item in result['unresolved']
    )


@pytest.fixture
def automation_readback():
    brief = _brief_with_automation()
    brief.activities[0].automations.append(_automation())
    bundle = build_fhir_bundle(
        brief,
        patient_demographics={'id': PATIENT, 'identifiers': IDENTIFIERS},
        careplan_id='workflow-7',
        patient_in_destination=True,
    )
    server = FakeReadback(bundle)
    server.add('Patient/' + PATIENT, {'resourceType': 'Patient', 'id': PATIENT})
    server.add('Patient/another', {'resourceType': 'Patient', 'id': 'another'})
    return bundle, server


def test_an_unchanged_automation_reads_back_verified(automation_readback):
    bundle, server = automation_readback
    result = verify_written_references(bundle, server.ids, base_url=ISSUER, get=server)
    assert result['status'] == 'verified', result


@pytest.mark.parametrize('swap_definitions', [False, True])
def test_readback_keeps_each_automation_definition_paired_with_its_task(
    automation_readback, swap_definitions,
):
    bundle, server = automation_readback
    careplan = next(resource for resource in server.resources.values()
                    if resource['resourceType'] == 'CarePlan')
    links = careplan['activity'][0]['extension']
    links.reverse()
    if swap_definitions:
        first, second = (link['extension'][0] for link in links)
        first['valueReference'], second['valueReference'] = second['valueReference'], first['valueReference']
    result = verify_written_references(bundle, server.ids, base_url=ISSUER, get=server)
    assert result['status'] == ('failed' if swap_definitions else 'verified'), result


@pytest.mark.parametrize(('resource_type', 'path', 'mutate'), [
    ('CarePlan', 'activity[activity-home-bp].extension.activity-automation',
     lambda resource: resource['activity'][0].pop('extension')),
    ('Task', 'for', lambda resource: resource['for'].update(reference='Patient/another')),
    ('Task', 'input.process-definition',
     lambda resource: resource['input'][0]['type']['coding'][0].update(code='parameter')),
    ('DocumentReference', 'subject',
     lambda resource: resource['subject'].update(reference='Patient/another')),
    ('DocumentReference', 'context.related',
     lambda resource: resource['context']['related'].pop()),
])
def test_mismatched_automation_references_fail_readback(automation_readback, resource_type, path, mutate):
    bundle, server = automation_readback
    reference, resource = next(
        (reference, resource) for reference, resource in server.resources.items()
        if resource['resourceType'] == resource_type
    )
    mutate(resource)
    result = verify_written_references(bundle, server.ids, base_url=ISSUER, get=server)
    assert result['status'] == 'failed', result
    assert any(
        item['from'] == reference and item['path'] == path and item['reason'] == 'missing-reference'
        for item in result['unresolved']
    )


def test_relative_and_same_base_absolute_references_are_equivalent(automation_readback):
    bundle, server = automation_readback
    references = {reference: ISSUER + reference for reference in server.resources}
    for reference, resource in server.resources.items():
        server.resources[reference] = _rewrite_refs(resource, references)
    result = verify_written_references(bundle, server.ids, base_url=ISSUER, get=server)
    assert result['status'] == 'verified', result
    assert len(server.calls) == len(set(server.calls))


def test_an_absolute_reference_to_another_base_on_the_same_host_is_rejected(automation_readback):
    bundle, server = automation_readback
    careplan = next(resource for resource in server.resources.values()
                    if resource['resourceType'] == 'CarePlan')
    other_destination = ISSUER.rstrip('/') + '-other/' + careplan['subject']['reference']
    careplan['subject']['reference'] = other_destination
    result = verify_written_references(bundle, server.ids, base_url=ISSUER, get=server)
    assert result['status'] == 'failed'
    assert other_destination not in server.calls
    assert any(
        item['reference'] == other_destination and item['reason'] == 'foreign-reference'
        for item in result['unresolved']
    )


def test_signed_hashes_with_no_target_identifiers_is_a_mismatch():
    get = FakeGet(body={'resourceType': 'Patient', 'id': PATIENT, 'identifier': []})
    with pytest.raises(HTTPException) as exc:
        _check(_record(), _destination_bundle(), get)
    assert exc.value.status_code == 409
    assert exc.value.detail == {'error': 'destination-patient-mismatch'}


def test_a_record_without_hashes_records_an_auditable_skip():
    result = _check(_record(hashes=[]), _destination_bundle(), FakeGet())
    assert result == {'identity_check': 'skipped'}


def test_a_checked_identity_is_reported_when_hashes_match():
    result = _check(_record(), _destination_bundle(), FakeGet())
    assert result == {'identity_check': 'checked'}
