"""Crash, retry, and reference-rewrite checks for FHIR automation publication."""

from base64 import b64encode
from copy import deepcopy
from datetime import datetime, timezone
from types import SimpleNamespace
from urllib.parse import parse_qs

import requests

from acp_writer.services.ai_transparency import (
    ACP_CS_BASE,
    ACP_EXT_BASE,
    AUTOMATION_ID_SYSTEM,
    AUTOMATION_REVISION_SYSTEM,
    AUTOMATION_TEMPLATE_EXT,
    AUTOMATION_INPUT_SYSTEM,
)
from acp_writer.services.automation_publisher import AutomationPublisher
from acp_writer.services.job_store import JobStore


def _bundle():
    task_urn = "urn:uuid:task-1"
    doc_urn = "urn:uuid:doc-1"
    careplan_urn = "urn:uuid:careplan-1"
    patient_urn = "urn:uuid:patient-1"
    xml = "<bpmn:definitions xmlns:bpmn='http://www.omg.org/spec/BPMN/20100524/MODEL'/>"
    task = {
        "resourceType": "Task",
        "id": "task-1",
        "identifier": [
            {"system": AUTOMATION_ID_SYSTEM, "value": "automation-1"},
            {"system": AUTOMATION_REVISION_SYSTEM, "value": "0123456789ab"},
        ],
        "extension": [{
            "url": AUTOMATION_TEMPLATE_EXT,
            "extension": [
                {"url": "templateId", "valueString": "template-1"},
                {"url": "version", "valueString": "abcdef012345"},
                {"url": "sourceCpg", "valueString": "cpg-1"},
            ],
        }],
        "status": "requested",
        "intent": "plan",
        "for": {"reference": patient_urn},
        "focus": {"reference": careplan_urn},
        "basedOn": [{"reference": careplan_urn}],
        "input": [{
            "type": {"coding": [{"system": AUTOMATION_INPUT_SYSTEM, "code": "process-definition"}]},
            "valueReference": {"reference": doc_urn},
        }],
    }
    document = {
        "resourceType": "DocumentReference",
        "id": "doc-1",
        "status": "current",
        "content": [{"attachment": {
            "contentType": "application/xml",
            "data": b64encode(xml.encode()).decode(),
        }}],
        "subject": {"reference": patient_urn},
        "context": {"related": [{"reference": careplan_urn}, {"reference": task_urn}]},
    }
    careplan = {
        "resourceType": "CarePlan",
        "id": "careplan-1",
        "identifier": [{"system": f"{ACP_CS_BASE}/careplan-id", "value": "cp-1"}],
        "subject": {"reference": patient_urn},
        "activity": [{
            "id": "activity-1",
            "extension": [{
                "url": f"{ACP_EXT_BASE}/activity-automation",
                "extension": [
                    {"url": "definition", "valueReference": {"reference": doc_urn}},
                    {"url": "instance", "valueReference": {"reference": task_urn}},
                    {"url": "status", "valueCode": "enabled"},
                ],
            }],
        }],
    }
    return {
        "resourceType": "Bundle",
        "type": "transaction",
        "entry": [
            {
                "fullUrl": patient_urn,
                "resource": {"resourceType": "Patient", "id": "patient-1"},
                "request": {
                    "method": "POST",
                    "url": "Patient",
                    "ifNoneExist": "identifier=http://hospital.example/mrn|x",
                },
            },
            {"fullUrl": careplan_urn, "resource": careplan},
            {"fullUrl": doc_urn, "resource": document},
            {"fullUrl": task_urn, "resource": task},
        ],
    }


def _response(bundle):
    locations = {
        "Patient": "Patient/patient-server",
        "CarePlan": "CarePlan/careplan-server",
        "DocumentReference": "DocumentReference/doc-server",
        "Task": "Task/task-server",
    }
    return {"entry": [
        {"response": {"location": locations[entry["resource"]["resourceType"]] + "/_history/1"}}
        for entry in bundle["entry"]
    ]}


class _Client:
    def __init__(self, *, get_result=None, post_status=201, resources=None):
        self.get_result = get_result
        self.post_status = post_status
        self.resources = resources or {}
        self.posts = []
        self.gets = []

    def get(self, url, **kwargs):
        self.gets.append((url, kwargs))
        resource = next(
            (item for ref, item in self.resources.items() if url.endswith("/" + ref)),
            None,
        )
        if resource is not None:
            return SimpleNamespace(
                status_code=200, json=lambda: resource, raise_for_status=lambda: None,
            )
        if self.get_result is not None:
            return SimpleNamespace(
                status_code=200,
                json=lambda: self.get_result,
                raise_for_status=lambda: None,
            )
        if self.resources:
            return SimpleNamespace(
                status_code=404, json=lambda: {}, raise_for_status=lambda: None,
            )
        return SimpleNamespace(
            status_code=200,
            json=lambda: {"entry": []},
            raise_for_status=lambda: None,
        )

    def post(self, url, **kwargs):
        self.posts.append((url, kwargs))
        return SimpleNamespace(
            status_code=self.post_status,
            content=b"{}",
            text="service unavailable",
            json=lambda: {"status": "accepted"},
        )


_APPROVAL_RECORD = {
    "issuer": "",
    "sessionSubject": "patient-1",
    "destination": {
        "issuer": "",
        "patientId": "patient-1",
        "mode": "standalone",
        "patientIdentifierHashes": [],
    },
}
_VERIFIED = {"status": "verified", "checked": 1, "unresolved": []}


def _publisher(tmp_path, *, automation_url="http://automation", automation_token="test-token"):
    return AutomationPublisher(
        JobStore(directory=tmp_path),
        fhir_url="http://fhir/fhir/R4",
        automation_url=automation_url,
        automation_token=automation_token,
    )


def _job(publisher, *, revisions=None, bundle=None):
    return publisher.start_approval(
        "cp-1",
        revisions if revisions is not None else [{"automation_id": "automation-1", "revision": "0123456789ab"}],
        {"display": "Dr Example"},
        datetime(2026, 10, 9, tzinfo=timezone.utc),
        bundle=bundle or _bundle(),
        approval_record=_APPROVAL_RECORD,
    )


def _record(publisher, job, response=None, *, verification=_VERIFIED):
    return publisher.record_write(
        job,
        response if response is not None else _response(job["bundle"]),
        verification=verification,
    )


def _bundle_without_automations():
    bundle = _bundle()
    bundle["entry"] = [
        entry for entry in bundle["entry"]
        if (entry.get("resource") or {}).get("resourceType") in {"Patient", "CarePlan"}
    ]
    careplan = next(
        entry["resource"] for entry in bundle["entry"]
        if entry["resource"].get("resourceType") == "CarePlan"
    )
    for activity in careplan.get("activity", []):
        activity["extension"] = []
    return bundle


