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

from acp_writer.services.ai_transparency import ACTIVITY_AUTOMATION_EXT
from acp_writer.validators.fhir_bundle_builder import patient_identifier_criterion

_PATIENT_ID = re.compile(r"[A-Za-z0-9.-]{1,64}")
_REST_REFERENCE = re.compile(
    r"[A-Z][A-Za-z0-9]*/[A-Za-z0-9.-]{1,64}(?:/_history/[A-Za-z0-9.-]{1,64})?"
)
MAX_REFERENCES = 200
ReferenceGroup = tuple[str | None, ...]
References = dict[str, list[ReferenceGroup]]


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


@trace_safe(name="write_verification.check_patient_create")
def _check_patient_create(entry: dict, expected_hashes: set[str]) -> None:
    request = entry.get("request") or {}
    if request.get("method") != "POST" or request.get("url") != "Patient":
        raise _mismatch()

    criteria: set[str] = set()
    for identifier in entry["resource"].get("identifier") or []:
        system = identifier.get("system") if isinstance(identifier, dict) else None
        value = identifier.get("value") if isinstance(identifier, dict) else None
        if (
            not isinstance(system, str) or not system or "|" in system
            or not isinstance(value, str) or not value
            or identifier_hash(system, value) not in expected_hashes
        ):
            raise HTTPException(409, detail={"error": "destination-patient-mismatch"})
        criteria.add(patient_identifier_criterion(system, value))
    criterion = request.get("ifNoneExist")
    if not isinstance(criterion, str) or criterion not in criteria:
        raise HTTPException(409, detail={"error": "destination-patient-mismatch"})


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

    Returns ``{"identity_check": "checked"|"skipped"}``. Only literal mode can
    skip the identifier check when the signed record carries no hashes.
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
    expected_hashes = set(destination.get("patientIdentifierHashes") or [])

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
        _check_patient_create(patient_entry, expected_hashes)
        return {"identity_check": "checked"}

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
    returned_hashes = set(patient_identifier_hashes(patient))
    if expected_hashes and (not returned_hashes or not (expected_hashes & returned_hashes)):
        raise HTTPException(409, detail={"error": "destination-patient-mismatch"})
    if not expected_hashes:
        return {"identity_check": "skipped"}
    return {"identity_check": "checked"}


def _reference(value: Any) -> str | None:
    reference = value.get("reference") if isinstance(value, dict) else None
    return reference if isinstance(reference, str) and reference else None


def _reference_groups(*values: Any) -> list[ReferenceGroup]:
    return [(reference,) for value in values if (reference := _reference(value))]


@trace_safe(name="write_verification.careplan_references")
def _careplan_references(resource: dict) -> References:
    references = {
        "subject": _reference_groups(resource.get("subject")),
        "addresses": _reference_groups(*(resource.get("addresses") or [])),
        "goal": _reference_groups(*(resource.get("goal") or [])),
        "activity": [],
    }
    for index, activity in enumerate(resource.get("activity") or []):
        if not isinstance(activity, dict):
            continue
        references["activity"].extend(_reference_groups(activity.get("reference")))
        activity_id = activity.get("id") or f"#{index}"
        path = f"activity[{activity_id}].extension.activity-automation"
        for extension in activity.get("extension") or []:
            if extension.get("url") != ACTIVITY_AUTOMATION_EXT:
                continue
            links: dict[str, list[str]] = {"definition": [], "instance": []}
            for part in extension.get("extension") or []:
                name = part.get("url")
                reference = _reference(part.get("valueReference"))
                if name in links and reference:
                    links[name].append(reference)
            # Keep the definition and instance paired even if extensions are reordered.
            references.setdefault(path, []).append(
                (*sorted(links["definition"]), None, *sorted(links["instance"]))
            )
    return references


def _provenance_references(resource: dict) -> References:
    return {
        "target": _reference_groups(*(resource.get("target") or [])),
        "agent.who": _reference_groups(*(
            agent.get("who") for agent in resource.get("agent") or [] if isinstance(agent, dict)
        )),
        "entity.what": _reference_groups(*(
            entity.get("what") for entity in resource.get("entity") or [] if isinstance(entity, dict)
        )),
    }


@trace_safe(name="write_verification.task_references")
def _task_references(resource: dict) -> References:
    return {
        "for": _reference_groups(resource.get("for")),
        "focus": _reference_groups(resource.get("focus")),
        "basedOn": _reference_groups(*(resource.get("basedOn") or [])),
        "input.process-definition": _reference_groups(*(
            item.get("valueReference") for item in resource.get("input") or []
            if any(coding.get("code") == "process-definition"
                   for coding in (item.get("type") or {}).get("coding") or [])
        )),
    }


@trace_safe(name="write_verification.document_references")
def _document_references(resource: dict) -> References:
    return {
        "subject": _reference_groups(resource.get("subject")),
        "context.related": _reference_groups(*((resource.get("context") or {}).get("related") or [])),
    }


