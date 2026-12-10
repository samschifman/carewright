"""The BFF registers every artifact and only admits runs when the library is ready."""

import asyncio
import hashlib
import json

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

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
        self.template_latest = {}
        self.fail_names = set()

    def restart(self):
        self.models.clear()
        self.guidelines.clear()
        self.recommendations.clear()
        self.templates.clear()
        self.template_latest.clear()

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
            self.template_latest[summary["id"]] = summary["version"]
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
                for i, v in self.template_latest.items()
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


def test_stale_listing_preserves_a_publication_and_supervision_relists(wired, monkeypatch):
    store, downstream = wired
    bff._reload_cpg_artifacts()
    original_list = bff._list_published_keys
    key = "published/CPG-B/metadata.json"

    def list_during_publication(client):
        listed = original_list(client)
        if key not in store.objects:
            store.objects[key] = json.dumps({"cpg_id": "CPG-B", "title": "New guideline"})
            result = bff._process_notification_artifact("CPG-B", {
                "type": "metadata", "ref": f"cpg-artifacts:{key}",
            })
            assert result["registered"] is True
        return listed

    monkeypatch.setattr(bff, "_list_published_keys", list_during_publication)
    bff._reload_cpg_artifacts()

    assert "CPG-B" in bff._inventory
    assert bff._library_ready()[0] is False
    assert bff._registration_retry_round() == "reloaded"
    del downstream.guidelines["CPG-B"]
    ready, failures = bff._library_ready()
    assert ready is False
    assert any(f["cpgId"] == "CPG-B" and f["code"] == "missing-downstream" for f in failures)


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
    assert bff._registration_retry_round() == "reloaded"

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

    assert bff._registration_retry_round() == "reloaded"
    assert bff._registration_retry_round() == "reloaded"
    assert bff._inventory_listed is False
    assert downstream.models == {}

    assert bff._registration_retry_round() == "reloaded"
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

    assert bff._registration_retry_round() == "reloaded"
    assert bff._library_ready()[0] is True


def test_a_stale_model_is_not_ready_and_is_reregistered(wired):
    store, downstream = wired
    bff._reload_cpg_artifacts()
    downstream.models["a"]["content_digest"] = "0" * 64
    bff._ready_cache["at"] = 0.0

    ready, failures = bff._library_ready()

    assert ready is False
    assert any(f["code"] == "stale-downstream" for f in failures)
    assert bff._registration_retry_round() == "reloaded"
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
    downstream.template_latest.clear()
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


# --- F1: only the latest template version is reconciled -----------------------

def test_multiple_template_versions_are_ready_and_latest_wins(wired):
    store, downstream = wired
    store.objects["published/CPG-A/bpmn/t/222222222222.template.json"] = json.dumps(
        {"summary": {"id": "t", "version": "222222222222"}})
    store.objects["published/CPG-A/bpmn/t/latest.json"] = json.dumps({"version": "222222222222"})

    bff._reload_cpg_artifacts()

    assert bff._library_ready()[0] is True
    # Older versions stay registered so pinned lookups keep working, ...
    assert ("t", "111111111111") in downstream.templates
    assert ("t", "222222222222") in downstream.templates
    # ... but only the latest version is tracked and required downstream.
    assert bff._inventory["CPG-A"]["templates"]["t"]["version"] == "222222222222"
    assert downstream.template_latest["t"] == "222222222222"


def test_stale_template_version_is_not_ready(wired):
    store, downstream = wired
    bff._reload_cpg_artifacts()
    downstream.template_latest["t"] = "999999999999"
    bff._ready_cache["at"] = 0.0

    ready, failures = bff._library_ready()

    assert ready is False
    assert any(f["kind"] == "bpmn" and f["code"] == "stale-downstream" for f in failures)


# --- F2: re-delivery replaces the inventory entry instead of appending -------

def test_redelivery_with_changed_dmn_stays_ready(wired):
    store, downstream = wired
    bff._reload_cpg_artifacts()
    assert bff._library_ready()[0] is True
    store.objects["published/CPG-A/dmn/a.dmn"] = b'<definitions id="a" name="A" v="2"/>'
    TestClient(bff.app).post("/api/v1/notifications/artifacts-available", json={
        "cpg_id": "CPG-A", "artifacts": [{
            "type": "dmn", "ref": "cpg-artifacts:published/CPG-A/dmn/a.dmn",
            "name": "a", "model_id": "a"}]})
    bff._ready_cache["at"] = 0.0
    assert bff._library_ready()[0] is True