def test_start_approval_persists_before_any_external_write(tmp_path):
    publisher = _publisher(tmp_path)
    job = _job(publisher)
    assert job["state"] == "approving"
    assert publisher.store.get("cp-1", job["job_id"])["bundle"] == _bundle()


def test_duplicate_approval_uses_same_job_without_creating_another(tmp_path):
    publisher = _publisher(tmp_path)
    first = _job(publisher)
    second = _job(publisher)
    assert first["job_id"] == second["job_id"]
    assert len(publisher.store.list("cp-1")) == 1


def test_record_write_rewrites_task_and_document_references(tmp_path):
    publisher = _publisher(tmp_path)
    job = _job(publisher)
    pending = _record(publisher, job)
    assert pending["state"] == "pending"
    item = pending["publication_payload"]["automations"][0]
    assert item["task"]["id"] == "task-server"
    assert item["task"]["for"]["reference"] == "Patient/patient-server"
    assert item["task"]["basedOn"][0]["reference"] == "CarePlan/careplan-server"
    assert item["task"]["focus"]["reference"] == "CarePlan/careplan-server"
    assert item["task"]["input"][0]["valueReference"]["reference"] == "DocumentReference/doc-server"
    assert item["document_reference"]["id"] == "doc-server"
    assert item["document_reference"]["context"]["related"] == [
        {"reference": "CarePlan/careplan-server"},
        {"reference": "Task/task-server"},
    ]
    assert item["activity_ids"] == ["activity-1"]


def test_successful_publish_uses_job_id_as_idempotency_key(tmp_path):
    publisher = _publisher(tmp_path)
    job = _job(publisher)
    pending = _record(publisher, job)
    client = _Client()
    result = publisher.publish(pending, client)
    assert result["state"] == "published"
    assert client.posts[0][1]["headers"] == {
        "Idempotency-Key": job["job_id"],
        "X-Automation-Token": "test-token",
    }
    assert client.posts[0][1]["timeout"] == 5
    assert client.posts[0][1]["allow_redirects"] is False
    stored = publisher.store.get("cp-1", job["job_id"])
    assert "test-token" not in repr(stored)


def test_publish_redirect_is_not_followed_and_remains_retryable(tmp_path):
    publisher = _publisher(tmp_path)
    job = _job(publisher)
    pending = _record(publisher, job)
    client = _Client(post_status=302)

    result = publisher.publish(pending, client)

    assert result["state"] == "pending"
    assert client.posts[0][1]["allow_redirects"] is False


def test_withdraw_uses_auth_header_without_following_redirects(tmp_path):
    publisher = _publisher(tmp_path)
    client = _Client(post_status=302)

    result = publisher.withdraw("cp-1", client)

    assert result["receiver_status"] == 302
    assert client.posts[0][1]["headers"] == {"X-Automation-Token": "test-token"}
    assert client.posts[0][1]["allow_redirects"] is False
    assert "test-token" not in repr(publisher.store.get_withdrawal("cp-1"))


def test_automation_configuration_normalizes_blank_values_and_explicit_empty_disables_env(tmp_path, monkeypatch):
    from acp_writer.services import automation_publisher as publisher_module

    monkeypatch.setattr(publisher_module, "AUTOMATION_SERVICE_URL", " http://configured/ ")
    monkeypatch.setattr(publisher_module, "AUTOMATION_SERVICE_TOKEN", " configured-token ")
    inherited = AutomationPublisher(JobStore(directory=tmp_path))
    disabled = AutomationPublisher(
        JobStore(directory=tmp_path / "disabled"),
        automation_url="  ",
        automation_token="\t",
    )

    assert inherited.automation_url == "http://configured"
    assert inherited.automation_token == "configured-token"
    assert disabled.automation_url is None
    assert disabled.automation_token is None

    monkeypatch.setattr(publisher_module, "AUTOMATION_SERVICE_URL", "")
    monkeypatch.setattr(publisher_module, "AUTOMATION_SERVICE_TOKEN", "")
    unconfigured = AutomationPublisher(JobStore(directory=tmp_path / "unconfigured"))
    assert unconfigured.automation_url is None
    assert unconfigured.automation_token is None


def test_record_write_without_revisions_is_not_applicable_without_automation_configuration(tmp_path):
    publisher = _publisher(tmp_path, automation_url="", automation_token="")
    job = _job(publisher, revisions=[], bundle=_bundle_without_automations())
    client = _Client()

    result = _record(publisher, job)
    assert result["state"] == "not-applicable"
    assert "configuration_reason" not in result
    assert publisher.publish(result, client)["state"] == "not-applicable"
    publisher.schedule_retries(result, client)
    assert client.posts == []


def test_missing_url_takes_precedence_and_never_sends_or_schedules(tmp_path, monkeypatch):
    publisher = _publisher(tmp_path, automation_url=" ", automation_token="")
    job = _job(publisher)
    job["last_error"] = "stale publication error"
    result = _record(publisher, job)
    client = _Client()

    def unexpected_thread(*args, **kwargs):
        raise AssertionError("disabled publication must not start a retry thread")

    monkeypatch.setattr("acp_writer.services.automation_publisher.threading.Thread", unexpected_thread)
    assert result["state"] == "unconfigured"
    assert result["configuration_reason"] == "missing-url"
    assert "last_error" not in result
    assert publisher.publish(result, client)["state"] == "unconfigured"
    publisher.schedule_retries(result, client)
    assert client.posts == []


def test_missing_token_is_terminal_without_automation_request(tmp_path):
    publisher = _publisher(tmp_path, automation_token="\n")
    job = _job(publisher)
    client = _Client()

    result = _record(publisher, job)

    assert result["state"] == "unconfigured"
    assert result["configuration_reason"] == "missing-token"
    assert publisher.publish(result, client)["state"] == "unconfigured"
    assert client.posts == []


def test_terminal_states_are_preserved_and_never_scheduled(tmp_path, monkeypatch):
    publisher = _publisher(tmp_path)
    client = _Client()
    monkeypatch.setattr("acp_writer.services.automation_publisher.time.sleep", lambda _delay: None)

    def unexpected_thread(*args, **kwargs):
        raise AssertionError("terminal publication state must not start a retry thread")

    monkeypatch.setattr("acp_writer.services.automation_publisher.threading.Thread", unexpected_thread)
    for state in ("published", "withdrawn", "unconfigured", "not-applicable"):
        job = _job(publisher)
        terminal = {**job, "state": state, "last_error": "stale error"}
        publisher.store.put(terminal)
        result = publisher.publish(terminal, client)
        publisher.schedule_retries(result, client)
        publisher._retry_worker("cp-1", job["job_id"], client)
        assert result["state"] == state
        assert publisher.store.get("cp-1", job["job_id"])["state"] == state

    assert client.posts == []


