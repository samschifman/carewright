"""SMART authorization-code, PKCE, browser nonce and patient binding."""
import base64
import hashlib
import json
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from acp_writer.services import bff
from cpg_contracts.web_session import (
    MemorySessionStore,
    OneTimeStore,
    SessionManager,
    token_hash,
)
from fastapi.testclient import TestClient


class FakeAuthorizationServer:
    def __init__(self):
        self.codes = {}
        self.patient = 'synthetic-patient'
        self.summary_status = 200
        self.count_status = 200
        self.count_body = None
        self.calls = []

    def authorize(self, location):
        query = {k: v[0] for k, v in parse_qs(urlsplit(location).query).items()}
        assert query['code_challenge_method'] == 'S256'
        assert query['scope'] == 'launch openid fhirUser patient/*.read user/Practitioner.read'
        self.codes['synthetic-code-' + query['state']] = query['code_challenge']
        return 'synthetic-code-' + query['state'], query['state']

    def handle(self, request):
        self.calls.append(request)
        if request.url.path.endswith('.well-known/smart-configuration'):
            return httpx.Response(200, json={'authorization_endpoint': 'https://ehr.example/oauth2/authorize', 'token_endpoint': 'https://ehr.example/oauth2/token'})
        if request.url.path == '/oauth2/token':
            assert request.headers['authorization'] == 'Basic ' + base64.b64encode(b'client:client-secret').decode()
            form = {k: v[0] for k, v in parse_qs(request.content.decode()).items()}
            challenge = self.codes.pop(form['code'], None)
            actual = base64.urlsafe_b64encode(hashlib.sha256(form['code_verifier'].encode()).digest()).rstrip(b'=').decode()
            if actual != challenge:
                return httpx.Response(400, json={'error': 'invalid_grant'})
            return httpx.Response(200, json={'access_token': 'synthetic-access-token', 'patient': self.patient})
        if request.url.path.endswith('/$summary'):
            assert request.headers['authorization'] == 'Bearer synthetic-access-token'
            return httpx.Response(self.summary_status, json={'resourceType': 'Bundle', 'entry': [{'resource': {'resourceType': 'Patient', 'id': self.patient}}]})
        if request.url.path.endswith('/Patient'):
            # A count-only search, answered as the EHR answers it: a total and
            # no entries. A read of the record (Patient/<id>) is not served
            # here, because the EHR returns the whole record for one.
            assert request.headers['authorization'] == 'Bearer synthetic-access-token'
            assert dict(request.url.params) == {'_id': str(self.patient), '_summary': 'count'}
            body = {'resourceType': 'Bundle', 'type': 'searchset', 'total': 1} if self.count_body is None else self.count_body
            return httpx.Response(self.count_status, json=body)
        raise AssertionError('Unexpected server request')


@pytest.fixture
def browser(monkeypatch):
    server = FakeAuthorizationServer()
    for key, value in {
        'SMART_CLIENT_ID': 'client', 'SMART_CLIENT_SECRET': 'client-secret',
        'SMART_ISS_ALLOWLIST': 'https://ehr.example/fhir/R4/',
        'SMART_REDIRECT_URI': 'https://writer.example/api/v1/launch/callback',
        'ACP_PUBLIC_ORIGIN': 'https://writer.example', 'SMART_FHIR_INTERNAL_BASE': '',
        'ACP_ALLOW_DIRECT_IPS': False,
    }.items():
        monkeypatch.setattr(bff, key, value)
    monkeypatch.setattr(bff, '_http', httpx.AsyncClient(transport=httpx.MockTransport(server.handle)))
    monkeypatch.setattr(bff, '_sessions', SessionManager(MemorySessionStore(), cookie_name='acp_session', public_origin='https://writer.example'))
    monkeypatch.setattr(bff, '_launch_states', OneTimeStore())
    monkeypatch.setattr(bff, '_phi_store', None)
    monkeypatch.setattr(bff, '_pending_runs', {})
    monkeypatch.setattr(bff, '_run_metadata_cache', {})
    monkeypatch.setattr(bff, '_discovery_cache', {})
    monkeypatch.setattr(bff, '_sonataflow', None)
    client = TestClient(bff.app, base_url='https://writer.example', follow_redirects=False)
    client.server = server
    return client


