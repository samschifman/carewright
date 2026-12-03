"""Destination binding and post-write verification for approved care plans.

Nothing here reads patient values into logs or traces: identifiers are hashed
before they are compared, and only stable error codes leave this module.
"""

from __future__ import annotations

import hashlib
import os
import re
from typing import Any, Callable, Iterator

import requests
from cpg_contracts.tracing import trace_safe
from fastapi import HTTPException

_PATIENT_ID = re.compile(r"[A-Za-z0-9.-]{1,64}")
MAX_REFERENCES = 200


class DestinationUnreachable(Exception):
    """The target could not be read; the write is not attempted."""

    def __init__(self, code: str = "ehr-unreachable") -> None:
        super().__init__(code)
        self.code = code


def _issuer(value: str) -> str:
    return value.rstrip("/") + "/"


def write_target_issuers() -> set[str]:
    """Issuers this deployment writes to; unset means none."""
    raw = os.environ.get("ACP_WRITE_TARGET_ISSUERS", "")
    return {
        _issuer(value.strip())
        for value in raw.split(",")
        if value.strip()
    }


def allow_patient_import() -> bool:
    return os.environ.get("ACP_ALLOW_PATIENT_IMPORT", "").lower() == "true"


def identifier_hash(system: str, value: str) -> str:
    return hashlib.sha256(f"{system}|{value}".encode("utf-8")).hexdigest()


def _patient_resource(resource: Any) -> dict | None:
    if not isinstance(resource, dict):
        return None
    if resource.get("resourceType") == "Patient":
        return resource
    if resource.get("resourceType") == "Bundle":
        for entry in resource.get("entry") or []:
            candidate = (entry or {}).get("resource") or {}
            if candidate.get("resourceType") == "Patient":
                return candidate
    return None


def patient_identifier_hashes(resource: Any) -> list[str]:
    """SHA-256 of each ``system|value`` on the resource's Patient, sorted."""
    patient = _patient_resource(resource) or {}
    hashes = {
        identifier_hash(str(item.get("system") or ""), str(item.get("value") or ""))
        for item in patient.get("identifier") or []
        if isinstance(item, dict) and item.get("value")
    }
    return sorted(hashes)


def _entries(bundle: dict) -> list[dict]:
    return [
        entry for entry in bundle.get("entry") or []
        if isinstance(entry, dict)
    ]


def _patient_entries(bundle: dict) -> list[dict]:
    return [
        entry for entry in _entries(bundle)
        if (entry.get("resource") or {}).get("resourceType") == "Patient"
    ]


def _patient_references(bundle: dict) -> Iterator[tuple[str, str]]:
    """Every reference in the bundle that must name the plan's patient."""
    for entry in _entries(bundle):
        resource = entry.get("resource") or {}
        resource_type = resource.get("resourceType") or "resource"
        subject = (resource.get("subject") or {}).get("reference")
        if isinstance(subject, str):
            yield f"{resource_type}.subject", subject
        if resource_type == "Task":
            task_for = (resource.get("for") or {}).get("reference")
            if isinstance(task_for, str):
                yield "Task.for", task_for


def _mismatch() -> HTTPException:
    return HTTPException(409, detail={"error": "destination-mismatch"})


@trace_safe(name="write_verification.check_destination")
def check_destination(
    record: dict,
    bundle: dict,
    *,
    base_url: str,
    headers: dict[str, str] | None = None,
    get: Callable[..., Any] | None = None,
) -> dict:
    """Refuse a write whose record and bundle do not name the same destination.

    Literal mode (no Patient entry) additionally reads the patient from the
    target. Any network failure raises :class:`DestinationUnreachable` so the
    caller can record a failed delivery instead of answering with an HTTP error.

    Returns ``{"identity_check": "checked"|"skipped"}`` in literal mode so the
    writer can record an auditable skip when the signed record carries no
    identifier hashes; ``{}`` otherwise.
    """
    destination = record.get("destination") if isinstance(record, dict) else None
    if not isinstance(destination, dict):
        raise _mismatch()
    issuer = record.get("issuer") or ""
    subject = record.get("sessionSubject")
    if (
        destination.get("issuer") != issuer
        or destination.get("patientId") != subject
        or not isinstance(subject, str)
        or not _PATIENT_ID.fullmatch(subject)
    ):
        raise _mismatch()

    patient_entries = _patient_entries(bundle)
    literal = not patient_entries
    mode = destination.get("mode")

    if literal:
        expected = f"Patient/{subject}"
        if mode != "destination":
            raise _mismatch()
        if not issuer or _issuer(issuer) not in write_target_issuers():
            raise _mismatch()
        for path, reference in _patient_references(bundle):
            if reference != expected:
                raise _mismatch()
    else:
        if len(patient_entries) != 1:
            raise _mismatch()
        patient_entry = patient_entries[0]
        patient_ref = patient_entry.get("fullUrl")
        if not isinstance(patient_ref, str) or not patient_ref:
            raise _mismatch()
        if not ((patient_entry.get("request") or {}).get("ifNoneExist")):
            raise _mismatch()
        if mode not in {"standalone", "import"}:
            raise _mismatch()
        if mode == "import" and not allow_patient_import():
            raise _mismatch()
        for path, reference in _patient_references(bundle):
            if reference != patient_ref:
                raise _mismatch()

    if not literal:
        return {}

    if get is None:
        get = requests.get
    url = f"{base_url.rstrip('/')}/Patient/{subject}"
    try:
        response = get(url, headers=headers or {}, timeout=10)
    except requests.RequestException:
        raise DestinationUnreachable() from None
    status = getattr(response, "status_code", 0)
    if status in {404, 410}:
        raise HTTPException(409, detail={"error": "destination-patient-missing"})
    if status < 200 or status >= 300:
        raise DestinationUnreachable()
    try:
        patient = response.json()
    except ValueError:
        raise DestinationUnreachable() from None
    expected_hashes = set(destination.get("patientIdentifierHashes") or [])
    returned_hashes = set(patient_identifier_hashes(patient))
    if expected_hashes and (not returned_hashes or not (expected_hashes & returned_hashes)):
        raise HTTPException(409, detail={"error": "destination-patient-mismatch"})
    if not expected_hashes:
        return {"identity_check": "skipped"}
    return {"identity_check": "checked"}