def test_retry_prefers_existing_pending_or_failed_jobs_over_newer_terminal_jobs(tmp_path):
    publisher = _publisher(tmp_path)
    retryable = _job(publisher)
    pending = _record(publisher, retryable)
    terminal = _job(
        publisher,
        revisions=[{"automation_id": "automation-2", "revision": "abcdef012345"}],
    )
    terminal.update({"state": "published", "updated_at": "9999-01-01T00:00:00+00:00"})
    publisher.store.put(terminal)
    client = _Client()

    result = publisher.retry("cp-1", client)

    assert result["job_id"] == pending["job_id"]
    assert result["state"] == "published"
    assert len(client.posts) == 1


def test_tombstone_prevents_publication_send(tmp_path):
    publisher = _publisher(tmp_path)
    job = _job(publisher)
    pending = _record(publisher, job)
    client = _Client()
    publisher.withdraw("cp-1", client)
    client.posts.clear()
    result = publisher.publish(pending, client)
    assert result["state"] == "withdrawn"
    assert client.posts == []


def test_withdraw_without_configuration_persists_tombstone_and_marks_jobs(tmp_path):
    publisher = _publisher(tmp_path, automation_url="", automation_token="")
    job = _job(publisher)
    pending = _record(publisher, job)
    client = _Client()

    result = publisher.withdraw("cp-1", client)

    assert result["status"] == "withdrawn"
    assert result["remote_status"] == "unconfigured"
    assert publisher.store.get_withdrawal("cp-1")["status"] == "withdrawn"
    assert publisher.store.get("cp-1", job["job_id"])["state"] == "withdrawn"
    assert publisher.retry("cp-1", client)["state"] == "withdrawn"
    assert client.posts == []


def test_approving_recovery_lookup_failure_does_not_resend_or_publish(tmp_path):
    publisher = _publisher(tmp_path, automation_url="", automation_token="")
    job = _job(publisher)
    calls = []

    class FailedFhirClient:
        def get(self, url, **kwargs):
            calls.append(("get", url))
            raise requests.ConnectionError("offline")

        def post(self, url, **kwargs):
            calls.append(("post", url))
            raise AssertionError("uncertain FHIR write must not be replayed")

    automation = _Client()
    publisher.reconcile_on_start(FailedFhirClient(), automation)

    assert calls == [("get", "http://fhir/fhir/R4/CarePlan")]
    assert publisher.store.get("cp-1", job["job_id"])["state"] == "approving"
    assert automation.posts == []


def test_approving_recovery_still_queries_fhir_when_automation_is_unconfigured(tmp_path, monkeypatch):
    publisher = _publisher(tmp_path, automation_url="", automation_token="")
    job = _job(publisher)
    careplan = deepcopy(job["bundle"]["entry"][1]["resource"])
    careplan["id"] = "careplan-server"
    careplan["subject"]["reference"] = "Patient/patient-server"
    fhir = _Client(get_result={"entry": [{"resource": careplan}]})
    automation = _Client()
    scheduled = []
    monkeypatch.setattr(publisher, "schedule_retries", lambda *args: scheduled.append(args))

    publisher.reconcile_on_start(fhir, automation)

    current = publisher.store.get("cp-1", job["job_id"])
    assert fhir.gets[0][0] == "http://fhir/fhir/R4/CarePlan"
    assert len(fhir.gets) >= 1
    assert fhir.posts == []
    assert current["state"] == "unconfigured"
    assert current["configuration_reason"] == "missing-url"
    assert automation.posts == []
    assert scheduled == []


def test_approving_recovery_resends_confirmed_absent_fhir_write_without_automation(tmp_path, monkeypatch):
    publisher = _publisher(tmp_path, automation_url="", automation_token="")
    job = _job(publisher)
    transaction_response = _response(job["bundle"])

    class FhirClient(_Client):
        def post(self, url, **kwargs):
            self.posts.append((url, kwargs))
            return SimpleNamespace(
                status_code=201,
                json=lambda: transaction_response,
                raise_for_status=lambda: None,
            )

    fhir = FhirClient(get_result={"entry": []})
    automation = _Client()
    scheduled = []
    monkeypatch.setattr(publisher, "schedule_retries", lambda *args: scheduled.append(args))

    publisher.reconcile_on_start(fhir, automation)

    current = publisher.store.get("cp-1", job["job_id"])
    assert len(fhir.gets) >= 1
    assert len(fhir.posts) == 1
    assert current["state"] == "unconfigured"
    assert current["configuration_reason"] == "missing-url"
    assert automation.posts == []
    assert scheduled == []


def test_crash_after_fhir_write_redrive_recovers_without_duplicate_transaction(tmp_path):
    publisher = _publisher(tmp_path)
    job = _job(publisher)
    recovered_careplan = deepcopy(job["bundle"]["entry"][1]["resource"])
    recovered_careplan["id"] = "careplan-server"
    recovered_careplan["subject"]["reference"] = "Patient/patient-server"
    for activity in recovered_careplan["activity"]:
        for extension in activity.get("extension", []):
            for item in extension.get("extension", []):
                reference = item.get("valueReference", {}).get("reference")
                if reference == "urn:uuid:doc-1":
                    item["valueReference"]["reference"] = "DocumentReference/doc-server"
                elif reference == "urn:uuid:task-1":
                    item["valueReference"]["reference"] = "Task/task-server"
    fhir = _Client(
        get_result={"entry": [{"resource": recovered_careplan}]},
        resources={
            "CarePlan/careplan-server": recovered_careplan,
            "Patient/patient-server": {"resourceType": "Patient"},
        },
    )
    automation = _Client()
    publisher.reconcile_on_start(fhir, automation)
    current = publisher.store.get("cp-1", job["job_id"])
    assert current["state"] == "published"
    assert fhir.gets[0][1]["params"]["identifier"].endswith("|cp-1")
    assert fhir.posts == [], "the transaction already exists on FHIR and must not be posted again"
    assert len(automation.posts) == 1
    payload = current["publication_payload"]["automations"][0]
    assert payload["task"]["focus"]["reference"] == "CarePlan/careplan-server"

    def references_with_urn(value):
        if isinstance(value, dict):
            for child in value.values():
                yield from references_with_urn(child)
        elif isinstance(value, list):
            for child in value:
                yield from references_with_urn(child)
        elif isinstance(value, str) and value.startswith("urn:uuid:"):
            yield value

    assert list(references_with_urn(payload["task"])) == []
    assert list(references_with_urn(payload["document_reference"])) == []