def begin(browser, review=False):
    response = browser.get('/api/v1/launch/review' if review else '/api/v1/launch',
                           params={'iss': 'https://ehr.example/fhir/R4', 'launch': 'synthetic-launch'})
    assert response.status_code == 302
    assert 'HttpOnly' in response.headers['set-cookie']
    return browser.server.authorize(response.headers['location'])


def test_write_mode_follows_the_configured_write_targets(monkeypatch):
    monkeypatch.setattr(bff, 'ACP_WRITE_TARGET_ISSUERS', '')
    monkeypatch.setattr(bff, 'ACP_ALLOW_PATIENT_IMPORT', False)
    assert bff._write_mode('') == 'standalone'
    assert bff._write_mode('https://ehr.example/fhir/R4') == 'blocked'

    monkeypatch.setattr(bff, 'ACP_WRITE_TARGET_ISSUERS', 'https://ehr.example/fhir/R4/')
    assert bff._write_mode('https://ehr.example/fhir/R4') == 'destination'
    assert bff._write_mode('https://other.example/fhir/R4') == 'blocked'

    monkeypatch.setattr(bff, 'ACP_ALLOW_PATIENT_IMPORT', True)
    assert bff._write_mode('https://other.example/fhir/R4') == 'import'
    assert bff._write_mode('') == 'standalone'


def test_the_patient_import_flag_is_logged_when_set(monkeypatch, caplog):
    monkeypatch.setattr(bff, 'ACP_ALLOW_PATIENT_IMPORT', False)
    bff.log_write_policy()
    assert 'ACP_ALLOW_PATIENT_IMPORT' not in caplog.text

    monkeypatch.setattr(bff, 'ACP_ALLOW_PATIENT_IMPORT', True)
    bff.log_write_policy()
    assert 'ACP_ALLOW_PATIENT_IMPORT' in caplog.text


def callback(browser, code, state):
    return browser.get('/api/v1/launch/callback', params={'code': code, 'state': state})


def test_launch_session_and_logout(browser):
    assert browser.get('/api/v1/session').status_code == 401
    code, state = begin(browser)
    response = callback(browser, code, state)
    assert response.status_code == 302
    assert response.headers['location'].startswith('https://writer.example/runs/')
    assert 'acp_session=' in response.headers['set-cookie']
    for attribute in ('HttpOnly', 'Secure', 'SameSite=lax', 'Path=/'):
        assert attribute in response.headers['set-cookie']
    old_cookie = browser.cookies.get('acp_session')
    session = browser.get('/api/v1/session').json()
    assert session['subject'] == 'synthetic-patient'
    assert session['kind'] == 'patient'
    run_id = session['runIds'][0]
    assert browser.get('/api/v1/runs/' + run_id).status_code == 200
    assert browser.get('/api/v1/runs').json()[0]['runId'] == run_id
    assert browser.get('/api/v1/status').status_code == 200
    assert browser.post('/api/v1/session/logout').status_code == 403
    assert browser.post('/api/v1/session/logout', headers={'X-CSRF-Token': 'wrong'}).status_code == 403
    assert browser.post('/api/v1/session/logout', headers={'X-CSRF-Token': session['csrfToken']}).status_code == 204
    assert browser.get('/api/v1/session').status_code == 401
    browser.cookies.set('acp_session', old_cookie)
    assert browser.get('/api/v1/session').status_code == 401
    assert 'synthetic-access-token' not in json.dumps(bff._pending_runs)
    assert 'synthetic-access-token' not in json.dumps(bff._sessions.store._sessions, default=lambda s: s.__dict__)