def _reference_list(resource: dict, path: str) -> list[str]:
    values: list[str] = []
    for value in resource.get(path) or []:
        reference = (value or {}).get("reference") if isinstance(value, dict) else None
        if isinstance(reference, str) and reference:
            values.append(reference)
    return values


def _careplan_references(resource: dict) -> dict[str, list[str]]:
    subject = (resource.get("subject") or {}).get("reference")
    activities: list[str] = []
    for item in resource.get("activity") or []:
        if not isinstance(item, dict):
            continue
        reference = item.get("reference")
        value = reference.get("reference") if isinstance(reference, dict) else None
        if isinstance(value, str) and value:
            activities.append(value)
    return {
        "subject": [subject] if isinstance(subject, str) and subject else [],
        "addresses": _reference_list(resource, "addresses"),
        "goal": _reference_list(resource, "goal"),
        "activity": activities,
    }


def _provenance_references(resource: dict) -> dict[str, list[str]]:
    agents = [
        ((agent or {}).get("who") or {}).get("reference")
        for agent in resource.get("agent") or []
        if isinstance(agent, dict)
    ]
    entities = [
        ((entity or {}).get("what") or {}).get("reference")
        for entity in resource.get("entity") or []
        if isinstance(entity, dict)
    ]
    return {
        "target": _reference_list(resource, "target"),
        "agent.who": [value for value in agents if isinstance(value, str) and value],
        "entity.what": [value for value in entities if isinstance(value, str) and value],
    }


def _translate(reference: str, id_map: dict[str, str]) -> str | None:
    if reference in id_map:
        return id_map[reference]
    if reference.startswith("urn:"):
        return None
    return reference


def _compare(
    *, from_ref: str, approved: dict[str, list[str]], stored: dict[str, list[str]],
    id_map: dict[str, str], unresolved: list[dict],
) -> None:
    for path, expected_values in approved.items():
        expected = [value for value in (_translate(v, id_map) for v in expected_values) if value]
        actual = stored.get(path) or []
        missing = [value for value in expected if value not in actual]
        extra = [value for value in actual if value not in expected]
        for reference in missing:
            unresolved.append({
                "from": from_ref, "path": path, "reference": reference,
                "reason": "missing-reference",
            })
        for reference in extra:
            unresolved.append({
                "from": from_ref, "path": path, "reference": reference,
                "reason": "unexpected-reference",
            })


def _under_base(reference: str, base_url: str) -> bool:
    base = base_url.rstrip("/")
    return reference == base or reference.startswith(base + "/")