def test_approval_recovery_reuses_writer_auth_headers(tmp_path, monkeypatch):
    publisher = _publisher(tmp_path)
    job = _job(publisher)
    recovered_careplan = deepcopy(job["bundle"]["entry"][1]["resource"])
    recovered_careplan["id"] = "careplan-server"
    recovered_careplan["subject"]["reference"] = "Patient/patient-server"
    fhir = _Client(get_result={"entry": [{"resource": recovered_careplan}]})
    monkeypatch.setattr(
        "acp_writer.nodes.fhir_server_writer._get_auth_headers",
        lambda: {"Authorization": "Bearer test-token"},
    )

    recovered, lookup_ok = publisher.recover_approval_if_written(job, fhir)

    assert lookup_ok is True
    assert recovered is not None
    assert fhir.gets[0][1]["headers"] == {"Authorization": "Bearer test-token"}


def test_approving_job_reconcile_redrives_when_fhir_has_no_matching_careplan(tmp_path):
    publisher = _publisher(tmp_path)
    job = _job(publisher)
    transaction_response = _response(job["bundle"])

    class FhirClient(_Client):
        def post(self, url, **kwargs):
            self.posts.append((url, kwargs))
            return SimpleNamespace(
                status_code=201,
                json=lambda: transaction_response,
                raise_for_status=lambda: None,
            )

    fhir = FhirClient(
        get_result={"entry": []},
        resources={
            "CarePlan/careplan-server": {
                "resourceType": "CarePlan",
                "subject": {"reference": "Patient/patient-server"},
            },
            "Patient/patient-server": {"resourceType": "Patient"},
        },
    )
    automation = _Client()
    publisher.reconcile_on_start(fhir, automation)
    current = publisher.store.get("cp-1", job["job_id"])
    assert current["state"] == "published"
    assert len(fhir.posts) == 1
    assert len(automation.posts) == 1


def test_pending_job_is_resumed_on_startup(tmp_path, monkeypatch):
    publisher = _publisher(tmp_path)
    job = _job(publisher)
    pending = _record(publisher, job)
    publisher.store.put(pending)
    scheduled = []
    monkeypatch.setattr(publisher, "schedule_retries", lambda current, client: scheduled.append(current))
    client = _Client(post_status=503)
    publisher.reconcile_on_start(_Client(), client)
    assert len(client.posts) == 1
    assert scheduled


def test_pending_job_restart_marks_unconfigured_without_fhir_or_automation_calls(tmp_path):
    configured = _publisher(tmp_path)
    job = _job(configured)
    pending = _record(configured, job)
    disabled = AutomationPublisher(
        configured.store,
        fhir_url="http://fhir/fhir/R4",
        automation_url="http://automation",
        automation_token="",
    )
    fhir = _Client()
    automation = _Client()

    disabled.reconcile_on_start(fhir, automation)

    current = configured.store.get("cp-1", job["job_id"])
    assert pending["state"] == "pending"
    assert current["state"] == "unconfigured"
    assert current["configuration_reason"] == "missing-token"
    assert fhir.gets == []
    assert fhir.posts == []
    assert automation.posts == []


def test_retry_worker_uses_backoff_and_marks_exhausted_job_failed(tmp_path, monkeypatch):
    publisher = _publisher(tmp_path)
    job = _job(publisher)
    pending = _record(publisher, job)
    pending["publish_attempts"] = 1
    publisher.store.put(pending)
    delays = []
    monkeypatch.setattr("acp_writer.services.automation_publisher.time.sleep", delays.append)
    client = _Client(post_status=503)
    publisher._retry_worker("cp-1", job["job_id"], client)
    current = publisher.store.get("cp-1", job["job_id"])
    assert delays == [2, 8, 30]
    assert current["publish_attempts"] == 4
    assert current["state"] == "failed"


def test_publish_refuses_a_job_without_a_verified_readback(tmp_path):
    publisher = _publisher(tmp_path)
    job = _job(publisher)
    pending = publisher.record_write(
        job, _response(job["bundle"]),
        verification={"status": "unavailable", "checked": 0, "unresolved": []},
    )
    client = _Client()

    result = publisher.publish(pending, client)

    assert client.posts == []
    assert result["state"] == "pending"
    assert result["last_error"] == "write-unverified"


def test_reconcile_verifies_a_written_job_before_it_publishes(tmp_path):
    publisher = _publisher(tmp_path)
    job = _job(publisher)
    pending = publisher.record_write(job, _response(job["bundle"]), verification=None)
    publisher.store.put(pending)
    fhir = _Client(resources={
        "CarePlan/careplan-server": {
            "resourceType": "CarePlan",
            "subject": {"reference": "Patient/patient-server"},
        },
        "Patient/patient-server": {"resourceType": "Patient"},
    })
    automation = _Client()

    publisher.reconcile_on_start(fhir, automation)

    current = publisher.store.get("cp-1", job["job_id"])
    assert current["verification"]["status"] == "verified"
    assert current["state"] == "published"
    assert len(automation.posts) == 1


def test_reconcile_publishes_nothing_when_the_readback_fails(tmp_path):
    publisher = _publisher(tmp_path)
    job = _job(publisher)
    pending = publisher.record_write(job, _response(job["bundle"]), verification=None)
    publisher.store.put(pending)
    fhir = _Client(resources={
        "CarePlan/careplan-server": {
            "resourceType": "CarePlan",
            "subject": {"reference": "Patient/patient-server"},
        },
    })
    automation = _Client()

    publisher.reconcile_on_start(fhir, automation)

    current = publisher.store.get("cp-1", job["job_id"])
    assert current["verification"]["status"] == "failed"
    assert current["state"] == "pending"
    assert current["last_error"] == "write-unverified"
    assert automation.posts == []


def test_reconcile_verifies_a_written_plan_with_no_automations(tmp_path):
    publisher = _publisher(tmp_path)
    job = _job(publisher, revisions=[], bundle=_bundle_without_automations())
    pending = publisher.record_write(
        job, _response(job["bundle"]), verification=None,
    )
    publisher.store.put(pending)
    assert pending["state"] == "not-applicable"
    fhir = _Client(resources={
        "CarePlan/careplan-server": {
            "resourceType": "CarePlan",
            "subject": {"reference": "Patient/patient-server"},
        },
        "Patient/patient-server": {"resourceType": "Patient"},
    })

    publisher.reconcile_on_start(fhir, _Client())

    current = publisher.store.get("cp-1", job["job_id"])
    assert current["verification"]["status"] == "verified"
    assert current["state"] == "not-applicable"