def test_redelivery_with_renamed_dmn_file_keeps_one_entry(wired):
    store, downstream = wired
    bff._reload_cpg_artifacts()
    store.objects.pop("published/CPG-A/dmn/a.dmn")
    store.objects["published/CPG-A/dmn/renamed.dmn"] = b'<definitions id="a" name="A"/>'
    TestClient(bff.app).post("/api/v1/notifications/artifacts-available", json={
        "cpg_id": "CPG-A", "artifacts": [{
            "type": "dmn", "ref": "cpg-artifacts:published/CPG-A/dmn/renamed.dmn",
            "name": "renamed", "model_id": "a"}]})
    bff._ready_cache["at"] = 0.0
    assert bff._library_ready()[0] is True
    assert sorted(bff._inventory["CPG-A"]["models"]) == ["a", "b"]


# --- F3: one key scheme; reload clears stale failures ------------------------

def test_failed_notification_under_display_name_clears_on_reload(wired):
    store, downstream = wired
    bff._reload_cpg_artifacts()
    downstream.fail_names.add(b'<definitions id="a" name="A"/>')
    TestClient(bff.app).post("/api/v1/notifications/artifacts-available", json={
        "cpg_id": "CPG-A", "artifacts": [{
            "type": "dmn", "ref": "cpg-artifacts:published/CPG-A/dmn/a.dmn",
            "name": "Model A Display"}]})
    downstream.fail_names.clear()
    bff._reload_cpg_artifacts()
    assert bff._library_ready()[0] is True


def test_invalid_ref_notification_does_not_block_runs(wired):
    store, downstream = wired
    bff._reload_cpg_artifacts()
    response = TestClient(bff.app).post("/api/v1/notifications/artifacts-available", json={
        "cpg_id": "CPG-A", "artifacts": [{
            "type": "dmn", "ref": "cpg-artifacts:uploads/x.dmn", "name": "x"}]})
    assert response.json()["errors"][0]["code"] == "invalid-ref"
    assert bff._library_ready()[0] is True


# --- F4: the retry loop is a supervisor that never gives up while failing ----

def test_supervision_round_detects_drift_and_reports_ready(wired):
    store, downstream = wired
    bff._reload_cpg_artifacts()
    assert bff._registration_retry_round() == "ready"

    downstream.restart()
    bff._ready_cache["at"] = 0.0
    assert bff._registration_retry_round() == "reloaded"
    assert bff._library_ready()[0] is True


def test_registration_retry_loop_backs_off_and_alerts_once(monkeypatch):
    outcomes = iter(["reloaded"] * 25 + ["ready", "disabled"])
    sleeps = []

    monkeypatch.setattr(bff, "_artifacts_store", object())
    monkeypatch.setattr(bff, "_registration_retry_round", lambda: next(outcomes))

    async def fake_sleep(delay):
        sleeps.append(delay)

    async def run_round(fn, *args, **kwargs):
        return fn()

    alerts = []
    monkeypatch.setattr(bff.asyncio, "sleep", fake_sleep)
    monkeypatch.setattr(bff.asyncio, "to_thread", run_round)
    monkeypatch.setattr(bff.logger, "error", lambda *a, **k: alerts.append(a))

    asyncio.run(bff._registration_retry_loop())

    assert sleeps[0] == bff.REGISTRATION_RETRY_INTERVAL
    assert max(sleeps) == bff.REGISTRATION_RETRY_MAX_INTERVAL
    assert sleeps[-1] == bff.REGISTRATION_RETRY_INTERVAL
    assert len(alerts) == 1


# --- Readiness never waits behind registration --------------------------------

def _hold_inventory_lock():
    """Hold the inventory lock from another thread until the returned event is set."""
    import threading

    held = threading.Event()
    release = threading.Event()

    def holder():
        with bff._inventory_lock:
            held.set()
            release.wait(5)

    thread = threading.Thread(target=holder, daemon=True)
    thread.start()
    assert held.wait(5)
    return release, thread


def test_readiness_does_not_wait_for_a_busy_registration(wired, monkeypatch):
    import time as _time

    bff._reload_cpg_artifacts()
    monkeypatch.setattr(bff, "READY_LOCK_TIMEOUT_SECONDS", 0.05)
    release, thread = _hold_inventory_lock()
    try:
        started = _time.monotonic()
        ready, failures = bff._library_ready()
        elapsed = _time.monotonic() - started
    finally:
        release.set()
        thread.join(5)

    assert ready is False
    assert failures == [bff._registration_busy()]
    assert elapsed < 1.0


def test_downstream_comparison_runs_outside_the_inventory_lock(wired, monkeypatch):
    import threading

    store, downstream = wired
    bff._reload_cpg_artifacts()
    lock_free_during_get = []
    real_get = downstream.get

    def probe(result):
        # Another thread (a notification, say) tries to take the lock while the
        # downstream call is in flight.
        acquired = bff._inventory_lock.acquire(timeout=0.5)
        if acquired:
            bff._inventory_lock.release()
        result.append(acquired)

    def probing_get(url, **kwargs):
        result = []
        thread = threading.Thread(target=probe, args=(result,))
        thread.start()
        thread.join(5)
        lock_free_during_get.append(result == [True])
        return real_get(url, **kwargs)

    monkeypatch.setattr(bff.http_requests, "get", probing_get)
    bff._ready_cache["at"] = 0.0

    assert bff._library_ready()[0] is True
    assert lock_free_during_get and all(lock_free_during_get)


