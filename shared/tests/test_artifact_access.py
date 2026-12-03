from io import BytesIO

import pytest

from cpg_contracts.artifact_paths import (
    safe_object_name,
    validate_object_key,
    validated_run_artifact_key,
)
from cpg_contracts.artifact_store import ArtifactStore


class _Client:
    def __init__(self):
        self.calls = []

    def get_object(self, **kwargs):
        self.calls.append(kwargs)
        return {"Body": BytesIO(b"artifact")}


class _PutClient:
    def __init__(self):
        self.calls = []

    def put_object(self, **kwargs):
        self.calls.append(kwargs)

    def generate_presigned_url(self, *args, **kwargs):
        self.calls.append((args, kwargs))
        return "http://minio/presigned"


@pytest.mark.parametrize(
    "key",
    [
        "published/SYN-HTN-2026-001/metadata.json",
        "published/SYN-HTN-2026-001/dmn/blood-pressure-0123456789ab.dmn",
        "uploads/abcd1234/report-2024.pdf",
        "a",
        "a/b/c.d",
    ],
)
def test_valid_object_keys_are_accepted(key):
    assert validate_object_key(key) == key


@pytest.mark.parametrize(
    "key",
    [
        "",
        "published/SYN HTN/metadata.json",
        "published/100%/metadata.json",
        "/leading.json",
        "trailing/",
        "nested//artifact.json",
        "nested/../artifact.json",
        "published/..",
        "published/café.json",
        "a" * 513,
        "published/-leading-dash.json",
    ],
)
def test_invalid_object_keys_are_refused(key):
    with pytest.raises(ValueError):
        validate_object_key(key)


@pytest.mark.parametrize("method", ["put", "put_raw"])
def test_writes_validate_the_key_before_any_client_call(method):
    store = ArtifactStore(endpoint_url="http://minio", bucket="cpg-artifacts")
    client = _PutClient()
    store._client = client

    with pytest.raises(ValueError):
        if method == "put":
            store.put("published/a decision with spaces.dmn", {"x": 1})
        else:
            store.put_raw("published/a decision with spaces.dmn", b"x")

    assert client.calls == []


def test_safe_object_name_keeps_a_usable_segment():
    assert safe_object_name("clinical guideline (2024) café.pdf", "document.pdf") == (
        "clinical-guideline-2024-caf-.pdf"
    )
    assert safe_object_name("../..", "document.pdf") == "document.pdf"
    assert safe_object_name("   ", "document.pdf") == "document.pdf"
    assert safe_object_name("a" * 200, "document.pdf") == "a" * 100


def test_get_raw_in_bucket_uses_configured_bucket_and_literal_key():
    store = ArtifactStore(endpoint_url="http://minio", bucket="cpg-phi")
    client = _Client()
    store._client = client

    data = store.get_raw_in_bucket("cpg-phi", "cpg-uploads:run-123/fhir_bundle.json")

    assert data == b"artifact"
    assert client.calls == [{
        "Bucket": "cpg-phi",
        "Key": "cpg-uploads:run-123/fhir_bundle.json",
    }]


def test_get_raw_in_bucket_rejects_a_different_bucket_before_client_access():
    store = ArtifactStore(endpoint_url="http://minio", bucket="cpg-phi")
    client = _Client()
    store._client = client

    with pytest.raises(ValueError):
        store.get_raw_in_bucket("cpg-uploads", "run-123/analysis_result.json")

    assert client.calls == []


def test_trusted_get_raw_still_reads_qualified_refs():
    store = ArtifactStore(endpoint_url="http://minio", bucket="cpg-phi")
    client = _Client()
    store._client = client

    data = store.get_raw("cpg-uploads:run-123/analysis_result.json")

    assert data == b"artifact"
    assert client.calls == [{
        "Bucket": "cpg-uploads",
        "Key": "run-123/analysis_result.json",
    }]


@pytest.mark.parametrize(
    ("run_id", "path"),
    [
        ("01234567-89ab-cdef-0123-456789abcdef", "fhir_bundle.json"),
        ("run-123", "nested/analysis_result.json"),
    ],
)
def test_validated_run_artifact_key_preserves_valid_components(run_id, path):
    assert validated_run_artifact_key(run_id, path) == f"{run_id}/{path}"


@pytest.mark.parametrize(
    ("run_id", "path"),
    [
        ("automation-publications", "careplan/jobs/job.json"),
        ("run-123", "automation-publications/careplan/jobs/job.json"),
        ("run:123", "artifact.json"),
        ("run/123", "artifact.json"),
        ("run-123", ""),
        ("run-123", "/leading.json"),
        ("run-123", "nested//artifact.json"),
        ("run-123", "./artifact.json"),
        ("run-123", "nested/../artifact.json"),
        ("run-123", "cpg-phi:other/key"),
        ("run-123", "nested/%2e%2e/artifact.json"),
        ("run-123", "nested\\artifact.json"),
        ("run-123", "nested/%252e%252e/artifact.json"),
        ("run-123", "line\nbreak.json"),
        ("r" * 129, "artifact.json"),
        ("é", "artifact.json"),
    ],
)
def test_validated_run_artifact_key_rejects_untrusted_components(run_id, path):
    with pytest.raises(ValueError):
        validated_run_artifact_key(run_id, path)