def test_reconciler_does_not_replay_a_write_whose_destination_check_fails(tmp_path):
    publisher = _publisher(tmp_path)
    forged_record = {
        "issuer": "https://issuer.example",
        "sessionSubject": "patient-1",
        "destination": {
            "issuer": "https://other.example",
            "patientId": "patient-1",
            "mode": "standalone",
            "patientIdentifierHashes": [],
        },
    }
    job = publisher.start_approval(
        "cp-1",
        [{"automation_id": "automation-1", "revision": "0123456789ab"}],
        {"display": "Dr Example"},
        datetime(2026, 10, 9, tzinfo=timezone.utc),
        bundle=_bundle(),
        approval_record=forged_record,
    )
    fhir = _Client(get_result={"entry": []})

    publisher.reconcile_on_start(fhir, _Client())

    current = publisher.store.get("cp-1", job["job_id"])
    assert current["state"] == "refused"
    assert current["last_error"] == "destination-mismatch"
    assert fhir.posts == []

    # A refused job is terminal: a second reconcile must not replay it.
    publisher.reconcile_on_start(fhir, _Client())
    assert publisher.store.get("cp-1", job["job_id"])["state"] == "refused"
    assert fhir.posts == []


def _literal_bundle():
    bundle = _bundle()
    bundle["entry"] = [
        entry for entry in bundle["entry"]
        if (entry.get("resource") or {}).get("resourceType") != "Patient"
    ]
    for entry in bundle["entry"]:
        resource = entry["resource"]
        if resource.get("subject", {}).get("reference") == "urn:uuid:patient-1":
            resource["subject"]["reference"] = "Patient/patient-1"
        if resource.get("for", {}).get("reference") == "urn:uuid:patient-1":
            resource["for"]["reference"] = "Patient/patient-1"
    return bundle


def test_recovery_of_a_literal_mode_job_succeeds(tmp_path, monkeypatch):
    monkeypatch.setenv("ACP_WRITE_TARGET_ISSUERS", "https://issuer.example")
    literal_record = {
        "issuer": "https://issuer.example",
        "sessionSubject": "patient-1",
        "destination": {
            "issuer": "https://issuer.example",
            "patientId": "patient-1",
            "mode": "destination",
            "patientIdentifierHashes": [],
        },
    }
    publisher = _publisher(tmp_path)
    job = publisher.start_approval(
        "cp-1",
        [{"automation_id": "automation-1", "revision": "0123456789ab"}],
        {"display": "Dr Example"},
        datetime(2026, 10, 9, tzinfo=timezone.utc),
        bundle=_literal_bundle(),
        approval_record=literal_record,
    )
    recovered_careplan = deepcopy(job["bundle"]["entry"][0]["resource"])
    recovered_careplan["id"] = "careplan-server"
    for activity in recovered_careplan["activity"]:
        for extension in activity.get("extension", []):
            for item in extension.get("extension", []):
                reference = item.get("valueReference", {}).get("reference")
                if reference == "urn:uuid:doc-1":
                    item["valueReference"]["reference"] = "DocumentReference/doc-server"
                elif reference == "urn:uuid:task-1":
                    item["valueReference"]["reference"] = "Task/task-server"
    fhir = _Client(
        get_result={"entry": [{"resource": recovered_careplan}]},
        resources={
            "CarePlan/careplan-server": recovered_careplan,
            "Patient/patient-1": {"resourceType": "Patient"},
        },
    )
    automation = _Client()

    publisher.reconcile_on_start(fhir, automation)

    current = publisher.store.get("cp-1", job["job_id"])
    assert fhir.posts == []
    assert current["publication_payload"]["patient_server_id"] == "Patient/patient-1"
    assert current["verification"]["status"] == "verified"
    assert current["state"] == "published"


def _rewrite_urns(value, ids):
    if isinstance(value, dict):
        return {key: _rewrite_urns(item, ids) for key, item in value.items()}
    if isinstance(value, list):
        return [_rewrite_urns(item, ids) for item in value]
    if isinstance(value, str):
        return ids.get(value, value)
    return value


def _served_resources(bundle, response):
    ids = {}
    for source, result in zip(bundle["entry"], response["entry"]):
        parts = (result.get("response") or {}).get("location", "").split("/")
        ids[source["fullUrl"]] = f"{parts[0]}/{parts[1]}"
    resources = {}
    for entry in bundle["entry"]:
        reference = ids[entry["fullUrl"]]
        resource = _rewrite_urns(deepcopy(entry["resource"]), ids)
        resource["id"] = reference.split("/")[1]
        resources[reference] = resource
    return resources


def test_retry_reverifies_an_unavailable_readback_and_publishes(tmp_path):
    publisher = _publisher(tmp_path)
    job = _job(publisher)
    response = _response(job["bundle"])
    job = publisher.record_write(
        job, response,
        verification={"status": "unavailable", "checked": 0, "unresolved": []},
    )
    assert job["state"] == "pending"
    fhir = _Client(resources=_served_resources(job["bundle"], response))
    automation = _Client()

    result = publisher.retry("cp-1", client=automation, fhir_client=fhir)

    assert result["verification"]["status"] == "verified"
    assert result["state"] == "published"
    assert len(automation.posts) == 1


def test_retry_does_not_reverify_a_definitively_failed_readback(tmp_path):
    publisher = _publisher(tmp_path)
    job = _job(publisher)
    response = _response(job["bundle"])
    failed = {
        "status": "failed", "checked": 1,
        "unresolved": [{"from": "bundle", "path": "entry", "reference": "x", "reason": "missing-reference"}],
    }
    job = publisher.record_write(job, response, verification=failed)
    fhir = _Client(resources=_served_resources(job["bundle"], response))

    result = publisher.retry("cp-1", client=_Client(), fhir_client=fhir)

    assert fhir.gets == [], "a failed readback is definitive and must not be re-read"
    assert result["verification"]["status"] == "failed"
    assert result["last_error"] == "write-unverified"
    assert result["state"] != "published"


def test_retry_worker_reverifies_until_the_readback_succeeds(tmp_path, monkeypatch):
    publisher = _publisher(tmp_path)
    job = _job(publisher)
    response = _response(job["bundle"])
    job = publisher.record_write(
        job, response,
        verification={"status": "unavailable", "checked": 0, "unresolved": []},
    )
    resources = _served_resources(job["bundle"], response)

    class Flaky(_Client):
        def __init__(self, served):
            super().__init__(resources=served)
            self.fail_next = True

        def get(self, url, **kwargs):
            if self.fail_next:
                self.fail_next = False
                self.gets.append((url, kwargs))
                return SimpleNamespace(
                    status_code=503, json=lambda: {}, raise_for_status=lambda: None,
                )
            return super().get(url, **kwargs)

    fhir = Flaky(resources)
    automation = _Client()
    monkeypatch.setattr(
        "acp_writer.services.automation_publisher.time.sleep", lambda _seconds: None,
    )

    publisher._retry_worker("cp-1", job["job_id"], automation, fhir)

    current = publisher.store.get("cp-1", job["job_id"])
    assert current["verification"]["status"] == "verified"
    assert current["state"] == "published"
    assert len(automation.posts) == 1