def test_review_launch_opens_the_writer_without_starting_a_run(browser):
    """A review launch authorizes as usual, then starts nothing.

    It yields the same patient-scoped session as an ordinary launch, so runs
    that already exist for the patient are listed and can be opened.
    """
    code, state = begin(browser)
    assert callback(browser, code, state).status_code == 302
    earlier = browser.get('/api/v1/session').json()['runIds'][0]
    browser.cookies.clear()
    browser.server.calls.clear()

    code, state = begin(browser, review=True)
    response = callback(browser, code, state)
    assert response.status_code == 302
    assert response.headers['location'] == 'https://writer.example/runs'
    session = browser.get('/api/v1/session').json()
    assert (session['kind'], session['subject'], session['runIds']) == ('patient', 'synthetic-patient', [])
    assert list(bff._pending_runs) == [earlier]
    # The user's token was used once, for a count of that patient: no record
    # and no clinical summary was requested.
    reads = [(call.url.path, dict(call.url.params)) for call in browser.server.calls if '/Patient' in call.url.path]
    assert reads == [('/fhir/R4/Patient', {'_id': 'synthetic-patient', '_summary': 'count'})]
    assert [item['runId'] for item in browser.get('/api/v1/runs').json()] == [earlier]
    assert browser.get('/api/v1/runs/' + earlier).status_code == 200


def test_review_launch_works_when_new_runs_are_blocked_by_readiness(browser, monkeypatch):
    monkeypatch.setattr(bff, '_artifacts_store', object())
    monkeypatch.setattr(bff, '_library_ready', lambda: (False, []))

    code, state = begin(browser)
    response = callback(browser, code, state)
    assert response.status_code == 503
    assert response.json() == {'detail': {'error': 'artifacts-not-registered'}}
    assert browser.get('/api/v1/session').status_code == 401

    code, state = begin(browser, review=True)
    response = callback(browser, code, state)
    assert response.status_code == 302
    assert response.headers['location'] == 'https://writer.example/runs'
    assert browser.get('/api/v1/session').json()['runIds'] == []
    assert bff._pending_runs == {}


def test_review_launch_keeps_the_launch_checks(browser):
    assert browser.get('/api/v1/launch/review', params={'iss': 'https://untrusted.example/', 'launch': 'x'}).status_code == 400
    code, state = begin(browser, review=True)
    browser.cookies.set('acp_launch', 'different-browser', domain='writer.example', path='/')
    assert callback(browser, code, state).status_code == 400
    browser.cookies.clear()
    code, state = begin(browser, review=True)
    assert callback(browser, code, state).status_code == 302
    _, fresh_state = begin(browser, review=True)
    assert callback(browser, code, fresh_state).status_code == 403
    browser.cookies.clear()
    code, state = begin(browser, review=True)
    browser.server.patient = None
    assert callback(browser, code, state).status_code == 403
    assert browser.get('/api/v1/session').status_code == 401
    assert bff._pending_runs == {}


@pytest.mark.parametrize('ehr', [
    {'count_status': 403}, {'count_status': 503},
    {'count_body': {'resourceType': 'Bundle', 'type': 'searchset', 'total': 0}},
    {'count_body': {'resourceType': 'Bundle', 'type': 'searchset', 'total': 2}},
    {'count_body': {'resourceType': 'Bundle', 'type': 'searchset', 'total': '1'}},
    {'count_body': {'resourceType': 'Bundle', 'type': 'searchset', 'total': True}},
    {'count_body': {'resourceType': 'Bundle', 'type': 'searchset'}},
    {'count_body': {'resourceType': 'Patient', 'id': 'synthetic-patient', 'total': 1}},
])
def test_review_launch_needs_the_user_to_be_able_to_see_the_patient(browser, ehr):
    """No session unless the user's own token can see exactly the launched patient.

    A launch that starts a run proves this by reading the summary. A review
    launch reads no summary, so it must not skip the proof.
    """
    for name, value in ehr.items():
        setattr(browser.server, name, value)
    code, state = begin(browser, review=True)
    response = callback(browser, code, state)
    assert response.status_code == 403
    assert response.json() == {'detail': {'error': 'launch-failed'}}
    assert 'acp_session=' not in response.headers.get('set-cookie', '')
    assert browser.get('/api/v1/session').status_code == 401
    assert bff._pending_runs == {}


