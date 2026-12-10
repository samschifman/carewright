"""Coordinate durable FHIR approval and automation publication jobs."""

from __future__ import annotations

import hashlib
import logging
import os
import re
import threading
import time
from copy import deepcopy
from datetime import datetime, timezone
from typing import Any

import requests
from acp_writer.services.ai_transparency import (
    ACP_CS_BASE,
    AUTOMATION_ID_SYSTEM,
    AUTOMATION_REVISION_SYSTEM,
    AUTOMATION_TEMPLATE_EXT,
)
from acp_writer.services.job_store import JobStore
from cpg_contracts.automation.instances import (
    PublicationPayload,
    PublishedAutomation,
    TemplateRef,
)
from cpg_contracts.tracing import trace_safe

logger = logging.getLogger(__name__)

FHIR_SERVER_URL = os.environ.get("FHIR_SERVER_URL", "http://localhost:8103/fhir/R4")
AUTOMATION_SERVICE_URL = os.environ.get("AUTOMATION_SERVICE_URL", "")
AUTOMATION_SERVICE_TOKEN = os.environ.get("AUTOMATION_SERVICE_TOKEN", "")
TERMINAL_PUBLICATION_STATES = frozenset({
    "published", "withdrawn", "unconfigured", "not-applicable", "refused",
})
_store = JobStore()

_MAX_PROVENANCE_PAGES = 20
_INSTANT_KEYS = frozenset({"recorded", "occurredDateTime", "start", "end"})


class _RecoveryLookupUntrusted(Exception):
    """A recovery lookup could not be trusted (transport or foreign next link)."""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _normalized_optional(value: str | None) -> str | None:
    normalized = value.strip() if isinstance(value, str) else ""
    return normalized or None


def _automation_auth_headers(token: str | None) -> dict[str, str]:
    if not token:
        raise ValueError("automation service token is not configured")
    return {"X-Automation-Token": token}


def is_terminal_publication(job: dict) -> bool:
    return job.get("state") in TERMINAL_PUBLICATION_STATES


def verification_status(job: dict) -> str | None:
    verification = job.get("verification")
    return verification.get("status") if isinstance(verification, dict) else None


def publication_status_view(job: dict) -> dict:
    view = {
        "state": job.get("state"),
        "publish_attempts": job.get("publish_attempts", 0),
    }
    if job.get("configuration_reason"):
        view["configuration_reason"] = job["configuration_reason"]
    return view


@trace_safe(name="automation.publication.entry_index")
def _entry_index(bundle: dict) -> dict[str, dict]:
    return {
        entry.get("fullUrl", ""): entry.get("resource", {})
        for entry in bundle.get("entry", [])
        if entry.get("fullUrl") and entry.get("resource")
    }


def _under_base(reference: str, base_url: str) -> bool:
    base = (base_url or "").rstrip("/")
    return bool(base) and (reference == base or reference.startswith(base + "/"))


def _is_own_page_link(url: str, base_url: str) -> bool:
    """Whether a searchset ``next`` link points back at our FHIR base.

    HAPI writes paging links as ``[base]?_getpages=...`` (no slash after the
    base); other servers use ``[base]/Provenance?...``. Both are ours. Anything
    on another host or path is not, and must never receive our auth headers.
    """
    base = (base_url or "").rstrip("/")
    return _under_base(url, base) or (bool(base) and url.startswith(base + "?"))


# The Provenance matching helpers below are pure (no I/O) and run inside a
# candidates x Provenances loop. They are covered by the span on
# AutomationPublisher._complete_recovered_ids rather than traced one by one,
# which would emit a span per comparison.