# ── F5: recovery completes the id map from the destination ──────────────────

def _recovery_bundle():
    from acp_writer.planning_brief import (
        ActivityType,
        FHIRCode,
        PlanActivity,
        PlanGoal,
        PlanningBrief,
        TargetValue,
    )
    from acp_writer.validators.fhir_bundle_builder import build_fhir_bundle
    from tests.test_fhir_automation_shapes import _automation

    brief = PlanningBrief(
        patient_reference="Patient/example",
        applicable_cpgs=["SYN-CPG-1"],
        goals=[PlanGoal(
            description="Synthetic goal",
            target_measure_code=FHIRCode(system="http://loinc.org", code="8480-6"),
            target_value=TargetValue(high=140, unit="mmHg"),
            source_cpg="SYN-CPG-1",
            source_recommendation_id="rec-goal",
        )],
        activities=[PlanActivity(
            id="activity-1",
            type=ActivityType.MONITORING,
            description="Monitor home blood pressure",
            source_cpg="SYN-CPG-1",
            source_recommendation_id="rec-act",
            automations=[_automation()],
        )],
    )
    return build_fhir_bundle(
        brief,
        patient_demographics={
            "id": "example",
            "identifiers": [{"system": "http://hospital.example/mrn", "value": "MRN-1"}],
        },
        model_id="test-model",
        prompts={"activity-1:home-bp-monitoring:synthesis:1": "synthetic prompt"},
        careplan_id="cp-recover",
    )


def _realistic_recovery_bundle(monkeypatch):
    from acp_writer.planning_brief import (
        ActivityType,
        ConflictEntry,
        FHIRCode,
        PlanActivity,
        PlanGoal,
        PlanningBrief,
        TargetValue,
    )
    from acp_writer.validators.fhir_bundle_builder import build_fhir_bundle
    from tests.test_fhir_automation_shapes import _automation

    monkeypatch.setenv("LLM_MODEL_CARD_URL", "https://models.example.test/card")
    brief = PlanningBrief(
        patient_reference="Patient/example",
        applicable_cpgs=["SYN-CPG-1"],
        goals=[PlanGoal(
            description="Synthetic goal",
            target_measure_code=FHIRCode(system="http://loinc.org", code="8480-6"),
            target_value=TargetValue(high=140, unit="mmHg"),
            source_cpg="SYN-CPG-1",
            source_recommendation_ids=["rec-goal-a", "rec-goal-b"],
        )],
        activities=[
            PlanActivity(
                id="activity-1",
                type=ActivityType.MONITORING,
                description="Monitor home blood pressure",
                source_cpg="SYN-CPG-1",
                source_recommendation_ids=["rec-act-a", "rec-act-b"],
                automations=[_automation()],
            ),
            PlanActivity(
                id="activity-2",
                type=ActivityType.LIFESTYLE,
                description="Synthetic lifestyle activity one",
                source_cpg="SYN-CPG-1",
                source_recommendation_id="rec-life-a",
            ),
            PlanActivity(
                id="activity-3",
                type=ActivityType.LIFESTYLE,
                description="Synthetic lifestyle activity two",
                source_cpg="SYN-CPG-1",
                source_recommendation_id="rec-life-b",
            ),
        ],
        conflicts=[ConflictEntry(
            id="conflict-1",
            description="Synthetic conflict",
            goal_indices=[0],
            activity_indices=[0, 1],
        )],
    )
    return build_fhir_bundle(
        brief,
        patient_demographics={
            "id": "example",
            "identifiers": [{"system": "http://hospital.example/mrn", "value": "MRN-1"}],
        },
        model_id="test-model",
        prompts={
            "plan_composer": "synthetic plan prompt",
            "conflict_analyst": "synthetic conflict prompt",
            "activity-1:home-bp-monitoring:synthesis:1": "synthetic automation prompt",
        },
        careplan_id="cp-recovery",
    )


def _server_entries(bundle):
    ids = {}
    counts = {}
    for entry in bundle["entry"]:
        resource_type = entry["resource"]["resourceType"]
        counts[resource_type] = counts.get(resource_type, 0) + 1
        ids[entry["fullUrl"]] = f"{resource_type}/{resource_type.lower()}-{counts[resource_type]}"
    entries = []
    for entry in bundle["entry"]:
        resource = _rewrite_urns(deepcopy(entry["resource"]), ids)
        resource["id"] = ids[entry["fullUrl"]].split("/")[1]
        entries.append({"fullUrl": ids[entry["fullUrl"]], "resource": resource})
    return ids, entries


class _BundleServer:
    """A fake FHIR server: assigns ids, rewrites every urn, and serves by id."""

    def __init__(
        self,
        bundle,
        *,
        duplicate_aggregate=False,
        page_size=None,
        fail_provenance_search_times=0,
        foreign_next_link=False,
        hapi_next_links=False,
    ):
        self.ids, entries = _server_entries(bundle)
        self.resources = {entry["fullUrl"]: entry["resource"] for entry in entries}
        self.careplan = next(
            entry["resource"] for entry in entries
            if entry["resource"]["resourceType"] == "CarePlan"
        )
        self.provenances = [
            entry["resource"] for entry in entries
            if entry["resource"]["resourceType"] == "Provenance"
        ]
        if duplicate_aggregate:
            aggregate = max(self.provenances, key=lambda item: len(item.get("target") or []))
            duplicate = deepcopy(aggregate)
            duplicate["id"] = "provenance-duplicate"
            self.provenances.append(duplicate)
            self.resources["Provenance/provenance-duplicate"] = duplicate
        self.page_size = page_size
        self.fail_provenance_search_times = fail_provenance_search_times
        self.foreign_next_link = foreign_next_link
        self.hapi_next_links = hapi_next_links
        self.gets = []
        self.posts = []

    @staticmethod
    def _response(body, status=200):
        return SimpleNamespace(
            status_code=status, json=lambda: body, raise_for_status=lambda: None,
        )

    def get(self, url, **kwargs):
        self.gets.append((url, kwargs))
        path, _, query = url.partition("?")
        query_params = parse_qs(query)
        if "_getpages" in query_params:
            # HAPI-shaped follow-up page: [base]?_getpages=<search state>.
            target, page = query_params["_getpages"][0].rsplit("|", 1)
            path = f"{path}/Provenance"
            query_params = {"target": [target], "page": [page]}
        if path.endswith("/CarePlan"):
            return self._response({"entry": [{"resource": self.careplan}]})
        if path.endswith("/Provenance"):
            if self.fail_provenance_search_times > 0:
                self.fail_provenance_search_times -= 1
                raise requests.ConnectionError("simulated provenance search failure")
            params = kwargs.get("params") or {}
            target = params.get("target") or (query_params.get("target") or [None])[0]
            page = int((query_params.get("page") or ["1"])[0])
            matches = [
                {"resource": prov}
                for prov in self.provenances
                if target in {
                    (item or {}).get("reference")
                    for item in prov.get("target") or []
                }
            ]
            if not self.page_size:
                return self._response({"entry": matches})
            chunks = [
                matches[start:start + self.page_size]
                for start in range(0, len(matches), self.page_size)
            ] or [[]]
            index = page - 1
            body = {"entry": chunks[index] if index < len(chunks) else []}
            if index + 1 < len(chunks):
                host = "elsewhere.example" if self.foreign_next_link else "fhir"
                if self.hapi_next_links:
                    next_url = f"http://{host}/fhir/R4?_getpages={target}|{page + 1}"
                else:
                    next_url = f"http://{host}/fhir/R4/Provenance?target={target}&page={page + 1}"
                body["link"] = [{"relation": "next", "url": next_url}]
            return self._response(body)
        reference = path.split("/fhir/R4/", 1)[-1]
        resource = self.resources.get(reference)
        if resource is None:
            return self._response({}, status=404)
        return self._response(resource)

    def post(self, url, **kwargs):
        self.posts.append((url, kwargs))
        return SimpleNamespace(
            status_code=201, content=b"{}", json=lambda: {"status": "accepted"},
        )