_REFERENCE_EXTRACTORS = {
    "CarePlan": _careplan_references,
    "DocumentReference": _document_references,
    "Provenance": _provenance_references,
    "Task": _task_references,
}


def _local_reference(reference: str, base_url: str) -> str | None:
    """Return the destination-relative reference, preserving a version if present."""
    prefix = base_url.rstrip("/") + "/"
    relative = reference[len(prefix):] if reference.startswith(prefix) else reference.removeprefix("/")
    if not _REST_REFERENCE.fullmatch(relative) or any(
        part in {".", ".."} for part in relative.split("/")
    ):
        return None
    return relative


@trace_safe(name="write_verification.compare_references")
def _compare(
    *, from_ref: str, approved: References, stored: References,
    id_map: dict[str, str], base_url: str, unresolved: list[dict],
) -> None:
    def normalized(groups: list[ReferenceGroup], mapping: dict[str, str]) -> dict[ReferenceGroup, None]:
        result = {}
        for group in groups:
            translated = (mapping.get(value, value) if value else None for value in group)
            canonical = tuple(
                (_local_reference(value, base_url) or value) if value else None
                for value in translated
            )
            result[canonical] = None
        return result

    for path in dict.fromkeys([*approved, *stored]):
        expected = normalized(approved.get(path, []), id_map)
        actual = normalized(stored.get(path, []), {})
        for reason, groups, other in (
            ("missing-reference", expected, actual),
            ("unexpected-reference", actual, expected),
        ):
            for group in groups:
                if group in other:
                    continue
                for reference in filter(None, group):
                    unresolved.append({
                        "from": from_ref, "path": path, "reference": reference, "reason": reason,
                    })


@trace_safe(name="write_verification.verify_written_references")
def verify_written_references(
    bundle: dict,
    server_ids: dict[str, str],
    *,
    base_url: str,
    headers: dict[str, str] | None = None,
    get: Callable[..., Any] | None = None,
) -> dict:
    """Compare the destination's plan and automation references with the approved bundle."""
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
    reads: dict[str, tuple[dict | None, str | None]] = {}

    @trace_safe(name="write_verification.read_resource")
    def _fetch(reference: str) -> tuple[dict | None, str | None]:
        url = f"{base_url.rstrip('/')}/{reference}"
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

    def _read(reference: str) -> tuple[dict | None, str | None]:
        local = _local_reference(reference, base_url)
        if local is None:
            return None, "foreign-reference"
        if local not in reads:
            reads[local] = _fetch(local)
        return reads[local]

    collected: dict[str, tuple[str, str, str]] = {}
    reference_entries = [careplan_entry]
    reference_entries.extend(
        entry for entry in entries
        if (entry.get("resource") or {}).get("resourceType") in _REFERENCE_EXTRACTORS
        and entry is not careplan_entry
    )
    for entry in reference_entries:
        approved = entry["resource"]
        from_ref = id_map[entry["fullUrl"]]
        stored, reason = _read(from_ref)
        if reason == "unavailable":
            return {"status": "unavailable", "checked": 0, "unresolved": unresolved}
        if stored is None:
            unresolved.append({
                "from": from_ref, "path": "", "reference": from_ref,
                "reason": reason or "not-found",
            })
            if entry is careplan_entry:
                return {"status": "failed", "checked": 0, "unresolved": unresolved}
            continue

        extract = _REFERENCE_EXTRACTORS[approved["resourceType"]]
        stored_refs = extract(stored)
        for path, groups in stored_refs.items():
            for group in groups:
                for reference in filter(None, group):
                    key = _local_reference(reference, base_url) or reference
                    collected.setdefault(key, (from_ref, path, reference))
        if len(collected) > MAX_REFERENCES:
            break
        _compare(
            from_ref=from_ref, approved=extract(approved), stored=stored_refs,
            id_map=id_map, base_url=base_url, unresolved=unresolved,
        )

    if len(collected) > MAX_REFERENCES:
        return {"status": "unavailable", "checked": 0, "unresolved": [{
            "from": careplan_ref, "path": "", "reference": "",
            "reason": "too-many-references",
        }]}

    checked = 0
    for key in sorted(collected):
        from_ref, path, reference = collected[key]
        if reference.startswith("#"):
            continue
        checked += 1
        if reference.startswith("urn:"):
            unresolved.append({
                "from": from_ref, "path": path, "reference": reference,
                "reason": "urn-reference",
            })
            continue
        resource, reason = _read(reference)
        if reason == "unavailable":
            return {"status": "unavailable", "checked": checked, "unresolved": unresolved}
        if resource is None:
            unresolved.append({
                "from": from_ref, "path": path, "reference": reference,
                "reason": reason or "not-found",
            })

    status = "failed" if unresolved else "verified"
    return {"status": status, "checked": checked, "unresolved": unresolved}