def _parse_instant(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.replace(microsecond=(parsed.microsecond // 1000) * 1000)


def _same_instant(left: Any, right: Any) -> bool:
    """Compare two ISO instants truncated to whole milliseconds, then as strings."""
    parsed_left = _parse_instant(left)
    parsed_right = _parse_instant(right)
    if parsed_left is None or parsed_right is None:
        return left == right
    return parsed_left == parsed_right


def _normalise_provenance(resource: dict) -> dict:
    """Drop the fields the server rewrites or adds before content matching."""
    return {
        key: value
        for key, value in (resource or {}).items()
        if key not in {"id", "meta", "text"}
    }


def _normalise_server_reference(value: Any, base_url: str) -> str | None:
    """Strip the FHIR base prefix and any history suffix; None if foreign."""
    if not isinstance(value, str) or not value:
        return value if isinstance(value, str) else None
    reference = value
    if "://" in reference:
        if not _under_base(reference, base_url):
            return None
        reference = reference[len(base_url.rstrip("/")):].lstrip("/")
    return re.sub(r"/_history/[^/]+$", "", reference)


def _match_reference(
    bundle_reference: str,
    server_reference: str,
    mapped: dict[str, str],
    tentative: dict[str, str],
    base_url: str,
) -> bool:
    server_value = _normalise_server_reference(server_reference, base_url)
    if bundle_reference.startswith("urn:"):
        if bundle_reference in mapped:
            return server_value == _normalise_server_reference(mapped[bundle_reference], base_url)
        if bundle_reference in tentative:
            return tentative[bundle_reference] == server_value
        if server_value is None:
            return False
        known = {_normalise_server_reference(value, base_url) for value in mapped.values()}
        if server_value in known or server_value in tentative.values():
            return False
        tentative[bundle_reference] = server_value
        return True
    return _normalise_server_reference(bundle_reference, base_url) == server_value


def _walk_match(
    bundle_value: Any,
    server_value: Any,
    key: str,
    mapped: dict[str, str],
    tentative: dict[str, str],
    base_url: str,
) -> bool:
    if isinstance(bundle_value, dict) and isinstance(server_value, dict):
        if set(bundle_value) != set(server_value):
            return False
        return all(
            _walk_match(bundle_value[child], server_value[child], child, mapped, tentative, base_url)
            for child in bundle_value
        )
    if isinstance(bundle_value, list) and isinstance(server_value, list):
        if len(bundle_value) != len(server_value):
            return False
        return all(
            _walk_match(bundle_item, server_item, key, mapped, tentative, base_url)
            for bundle_item, server_item in zip(bundle_value, server_value)
        )
    if isinstance(bundle_value, str) and isinstance(server_value, str):
        if key == "reference":
            return _match_reference(bundle_value, server_value, mapped, tentative, base_url)
        if key in _INSTANT_KEYS:
            return _same_instant(bundle_value, server_value)
        return bundle_value == server_value
    return bundle_value == server_value


def _bind_provenance(
    bundle_resource: dict,
    server_resource: dict,
    mapped: dict[str, str],
    base_url: str,
) -> dict[str, str] | None:
    """Return the wildcard urn bindings if the server copy is content-identical."""
    tentative: dict[str, str] = {}
    matched = _walk_match(
        _normalise_provenance(bundle_resource),
        _normalise_provenance(server_resource),
        "",
        mapped,
        tentative,
        base_url,
    )
    return tentative if matched else None


def _filled(value: Any, references: dict[str, str]) -> Any:
    if isinstance(value, dict):
        return {key: _filled(item, references) for key, item in value.items()}
    if isinstance(value, list):
        return [_filled(item, references) for item in value]
    if isinstance(value, str) and value.startswith("urn:"):
        return references.get(value, value)
    return value


def _next_page_url(body: dict) -> str | None:
    for link in body.get("link") or []:
        if isinstance(link, dict) and link.get("relation") == "next":
            url = link.get("url")
            if isinstance(url, str) and url:
                return url
    return None


@trace_safe(name="automation.publication.resource_ids")
def _resource_ids(bundle: dict, transaction_response: dict) -> dict[str, str]:
    result = {}
    for source, response in zip(bundle.get("entry", []), transaction_response.get("entry", [])):
        full_url = source.get("fullUrl")
        location = (response.get("response") or {}).get("location", "")
        parts = location.split("/")
        if full_url and len(parts) >= 2 and parts[0] and parts[1]:
            result[full_url] = f"{parts[0]}/{parts[1]}"
    return result


def _rewrite_references(value: Any, references: dict[str, str]) -> Any:
    if isinstance(value, dict):
        return {key: _rewrite_references(item, references) for key, item in value.items()}
    if isinstance(value, list):
        return [_rewrite_references(item, references) for item in value]
    if isinstance(value, str):
        return references.get(value, value)
    return value


def _identifier(resource: dict, system: str) -> str | None:
    return next(
        (item.get("value") for item in resource.get("identifier", []) if item.get("system") == system),
        None,
    )


@trace_safe(name="automation.publication.template_refs")
def _template_refs(task: dict) -> list[TemplateRef]:
    refs = []
    for block in task.get("extension", []):
        if block.get("url") != AUTOMATION_TEMPLATE_EXT:
            continue
        fields = {item.get("url"): item for item in block.get("extension", [])}
        template_id = fields.get("templateId", {}).get("valueString")
        version = fields.get("version", {}).get("valueString")
        if template_id and version:
            source_cpg = fields.get("sourceCpg", {}).get("valueString")
            refs.append(TemplateRef(
                template_id=template_id,
                version=version,
                source_cpg=source_cpg,
            ))
    return refs


@trace_safe(name="automation.publication.build_payload")
def _build_payload(job: dict, references: dict[str, str]) -> dict:
    bundle = job["bundle"]
    entries = _entry_index(bundle)
    careplan_entry = next(
        (entry for entry in bundle.get("entry", [])
         if (entry.get("resource") or {}).get("resourceType") == "CarePlan"),
        None,
    )
    patient_entry = next(
        (entry for entry in bundle.get("entry", [])
         if (entry.get("resource") or {}).get("resourceType") == "Patient"),
        None,
    )
    if careplan_entry is None:
        raise ValueError("approved transaction must contain a CarePlan")
    careplan = careplan_entry["resource"]
    careplan_urn = careplan_entry["fullUrl"]
    careplan_server_id = references.get(careplan_urn)
    if not careplan_server_id:
        raise ValueError("FHIR transaction response is missing the CarePlan server id")
    if patient_entry is not None:
        patient_server_id = references.get(patient_entry["fullUrl"])
        if not patient_server_id:
            raise ValueError("FHIR transaction response is missing the Patient server id")
    else:
        # Destination mode: the plan already names the patient that lives in
        # the target, so there is no Patient entry to translate.
        patient_server_id = _rewrite_references(
            careplan.get("subject") or {}, references,
        ).get("reference")
        if not patient_server_id:
            raise ValueError("approved transaction names no patient")
    activity_ids_by_task: dict[str, list[str]] = {}
    for activity in careplan.get("activity", []):
        activity_id = activity.get("id")
        for extension in activity.get("extension", []):
            if not extension.get("url", "").endswith("/activity-automation"):
                continue
            task_ref = next(
                (item.get("valueReference", {}).get("reference")
                 for item in extension.get("extension", []) if item.get("url") == "instance"),
                None,
            )
            if task_ref and activity_id:
                activity_ids_by_task.setdefault(task_ref, []).append(activity_id)

    automations = []
    for task_entry in bundle.get("entry", []):
        task = task_entry.get("resource") or {}
        if task.get("resourceType") != "Task":
            continue
        automation_id = _identifier(task, AUTOMATION_ID_SYSTEM)
        revision = _identifier(task, AUTOMATION_REVISION_SYSTEM)
        if not automation_id or not revision:
            continue
        process_input = next(
            (
                item for item in task.get("input", [])
                if any(coding.get("code") == "process-definition"
                       for coding in (item.get("type") or {}).get("coding", []))
            ),
            None,
        )
        if process_input is None:
            raise ValueError(f"automation Task {automation_id} has no process-definition input")
        docref_urn = process_input.get("valueReference", {}).get("reference")
        document = entries.get(docref_urn)
        if not document or document.get("resourceType") != "DocumentReference":
            raise ValueError(f"automation Task {automation_id} references a missing DocumentReference")
        activity_ids = activity_ids_by_task.get(task_entry["fullUrl"], [])
        if not activity_ids:
            raise ValueError(f"automation Task {automation_id} is not linked from a CarePlan activity")
        task_copy = _rewrite_references(deepcopy(task), references)
        document_copy = _rewrite_references(deepcopy(document), references)
        task_copy["id"] = references.get(task_entry["fullUrl"], task_copy.get("id", "")).split("/", 1)[-1]
        document_copy["id"] = references.get(docref_urn, document_copy.get("id", "")).split("/", 1)[-1]
        automations.append(PublishedAutomation(
            automation_id=automation_id,
            activity_ids=sorted(set(activity_ids)),
            revision=revision,
            template_refs=_template_refs(task),
            task=task_copy,
            document_reference=document_copy,
        ).model_dump(mode="json"))

    reviewer = job.get("reviewer") or "Unknown reviewer"
    if isinstance(reviewer, dict):
        reviewer = reviewer.get("display") or reviewer.get("reference") or "Unknown reviewer"
    payload = PublicationPayload(
        job_id=job["job_id"],
        careplan_id=job["careplan_id"],
        careplan_server_id=careplan_server_id,
        patient_server_id=patient_server_id,
        approved_at=job["approved_at"],
        reviewer=str(reviewer),
        automations=automations,
    )
    return payload.model_dump(mode="json")


class AutomationPublisher:
    """Persist approval before FHIR write and publish with idempotent retries."""

    def __init__(
        self,
        store: JobStore | None = None,
        *,
        fhir_url: str | None = None,
        automation_url: str | None = None,
        automation_token: str | None = None,
    ) -> None:
        self.store = store or _store
        self.fhir_url = (fhir_url or FHIR_SERVER_URL).rstrip("/")
        url_value = AUTOMATION_SERVICE_URL if automation_url is None else automation_url
        token_value = AUTOMATION_SERVICE_TOKEN if automation_token is None else automation_token
        normalized_url = _normalized_optional(url_value)
        self.automation_url = normalized_url.rstrip("/") if normalized_url else None
        self.automation_token = _normalized_optional(token_value)

    def _post_write_state(self, job: dict) -> tuple[str, str | None]:
        if not job.get("revisions"):
            return "not-applicable", None
        if not self.automation_url:
            return "unconfigured", "missing-url"
        if not self.automation_token:
            return "unconfigured", "missing-token"
        return "pending", None

    def _mark_withdrawn(self, job: dict) -> dict:
        current = self.store.get(job["careplan_id"], job["job_id"]) or job
        if current.get("state") == "withdrawn":
            return current
        updated = {**current, "state": "withdrawn", "updated_at": _now()}
        updated.pop("configuration_reason", None)
        self.store.put(updated)
        return updated

    def _mark_post_write_state(self, job: dict) -> dict:
        state, reason = self._post_write_state(job)
        updated = {**job, "state": state, "updated_at": _now()}
        updated.pop("last_error", None)
        if reason:
            updated["configuration_reason"] = reason
        else:
            updated.pop("configuration_reason", None)
        self.store.put(updated)
        return updated

    @trace_safe(name="automation.publication.start_approval", ids=('careplan_id',))
    def start_approval(
        self,
        careplan_id: str,
        revisions: list[dict[str, str]],
        reviewer: Any,
        approved_at: str | datetime,
        *,
        bundle: dict,
        approval_record: dict | None = None,
    ) -> dict:
        job, _was_existing = self.start_approval_with_status(
            careplan_id, revisions, reviewer, approved_at, bundle=bundle,
            approval_record=approval_record,
        )
        return job

    def start_approval_with_status(
        self,
        careplan_id: str,
        revisions: list[dict[str, str]],
        reviewer: Any,
        approved_at: str | datetime,
        *,
        bundle: dict,
        patient_reference: str = "",
        issuer: str = "",
        approval_record: dict | None = None,
    ) -> tuple[dict, bool]:
        """Persist the approval and report whether this call reused a prior job.

        ``patient_reference`` and ``issuer`` come from the signed approval
        record and are kept with the job so access scoping survives a restart.
        ``approval_record`` is kept too, so the startup reconciler can re-apply
        the destination check before it replays an interrupted transaction.
        """
        revision_key = sorted(
            (item.get("automation_id", ""), item.get("revision", ""))
            for item in revisions
        )
        job_id = hashlib.sha256(
            f"{careplan_id}:{revision_key}".encode("utf-8")
        ).hexdigest()[:32]
        existing = self.store.get(careplan_id, job_id)
        if existing is not None:
            return existing, True
        approved = approved_at.isoformat() if isinstance(approved_at, datetime) else approved_at
        reviewer_value = reviewer.model_dump(mode="json") if hasattr(reviewer, "model_dump") else reviewer
        job = {
            "job_id": job_id,
            "careplan_id": careplan_id,
            "revisions": revision_key,
            "reviewer": reviewer_value,
            "approved_at": approved,
            "state": "approving",
            "attempts": 0,
            "publish_attempts": 0,
            "created_at": _now(),
            "updated_at": _now(),
            "bundle": deepcopy(bundle),
            "patient_reference": patient_reference or "",
            "issuer": issuer or "",
            "approval_record": deepcopy(approval_record) if isinstance(approval_record, dict) else None,
        }
        self.store.put(job)
        return job, False

    @trace_safe(name="automation.publication.record_write")
    def record_write(
        self,
        job: dict,
        transaction_response: dict,
        *,
        verification: dict | None = None,
    ) -> dict:
        """Persist server-id mappings and a reference-rewritten publication."""
        references = _resource_ids(job["bundle"], transaction_response)
        payload = _build_payload(job, references)
        updated = {
            **job,
            "server_ids": references,
            "server_ids_complete": len(references) == len(job["bundle"].get("entry", [])),
            "publication_payload": payload,
            "attempts": job.get("attempts", 0) + 1,
            "transaction_response": transaction_response,
            "updated_at": _now(),
        }
        if verification is not None:
            updated["verification"] = verification
        return self._mark_post_write_state(updated)

    @trace_safe(name="automation.publication.recovered_references")
    def _recovered_references(self, job: dict, careplan_resource: dict) -> dict[str, str]:
        """Map the bundle's urns to server ids reachable from the recovered CarePlan."""
        bundle = job["bundle"]
        original_cp_entry = next(
            entry for entry in bundle.get("entry", [])
            if (entry.get("resource") or {}).get("resourceType") == "CarePlan"
        )
        original_patient_entry = next(
            (entry for entry in bundle.get("entry", [])
             if (entry.get("resource") or {}).get("resourceType") == "Patient"),
            None,
        )
        references = {
            original_cp_entry["fullUrl"]: f"CarePlan/{careplan_resource['id']}",
        }
        if original_patient_entry is not None:
            references[original_patient_entry["fullUrl"]] = (
                careplan_resource.get("subject", {}).get("reference", "")
            )
        old_activities = original_cp_entry["resource"].get("activity", [])
        new_activities = careplan_resource.get("activity", [])
        for old, current in zip(old_activities, new_activities):
            old_exts = {
                item.get("url"): item for item in old.get("extension", [])
                if item.get("url", "").endswith("/activity-automation")
            }
            current_exts = {
                item.get("url"): item for item in current.get("extension", [])
                if item.get("url", "").endswith("/activity-automation")
            }
            for name in ("definition", "instance"):
                old_ref = next((
                    item.get("valueReference", {}).get("reference")
                    for extension in old_exts.values()
                    for item in extension.get("extension", []) if item.get("url") == name
                ), None)
                new_ref = next((
                    item.get("valueReference", {}).get("reference")
                    for extension in current_exts.values()
                    for item in extension.get("extension", []) if item.get("url") == name
                ), None)
                if old_ref and new_ref:
                    references[old_ref] = new_ref
        return references

    @trace_safe(name="automation.publication.provenance_candidates")
    def _provenance_candidates(
        self, references: dict[str, str], fhir_client: Any,
    ) -> dict[str, dict]:
        """Collect server Provenances that target any already-mapped reference."""
        from acp_writer.nodes.fhir_server_writer import AuthUnavailable, _get_auth_headers

        try:
            headers = _get_auth_headers()
        except AuthUnavailable as exc:
            raise _RecoveryLookupUntrusted("auth-unavailable") from exc
        base = self.fhir_url.rstrip("/")
        candidates: dict[str, dict] = {}
        seen: set[str] = set()
        for reference in set(references.values()):
            target = _normalise_server_reference(reference, base)
            if not target or target in seen:
                continue
            if target.split("/", 1)[0] == "Patient":
                continue
            seen.add(target)
            self._collect_provenances(target, base, headers, fhir_client, candidates)
        return candidates

    @trace_safe(name="automation.publication.collect_provenances")
    def _collect_provenances(
        self,
        target: str,
        base: str,
        headers: dict[str, str],
        fhir_client: Any,
        candidates: dict[str, dict],
    ) -> None:
        """Page through Provenance search results, failing closed on any doubt."""
        url = f"{base}/Provenance"
        params: dict[str, Any] | None = {"target": target, "_count": 100}
        for _page in range(_MAX_PROVENANCE_PAGES):
            try:
                response = fhir_client.get(url, params=params, headers=headers, timeout=5)
            except requests.RequestException as exc:
                raise _RecoveryLookupUntrusted(type(exc).__name__) from exc
            status = getattr(response, "status_code", 200)
            if status is not None and status >= 400:
                raise _RecoveryLookupUntrusted("non-2xx")
            try:
                response.raise_for_status()
                body = response.json()
            except (requests.RequestException, ValueError, AttributeError) as exc:
                raise _RecoveryLookupUntrusted(type(exc).__name__) from exc
            if not isinstance(body, dict):
                raise _RecoveryLookupUntrusted("unparseable")
            for entry in body.get("entry") or []:
                resource = (entry or {}).get("resource") or {}
                if resource.get("resourceType") == "Provenance" and resource.get("id"):
                    candidates[resource["id"]] = resource
            next_url = _next_page_url(body)
            if not next_url:
                return
            if not _is_own_page_link(next_url, base):
                raise _RecoveryLookupUntrusted("foreign-next-link")
            url = next_url
            params = None
        raise _RecoveryLookupUntrusted("page-cap")

    @trace_safe(name="automation.publication.complete_recovered_ids")
    def _complete_recovered_ids(
        self,
        job: dict,
        careplan_resource: dict,
        fhir_client: Any,
        references: dict[str, str],
    ) -> tuple[dict[str, str], list[dict]]:
        """Complete a recovered id map from the destination; report what stays unmapped.

        Goal and activity links are mapped positionally from the recovered
        CarePlan. Each bundle Provenance is then content-matched against the
        server Provenances: known urns must agree and unknown urns are bound from
        the same position. A unique fit is accepted; identical Provenances are
        paired in order only when both sides have the same count. Anything still
        unmapped is returned so verification reports ``recovery-incomplete``.
        """
        bundle = job["bundle"]
        entries = bundle.get("entry", [])
        original_cp_entry = next(
            (entry for entry in entries
             if (entry.get("resource") or {}).get("resourceType") == "CarePlan"),
            None,
        )
        if original_cp_entry is None:
            return references, []
        original_cp = original_cp_entry.get("resource") or {}

        old_goals = original_cp.get("goal") or []
        new_goals = careplan_resource.get("goal") or []
        if len(old_goals) == len(new_goals):
            for old, current in zip(old_goals, new_goals):
                old_ref = (old or {}).get("reference")
                new_ref = (current or {}).get("reference")
                if isinstance(old_ref, str) and isinstance(new_ref, str):
                    references.setdefault(old_ref, new_ref)

        old_activities = original_cp.get("activity") or []
        new_activities = careplan_resource.get("activity") or []
        if len(old_activities) == len(new_activities):
            for old, current in zip(old_activities, new_activities):
                old_ref = ((old or {}).get("reference") or {}).get("reference")
                new_ref = ((current or {}).get("reference") or {}).get("reference")
                if isinstance(old_ref, str) and isinstance(new_ref, str):
                    references.setdefault(old_ref, new_ref)

        candidates = self._provenance_candidates(references, fhir_client)
        # An entry without a fullUrl can never be recorded as matched, so it must
        # not enter the loop below (it would report progress forever). Such an
        # entry is left for verification to report as id-map-incomplete.
        bundle_provenances = [
            (entry["fullUrl"], entry.get("resource") or {})
            for entry in entries
            if entry.get("fullUrl")
            and (entry.get("resource") or {}).get("resourceType") == "Provenance"
        ]
        assigned: set[str] = set()
        matched: set[str] = set()
        while True:
            if self._assign_unique(bundle_provenances, candidates, references, assigned, matched):
                continue
            if self._assign_identical_groups(
                bundle_provenances, candidates, references, assigned, matched,
            ):
                continue
            break

        missing = [
            {
                "from": "bundle",
                "path": "entry",
                "reference": entry.get("fullUrl") or "",
                "resourceType": (entry.get("resource") or {}).get("resourceType") or "",
                "reason": "recovery-incomplete",
            }
            for entry in entries
            if entry.get("fullUrl") and entry.get("fullUrl") not in references
        ]
        return references, missing

    def _candidate_fits(
        self,
        resource: dict,
        candidates: dict[str, dict],
        references: dict[str, str],
        assigned: set[str],
    ) -> list[tuple[str, dict[str, str]]]:
        fits: list[tuple[str, dict[str, str]]] = []
        for candidate_id, candidate in candidates.items():
            if candidate_id in assigned:
                continue
            bindings = _bind_provenance(resource, candidate, references, self.fhir_url)
            if bindings is not None:
                fits.append((candidate_id, bindings))
        return fits

    def _commit_binding(
        self,
        full_url: str,
        candidate_id: str,
        bindings: dict[str, str],
        references: dict[str, str],
        assigned: set[str],
        matched: set[str],
    ) -> None:
        if not full_url:
            return
        references.setdefault(full_url, f"Provenance/{candidate_id}")
        for urn, value in bindings.items():
            references.setdefault(urn, value)
        assigned.add(candidate_id)
        matched.add(full_url)

    def _assign_unique(
        self,
        bundle_provenances: list[tuple[str, dict]],
        candidates: dict[str, dict],
        references: dict[str, str],
        assigned: set[str],
        matched: set[str],
    ) -> bool:
        progress = False
        for full_url, resource in bundle_provenances:
            if full_url in matched:
                continue
            fits = self._candidate_fits(resource, candidates, references, assigned)
            if len(fits) != 1:
                continue
            candidate_id, bindings = fits[0]
            self._commit_binding(
                full_url, candidate_id, bindings, references, assigned, matched,
            )
            progress = True
        return progress

    def _assign_identical_groups(
        self,
        bundle_provenances: list[tuple[str, dict]],
        candidates: dict[str, dict],
        references: dict[str, str],
        assigned: set[str],
        matched: set[str],
    ) -> bool:
        progress = False
        by_url = dict(bundle_provenances)
        for full_url, resource in bundle_provenances:
            if full_url in matched:
                continue
            fits = self._candidate_fits(resource, candidates, references, assigned)
            if len(fits) <= 1:
                continue
            group_key = _normalise_provenance(_filled(resource, references))
            group = [
                other_url for other_url, other in bundle_provenances
                if other_url not in matched
                and _normalise_provenance(_filled(other, references)) == group_key
            ]
            fit_ids = sorted(candidate_id for candidate_id, _ in fits)
            if len(fit_ids) != len(group):
                continue
            shapes = [_normalise_provenance(candidates[cid]) for cid in fit_ids]
            if any(shape != shapes[0] for shape in shapes):
                continue
            for group_url, candidate_id in zip(group, fit_ids):
                bindings = _bind_provenance(
                    by_url[group_url], candidates[candidate_id], references, self.fhir_url,
                )
                if bindings is None:
                    continue
                self._commit_binding(
                    group_url, candidate_id, bindings, references, assigned, matched,
                )
                progress = True
        return progress

    @trace_safe(name="automation.publication.record_recovered_write")
    def record_recovered_write(
        self,
        job: dict,
        careplan_resource: dict,
        *,
        verification: dict | None = None,
        references: dict[str, str] | None = None,
        recovery_unresolved: list[dict] | None = None,
    ) -> dict:
        """Rebuild transaction references from an existing CarePlan search hit."""
        bundle = job["bundle"]
        if references is None:
            references = self._recovered_references(job, careplan_resource)
        payload = _build_payload(job, references)
        missing = [
            entry.get("fullUrl") for entry in bundle.get("entry", [])
            if entry.get("fullUrl") and entry.get("fullUrl") not in references
        ]
        updated = {
            **job,
            "server_ids": references,
            "server_ids_complete": not missing,
            "publication_payload": payload,
            "attempts": job.get("attempts", 0) + 1,
            "updated_at": _now(),
        }
        if recovery_unresolved is not None:
            if recovery_unresolved:
                updated["recovery_unresolved"] = recovery_unresolved
            else:
                updated.pop("recovery_unresolved", None)
        if verification is not None:
            updated["verification"] = verification
        return self._mark_post_write_state(updated)

    @trace_safe(name="automation.publication.attach_verification")
    def attach_verification(self, job: dict, verification: dict | None) -> dict:
        """Store the readback result on a job whose write was already recorded."""
        updated = {**job, "updated_at": _now()}
        if isinstance(verification, dict):
            updated["verification"] = verification
        self.store.put(updated)
        return updated

    def recover_approval_if_written(
        self,
        job: dict,
        fhir_client: Any = requests,
    ) -> tuple[dict | None, bool]:
        """Search before replaying an interrupted approval transaction.

        The boolean is false when the lookup could not be trusted; callers must
        leave the job pending recovery rather than risk a duplicate transaction.
        """
        if job.get("state") != "approving":
            return None, True
        from acp_writer.nodes.fhir_server_writer import AuthUnavailable, _get_auth_headers

        identifier = f"{ACP_CS_BASE}/careplan-id|{job['careplan_id']}"
        try:
            response = fhir_client.get(
                f"{self.fhir_url}/CarePlan",
                params={"identifier": identifier},
                headers=_get_auth_headers(),
                timeout=5,
            )
            response.raise_for_status()
            entries = response.json().get("entry", [])
        except (requests.RequestException, ValueError, AuthUnavailable) as exc:
            logger.warning('Could not search for approval job exception_type=%s (details redacted)', type(exc).__name__)
            return None, False
        if not entries:
            return None, True
        careplan = entries[0].get("resource", {})
        if not careplan.get("id"):
            logger.warning("FHIR search returned a CarePlan without an id for job %s", job["job_id"])
            return None, False
        try:
            references = self._recovered_references(job, careplan)
            references, missing = self._complete_recovered_ids(
                job, careplan, fhir_client, references,
            )
            return self.record_recovered_write(
                job, careplan, references=references, recovery_unresolved=missing,
            ), True
        except (KeyError, StopIteration, ValueError, _RecoveryLookupUntrusted) as exc:
            logger.warning('Could not reconcile approval job exception_type=%s (details redacted)', type(exc).__name__)
            return None, False

    @trace_safe(name="automation.publication.publish")
    def publish(self, job: dict, client: Any = requests) -> dict:
        """Make one idempotent publication attempt, honoring withdrawal tombstones."""
        if self.store.get_withdrawal(job["careplan_id"]) is not None:
            return self._mark_withdrawn(job)
        if is_terminal_publication(job):
            return job
        if verification_status(job) != "verified":
            updated = {**job, "last_error": "write-unverified", "updated_at": _now()}
            self.store.put(updated)
            return updated
        if job.get("state") not in {"pending", "failed"}:
            return job
        state, reason = self._post_write_state(job)
        if state != "pending":
            updated = {**job, "state": state, "updated_at": _now()}
            updated.pop("last_error", None)
            if reason:
                updated["configuration_reason"] = reason
            else:
                updated.pop("configuration_reason", None)
            self.store.put(updated)
            return updated
        payload = job.get("publication_payload")
        if not payload:
            return {**job, "state": "failed", "last_error": "publication payload missing"}
        current = {
            **job,
            "publish_attempts": job.get("publish_attempts", 0) + 1,
            "last_attempt_at": _now(),
            "updated_at": _now(),
        }
        self.store.put(current)
        try:
            response = client.post(
                f"{self.automation_url}/api/v1/automations",
                json=payload,
                headers={
                    "Idempotency-Key": job["job_id"],
                    **_automation_auth_headers(self.automation_token),
                },
                timeout=5,
                allow_redirects=False,
            )
            if response.status_code in {200, 201}:
                try:
                    response_body = response.json() if response.content else {}
                except ValueError:
                    response_body = {"status": "accepted"}
                current.update({
                    "state": "published",
                    "publication_response": response_body,
                    "updated_at": _now(),
                })
            else:
                current.update({
                    "state": "failed" if current["publish_attempts"] >= 4 else "pending",
                    "last_error": f"automation service returned {response.status_code}: {response.text[:500]}",
                    "updated_at": _now(),
                })
        except requests.RequestException as exc:
            current.update({
                "state": "failed" if current["publish_attempts"] >= 4 else "pending",
                "last_error": str(exc)[:500],
                "updated_at": _now(),
            })
        self.store.put(current)
        return current

    @trace_safe(name="automation.publication.schedule_retries")
    def schedule_retries(
        self, job: dict, client: Any = requests, fhir_client: Any = requests,
    ) -> None:
        """Schedule up to three delayed attempts after the inline publication."""
        if self.store.get_withdrawal(job["careplan_id"]) is not None:
            self._mark_withdrawn(job)
            return
        # An unavailable readback may become verified on retry; a failed one is
        # definitive and must not be retried.
        if verification_status(job) not in {"verified", "unavailable"}:
            return
        if job.get("state") != "pending" or is_terminal_publication(job):
            return
        if not self.automation_url or not self.automation_token:
            self._mark_post_write_state(job)
            return
        thread = threading.Thread(
            target=self._retry_worker,
            args=(job["careplan_id"], job["job_id"], client, fhir_client),
            daemon=True,
            name=f"automation-publish-{job['job_id'][:8]}",
        )
        thread.start()

    @trace_safe(name="automation.publication.retry_worker", ids=('careplan_id', 'job_id'))
    def _retry_worker(
        self, careplan_id: str, job_id: str, client: Any, fhir_client: Any = requests,
    ) -> None:
        for delay in (2, 8, 30):
            time.sleep(delay)
            job = self.store.get(careplan_id, job_id)
            if job is None:
                return
            if self.store.get_withdrawal(careplan_id) is not None:
                self._mark_withdrawn(job)
                return
            if is_terminal_publication(job):
                return
            if job.get("server_ids") and verification_status(job) in {None, "unavailable"}:
                job = self._verify_written(job, fhir_client)
                if is_terminal_publication(job):
                    return
            updated = self.publish(job, client)
            if is_terminal_publication(updated):
                return
        job = self.store.get(careplan_id, job_id)
        if job and job.get("state") in {"pending", "failed"} and not is_terminal_publication(job):
            self.store.put({**job, "state": "failed", "updated_at": _now()})

    @trace_safe(name="automation.publication.withdraw", ids=('careplan_id',))
    def withdraw(self, careplan_id: str, client: Any = requests) -> dict:
        """Write a durable tombstone before asking the receiver to withdraw."""
        marker = self.store.get_withdrawal(careplan_id)
        if marker is None:
            marker = {"careplan_id": careplan_id, "status": "withdrawn", "withdrawn_at": _now()}
        marker = {**marker, "careplan_id": careplan_id, "status": "withdrawn"}
        self.store.put_withdrawal(careplan_id, marker)
        for job in self.store.list(careplan_id):
            self._mark_withdrawn(job)
        if not self.automation_url or not self.automation_token:
            return {**marker, "remote_status": "unconfigured"}
        try:
            response = client.post(
                f"{self.automation_url}/api/v1/automations/{careplan_id}/withdraw",
                headers=_automation_auth_headers(self.automation_token),
                timeout=5,
                allow_redirects=False,
            )
            marker = {**marker, "receiver_status": response.status_code}
        except requests.RequestException as exc:
            marker = {**marker, "receiver_error": str(exc)[:500]}
        return marker

    @trace_safe(name="automation.publication.retry", ids=('careplan_id',))
    def retry(
        self, careplan_id: str, client: Any = requests, fhir_client: Any = requests,
    ) -> dict | None:
        jobs = self.store.list(careplan_id)
        if not jobs:
            return None
        if self.store.get_withdrawal(careplan_id) is not None:
            jobs = [self._mark_withdrawn(job) for job in jobs]
        retryable = [job for job in jobs if job.get("state") in {"pending", "failed"}]
        if retryable:
            job = max(retryable, key=lambda item: item.get("updated_at", ""))
        else:
            terminal = [job for job in jobs if is_terminal_publication(job)]
            job = max(terminal or jobs, key=lambda item: item.get("updated_at", ""))
            return job
        # Re-verify a plan whose readback was unavailable before publishing; a
        # "failed" verification is definitive and is never retried.
        if job.get("server_ids") and verification_status(job) in {None, "unavailable"}:
            job = self._verify_written(job, fhir_client)
        result = self.publish(job, client)
        if result.get("state") == "pending":
            self.schedule_retries(result, client, fhir_client)
        return result

    @trace_safe(name="automation.publication.reconcile")
    def reconcile_on_start(self, fhir_client: Any = requests, automation_client: Any = requests) -> None:
        """Resume interrupted FHIR writes and queued automation publication jobs."""
        for job in self.store.list():
            if self.store.get_withdrawal(job["careplan_id"]):
                self._mark_withdrawn(job)
                continue
            if job.get("state") == "approving":
                recovered, lookup_ok = self.recover_approval_if_written(job, fhir_client)
                if not lookup_ok:
                    continue
                if recovered is not None:
                    job = recovered
                else:
                    if not self._destination_allows_replay(job, fhir_client):
                        continue
                    from acp_writer.nodes.fhir_server_writer import _get_auth_headers

                    try:
                        write_response = fhir_client.post(
                            self.fhir_url,
                            json=job["bundle"],
                            headers={"Content-Type": "application/fhir+json", **_get_auth_headers()},
                            timeout=30,
                        )
                        if write_response.status_code not in {200, 201}:
                            continue
                        job = self.record_write(job, write_response.json())
                    except (requests.RequestException, ValueError) as exc:
                        logger.warning('Could not resume approval job exception_type=%s (details redacted)', type(exc).__name__)
                        continue
            # Verify every written job before publication is considered —
            # including plans with no automations, and including jobs whose
            # publication already reached a terminal state.
            if job.get("server_ids") and verification_status(job) not in {"verified", "failed"}:
                job = self._verify_written(job, fhir_client)
            if (
                job.get("state") in {"pending", "failed"}
                and job.get("publish_attempts", 0) < 4
            ):
                result = self.publish(job, automation_client)
                if result.get("state") == "pending":
                    self.schedule_retries(result, automation_client)

    @trace_safe(name="automation.publication.destination_allows_replay")
    def _destination_allows_replay(self, job: dict, fhir_client: Any) -> bool:
        """Refuse to replay a transaction whose signed destination is not ours."""
        from acp_writer.nodes.fhir_server_writer import AuthUnavailable, _get_auth_headers
        from acp_writer.services.write_verification import (
            DestinationUnreachable,
            check_destination,
        )
        from fastapi import HTTPException

        record = job.get("approval_record")
        if not isinstance(record, dict):
            logger.warning(
                'Not replaying approval job %s: no signed approval record', job.get("job_id"),
            )
            return False
        try:
            headers = _get_auth_headers()
            check_destination(
                record, job.get("bundle") or {},
                base_url=self.fhir_url, headers=headers, get=fhir_client.get,
            )
        except DestinationUnreachable:
            logger.warning(
                'Not replaying approval job %s: destination unreachable', job.get("job_id"),
            )
            return False
        except HTTPException as exc:
            code = (exc.detail or {}).get("error") if isinstance(exc.detail, dict) else None
            logger.warning(
                'Not replaying approval job %s: destination refused code=%s',
                job.get("job_id"), code,
            )
            # A definitive refusal is terminal: never replay it on a later
            # restart, even if the destination config later changes.
            self.store.put({
                **job, "state": "refused", "last_error": code, "updated_at": _now(),
            })
            return False
        except AuthUnavailable:
            logger.warning(
                'Not replaying approval job %s: auth unavailable', job.get("job_id"),
            )
            return False
        return True

    @trace_safe(name="automation.publication.verify_written")
    def _verify_written(self, job: dict, fhir_client: Any) -> dict:
        """Read the written plan back, store the result, and return the job."""
        from acp_writer.nodes.fhir_server_writer import AuthUnavailable, _get_auth_headers
        from acp_writer.services.write_verification import verify_written_references

        # A recovered plan whose id map could not be completed from the
        # destination is the accepted limit: report each unmapped entry as
        # recovery-incomplete instead of asking verification to resolve urns.
        recovery_unresolved = job.get("recovery_unresolved")
        if recovery_unresolved:
            verification = {
                "status": "unavailable",
                "checked": 0,
                "unresolved": recovery_unresolved,
            }
            updated = {**job, "verification": verification, "updated_at": _now()}
            self.store.put(updated)
            return updated

        try:
            headers = _get_auth_headers()
            verification = verify_written_references(
                job.get("bundle") or {},
                job.get("server_ids") or {},
                base_url=self.fhir_url,
                headers=headers,
                get=fhir_client.get,
            )
        except AuthUnavailable:
            verification = {"status": "unavailable", "checked": 0, "unresolved": []}
        except Exception as exc:
            logger.warning(
                'Could not verify written plan job_id=%s exception_type=%s (details redacted)',
                job.get("job_id"), type(exc).__name__,
            )
            verification = {"status": "unavailable", "checked": 0, "unresolved": []}
        updated = {**job, "verification": verification, "updated_at": _now()}
        self.store.put(updated)
        return updated


_publisher = AutomationPublisher()


def get_publisher() -> AutomationPublisher:
    """Return the process-wide publisher used by approval endpoints."""
    return _publisher