def test_only_the_review_route_opens_the_writer_without_a_run(browser):
    """The route decides. No parameter on the ordinary launch or on the return leg skips the run."""
    hints = {'intent': 'review', 'review_only': 'true'}
    response = browser.get('/api/v1/launch', params={'iss': 'https://ehr.example/fhir/R4', 'launch': 'synthetic-launch', **hints})
    assert response.status_code == 302
    code, state = browser.server.authorize(response.headers['location'])
    response = browser.get('/api/v1/launch/callback', params={'code': code, 'state': state, **hints})
    assert response.headers['location'].startswith('https://writer.example/runs/')
    assert len(bff._pending_runs) == 1


def test_issuer_state_and_login_csrf(browser):
    assert browser.get('/api/v1/launch', params={'iss': 'https://untrusted.example/', 'launch': 'x'}).status_code == 400
    assert callback(browser, 'unknown', 'unknown').status_code == 400
    code, state = begin(browser)
    browser.cookies.clear()
    assert callback(browser, code, state).status_code == 400
    code, state = begin(browser)
    browser.cookies.set('acp_launch', 'different-browser', domain='writer.example', path='/')
    assert callback(browser, code, state).status_code == 400


def test_replay_missing_patient_and_bad_pkce(browser):
    code, state = begin(browser)
    assert callback(browser, code, state).status_code == 302
    _, fresh_state = begin(browser)
    assert callback(browser, code, fresh_state).status_code == 403
    code, state = begin(browser)
    bff._launch_states._records['pending/' + token_hash(state) + '.json']['payload']['verifier'] = 'wrong-verifier'
    assert callback(browser, code, state).status_code == 403
    code, state = begin(browser)
    browser.server.patient = None
    assert callback(browser, code, state).status_code == 403


def test_summary_failure_and_oauth_error(browser):
    code, state = begin(browser)
    browser.server.summary_status = 503
    assert callback(browser, code, state).status_code == 502
    _, state = begin(browser)
    assert browser.get('/api/v1/launch/callback', params={'state': state, 'error': 'access_denied'}).status_code == 403


def test_direct_submission_is_opt_in_and_scoped(browser, monkeypatch):
    bundle = {'resourceType': 'Bundle', 'entry': [{'resource': {'resourceType': 'Patient', 'id': 'synthetic-patient'}}]}
    assert browser.post('/api/v1/runs', json={'ipsBundle': bundle}).status_code == 404
    monkeypatch.setattr(bff, 'ACP_ALLOW_DIRECT_IPS', True)
    # The flag alone is not enough: off a localhost origin the entry stays shut
    # and the session endpoint does not advertise it.
    for origin in ('https://writer.example', 'https://writer.apps.cluster.example', 'http://localhost.evil.example', ''):
        monkeypatch.setattr(bff, 'ACP_PUBLIC_ORIGIN', origin)
        assert browser.post('/api/v1/runs', json={'ipsBundle': bundle}).status_code == 404
        assert browser.get('/api/v1/session').json()['directIpsEnabled'] is False
    monkeypatch.setattr(bff, 'ACP_PUBLIC_ORIGIN', 'http://localhost:3001')
    response = browser.post('/api/v1/runs', json={'ipsBundle': bundle})
    assert response.status_code == 202
    assert bff.run_metadata(response.json()['runId'])['patientId'] == 'synthetic-patient'
    assert browser.get('/api/v1/session').json()['directIpsEnabled'] is True


def test_session_store_failure_is_503(browser, monkeypatch):
    code, state = begin(browser)
    assert callback(browser, code, state).status_code == 302
    def failed(*args): raise ConnectionError('internal details')
    monkeypatch.setattr(bff._sessions.store, 'get', failed)
    response = browser.get('/api/v1/runs')
    assert response.status_code == 503
    assert response.json() == {'detail': {'error': 'session-store-unavailable'}}


def test_summary_allows_repeated_patient_but_rejects_other_identity():
    patient = {'resource': {'resourceType': 'Patient', 'id': 'synthetic'}}
    assert bff._patient_id({'entry': [patient, patient]}) == 'synthetic'
    assert bff._patient_id({'entry': [patient, {'resource': {'resourceType': 'Patient', 'id': 'other'}}]}) is None
    assert bff._patient_id({'entry': [patient, {'resource': {'resourceType': 'Patient'}}]}) is None