def test_recovery_completes_the_id_map_from_the_destination(tmp_path):
    from acp_writer.nodes.fhir_server_writer import _automation_revisions

    publisher = _publisher(tmp_path)
    bundle = _recovery_bundle()
    job = _job(publisher, revisions=_automation_revisions(bundle), bundle=bundle)
    server = _BundleServer(bundle)
    automation = _Client()

    publisher.reconcile_on_start(server, automation)

    current = publisher.store.get(job["careplan_id"], job["job_id"])
    assert server.posts == [], "the transaction already exists and must not be re-posted"
    assert current["verification"]["status"] == "verified", current["verification"]
    assert current["server_ids_complete"] is True
    assert "recovery_unresolved" not in current
    assert current["state"] == "published"
    assert len(automation.posts) == 1


def test_ambiguous_recovered_provenance_is_recovery_incomplete(tmp_path):
    from acp_writer.nodes.fhir_server_writer import _automation_revisions

    # Unconfigured automation: the job never enters the publication queue, so the
    # assertion is about verification only and no retry worker is spawned.
    publisher = _publisher(tmp_path, automation_url="", automation_token="")
    bundle = _recovery_bundle()
    job = _job(publisher, revisions=_automation_revisions(bundle), bundle=bundle)
    server = _BundleServer(bundle, duplicate_aggregate=True)
    automation = _Client()

    publisher.reconcile_on_start(server, automation)

    current = publisher.store.get(job["careplan_id"], job["job_id"])
    assert server.posts == []
    assert current["verification"]["status"] == "unavailable"
    reasons = {item["reason"] for item in current["verification"]["unresolved"]}
    assert "recovery-incomplete" in reasons
    assert any(
        item.get("resourceType") == "Provenance"
        for item in current["verification"]["unresolved"]
    )
    assert current["state"] != "published"
    assert automation.posts == []


def _bundle_provenances(bundle):
    return [
        entry for entry in bundle["entry"]
        if (entry.get("resource") or {}).get("resourceType") == "Provenance"
    ]


def _docref_by_label(bundle, label):
    return next(
        (
            entry for entry in bundle["entry"]
            if (entry.get("resource") or {}).get("resourceType") == "DocumentReference"
            and entry["resource"].get("description") == f"Rendered prompt: {label}"
        ),
        None,
    )


def _target_paths(provenance):
    return [
        next(
            (
                ext.get("valueString")
                for ext in target.get("extension") or []
                if (ext.get("url") or "").endswith("targetPath")
            ),
            None,
        )
        for target in provenance.get("target") or []
    ]


def _recover_realistic(tmp_path, bundle, *, server=None):
    from acp_writer.nodes.fhir_server_writer import _automation_revisions

    publisher = _publisher(tmp_path)
    job = _job(publisher, revisions=_automation_revisions(bundle), bundle=bundle)
    server = server or _BundleServer(bundle)
    publisher.reconcile_on_start(server, _Client())
    current = publisher.store.get(job["careplan_id"], job["job_id"])
    return current, server, job, publisher


def test_realistic_recovery_verifies_and_publishes(tmp_path, monkeypatch):
    bundle = _realistic_recovery_bundle(monkeypatch)
    automation = _Client()
    publisher = _publisher(tmp_path)
    from acp_writer.nodes.fhir_server_writer import _automation_revisions

    job = _job(publisher, revisions=_automation_revisions(bundle), bundle=bundle)
    server = _BundleServer(bundle)

    publisher.reconcile_on_start(server, automation)

    current = publisher.store.get(job["careplan_id"], job["job_id"])
    assert server.posts == [], "the transaction already exists and must not be re-posted"
    assert current["server_ids_complete"] is True
    assert current["verification"]["status"] == "verified", current["verification"]
    assert "recovery_unresolved" not in current
    assert current["state"] == "published"
    assert len(automation.posts) == 1
    for full_url, server_id in server.ids.items():
        assert current["server_ids"].get(full_url) == server_id


def test_recovery_maps_the_plan_composer_prompt(tmp_path, monkeypatch):
    from acp_writer.validators import fhir_bundle_builder as builder

    real = builder.build_fhir_bundle

    def with_plan_prompt(brief, **kwargs):
        kwargs["prompts"] = {**kwargs.get("prompts", {}), "plan_composer": "synthetic plan prompt"}
        return real(brief, **kwargs)

    monkeypatch.setattr(builder, "build_fhir_bundle", with_plan_prompt)
    bundle = _realistic_recovery_bundle(monkeypatch)
    current, _, _, _ = _recover_realistic(tmp_path, bundle)

    docref = _docref_by_label(bundle, "plan_composer")
    assert docref is not None
    assert current["verification"]["status"] == "verified"
    assert current["server_ids"].get(docref["fullUrl"], "").startswith("DocumentReference/")


def test_recovery_pairs_goal_provenance_by_recommendation(tmp_path, monkeypatch):
    bundle = _realistic_recovery_bundle(monkeypatch)
    current, server, _, _ = _recover_realistic(tmp_path, bundle)
    goal_recommendations = {"rec-goal-a", "rec-goal-b"}
    seen = 0
    for entry in _bundle_provenances(bundle):
        provenance = entry["resource"]
        identifiers = {
            ((entity.get("what") or {}).get("identifier") or {}).get("value")
            for entity in provenance.get("entity") or []
        }
        if not identifiers & goal_recommendations:
            continue
        seen += 1
        server_id = current["server_ids"][entry["fullUrl"]]
        server_identifier = (
            ((server.resources[server_id]["entity"][0].get("what") or {}).get("identifier") or {})
            .get("value")
        )
        assert server_identifier == provenance["entity"][0]["what"]["identifier"]["value"]
    assert seen == 2