def test_readiness_is_not_cached_when_state_changes_during_the_comparison(wired, monkeypatch):
    store, downstream = wired
    bff._reload_cpg_artifacts()
    real_get = downstream.get
    changed = []

    def changing_get(url, **kwargs):
        if not changed:
            changed.append(True)
            bff._invalidate_ready_cache()   # what a concurrent registration does
        return real_get(url, **kwargs)

    monkeypatch.setattr(bff.http_requests, "get", changing_get)
    bff._ready_cache["at"] = 0.0

    ready, failures = bff._library_ready()

    assert ready is False
    assert failures == [bff._registration_busy()]
    assert bff._ready_cache["ready"] is False
    # The next check, with nothing changing, is ready and cached.
    assert bff._library_ready()[0] is True
    assert bff._ready_cache["ready"] is True


def test_supervision_round_waits_for_a_busy_registration_without_reloading(wired, monkeypatch):
    bff._reload_cpg_artifacts()
    reloads = []
    monkeypatch.setattr(bff, "_library_ready", lambda: (False, [bff._registration_busy()]))
    monkeypatch.setattr(bff, "_reload_cpg_artifacts", lambda: reloads.append(True))

    assert bff._registration_retry_round() == "busy"
    assert reloads == []


def test_busy_rounds_do_not_grow_the_backoff(monkeypatch):
    outcomes = iter(["reloaded", "busy", "busy", "disabled"])
    sleeps = []

    monkeypatch.setattr(bff, "_artifacts_store", object())
    monkeypatch.setattr(bff, "_registration_retry_round", lambda: next(outcomes))

    async def fake_sleep(delay):
        sleeps.append(delay)

    async def run_round(fn, *args, **kwargs):
        return fn()

    monkeypatch.setattr(bff.asyncio, "sleep", fake_sleep)
    monkeypatch.setattr(bff.asyncio, "to_thread", run_round)

    asyncio.run(bff._registration_retry_loop())

    first_backoff = bff.REGISTRATION_RETRY_INTERVAL * 2
    assert sleeps == [bff.REGISTRATION_RETRY_INTERVAL, first_backoff, first_backoff, first_backoff]


# --- Drift found on a snapshot is recorded without waiting --------------------

def test_drift_is_recorded_when_nothing_else_is_registering(wired):
    store, downstream = wired
    bff._reload_cpg_artifacts()
    downstream.restart()
    bff._ready_cache["at"] = 0.0

    ready, failures = bff._library_ready()

    assert ready is False
    assert all(set(f) == {"cpgId", "kind", "name", "code"} for f in failures)
    recorded = bff._failed_registrations()
    assert recorded and all(f["code"] == "missing-downstream" for f in recorded)


def test_drift_is_reported_without_waiting_for_a_busy_registration(wired, monkeypatch):
    import time as _time

    store, downstream = wired
    bff._reload_cpg_artifacts()
    downstream.restart()
    bff._ready_cache["at"] = 0.0
    monkeypatch.setattr(bff, "READY_LOCK_TIMEOUT_SECONDS", 0.05)
    real_get = downstream.get
    holders = []

    def get_while_a_reload_starts(url, **kwargs):
        if not holders:
            holders.append(_hold_inventory_lock())  # registration takes the lock mid-check
        return real_get(url, **kwargs)

    monkeypatch.setattr(bff.http_requests, "get", get_while_a_reload_starts)
    try:
        started = _time.monotonic()
        ready, failures = bff._library_ready()
        elapsed = _time.monotonic() - started
    finally:
        for release, thread in holders:
            release.set()
            thread.join(5)

    assert ready is False
    assert any(f["code"] == "missing-downstream" for f in failures)
    assert elapsed < 1.0
    # Registration held the lock, so the drift was reported but not recorded.
    assert bff._failed_registrations() == []


def test_drift_from_a_superseded_snapshot_is_not_recorded(wired, monkeypatch):
    store, downstream = wired
    bff._reload_cpg_artifacts()
    downstream.restart()
    bff._ready_cache["at"] = 0.0
    real_get = downstream.get
    changed = []

    def changing_get(url, **kwargs):
        if not changed:
            changed.append(True)
            bff._invalidate_ready_cache()   # a registration lands mid-check
        return real_get(url, **kwargs)

    monkeypatch.setattr(bff.http_requests, "get", changing_get)

    ready, failures = bff._library_ready()

    assert ready is False
    assert failures
    assert bff._failed_registrations() == []