def test_discovery_failure_does_not_guess_provider_endpoints(browser, monkeypatch):
    monkeypatch.setattr(bff, '_http', httpx.AsyncClient(transport=httpx.MockTransport(
        lambda request: httpx.Response(503))))
    response = browser.get('/api/v1/launch', params={'iss':'https://ehr.example/fhir/R4/', 'launch':'synthetic'})
    assert response.status_code == 503
    assert response.json() == {'detail':{'error':'smart-unconfigured'}}


def test_persistent_launch_requires_session_key(browser, monkeypatch):
    monkeypatch.setattr(bff, '_phi_store', object())
    monkeypatch.setattr(bff, 'SESSION_SIGNING_KEY', '')
    response = browser.get('/api/v1/launch', params={'iss':'https://ehr.example/fhir/R4/', 'launch':'synthetic'})
    assert response.status_code == 503
    assert response.json() == {'detail':{'error':'signing-key-unconfigured'}}


def test_unsigned_ips_cannot_become_signed_run_metadata(browser, monkeypatch):
    from unittest.mock import Mock
    store = Mock()
    store.get.side_effect = KeyError('no run.json')
    monkeypatch.setattr(bff, '_phi_store', store)
    monkeypatch.setattr(bff, 'SESSION_SIGNING_KEY', 'synthetic-session-key')
    assert bff.run_metadata('planted-run') is None
    assert store.get.call_args.args == ('planted-run/run.json',)
    store.put.assert_not_called()


def test_writer_module_defaults_to_secure_cookies(monkeypatch):
    import importlib.util
    import sys
    from pathlib import Path

    from starlette.responses import Response
    monkeypatch.delenv('SESSION_COOKIE_SECURE', raising=False)
    monkeypatch.delenv('MINIO_ENDPOINT', raising=False)
    monkeypatch.delenv('SONATAFLOW_URL', raising=False)
    monkeypatch.setenv('ACP_PUBLIC_ORIGIN','https://writer.example')
    spec=importlib.util.spec_from_file_location('writer_secure_cookie_bff',Path(bff.__file__))
    module=importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules,spec.name,module)
    spec.loader.exec_module(module)
    assert module.SESSION_COOKIE_SECURE is True
    _,cookie=module._sessions.create('patient','synthetic')
    response=Response()
    module._sessions.set_cookie(response,cookie)
    for attribute in ('Secure','HttpOnly','SameSite=lax','Path=/'):
        assert attribute in response.headers['set-cookie']


@pytest.mark.parametrize('origin', ['https://writer.example', 'https://writer.apps.cluster.example', ''])
def test_service_refuses_to_start_with_direct_ips_off_localhost(origin):
    """The import-time guard: a cluster deployment cannot enable direct IPS."""
    import os
    import subprocess
    import sys

    env = {**os.environ, 'ACP_ALLOW_DIRECT_IPS': 'true', 'ACP_PUBLIC_ORIGIN': origin, 'MINIO_ENDPOINT': '', 'SONATAFLOW_URL': ''}
    result = subprocess.run(
        [sys.executable, '-c', 'import acp_writer.services.bff'],
        env=env, capture_output=True, text=True, timeout=120,
    )
    assert result.returncode != 0
    assert 'ACP_ALLOW_DIRECT_IPS requires a localhost ACP_PUBLIC_ORIGIN' in result.stderr


def test_service_starts_with_direct_ips_on_localhost():
    import os
    import subprocess
    import sys

    env = {**os.environ, 'ACP_ALLOW_DIRECT_IPS': 'true', 'ACP_PUBLIC_ORIGIN': 'http://localhost:3001',
           'SESSION_COOKIE_SECURE': 'false', 'MINIO_ENDPOINT': '', 'SONATAFLOW_URL': ''}
    result = subprocess.run(
        [sys.executable, '-c', 'import acp_writer.services.bff as b; assert b._direct_ips_allowed()'],
        env=env, capture_output=True, text=True, timeout=120,
    )
    assert result.returncode == 0, result.stderr[-400:]
