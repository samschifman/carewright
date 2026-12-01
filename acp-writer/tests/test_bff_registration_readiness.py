"""The BFF registers every artifact and only admits runs when the library is ready."""

import asyncio
import hashlib
import json

import pytest
from fastapi import HTTPException

from acp_writer.services import bff
from cpg_contracts.approvals import canonical_json


class FakeStore:
    def __init__(self, objects, list_failures=0):
        self.objects = objects
        self.list_failures = list_failures
        self.list_calls = 0

    def _get_client(self):
        return self

    def list_objects_v2(self, **kwargs):
        self.list_calls += 1
        if self.list_failures:
            self.list_failures -= 1
            raise RuntimeError("bucket unavailable")
        return {"Contents": [{"Key": key} for key in sorted(self.objects)]}

    def get(self, ref):
        return json.loads(self.objects[ref.split(":", 1)[1]])

    def get_raw(self, ref):
        value = self.objects[ref.split(":", 1)[1]]
        return value if isinstance(value, bytes) else value.encode()


class Response:
    def __init__(self, payload=None, status=200, error=None):
        self._payload = payload
        self.status_code = status
        self._error = error

    def raise_for_status(self):
        if self._error:
            raise FakeHTTPError(self.status_code)

    def json(self):
        return self._payload


class FakeHTTPError(Exception):
    def __init__(self, status):
        super().__init__(f"HTTP {status}")
        self.response = type("R", (), {"status_code": status})()


class Downstream:
    """A fake pair of services that keeps what the BFF registered."""

    def __init__(self):
        self.models = {}
        self.guidelines = {}
        self.recommendations = {}
        self.templates = {}
        self.fail_names = set()

    def restart(self):
        self.models.clear()
        self.guidelines.clear()
        self.recommendations.clear()
        self.templates.clear()

    def post(self, url, **kwargs):
        if url.endswith("/api/v1/decisions/models"):
            data = kwargs["data"]
            raw = data if isinstance(data, bytes) else str(data).encode()
            if raw in self.fail_names:
                raise FakeHTTPError(503)
            expected = (kwargs.get("params") or {}).get("expected_id")
            model_id = expected or raw.decode().split('id="', 1)[1].split('"', 1)[0]
            entry = {
                "id": model_id,
                "source_cpg": (kwargs.get("params") or {}).get("source_cpg"),
                "content_digest": hashlib.sha256(raw).hexdigest(),
            }
            self.models[model_id] = entry
            return Response(entry)
        if url.endswith("/api/v1/guidelines"):
            payload = kwargs["json"]
            digest = hashlib.sha256(canonical_json(payload)).hexdigest()
            self.guidelines[payload["cpg_id"]] = {
                "cpg_id": payload["cpg_id"], "content_digest": digest,
            }
            return Response(digest)
        if url.endswith("/api/v1/knowledge/recommendations/batch"):
            payload = kwargs["json"]
            self.recommendations[payload["source_cpg"]] = {
                "source_cpg": payload["source_cpg"],
                "count": len(payload["recommendations"]),
                "digest": hashlib.sha256(canonical_json(payload)).hexdigest(),
            }
            return Response({})
        if url.endswith("/api/v1/automation/templates"):
            summary = kwargs["json"]["summary"]
            self.templates[(summary["id"], summary["version"])] = summary
            return Response(summary)
        raise AssertionError(url)

    def get(self, url, **kwargs):
        if url.endswith("/api/v1/decisions/models"):
            return Response(list(self.models.values()))
        if url.endswith("/api/v1/guidelines"):
            return Response(list(self.guidelines.values()))
        if url.endswith("/api/v1/knowledge/recommendations/digests"):
            return Response(list(self.recommendations.values()))
        if url.endswith("/api/v1/automation/templates"):
            return Response([
                {"summary": {"id": i, "version": v}}
                for i, v in self.templates
            ])
        raise AssertionError(url)


def _objects():
    return {
        "published/CPG-A/metadata.json": json.dumps(
            {"cpg_id": "CPG-A", "title": "T", "version": "1"}),
        "published/CPG-A/dmn/a.dmn": b'<definitions id="a" name="A"/>',
        "published/CPG-A/dmn/b.dmn": b'<definitions id="b" name="B"/>',
        "published/CPG-A/recommendations.json": json.dumps(
            {"source_cpg": "CPG-A", "recommendations": [{"id": "r1"}]}),
        "published/CPG-A/bpmn/t/111111111111.template.json": json.dumps(
            {"summary": {"id": "t", "version": "111111111111"}}),
        "published/CPG-A/bpmn/t/latest.json": json.dumps({"version": "111111111111"}),
    }


@pytest.fixture
def wired(monkeypatch):
    downstream = Downstream()
    store = FakeStore(_objects())
    monkeypatch.setattr(bff, "_artifacts_store", store)
    monkeypatch.setattr(bff, "_phi_store", None)
    monkeypatch.setattr(bff.http_requests, "post", downstream.post)
    monkeypatch.setattr(bff.http_requests, "get", downstream.get)
    monkeypatch.setattr(bff, "_registration", {})
    monkeypatch.setattr(bff, "_inventory", {})
    monkeypatch.setattr(bff, "_inventory_listed", False)
    monkeypatch.setattr(bff, "_ready_cache", {"at": 0.0, "ready": False})
    return store, downstream