def test_recovery_pairs_inline_activity_provenance_by_target_path(tmp_path, monkeypatch):
    bundle = _realistic_recovery_bundle(monkeypatch)
    current, server, _, _ = _recover_realistic(tmp_path, bundle)
    inline = 0
    for entry in _bundle_provenances(bundle):
        paths = _target_paths(entry["resource"])
        if not any(path and "detail" in path for path in paths):
            continue
        inline += 1
        server_id = current["server_ids"][entry["fullUrl"]]
        assert _target_paths(server.resources[server_id]) == paths
    assert inline >= 2


def test_recovery_pairs_identical_provenances_in_order(tmp_path, monkeypatch):
    bundle = _realistic_recovery_bundle(monkeypatch)
    original = max(_bundle_provenances(bundle), key=lambda entry: len(entry["resource"].get("target") or []))
    duplicate = deepcopy(original)
    duplicate["fullUrl"] = "urn:uuid:duplicate-aggregate"
    duplicate["resource"]["id"] = "duplicate-aggregate"
    bundle["entry"].append(duplicate)

    current, server, _, _ = _recover_realistic(tmp_path, bundle)

    mapped = {
        current["server_ids"].get(original["fullUrl"]),
        current["server_ids"].get(duplicate["fullUrl"]),
    }
    assert None not in mapped
    assert len(mapped) == 2
    assert all(server_id.startswith("Provenance/") for server_id in mapped)
    assert current["verification"]["status"] == "verified"
    assert current["state"] == "published"


def test_transient_provenance_search_failure_leaves_job_approving(tmp_path, monkeypatch):
    bundle = _realistic_recovery_bundle(monkeypatch)
    automation = _Client()
    publisher = _publisher(tmp_path)
    from acp_writer.nodes.fhir_server_writer import _automation_revisions

    job = _job(publisher, revisions=_automation_revisions(bundle), bundle=bundle)
    server = _BundleServer(bundle, fail_provenance_search_times=1)

    publisher.reconcile_on_start(server, automation)
    current = publisher.store.get(job["careplan_id"], job["job_id"])
    assert current["state"] == "approving"
    assert "recovery_unresolved" not in current
    assert server.posts == []
    assert automation.posts == []

    publisher.reconcile_on_start(server, automation)
    current = publisher.store.get(job["careplan_id"], job["job_id"])
    assert current["verification"]["status"] == "verified"
    assert current["state"] == "published"


def test_provenance_search_follows_pagination(tmp_path, monkeypatch):
    bundle = _realistic_recovery_bundle(monkeypatch)
    current, _, _, _ = _recover_realistic(
        tmp_path, bundle, server=_BundleServer(bundle, page_size=2),
    )
    assert current["verification"]["status"] == "verified"
    assert current["state"] == "published"


def test_provenance_search_follows_hapi_style_next_links(tmp_path, monkeypatch):
    # HAPI pages as [base]?_getpages=..., with no slash after the base.
    bundle = _realistic_recovery_bundle(monkeypatch)
    server = _BundleServer(bundle, page_size=2, hapi_next_links=True)
    current, _, _, _ = _recover_realistic(tmp_path, bundle, server=server)
    assert any("_getpages=" in url for url, _ in server.gets)
    assert current["verification"]["status"] == "verified"
    assert current["state"] == "published"


def test_provenance_without_full_url_does_not_stall_recovery(tmp_path, monkeypatch):
    bundle = _realistic_recovery_bundle(monkeypatch)
    server = _BundleServer(bundle)
    stripped = deepcopy(bundle)
    provenance = next(
        entry for entry in stripped["entry"]
        if entry["resource"]["resourceType"] == "Provenance"
    )
    provenance.pop("fullUrl")

    current, _, _, _ = _recover_realistic(tmp_path, stripped, server=server)

    assert current["state"] != "approving"
    assert current["verification"]["status"] == "unavailable"
    assert current["state"] != "published"


def test_foreign_hapi_style_next_link_is_not_followed(tmp_path, monkeypatch):
    bundle = _realistic_recovery_bundle(monkeypatch)
    server = _BundleServer(bundle, page_size=2, hapi_next_links=True, foreign_next_link=True)
    current, _, _, _ = _recover_realistic(tmp_path, bundle, server=server)
    assert not any("elsewhere.example" in url for url, _ in server.gets)
    assert current["state"] == "approving"


def test_foreign_next_link_is_not_followed(tmp_path, monkeypatch):
    bundle = _realistic_recovery_bundle(monkeypatch)
    server = _BundleServer(bundle, page_size=2, foreign_next_link=True)
    current, _, _, _ = _recover_realistic(tmp_path, bundle, server=server)
    assert not any("elsewhere.example" in url for url, _ in server.gets)
    assert current["state"] == "approving"


def test_auth_unavailable_during_recovery_leaves_the_job_approving(tmp_path, monkeypatch):
    from acp_writer.nodes.fhir_server_writer import AuthUnavailable

    bundle = _realistic_recovery_bundle(monkeypatch)
    publisher = _publisher(tmp_path)
    from acp_writer.nodes.fhir_server_writer import _automation_revisions

    job = _job(publisher, revisions=_automation_revisions(bundle), bundle=bundle)

    def unavailable():
        raise AuthUnavailable("synthetic auth outage")

    monkeypatch.setattr("acp_writer.nodes.fhir_server_writer._get_auth_headers", unavailable)

    publisher.reconcile_on_start(_BundleServer(bundle), _Client())
    current = publisher.store.get(job["careplan_id"], job["job_id"])
    assert current["state"] == "approving"


def test_retry_after_withdrawal_keeps_the_plan_entered_in_error(tmp_path):
    from acp_writer.nodes import fhir_server_writer as writer

    publisher = _publisher(tmp_path)
    job = _job(publisher)
    response = _response(job["bundle"])
    publisher.record_write(
        job, response, verification={"status": "verified", "checked": 3, "unresolved": []},
    )
    writer._care_plans["cp-1"] = {"id": "cp-1", "status": "active", "bundle": job["bundle"]}
    try:
        publisher.withdraw("cp-1")
        writer._care_plans["cp-1"]["status"] = "entered-in-error"  # what reject_care_plan does

        result = publisher.retry("cp-1")
        writer.apply_retry_result_to_care_plan("cp-1", result)

        assert result["state"] == "withdrawn"
        assert writer._care_plans["cp-1"]["status"] == "entered-in-error"
    finally:
        writer._care_plans.pop("cp-1", None)