@trace_safe(name="write_verification.verify_written_references")
def verify_written_references(
    bundle: dict,
    server_ids: dict[str, str],
    *,
    base_url: str,
    headers: dict[str, str] | None = None,
    get: Callable[..., Any] | None = None,
) -> dict:
    """Read the written plan back and resolve every approved reference."""
    entries = _entries(bundle)
    unresolved: list[dict] = []
    id_map = server_ids if isinstance(server_ids, dict) else {}
    for entry in entries:
        full_url = entry.get("fullUrl")
        if not isinstance(full_url, str) or not id_map.get(full_url):
            unresolved.append({
                "from": "bundle", "path": "entry", "reference": str(full_url or ""),
                "reason": "id-map-incomplete",
            })
    if unresolved:
        return {"status": "unavailable", "checked": 0, "unresolved": unresolved}

    careplan_entry = next(
        (e for e in entries if (e.get("resource") or {}).get("resourceType") == "CarePlan"),
        None,
    )
    if careplan_entry is None:
        return {"status": "unavailable", "checked": 0, "unresolved": [{
            "from": "bundle", "path": "entry", "reference": "CarePlan",
            "reason": "id-map-incomplete",
        }]}

    if get is None:
        get = requests.get
    headers = headers or {}
    careplan_ref = id_map[careplan_entry["fullUrl"]]
    provenance_refs = [
        id_map[entry["fullUrl"]]
        for entry in entries
        if (entry.get("resource") or {}).get("resourceType") == "Provenance"
    ]

    def _read(reference: str) -> tuple[dict | None, str | None]:
        """Read one resource; ``(None, reason)`` means the scan is incomplete."""
        url = reference if "://" in reference else f"{base_url.rstrip('/')}/{reference.lstrip('/')}"
        if "://" in reference and not _under_base(reference, base_url):
            return None, "foreign-reference"
        try:
            response = get(url, headers=headers, timeout=10)
        except requests.RequestException:
            return None, "unavailable"
        status = getattr(response, "status_code", 0)
        if status in {404, 410}:
            return None, "not-found"
        if status < 200 or status >= 300:
            return None, "unavailable"
        try:
            body = response.json()
        except ValueError:
            return None, "unavailable"
        return (body if isinstance(body, dict) else None), None

    careplan, reason = _read(careplan_ref)
    if reason == "unavailable":
        return {"status": "unavailable", "checked": 0, "unresolved": []}
    if careplan is None:
        unresolved.append({
            "from": careplan_ref, "path": "", "reference": careplan_ref,
            "reason": reason or "not-found",
        })
        return {"status": "failed", "checked": 0, "unresolved": unresolved}

    stored_careplan = _careplan_references(careplan)
    approved_careplan = _careplan_references(careplan_entry["resource"])
    collected: dict[str, tuple[str, str]] = {}
    for path, values in stored_careplan.items():
        for reference in values:
            collected.setdefault(reference, (careplan_ref, path))
    if len(collected) > MAX_REFERENCES:
        return {"status": "unavailable", "checked": 0, "unresolved": [{
            "from": careplan_ref, "path": "", "reference": "",
            "reason": "too-many-references",
        }]}

    stored_provenances: dict[str, dict[str, list[str]]] = {}
    approved_provenances: dict[str, dict[str, list[str]]] = {}
    for provenance_entry in entries:
        resource = provenance_entry.get("resource") or {}
        if resource.get("resourceType") != "Provenance":
            continue
        reference = id_map[provenance_entry["fullUrl"]]
        stored, reason = _read(reference)
        if reason == "unavailable":
            return {"status": "unavailable", "checked": 0, "unresolved": []}
        if stored is None:
            unresolved.append({
                "from": reference, "path": "", "reference": reference,
                "reason": reason or "not-found",
            })
            continue
        stored_provenances[reference] = _provenance_references(stored)
        approved_provenances[reference] = _provenance_references(resource)
        for path, values in stored_provenances[reference].items():
            for value in values:
                collected.setdefault(value, (reference, path))

    if len(collected) > MAX_REFERENCES:
        return {"status": "unavailable", "checked": 0, "unresolved": [{
            "from": careplan_ref, "path": "", "reference": "",
            "reason": "too-many-references",
        }]}

    checked = 0
    for reference in sorted(collected):
        if reference.startswith("#"):
            continue
        checked += 1
        if reference.startswith("urn:"):
            from_ref, path = collected[reference]
            unresolved.append({
                "from": from_ref, "path": path, "reference": reference,
                "reason": "urn-reference",
            })
            continue
        if "://" in reference and not _under_base(reference, base_url):
            from_ref, path = collected[reference]
            unresolved.append({
                "from": from_ref, "path": path, "reference": reference,
                "reason": "foreign-reference",
            })
            continue
        resource, reason = _read(reference)
        if reason == "unavailable":
            return {"status": "unavailable", "checked": checked, "unresolved": unresolved}
        if resource is None:
            from_ref, path = collected[reference]
            unresolved.append({
                "from": from_ref, "path": path, "reference": reference,
                "reason": reason or "not-found",
            })

    _compare(
        from_ref=careplan_ref, approved=approved_careplan, stored=stored_careplan,
        id_map=id_map, unresolved=unresolved,
    )
    for reference, approved in approved_provenances.items():
        _compare(
            from_ref=reference, approved=approved,
            stored=stored_provenances.get(reference, {}),
            id_map=id_map, unresolved=unresolved,
        )

    status = "failed" if unresolved else "verified"
    return {"status": status, "checked": checked, "unresolved": unresolved}