def test_reload_passes_owner_and_keeps_going_after_one_failure(wired, monkeypatch):
    store, downstream = wired
    downstream.fail_names.add(b'<definitions id="a" name="A"/>')
    seen_params = []
    original_post = downstream.post

    def recording_post(url, **kwargs):
        if url.endswith("/api/v1/decisions/models"):
            seen_params.append(kwargs.get("params"))
        return original_post(url, **kwargs)

    monkeypatch.setattr(bff.http_requests, "post", recording_post)

    bff._reload_cpg_artifacts()

    assert "b" in downstream.models
    assert seen_params and all(p and p.get("source_cpg") == "CPG-A" for p in seen_params)
    failures = bff._failed_registrations()
    assert any(f["kind"] == "dmn" and f["code"] == "503" for f in failures)
    ready, _ = bff._library_ready()
    assert ready is False
    with pytest.raises(HTTPException) as caught:
        asyncio.run(bff._create_patient_run({}, "patient-1"))
    assert caught.value.status_code == 503
    assert caught.value.detail == {"error": "artifacts-not-registered"}


def test_a_model_stored_under_an_old_key_with_a_space_still_registers(wired):
    store, downstream = wired
    store.objects["published/CPG-A/dmn/old decision name.dmn"] = (
        b'<definitions id="old" name="Old"/>'
    )

    bff._reload_cpg_artifacts()

    assert "old" in downstream.models
    assert bff._library_ready()[0] is True


def test_status_reports_the_failures(wired, monkeypatch):
    store, downstream = wired
    downstream.fail_names.add(b'<definitions id="a" name="A"/>')
    bff._reload_cpg_artifacts()

    class AsyncResponse:
        status_code = 200

        def json(self):
            return {"decision_engine": {}, "knowledge_base": {}}

    class AsyncClient:
        async def get(self, *args, **kwargs):
            return AsyncResponse()

    monkeypatch.setattr(bff, "_http", AsyncClient())

    status = asyncio.run(bff.system_status())

    assert status["artifactRegistration"]["complete"] is False
    assert status["artifactRegistration"]["failures"]


def test_run_is_admitted_after_a_retry_clears_the_failure(wired, monkeypatch):
    store, downstream = wired
    downstream.fail_names.add(b'<definitions id="a" name="A"/>')
    bff._reload_cpg_artifacts()
    assert bff._library_ready()[0] is False

    downstream.fail_names.clear()
    assert bff._registration_retry_round(19) is True

    assert bff._library_ready()[0] is True
    result = asyncio.run(bff._create_patient_run({}, "patient-1"))
    assert result["status"] == "starting"


def test_failed_listing_is_not_ready_with_no_recorded_failures(wired):
    store, _ = wired
    store.list_failures = 5

    bff._reload_cpg_artifacts()

    assert bff._inventory_listed is False
    assert bff._failed_registrations() == []
    assert bff._library_ready()[0] is False
    with pytest.raises(HTTPException):
        asyncio.run(bff._create_patient_run({}, "patient-1"))


def test_listing_fails_twice_then_succeeds(wired):
    store, downstream = wired
    store.list_failures = 2

    assert bff._registration_retry_round(19) is True
    assert bff._registration_retry_round(18) is True
    assert bff._inventory_listed is False
    assert downstream.models == {}

    assert bff._registration_retry_round(17) is True
    assert bff._inventory_listed is True
    assert set(downstream.models) == {"a", "b"}
    assert bff._library_ready()[0] is True


def test_a_restarted_downstream_is_not_ready_and_is_reregistered(wired):
    store, downstream = wired
    bff._reload_cpg_artifacts()
    assert bff._library_ready()[0] is True

    downstream.restart()
    bff._ready_cache["at"] = 0.0
    ready, failures = bff._library_ready()

    assert ready is False
    assert any(f["code"] == "missing-downstream" for f in failures)

    assert bff._registration_retry_round(19) is True
    assert bff._library_ready()[0] is True


def test_a_stale_model_is_not_ready_and_is_reregistered(wired):
    store, downstream = wired
    bff._reload_cpg_artifacts()
    downstream.models["a"]["content_digest"] = "0" * 64
    bff._ready_cache["at"] = 0.0

    ready, failures = bff._library_ready()

    assert ready is False
    assert any(f["code"] == "stale-downstream" for f in failures)
    assert bff._registration_retry_round(19) is True
    assert bff._library_ready()[0] is True


def test_a_missing_recommendation_bundle_is_not_ready(wired):
    store, downstream = wired
    bff._reload_cpg_artifacts()
    downstream.recommendations.clear()
    bff._ready_cache["at"] = 0.0

    ready, failures = bff._library_ready()

    assert ready is False
    assert any(f["kind"] == "recommendations" and f["code"] == "missing-downstream"
               for f in failures)


def test_a_missing_template_is_not_ready(wired):
    store, downstream = wired
    bff._reload_cpg_artifacts()
    downstream.templates.clear()
    bff._ready_cache["at"] = 0.0

    ready, failures = bff._library_ready()

    assert ready is False
    assert any(f["kind"] == "bpmn" and f["code"] == "missing-downstream"
               for f in failures)


def test_notification_failure_code_appears_in_the_body(wired):
    store, downstream = wired
    downstream.fail_names.add(b'<definitions id="a" name="A"/>')

    from fastapi.testclient import TestClient

    response = TestClient(bff.app).post(
        "/api/v1/notifications/artifacts-available",
        json={"cpg_id": "CPG-A", "artifacts": [
            {"type": "dmn", "ref": "cpg-artifacts:published/CPG-A/dmn/a.dmn", "name": "a"},
        ]},
    )

    body = response.json()
    assert body["status"] == "partial"
    assert body["errors"] == [{"kind": "dmn", "name": "a", "code": "503"}]
    assert body["registered"] == 0
