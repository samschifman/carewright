"""BFF (Backend-for-Frontend) service for the acp-writer React UI.

Mediates between the SPA and SonataFlow/MinIO/backend pods.
Each backend dependency is independently optional — the BFF
degrades gracefully when SonataFlow or MinIO is not configured.
"""

import asyncio
import base64
import binascii
import hashlib
import json
import logging
import os
import re
import secrets
import threading
import time
from copy import deepcopy
from datetime import datetime, timezone
from urllib.parse import urlencode, urlsplit
from uuid import uuid4

import httpx
import requests as http_requests
from acp_writer.services.ai_transparency import (
    ACTIVITY_AUTOMATION_EXT,
    AUTOMATION_ID_SYSTEM,
    AUTOMATION_PARAMETER_SOURCE_EXT,
    AUTOMATION_REVISION_SYSTEM,
    AUTOMATION_TEMPLATE_EXT,
    plan_conflict_from_provenance,
)
from acp_writer.services.artifact_resolver import _format_number, enrich_run_detail
from acp_writer.services.sonataflow_client import (
    SonataFlowClient,
    map_to_run_detail,
    map_to_run_summary,
)
from acp_writer.services.write_verification import patient_identifier_hashes
from cpg_contracts.approvals import (
    artifact_revision,
    canonical_json,
    normalize_ref,
    sign_record,
    verify_record,
)
from cpg_contracts.artifact_paths import validated_run_artifact_key
from cpg_contracts.artifact_store import ArtifactStore
from cpg_contracts.service_auth import require_service_token, service_token_headers
from cpg_contracts.tracing import install_phi_span_processor, trace_safe
from cpg_contracts.web_session import (
    MemorySessionStore,
    ObjectStoreSessionStore,
    OneTimeStore,
    SessionManager,
    is_loopback_origin,
    new_pkce,
    sign_browser_record,
    token_hash,
    verify_browser_record,
)
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, RedirectResponse, Response

logger = logging.getLogger(__name__)

SONATAFLOW_URL = os.getenv("SONATAFLOW_URL", "")
MINIO_ENDPOINT = os.getenv("MINIO_ENDPOINT", "")
LLM_REASONING_URL = os.getenv("LLM_REASONING_URL", "http://acp-llm-reasoning:8080")
DECISION_ENGINE_URL = os.getenv("DECISION_ENGINE_URL", "http://acp-decision-engine:8080")
FHIR_SERVER_URL = os.getenv("FHIR_SERVER_URL", "http://acp-fhir-server:8080")

_phi_store: ArtifactStore | None = None
_artifacts_store: ArtifactStore | None = None
if MINIO_ENDPOINT:
    _ak = os.getenv("ARTIFACT_STORE_ACCESS_KEY", "minioadmin")
    _sk = os.getenv("ARTIFACT_STORE_SECRET_KEY", "minioadmin")
    _phi_store = ArtifactStore(
        endpoint_url=MINIO_ENDPOINT, bucket="cpg-phi",
        access_key=_ak, secret_key=_sk,
    )
    _artifacts_store = ArtifactStore(
        endpoint_url=MINIO_ENDPOINT, bucket="cpg-artifacts",
        access_key=_ak, secret_key=_sk,
    )

_sonataflow: SonataFlowClient | None = None
if SONATAFLOW_URL:
    _sonataflow = SonataFlowClient(SONATAFLOW_URL)

_http = httpx.AsyncClient(timeout=httpx.Timeout(10.0, connect=5.0))

# Browser sessions are kept separate from service credentials.
SMART_CLIENT_ID = os.getenv('SMART_CLIENT_ID', '')
SMART_CLIENT_SECRET = os.getenv('SMART_CLIENT_SECRET', '')
SMART_ISS_ALLOWLIST = os.getenv('SMART_ISS_ALLOWLIST', '')
SMART_SCOPES = os.getenv('SMART_SCOPES', 'launch openid fhirUser patient/*.read user/Practitioner.read')
SMART_FHIR_INTERNAL_BASE = os.getenv('SMART_FHIR_INTERNAL_BASE', '')
ACP_PUBLIC_ORIGIN = os.getenv('ACP_PUBLIC_ORIGIN', '').rstrip('/')
SMART_REDIRECT_URI = os.getenv('SMART_REDIRECT_URI') or (ACP_PUBLIC_ORIGIN + '/api/v1/launch/callback' if ACP_PUBLIC_ORIGIN else '')
ACP_ALLOW_DIRECT_IPS = os.getenv('ACP_ALLOW_DIRECT_IPS', '').lower() == 'true'
ACP_WRITE_TARGET_ISSUERS = os.getenv('ACP_WRITE_TARGET_ISSUERS', '')
ACP_ALLOW_PATIENT_IMPORT = os.getenv('ACP_ALLOW_PATIENT_IMPORT', '').lower() == 'true'
if ACP_ALLOW_DIRECT_IPS and not is_loopback_origin(ACP_PUBLIC_ORIGIN):
    # Direct IPS submission creates a patient session without the EHR. It is a
    # synthetic-data development entry and must never be reachable on a cluster.
    raise RuntimeError('ACP_ALLOW_DIRECT_IPS requires a localhost ACP_PUBLIC_ORIGIN')


def _direct_ips_allowed() -> bool:
    """Direct IPS is honoured only with the flag set and a loopback public origin."""
    return bool(ACP_ALLOW_DIRECT_IPS) and is_loopback_origin(ACP_PUBLIC_ORIGIN)


SESSION_COOKIE_SECURE = os.getenv('SESSION_COOKIE_SECURE', 'true').lower() != 'false'
SESSION_TTL_HOURS = float(os.getenv('SESSION_TTL_HOURS', '8'))
APPROVAL_SIGNING_KEY = os.getenv('APPROVAL_SIGNING_KEY', '')
SESSION_SIGNING_KEY = os.getenv('SESSION_SIGNING_KEY', '')
if _phi_store and not SESSION_SIGNING_KEY:
    logger.error('SESSION_SIGNING_KEY is required for persisted browser records')
_sessions = SessionManager(
    ObjectStoreSessionStore(_phi_store, signing_key=SESSION_SIGNING_KEY) if _phi_store else MemorySessionStore(),
    cookie_name='acp_session', ttl_hours=SESSION_TTL_HOURS, secure=SESSION_COOKIE_SECURE,
    public_origin=ACP_PUBLIC_ORIGIN,
)
_launch_states = OneTimeStore(_phi_store, prefix='pending/smart/', signing_key=SESSION_SIGNING_KEY)
_run_metadata_cache: dict[str, dict] = {}
_discovery_cache: dict[str, tuple[float, dict]] = {}
from cpg_contracts.web_session import AsyncKeyedLocks

_review_locks = AsyncKeyedLocks()


def _patient_id(bundle: dict) -> str | None:
    patients = [entry.get('resource', {}) for entry in bundle.get('entry', [])
                if entry.get('resource', {}).get('resourceType') == 'Patient']
    # Medplum may repeat the same Patient as the composition subject and an
    # included resource. Scope is one unique patient identity, not one entry.
    identifiers = {patient.get('id') for patient in patients if isinstance(patient.get('id'), str)}
    if not patients or len(identifiers) != 1 or any(patient.get('id') not in identifiers for patient in patients):
        return None
    identifier = next(iter(identifiers))
    return identifier if re.fullmatch(r'[A-Za-z0-9.-]{1,64}', identifier) else None



def _require_session_signing():
    if _phi_store and not SESSION_SIGNING_KEY:
        raise HTTPException(503, detail={'error': 'signing-key-unconfigured'})


@trace_safe(ids=('run_id',))
def run_metadata(run_id: str) -> dict | None:
    try:
        validated_run_artifact_key(run_id, 'run.json')
    except ValueError:
        return None
    if run_id in _run_metadata_cache:
        return _run_metadata_cache[run_id]
    if not _phi_store:
        return None
    try:
        record = _phi_store.get(f'{run_id}/run.json')
    except Exception as exc:
        if not _missing_object(exc):
            raise
        return None
    record = verify_browser_record(record, SESSION_SIGNING_KEY)
    if not record or record.get('runId') != run_id:
        return None
    _run_metadata_cache[run_id] = record
    return record


@trace_safe
def _persist_run_metadata(record: dict):
    if _phi_store:
        _phi_store.put(f"{record['runId']}/run.json", sign_browser_record(record, SESSION_SIGNING_KEY))
    _run_metadata_cache[record['runId']] = dict(record)


def _missing_object(exc):
    return isinstance(exc, KeyError) or getattr(exc, 'response', {}).get('Error', {}).get('Code') in {'NoSuchKey', 'NotFound', '404'}


@trace_safe
async def _patient_session(request: Request):
    session = await _sessions.require(mutating=request.method not in {'GET', 'HEAD', 'OPTIONS'})(request)
    if session.kind != 'patient':
        raise HTTPException(403, detail={'error': 'out-of-scope'})
    run_id = request.path_params.get('run_id')
    if run_id:
        # Validate artifact paths before any object-store lookup.
        try:
            validated_run_artifact_key(run_id, request.path_params.get('path', 'run.json'))
        except ValueError:
            raise HTTPException(400, detail={'error': 'artifact-path'}) from None
        if run_id not in session.run_ids:
            try:
                record = run_metadata(run_id)
            except Exception:
                raise _sessions.unavailable() from None
            if record is None:
                raise HTTPException(404, detail={'error': 'run-not-found'})
            if (record.get('patientId') != session.subject
                    or (record.get('iss') or '') != (session.meta.get('iss') or '')):
                raise HTTPException(403, detail={'error': 'out-of-scope'})
    return session


@trace_safe
async def _create_patient_run(ips_bundle: dict, patient: str, iss: str = '') -> dict:
    if _artifacts_store is not None:
        ready, failures = await asyncio.to_thread(_library_ready)
        if not ready:
            logger.warning(
                'Refusing a run while artifacts are unregistered failures=%d', len(failures))
            raise HTTPException(status_code=503, detail={'error': 'artifacts-not-registered'})
    write_mode = _write_mode(iss)
    patient_in_destination = write_mode == 'destination'
    run_id = uuid4().hex[:12]
    now = datetime.now(timezone.utc).isoformat()
    ips_ref = _phi_store.put(f'{run_id}/ips_bundle.json', ips_bundle) if _phi_store else ''
    _persist_run_metadata({
        'runId': run_id, 'patientId': patient, 'iss': iss, 'createdAt': now,
        'writeMode': write_mode, 'patientInDestination': patient_in_destination,
    })
    patient_name = _extract_patient_name(ips_bundle)
    _pending_runs[run_id] = {
        'run_id': run_id, 'status': 'starting', 'sonataflow_id': None,
        'patient_name': patient_name, 'ips_ref': ips_ref, 'created_at': now, 'error': None,
    }
    if _sonataflow:
        asyncio.create_task(_start_workflow_background(
            run_id, ips_ref or json.dumps(ips_bundle), patient_name,
            patient_in_destination=patient_in_destination,
        ))
    return {'runId': run_id, 'status': 'starting'}


def _reference_patient(reference):
    if not isinstance(reference, str):
        return None
    url = urlsplit(reference)
    if url.scheme and url.scheme not in {'http', 'https'}:
        return None
    if url.query or url.fragment:
        return None
    parts = url.path.rstrip('/').split('/')
    if len(parts) < 2 or parts[-2] != 'Patient' or not re.fullmatch(r'[A-Za-z0-9.-]{1,64}', parts[-1]):
        return None
    return parts[-1]


def _careplan_in_session(record, session) -> bool:
    """Whether a care plan record belongs to this session's patient and issuer.

    The fhir-server pod records both from the signed approval, so this never
    reads the bundle: its subject is a bundle-local reference, not the EHR
    patient. A record without an issuer matches only a session without one,
    exactly as run scoping does in ``_patient_session``.
    """
    if not isinstance(record, dict):
        return False
    patient = _reference_patient(record.get('patient_reference'))
    return (patient is not None and patient == session.subject
            and (record.get('issuer') or '') == (session.meta.get('iss') or ''))


install_phi_span_processor()

app = FastAPI(title="acp-writer-bff", version="0.1.0")

@app.middleware('http')
async def browser_response_policy(request: Request, call_next):
    response = await call_next(request)
    if request.url.path.startswith('/api/'):
        response.headers['Cache-Control'] = 'no-store'
        response.headers['Referrer-Policy'] = 'no-referrer'
    return response


app.add_middleware(
    CORSMiddleware,
    allow_origins=[ACP_PUBLIC_ORIGIN] if ACP_PUBLIC_ORIGIN else [],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


# ---------------------------------------------------------------------------
# Health
# ---------------------------------------------------------------------------

@app.get("/health")
def health():
    return {
        "status": "UP",
        "service": "bff",
        "minio": bool(_phi_store),
        "sonataflow": bool(SONATAFLOW_URL),
    }


_PUBLISHED_BUCKET = "cpg-artifacts"
_PUBLISHED_PREFIX = "published/"
_ARTIFACT_TYPES = {"metadata", "dmn", "recommendations", "bpmn"}


def _published_artifact_ref(ref) -> str:
    """Return the canonical ref of a published CPG artifact, or raise ValueError.

    Registration only ever reads published guideline artifacts. A reference
    that names another bucket (the PHI bucket shares these credentials) or a
    key outside ``published/`` is refused before any object-store read.
    """
    if not isinstance(ref, str) or not ref:
        raise ValueError("invalid-ref")
    qualifier = _PUBLISHED_BUCKET + ":"
    if ref.startswith(qualifier):
        key = ref[len(qualifier):]
    elif ":" in ref.split("/", 1)[0]:
        # A bucket (or URL scheme) qualifier other than the published bucket.
        raise ValueError("invalid-ref")
    else:
        key = ref
    if not key.startswith(_PUBLISHED_PREFIX) or "\\" in key or any(ord(c) < 32 or ord(c) == 127 for c in key):
        raise ValueError("invalid-ref")
    if any(segment in {"", ".", ".."} for segment in key.split("/")):
        raise ValueError("invalid-ref")
    return qualifier + key


# ---------------------------------------------------------------------------
# Notifications from cpg-ingester SonataFlow
# ---------------------------------------------------------------------------

# --- Registration inventory and library readiness (D10) ---

# ``_registration`` records the last attempt per (guideline, kind, name).
# ``_inventory`` is what the BFF believes it published, with the digests it
# sent, so readiness can compare content and not just presence.
_registration: dict[tuple[str, str, str], dict] = {}
_inventory: dict[str, dict] = {}
_inventory_listed = False
_ready_cache: dict[str, object] = {"at": 0.0, "ready": False}
# Serializes registrations (reload and notifications) and guards the records
# above. Registration holds it across downstream calls, so readiness checks
# must never wait on it for long; see _library_ready.
_inventory_lock = threading.RLock()
# Bumped on every inventory/registration change, so a readiness verdict reached
# on a snapshot is not cached if the state moved while it was being computed.
_ready_generation = 0
READY_CACHE_SECONDS = 30
READY_LOCK_TIMEOUT_SECONDS = 2.0
REGISTRATION_RETRY_INTERVAL = 30
REGISTRATION_RETRY_MAX_INTERVAL = 300
REGISTRATION_ALERT_ROUNDS = 20
REGISTRATION_BUSY_CODE = "registration-in-progress"


def _invalidate_ready_cache() -> None:
    global _ready_generation
    with _inventory_lock:
        _ready_generation += 1
        _ready_cache["at"] = 0.0
        _ready_cache["ready"] = False


def _registration_busy() -> dict:
    """The readiness failure reported while registration holds the inventory."""
    return {"cpgId": None, "kind": "registration", "name": "", "code": REGISTRATION_BUSY_CODE}


def _failure_code(exc: Exception) -> str:
    if isinstance(exc, ValueError) and str(exc) == "invalid-ref":
        return "invalid-ref"
    status = getattr(getattr(exc, "response", None), "status_code", None)
    if isinstance(status, int) and status:
        return str(status)
    return type(exc).__name__


def _attempt(kind: str, cpg_id: str, key: str, fn, display_name: str | None = None):
    """Run one registration and record its outcome; never raise.

    ``key`` is the scheme shared by the promotion and reload paths: the kind for
    metadata/recommendations and the object ref for DMN/BPMN. ``display_name``
    is kept only for human-readable status output.
    """
    name = display_name or key
    try:
        value = fn()
    except Exception as exc:
        code = _failure_code(exc)
        with _inventory_lock:
            _registration[(cpg_id, kind, key)] = {"status": "failed", "code": code, "name": name}
            _invalidate_ready_cache()
        logger.warning(
            "Artifact registration failed kind=%s cpg_id=%s code=%s", kind, cpg_id, code)
        return False, code
    with _inventory_lock:
        _registration[(cpg_id, kind, key)] = {"status": "registered", "code": "ok", "name": name}
        _invalidate_ready_cache()
    return True, value


def _drift(
    kind: str, cpg_id: str, key: str, code: str, display_name: str | None = None,
) -> dict:
    """One downstream problem found by reconciliation; recorded by _record_drift."""
    return {"cpgId": cpg_id, "kind": kind, "key": key, "name": display_name or key, "code": code}


def _drift_view(problem: dict) -> dict:
    """The status-facing shape of a drift problem (no registration key)."""
    return {name: problem[name] for name in ("cpgId", "kind", "name", "code")}


def _record_drift(problems: list[dict], generation: int) -> bool:
    """Record drift found on a snapshot as registration failures.

    Never waits long for ``_inventory_lock``. If registration holds it, or the
    state changed since the snapshot was taken, the problems describe state that
    is being (or has been) rebuilt, so they are not recorded. Returns whether
    they were recorded.
    """
    if not _inventory_lock.acquire(timeout=READY_LOCK_TIMEOUT_SECONDS):
        return False
    try:
        if _ready_generation != generation:
            return False
        for problem in problems:
            _registration[(problem["cpgId"], problem["kind"], problem["key"])] = {
                "status": "failed", "code": problem["code"], "name": problem["name"],
            }
        _invalidate_ready_cache()
        return True
    finally:
        _inventory_lock.release()


def _failed_registrations() -> list[dict]:
    with _inventory_lock:
        return [
            {"cpgId": cpg_id, "kind": kind, "name": info.get("name", key), "code": info["code"]}
            for (cpg_id, kind, key), info in sorted(_registration.items())
            if info.get("status") == "failed"
        ]


def _inventory_entry(cpg_id: str) -> dict:
    return _inventory.setdefault(cpg_id, {
        "metadata": None,
        "recommendations": None,
        "models": {},
        "templates": {},
    })


@app.post("/api/v1/notifications/artifacts-available", dependencies=[Depends(require_service_token('SERVICE_TOKEN_ACP_BFF', workflow_route=True))])
@trace_safe(name="bff.artifacts_available")
async def artifacts_available(request: Request):
    """Receive CPG artifact delivery notification from cpg-ingester.

    Pulls artifacts from MinIO and registers them with the appropriate
    backend pods so they are available for care plan generation.

    Expected payload (from cpg-ingester SonataFlow NotifyConsumers):
      {cpg_id, cpg_title, artifact_location, artifacts: [{type, ref, ...}]}
    """
    payload = await request.json()
    cpg_id = payload.get("cpg_id", "UNKNOWN")
    artifacts = payload.get("artifacts", [])
    logger.info("Received artifact notification for CPG %s (%d artifacts)", cpg_id, len(artifacts))

    results: dict = {"status": "ok", "registered": 0, "errors": []}

    for artifact in artifacts:
        outcome = await asyncio.to_thread(_process_notification_artifact, cpg_id, artifact)
        if outcome is None:
            continue
        if outcome.get("registered"):
            results["registered"] += 1
        elif outcome.get("error"):
            results["errors"].append(
                {"kind": outcome["kind"], "name": outcome["name"], "code": outcome["code"]})

    if results["errors"]:
        results["status"] = "partial"
    logger.info(
        "CPG %s: registered %d artifacts, %d errors",
        cpg_id, results["registered"], len(results["errors"]),
    )
    return results


@trace_safe(name="bff.process_notification_artifact", ids=("cpg_id",))
def _process_notification_artifact(cpg_id: str, artifact: dict) -> dict | None:
    """Register one delivered artifact (blocking; run via asyncio.to_thread)."""
    art_type = artifact.get("type", "")
    kind = art_type if art_type in _ARTIFACT_TYPES else "unknown"
    name = str(artifact.get("name") or "")
    ref = artifact.get("ref", "")
    if not ref:
        return None
    try:
        _published_artifact_ref(ref)
    except ValueError:
        logger.error("Rejected %s artifact with a reference outside the published area", kind)
        return {"kind": kind, "name": name, "code": "invalid-ref", "error": True}

    with _inventory_lock:
        entry = _inventory_entry(cpg_id)
        if art_type == "metadata":
            ok, value = _attempt(
                "metadata", cpg_id, "metadata",
                lambda: _register_metadata(ref), display_name="metadata")
            if ok:
                entry["metadata"] = value
        elif art_type == "dmn":
            model_id = artifact.get("model_id")
            ok, value = _attempt(
                "dmn", cpg_id, ref,
                lambda: _register_dmn_model(
                    ref, name or "unknown", cpg_id, model_id=model_id),
                display_name=name or ref,
            )
            if ok:
                model_key = value.get("id") or ref
                entry["models"][model_key] = {"name": name or ref, "ref": ref, **value}
        elif art_type == "recommendations":
            ok, value = _attempt(
                "recommendations", cpg_id, "recommendations",
                lambda: _register_recommendations(ref, cpg_id), display_name="recommendations")
            if ok:
                entry["recommendations"] = value
        elif art_type == "bpmn":
            ok, value = _attempt(
                "bpmn", cpg_id, ref,
                lambda: _register_automation_template(ref, cpg_id),
                display_name=name or ref,
            )
            if ok and isinstance(value, dict) and value.get("template_id") is not None:
                template_id = value["template_id"]
                entry["templates"][template_id] = {
                    "template_id": template_id, "version": value.get("version"),
                    "ref": ref, "name": name or ref,
                }
        else:
            logger.debug("Skipping artifact type %s", art_type)
            return None

    if ok:
        return {"kind": kind, "name": name, "registered": True}
    return {"kind": kind, "name": name, "code": value, "error": True}


def _register_metadata(ref: str) -> dict:
    """Pull CPG metadata from MinIO and register with the llm-reasoning pod."""
    if not _artifacts_store:
        raise RuntimeError("No artifact store configured")
    metadata = _artifacts_store.get(_published_artifact_ref(ref))
    resp = http_requests.post(
        f"{LLM_REASONING_URL}/api/v1/guidelines",
        headers=service_token_headers('SERVICE_TOKEN_ACP_LLM_REASONING'), json=metadata,
        timeout=10,
    )
    resp.raise_for_status()
    logger.info("Registered CPG metadata: %s", metadata.get("cpg_id", "?"))
    return {
        "cpg_id": metadata.get("cpg_id"),
        "content_digest": hashlib.sha256(canonical_json(metadata)).hexdigest(),
    }


def _register_dmn_model(
    ref: str, name: str, cpg_id: str | None = None, model_id: str | None = None,
) -> dict:
    """Pull DMN XML from MinIO and deploy to the decision-engine pod."""
    if not _artifacts_store:
        raise RuntimeError("No artifact store configured")
    dmn_xml = _artifacts_store.get_raw(_published_artifact_ref(ref))
    params = {"source_cpg": cpg_id} if cpg_id else {}
    if model_id:
        params["expected_id"] = model_id
    resp = http_requests.post(
        f"{DECISION_ENGINE_URL}/api/v1/decisions/models",
        params=params or None,
        data=dmn_xml,
        headers={**{"Content-Type": "application/xml"}, **service_token_headers('SERVICE_TOKEN_ACP_DECISION_ENGINE')},
        timeout=10,
    )
    resp.raise_for_status()
    summary = None
    try:
        candidate = resp.json()
    except Exception:
        candidate = None
    if isinstance(candidate, dict):
        summary = candidate
    logger.info("Registered DMN model: %s (source_cpg=%s)", name, cpg_id)
    raw = dmn_xml if isinstance(dmn_xml, (bytes, bytearray)) else str(dmn_xml).encode()
    return {
        "id": (summary or {}).get("id") or model_id,
        "content_digest": hashlib.sha256(bytes(raw)).hexdigest(),
    }


def _register_recommendations(ref: str, cpg_id: str) -> dict:
    """Pull recommendation bundle from MinIO and ingest into the llm-reasoning pod."""
    if not _artifacts_store:
        raise RuntimeError("No artifact store configured")
    bundle = _artifacts_store.get(_published_artifact_ref(ref))
    if bundle.get("source_cpg") != cpg_id:
        raise ValueError("recommendation-source-cpg-mismatch")
    resp = http_requests.post(
        f"{LLM_REASONING_URL}/api/v1/knowledge/recommendations/batch",
        headers=service_token_headers('SERVICE_TOKEN_ACP_LLM_REASONING'), json=bundle,
        timeout=30,
    )
    resp.raise_for_status()
    count = len(bundle.get("recommendations", []))
    logger.info("Registered %d recommendations for CPG %s", count, cpg_id)
    return {
        "source_cpg": cpg_id,
        "count": count,
        "content_digest": hashlib.sha256(canonical_json(bundle)).hexdigest(),
    }


@trace_safe(name="bff.register_automation_template", ids=('cpg_id',))
def _register_automation_template(ref: str, cpg_id: str) -> dict:
    """Pull a published template from MinIO and register it with decision-engine."""
    if not _artifacts_store:
        raise RuntimeError("No artifact store configured")
    template = _artifacts_store.get(_published_artifact_ref(ref))
    response = http_requests.post(
        f"{DECISION_ENGINE_URL}/api/v1/automation/templates",
        headers=service_token_headers('SERVICE_TOKEN_ACP_DECISION_ENGINE'), params={"source_cpg": cpg_id},
        json=template,
        timeout=30,
    )
    response.raise_for_status()
    summary = template.get("summary") or {}
    logger.info(
        "Registered automation template %s version %s for CPG %s",
        summary.get("id", "?"), summary.get("version", "?"), cpg_id,
    )
    return {
        "template_id": summary.get("id"),
        "version": summary.get("version"),
        "name": ref,
    }


@trace_safe(name="bff.list_published_keys")
def _list_published_keys(client) -> list[str]:
    keys: list[str] = []
    token = None
    while True:
        kwargs: dict = {"Bucket": _PUBLISHED_BUCKET, "Prefix": _PUBLISHED_PREFIX}
        if token:
            kwargs["ContinuationToken"] = token
        response = client.list_objects_v2(**kwargs)
        keys.extend(obj["Key"] for obj in response.get("Contents", []))
        if not response.get("IsTruncated"):
            break
        token = response.get("NextContinuationToken")
        if not token:
            break
    return keys


def _ordered_template_keys(
    keys: list[str], latest_keys: list[str] = (),
) -> tuple[list[str], dict[str, str]]:
    """Older versions first and the latest last, so the latest registration
    becomes current downstream.

    Returns the ordered keys and the ``{template_id: latest_version}`` map read
    from each ``latest.json`` pointer. A template with no readable pointer is
    absent from the map, so callers fall back to the last version registered.
    """
    latest: dict[str, str] = {}
    for key in latest_keys:
        template_id = key.rsplit("/", 2)[-2]
        try:
            pointer = _artifacts_store.get(_published_artifact_ref(f"cpg-artifacts:{key}"))
        except Exception as exc:
            logger.warning(
                'Could not read latest template pointer exception_type=%s (details redacted)',
                type(exc).__name__)
            continue
        version = pointer.get("version")
        if version is not None:
            latest[template_id] = version
    ordered = sorted(keys, key=lambda key: (
        key.rsplit("/", 2)[-2],
        key.rsplit("/", 1)[-1].removesuffix(".template.json")
        == latest.get(key.rsplit("/", 2)[-2]),
        key,
    ))
    return ordered, latest


@trace_safe(name="bff.register_cpg_inventory", ids=("cpg_id",))
def _register_cpg_inventory(cpg_id: str, listing: dict) -> dict:
    entry = {"metadata": None, "recommendations": None, "models": {}, "templates": {}}
    if listing.get("metadata"):
        ok, value = _attempt(
            "metadata", cpg_id, "metadata",
            lambda: _register_metadata(listing["metadata"]), display_name="metadata")
        if ok:
            entry["metadata"] = value
    for ref, name in sorted(listing.get("dmn", {}).items()):
        ok, value = _attempt(
            "dmn", cpg_id, ref,
            lambda ref=ref, name=name: _register_dmn_model(ref, name, cpg_id),
            display_name=name)
        if ok:
            model_key = value.get("id") or ref
            entry["models"][model_key] = {"name": name, "ref": ref, **value}
    if listing.get("recommendations"):
        ok, value = _attempt(
            "recommendations", cpg_id, "recommendations",
            lambda: _register_recommendations(listing["recommendations"], cpg_id),
            display_name="recommendations")
        if ok:
            entry["recommendations"] = value
    ordered_templates, latest = _ordered_template_keys(
        listing.get("templates", []), listing.get("latest", []))
    for key in ordered_templates:
        ref = f"cpg-artifacts:{key}"
        ok, value = _attempt(
            "bpmn", cpg_id, ref,
            lambda ref=ref: _register_automation_template(ref, cpg_id),
            display_name=_template_display_name(ref))
        if ok and isinstance(value, dict) and value.get("template_id") is not None:
            template_id = value["template_id"]
            version = value.get("version")
            expected_version = latest.get(template_id)
            if expected_version is None or version == expected_version:
                entry["templates"][template_id] = {
                    "template_id": template_id, "version": version, "ref": ref,
                    "name": _template_display_name(ref),
                }
    return entry


def _template_display_name(ref: str) -> str:
    """Readable label for a template ref; identifiers only, no clinical text."""
    key = ref.split(":", 1)[1] if ":" in ref else ref
    parts = key.rsplit("/", 1)[-1].removesuffix(".template.json")
    template_id = key.rsplit("/", 2)[-2] if key.count("/") >= 2 else parts
    return template_id


@trace_safe(name="bff.reload_cpg_artifacts")
def _reload_cpg_artifacts() -> None:
    """Scan MinIO published/ prefix, build the inventory, and re-register it.

    Called at startup and by the retry task. ``_inventory_listed`` becomes true
    only after the full listing succeeds; a failed listing leaves it false so
    readiness stays false and the retry task lists again.
    """
    global _inventory_listed
    if not _artifacts_store:
        _inventory_listed = True
        return
    with _inventory_lock:
        generation = _ready_generation
    try:
        client = _artifacts_store._get_client()
        keys = _list_published_keys(client)
    except Exception as exc:
        logger.warning(
            'Could not scan MinIO for published CPGs exception_type=%s (details redacted)',
            type(exc).__name__)
        with _inventory_lock:
            _inventory_listed = False
            _invalidate_ready_cache()
        return

    listings: dict[str, dict] = {}
    for key in keys:
        parts = key.split("/")
        if len(parts) < 3 or parts[0] + "/" != _PUBLISHED_PREFIX:
            continue
        cpg_id = parts[1]
        rest = "/".join(parts[2:])
        listing = listings.setdefault(cpg_id, {
            "metadata": None, "recommendations": None, "dmn": {}, "templates": [],
        })
        if rest == "metadata.json":
            listing["metadata"] = f"cpg-artifacts:{key}"
        elif rest == "recommendations.json":
            listing["recommendations"] = f"cpg-artifacts:{key}"
        elif rest.startswith("dmn/") and rest.endswith(".dmn"):
            listing["dmn"][f"cpg-artifacts:{key}"] = rest.rsplit("/", 1)[-1].removesuffix(".dmn")
        elif rest.startswith("bpmn/") and rest.endswith(".template.json"):
            listing["templates"].append(key)
        elif rest.startswith("bpmn/") and rest.endswith("/latest.json"):
            listing.setdefault("latest", []).append(key)

    with _inventory_lock:
        if generation != _ready_generation:
            # Keep the newer inventory and let the supervisor list again.
            _inventory_listed = False
            _invalidate_ready_cache()
            return
        _inventory_listed = True
        # A full reload is authoritative: drop last-attempt records so a failure
        # recorded by a notification cannot latch readiness off forever.
        _registration.clear()
        _inventory.clear()
        for cpg_id, listing in sorted(listings.items()):
            logger.info("Reloading CPG artifacts for %s", cpg_id)
            _inventory[cpg_id] = _register_cpg_inventory(cpg_id, listing)
        _invalidate_ready_cache()


@trace_safe(name="bff.reconcile_downstream")
def _reconcile_downstream(inventory: dict | None = None) -> list[dict]:
    """Compare the inventory with what the downstream services actually hold.

    Returns the drift problems found (empty when everything is current) without
    recording them. Runs without holding ``_inventory_lock``: it works on
    ``inventory`` (a snapshot taken by the caller, or one taken here) so slow
    downstream calls never block registration or other readiness checks.
    """
    if inventory is None:
        with _inventory_lock:
            inventory = deepcopy(_inventory)
    models_resp = http_requests.get(
        f"{DECISION_ENGINE_URL}/api/v1/decisions/models", timeout=5)
    models_resp.raise_for_status()
    models_by_id = {m.get("id"): m for m in models_resp.json()}

    guidelines_resp = http_requests.get(f"{LLM_REASONING_URL}/api/v1/guidelines", timeout=5)
    guidelines_resp.raise_for_status()
    guidelines_by_id = {g.get("cpg_id"): g for g in guidelines_resp.json()}

    digests_resp = http_requests.get(
        f"{LLM_REASONING_URL}/api/v1/knowledge/recommendations/digests",
        headers=service_token_headers('SERVICE_TOKEN_ACP_LLM_REASONING'),
        timeout=5,
    )
    digests_resp.raise_for_status()
    rec_by_cpg = {d.get("source_cpg"): d for d in digests_resp.json()}

    templates_resp = http_requests.get(
        f"{DECISION_ENGINE_URL}/api/v1/automation/templates", timeout=5)
    templates_resp.raise_for_status()
    listed_latest = {
        (t.get("summary") or {}).get("id"): (t.get("summary") or {}).get("version")
        for t in templates_resp.json()
    }

    problems: list[dict] = []
    for cpg_id, entry in sorted(inventory.items()):
        metadata = entry.get("metadata")
        guideline = guidelines_by_id.get(cpg_id)
        if metadata is not None:
            if guideline is None:
                problems.append(_drift(
                    "metadata", cpg_id, "metadata", "missing-downstream"))
                problems.append(_drift(
                    "recommendations", cpg_id, "recommendations", "missing-downstream"))
                for model in entry.get("models", {}).values():
                    problems.append(_drift(
                        "dmn", cpg_id, model.get("ref"),
                        "missing-downstream", display_name=model.get("name")))
                for template in entry.get("templates", {}).values():
                    problems.append(_drift(
                        "bpmn", cpg_id, template.get("ref"),
                        "missing-downstream", display_name=template.get("name")))
                continue
            if guideline.get("content_digest") != metadata.get("content_digest"):
                problems.append(_drift(
                    "metadata", cpg_id, "metadata", "stale-downstream"))

        for model in entry.get("models", {}).values():
            downstream = models_by_id.get(model.get("id"))
            if downstream is None:
                problems.append(_drift(
                    "dmn", cpg_id, model.get("ref"),
                    "missing-downstream", display_name=model.get("name")))
            elif downstream.get("content_digest") != model.get("content_digest"):
                problems.append(_drift(
                    "dmn", cpg_id, model.get("ref"),
                    "stale-downstream", display_name=model.get("name")))

        recommendations = entry.get("recommendations")
        if recommendations:
            downstream = rec_by_cpg.get(cpg_id)
            if downstream is None:
                problems.append(_drift(
                    "recommendations", cpg_id, "recommendations", "missing-downstream"))
            elif (downstream.get("digest") != recommendations.get("content_digest")
                  or downstream.get("count") != recommendations.get("count")):
                problems.append(_drift(
                    "recommendations", cpg_id, "recommendations", "stale-downstream"))

        for template_id, template in entry.get("templates", {}).items():
            listed_version = listed_latest.get(template_id)
            if listed_version is None:
                problems.append(_drift(
                    "bpmn", cpg_id, template.get("ref"),
                    "missing-downstream", display_name=template.get("name")))
            elif listed_version != template.get("version"):
                problems.append(_drift(
                    "bpmn", cpg_id, template.get("ref"),
                    "stale-downstream", display_name=template.get("name")))

    return problems


@trace_safe(name="bff.library_ready")
def _library_ready() -> tuple[bool, list[dict]]:
    """Whether every published artifact is registered downstream and current.

    Never waits long for ``_inventory_lock``: a reload or notification holds it
    while re-registering, which can take minutes against a slow downstream, and
    a run request must get a prompt "not ready" instead of hanging. The
    downstream comparison runs outside the lock on a snapshot of the inventory;
    a "ready" verdict is cached, and drift is recorded, only if nothing changed
    in the meantime and the lock is free within the same short wait.
    """
    if not _artifacts_store:
        return True, []
    if not _inventory_lock.acquire(timeout=READY_LOCK_TIMEOUT_SECONDS):
        return False, [_registration_busy()]
    try:
        if not _inventory_listed:
            return False, _failed_registrations()
        failures = _failed_registrations()
        if failures:
            return False, failures
        now = time.monotonic()
        if _ready_cache.get("ready") and (now - float(_ready_cache.get("at") or 0.0)) < READY_CACHE_SECONDS:
            return True, []
        snapshot = deepcopy(_inventory)
        generation = _ready_generation
    finally:
        _inventory_lock.release()

    try:
        problems = _reconcile_downstream(snapshot)
    except Exception as exc:
        logger.warning(
            'Downstream reconciliation failed exception_type=%s (details redacted)',
            type(exc).__name__)
        return False, [
            {"cpgId": None, "kind": "downstream", "name": "", "code": type(exc).__name__}
        ]
    if problems:
        _record_drift(problems, generation)
        return False, [_drift_view(problem) for problem in problems]

    if not _inventory_lock.acquire(timeout=READY_LOCK_TIMEOUT_SECONDS):
        return False, [_registration_busy()]
    try:
        if _ready_generation != generation:
            # A registration or reload changed the state while we compared:
            # the verdict is about a snapshot that is no longer current.
            return False, _failed_registrations() or [_registration_busy()]
        _ready_cache["at"] = now
        _ready_cache["ready"] = True
        return True, []
    finally:
        _inventory_lock.release()


@trace_safe(name="bff.registration_retry_round")
def _registration_retry_round() -> str:
    """One supervision round: 'disabled', 'ready', 'busy' or 'reloaded'."""
    if not _artifacts_store:
        return "disabled"
    if _inventory_listed and not _failed_registrations():
        ready, failures = _library_ready()  # reconciles at most every READY_CACHE_SECONDS;
        if ready:                           # drift is recorded as failures by _record_drift
            return "ready"
        if failures and all(f.get("code") == REGISTRATION_BUSY_CODE for f in failures):
            # A notification is registering right now; check again next round
            # rather than queue a full reload behind it.
            return "busy"
    _reload_cpg_artifacts()
    return "reloaded"


async def _registration_retry_loop():
    failing = 0
    while True:
        delay = REGISTRATION_RETRY_INTERVAL if failing == 0 else min(
            REGISTRATION_RETRY_INTERVAL * 2 ** min(failing, 4), REGISTRATION_RETRY_MAX_INTERVAL)
        await asyncio.sleep(delay)
        try:
            outcome = await asyncio.to_thread(_registration_retry_round)
        except Exception as exc:
            logger.warning('Registration round failed exception_type=%s', type(exc).__name__)
            outcome = "error"
        if outcome == "disabled":
            return
        if outcome == "ready":
            failing = 0
        elif outcome != "busy":
            failing += 1
        if failing == REGISTRATION_ALERT_ROUNDS:
            logger.error("Artifact registration still failing after %d rounds failures=%s", failing,
                         [{"cpgId": f["cpgId"], "kind": f["kind"], "code": f["code"]}
                          for f in _failed_registrations()])


# ---------------------------------------------------------------------------
# SonataFlow review notification (no-op acknowledgment)
# ---------------------------------------------------------------------------

@app.post("/api/v1/notify-review", dependencies=[Depends(require_service_token('SERVICE_TOKEN_ACP_BFF', workflow_route=True))])
def notify_review(payload: dict | None = None):
    """Called by SonataFlow when a review callback state is entered."""
    logger.info('Review notification (details redacted)')
    return {"status": "acknowledged"}


# ---------------------------------------------------------------------------
# Run management (SonataFlow-backed, async start)
# ---------------------------------------------------------------------------

# Pending runs: BFF-generated ID → tracking state.  Entries are promoted
# to SonataFlow-backed once the background start_workflow call returns.
_pending_runs: dict[str, dict] = {}


async def _start_workflow_background(
    run_id: str, ips_ref: str, patient_name: str,
    patient_in_destination: bool = False,
) -> None:
    """Start SonataFlow workflow in the background and update the pending-run mapping."""
    try:
        assert _sonataflow is not None
        instance = await _sonataflow.start_workflow(
            ips_ref, patient_name, business_key=run_id,
            patient_in_destination=patient_in_destination,
        )
        _pending_runs[run_id]["sonataflow_id"] = instance["id"]
        _pending_runs[run_id]["status"] = "running"
        metadata = run_metadata(run_id)
        if metadata:
            _persist_run_metadata({**metadata, "workflowInstanceId": instance["id"]})
        logger.info("Run %s → SonataFlow instance %s", run_id, instance["id"])
    except Exception as exc:
        _pending_runs[run_id]["status"] = "error"
        _pending_runs[run_id]["error"] = str(exc)
        logger.error('Failed to start workflow run_id=%s', run_id)


def _pending_run_summary(pr: dict) -> dict:
    return {
        "runId": pr["run_id"],
        "status": "starting" if pr["status"] == "starting" else pr["status"],
        "patientName": pr.get("patient_name", "Unknown Patient"),
        "patientReference": "",
        "currentSteps": [],
        "careplanId": None,
        "createdAt": pr["created_at"],
        "updatedAt": pr["created_at"],
    }


def _pending_run_detail(pr: dict) -> dict:
    return {
        "runId": pr["run_id"],
        "status": "starting" if pr["status"] == "starting" else pr["status"],
        "createdAt": pr["created_at"],
        "updatedAt": pr["created_at"],
        "currentSteps": [],
        "steps": [],
        "awaitingReview": None,
        "carePlan": None,
        "reviewIteration": 0,
        "previousFeedback": None,
        "careplanId": None,
        "error": pr.get("error"),
        "workflowData": None,
    }


@app.post("/api/v1/runs", status_code=202)
@trace_safe(name="bff.create_run")
async def create_run(request: Request):
    """Accept an IPS bundle, store in MinIO, and start a SonataFlow workflow.

    Returns immediately with a run ID. The SonataFlow workflow is started
    in the background — the UI polls GET /runs/{id} for progress.
    """
    _require_session_signing()
    if not _direct_ips_allowed():
        raise HTTPException(404, detail={'error': 'direct-ips-disabled'})
    body = await request.json()
    bundle = body.get('ipsBundle')
    patient = _patient_id(bundle) if isinstance(bundle, dict) else None
    if not patient:
        raise HTTPException(400, detail={'error': 'patient-context'})
    try:
        result = await _create_patient_run(bundle, patient)
        session, raw_id = _sessions.create('patient', patient, [result['runId']])
    except HTTPException:
        raise
    except Exception:
        raise _sessions.unavailable() from None
    response = JSONResponse(status_code=202, content=result)
    _sessions.set_cookie(response, raw_id)
    return response


def _attach_run_data(detail: dict, run_id: str) -> None:
    """Carry the run's write mode into findings (blocked runs cannot be approved)."""
    meta = run_metadata(run_id) or {}
    wd = detail.get("workflowData")
    if not isinstance(wd, dict):
        wd = {}
        detail["workflowData"] = wd
    wd["runData"] = {
        "writeMode": meta.get("writeMode"),
        "patientInDestination": bool(meta.get("patientInDestination")),
    }


def _resolve_sonataflow_id(run_id: str) -> str | None:
    """If run_id is a BFF pending-run ID, return its SonataFlow instance ID (if available)."""
    pr = _pending_runs.get(run_id)
    if pr:
        return pr.get("sonataflow_id")
    return None


async def _resolve_sf_id(run_id: str) -> str | None:
    """Resolve a run_id (the workflow business key) to its SonataFlow instance ID.

    Prefers the in-memory pending-run mapping; falls back to a business-key
    lookup in the data-index. A raw run_id is never a valid instance ID, so the
    fallback is what lets existing runs still be found after a BFF restart (when
    the in-memory map is empty).
    """
    sf_id = _resolve_sonataflow_id(run_id)
    if sf_id:
        return sf_id
    if _sonataflow:
        try:
            instance = await _sonataflow.get_instance_by_business_key(run_id)
        except Exception:
            instance = None
        if instance:
            return instance["id"]
    return None


@app.get("/api/v1/runs", dependencies=[Depends(_patient_session)])
async def list_runs(request: Request, status: str | None = None, limit: int = 50):
    summaries: list[dict] = []
    sf_ids_in_list: set[str] = set()

    if _sonataflow:
        instances = await _sonataflow.list_instances()
        sf_ids_in_list = {inst["id"] for inst in instances}
        for inst in instances:
            summary = map_to_run_summary(inst)
            summary['runId'] = inst.get('businessKey') or summary['runId']
            summaries.append(summary)

    # Include pending runs not yet visible in SonataFlow. The engine can index a
    # run before the BFF has its instance id (the start call is still in
    # flight, or its reply was lost), so match on the run id as well: the
    # indexed row is the accurate one and a run must be listed once.
    indexed_run_ids = {summary['runId'] for summary in summaries}
    for pr in _pending_runs.values():
        if pr["run_id"] in indexed_run_ids:
            continue
        if not pr.get("sonataflow_id") or (pr.get("sonataflow_id") and _sonataflow and pr["sonataflow_id"] not in sf_ids_in_list):
            summaries.append(_pending_run_summary(pr))

    subject = request.state.session.subject
    visible = []
    try:
        for summary in summaries:
            metadata = run_metadata(summary['runId'])
            if (metadata and metadata.get('patientId') == subject
                    and (metadata.get('iss') or '') == (request.state.session.meta.get('iss') or '')):
                visible.append(summary)
    except Exception:
        raise _sessions.unavailable() from None
    summaries = visible
    if status:
        summaries = [s for s in summaries if s["status"] == status]
    summaries.sort(key=lambda s: s.get("createdAt", ""), reverse=True)
    return summaries[:limit]


@app.get("/api/v1/runs/{run_id}", dependencies=[Depends(_patient_session)])
async def get_run(run_id: str):
    # Check pending runs first
    pr = _pending_runs.get(run_id)
    if pr:
        sf_id = pr.get("sonataflow_id")
        if _sonataflow:
            # Try direct ID lookup first, then business key for in-flight workflows
            instance = None
            if sf_id:
                try:
                    instance = await _sonataflow.get_instance(sf_id)
                except Exception:
                    pass
            if not instance:
                try:
                    instance = await _sonataflow.get_instance_by_business_key(run_id)
                except Exception:
                    pass
            if instance:
                if not sf_id:
                    pr["sonataflow_id"] = instance["id"]
                    pr["status"] = "running"
                detail = map_to_run_detail(instance)
                detail["runId"] = run_id
                _attach_run_data(detail, run_id)
                return enrich_run_detail(detail, _phi_store, _artifacts_store)
        return _pending_run_detail(pr)

    # Fall through: run not in the in-memory map (e.g. after a BFF restart).
    # run_id is the workflow business key; try a direct id lookup first (legacy
    # runs addressed by instance id), then resolve by business key.
    if not _sonataflow:
        return JSONResponse(status_code=503, content={"message": "SonataFlow not configured"})
    instance = None
    try:
        instance = await _sonataflow.get_instance(run_id)
    except Exception:
        instance = None
    if not instance:
        try:
            instance = await _sonataflow.get_instance_by_business_key(run_id)
        except Exception:
            instance = None
    if not instance:
        return JSONResponse(status_code=404, content={"message": f"Run {run_id} not found"})
    detail = map_to_run_detail(instance)
    detail["runId"] = run_id
    _attach_run_data(detail, run_id)
    return enrich_run_detail(detail, _phi_store, _artifacts_store)


@app.post("/api/v1/runs/{run_id}/review/{gate}", dependencies=[Depends(_patient_session)])
@trace_safe(name="bff.submit_review", ids=('run_id',))
async def submit_review(run_id: str, gate: str, request: Request):
    if gate != 'careplan':
        raise HTTPException(400, detail={'error': 'review-gate'})
    if not _sonataflow:
        raise HTTPException(503, detail={'error': 'workflow-unavailable'})
    try:
        review = await request.json()
    except ValueError:
        raise HTTPException(400, detail={'error':'approval-binding'}) from None
    if not isinstance(review, dict):
        raise HTTPException(400, detail={'error':'approval-binding'})
    round_number = review.get('reviewRound')
    revision = review.get('artifactRevision')
    decision = review.get('decision')
    if (type(round_number) is not int or round_number < 0 or round_number > 1000000
            or not isinstance(revision, str) or not re.fullmatch('[0-9a-f]{64}', revision)
            or decision not in {'approve', 'request_changes'}):
        raise HTTPException(400, detail={'error': 'approval-binding'})
    acknowledged_raw = review.get('acknowledgedFindings')
    if acknowledged_raw is None:
        acknowledged: list[str] = []
    elif isinstance(acknowledged_raw, list) and all(isinstance(item, str) for item in acknowledged_raw):
        acknowledged = sorted(set(acknowledged_raw))
    else:
        raise HTTPException(400, detail={'error': 'approval-binding'})
    if not APPROVAL_SIGNING_KEY:
        raise HTTPException(503, detail={'error': 'signing-key-unconfigured'})
    if _phi_store is None:
        raise HTTPException(503, detail={'error': 'approval-store-unavailable'})
    async with _review_locks.hold(run_id):
        sf_id = await _resolve_sf_id(run_id)
        if not sf_id:
            raise HTTPException(503, detail={'error': 'workflow-unavailable'})
        record_key = f'{run_id}/approvals/{round_number}.json'
        receipt_key = f'{run_id}/approval-deliveries/{round_number}.json'
        approval_ref = 'cpg-phi:' + record_key
        existing = None
        try:
            existing = await asyncio.to_thread(_phi_store.get, record_key)
        except Exception as exc:
            if not _missing_object(exc):
                raise HTTPException(503, detail={'error': 'approval-store-unavailable'}) from None
        if existing:
            if (not verify_record(existing, APPROVAL_SIGNING_KEY, os.getenv('APPROVAL_SIGNING_KEY_ID', 'v1'))
                    or existing.get('runId') != run_id or existing.get('workflowInstanceId') != sf_id
                    or existing.get('decision') != decision or existing.get('artifactRevision') != revision):
                raise HTTPException(409, detail={'error': 'approval-stale'})
            if decision == 'approve' and existing.get('acknowledgedFindings') != acknowledged:
                raise HTTPException(409, detail={'error': 'approval-stale'})
            try:
                receipt = await asyncio.to_thread(_phi_store.get, receipt_key)
            except Exception as exc:
                if not _missing_object(exc):
                    raise HTTPException(503, detail={'error': 'approval-store-unavailable'}) from None
                receipt = None
            if receipt and verify_record(receipt, APPROVAL_SIGNING_KEY, os.getenv('APPROVAL_SIGNING_KEY_ID', 'v1')) and receipt.get('approvalRef') == approval_ref and receipt.get('artifactRevision') == revision:
                return {**existing, 'duplicate': True}
            record = existing
        else:
            try:
                instance = await _sonataflow.get_instance(sf_id)
                detail = map_to_run_detail(instance)
                _attach_run_data(detail, run_id)
                current = await asyncio.to_thread(
                    enrich_run_detail, detail, _phi_store, _artifacts_store)
            except Exception:
                raise HTTPException(503, detail={'error': 'workflow-unavailable'}) from None
            if (current.get('awaitingReview') != gate or current.get('reviewIteration') != round_number
                    or current.get('artifactRevision') != revision or not current.get('artifactRef')):
                raise HTTPException(409, detail={'error': 'approval-stale'})
            current_findings = current.get('reviewFindings') or []
            if decision == 'approve':
                if any(item.get('severity') == 'blocking' for item in current_findings):
                    raise HTTPException(409, detail={'error': 'artifact-invalid'})
                advisory = {item['id'] for item in current_findings if item.get('severity') == 'advisory'}
                if set(acknowledged) != advisory:
                    raise HTTPException(409, detail={'error': 'findings-unacknowledged'})
            recorded_findings = [
                {'id': item['id'], 'severity': item['severity'], 'source': item['source'], 'code': item['code']}
                for item in current_findings
                if item.get('severity') in ('blocking', 'advisory')
            ]
            issuer = request.state.session.meta.get('iss') or ''
            subject = request.state.session.subject
            run_meta = run_metadata(run_id) or {}
            write_mode = run_meta.get('writeMode') or _write_mode(issuer)
            identifier_hashes: list[str] = []
            try:
                stored_ips = await asyncio.to_thread(
                    _phi_store.get, f'{run_id}/ips_bundle.json')
            except Exception as exc:
                if not _missing_object(exc):
                    raise HTTPException(
                        503, detail={'error': 'approval-store-unavailable'}) from None
            else:
                identifier_hashes = patient_identifier_hashes(stored_ips)
            from acp_writer.services.reviewer import default_reviewer
            record_fields = {
                'runId': run_id, 'workflowInstanceId': sf_id, 'reviewRound': round_number,
                'fhirBundleRef': normalize_ref(current['artifactRef']), 'artifactRevision': revision,
                'decision': decision, 'reviewer': default_reviewer().model_dump(),
                'sessionSubject': subject,
                'issuer': issuer,
                'destination': {
                    'issuer': issuer,
                    'patientId': subject,
                    'mode': write_mode,
                    'patientIdentifierHashes': identifier_hashes,
                },
                'reviewerHint': request.state.session.meta.get('fhirUser'),
                'recordedAt': datetime.now(timezone.utc).isoformat(),
                # Keep the server's sanitized event in the signed record so a
                # transport failure can retry the identical event after restart.
                'comment': review.get('comment'), 'feedback': review.get('feedback'),
                'findings': recorded_findings,
            }
            if decision == 'approve':
                record_fields['acknowledgedFindings'] = acknowledged
                record_fields['outcome'] = (
                    'no-action'
                    if any(item.get('source') == 'outcome' and item.get('code') == 'no-action'
                           for item in current_findings)
                    else 'write'
                )
            record = sign_record(
                record_fields, APPROVAL_SIGNING_KEY, os.getenv('APPROVAL_SIGNING_KEY_ID', 'v1'))
            try:
                await asyncio.to_thread(_phi_store.put, record_key, record)
            except Exception:
                raise HTTPException(503, detail={'error': 'approval-store-unavailable'}) from None
        event = {key: record[key] for key in ('decision', 'reviewRound', 'artifactRevision', 'reviewer', 'comment', 'feedback')}
        event.update(approvalRef=approval_ref, completed_at=record['recordedAt'])
        try:
            await _sonataflow.send_review(sf_id, gate, event, event_id=artifact_revision({'approvalRef': approval_ref, 'revision': revision}))
            await asyncio.to_thread(_phi_store.put, receipt_key, sign_record({'approvalRef': approval_ref, 'artifactRevision': revision}, APPROVAL_SIGNING_KEY, os.getenv('APPROVAL_SIGNING_KEY_ID', 'v1')))
        except Exception:
            logger.error('Review event delivery unavailable')
            raise HTTPException(503, detail={'error': 'workflow-unavailable'}) from None
        return JSONResponse(status_code=202, content={'runId': run_id, 'status': 'running', 'steps': [], 'reviewRound': round_number, 'artifactRevision': revision})


@app.delete("/api/v1/runs/{run_id}", dependencies=[Depends(_patient_session)])
async def cancel_run(run_id: str):
    if not _sonataflow:
        return JSONResponse(status_code=503, content={"message": "SonataFlow not configured"})
    sf_id = await _resolve_sf_id(run_id)
    if not sf_id:
        return JSONResponse(status_code=404, content={"message": f"Run {run_id} not found"})
    try:
        await _sonataflow.abort_instance(sf_id)
    except Exception:
        return JSONResponse(status_code=404, content={"message": f"Run {run_id} not found"})
    pr = _pending_runs.get(run_id)
    if pr:
        pr["status"] = "cancelled"
    return Response(status_code=204)


# ---------------------------------------------------------------------------
# Artifact proxy (MinIO)
# ---------------------------------------------------------------------------

@app.get("/api/v1/runs/{run_id}/artifacts/{path:path}", dependencies=[Depends(_patient_session)])
def get_artifact(run_id: str, path: str):
    try:
        key = validated_run_artifact_key(run_id, path)
    except ValueError:
        return JSONResponse(status_code=400, content={"message": "Invalid artifact path"})
    store = _phi_store
    if not store:
        return JSONResponse(status_code=503, content={"message": "No artifact store configured"})
    try:
        data = store.get_raw_in_bucket("cpg-phi", key)
    except Exception:
        return JSONResponse(status_code=404, content={"message": f"Artifact not found: {key}"})
    return Response(content=data, media_type="application/octet-stream")


# ---------------------------------------------------------------------------
# Care plan proxy (fhir-server pod)
# ---------------------------------------------------------------------------

@app.get("/api/v1/careplans", dependencies=[Depends(_patient_session)])
async def list_careplans(request: Request, patient: str | None = None, status: str | None = None):
    patient = request.state.session.subject
    params = {"patient": patient}
    if status:
        params["status"] = status
    try:
        resp = await _http.get(f"{FHIR_SERVER_URL}/api/v1/careplans", headers=service_token_headers('SERVICE_TOKEN_ACP_FHIR_SERVER'), params=params)
        resp.raise_for_status()
        raw_plans = resp.json()
    except Exception as exc:
        logger.error('Failed to list care plans exception_type=%s (details redacted)', type(exc).__name__)
        return JSONResponse(status_code=502, content={"message": "Failed to reach FHIR server"})
    return [
        _to_careplan_summary(cp)
        for cp in (raw_plans if isinstance(raw_plans, list) else [])
        if _careplan_in_session(cp, request.state.session)
    ]


@app.get("/api/v1/careplans/{careplan_id}", dependencies=[Depends(_patient_session)])
async def get_careplan(careplan_id: str, request: Request):
    try:
        resp = await _http.get(f"{FHIR_SERVER_URL}/api/v1/careplans/{careplan_id}", headers=service_token_headers('SERVICE_TOKEN_ACP_FHIR_SERVER'))
        resp.raise_for_status()
        raw = resp.json()
    except Exception as exc:
        logger.error('Failed to get care plan careplan_id=%s exception_type=%s (details redacted)', careplan_id, type(exc).__name__)
        return JSONResponse(status_code=502, content={"message": "Failed to reach FHIR server"})
    if not raw:
        return JSONResponse(status_code=404, content={"message": f"Care plan {careplan_id} not found"})
    if not _careplan_in_session(raw, request.state.session):
        raise HTTPException(403, detail={"error": "out-of-scope"})
    detail = _to_careplan_detail(raw)
    await _merge_brief_automations(detail, careplan_id)
    return detail


async def _merge_brief_automations(detail: dict, careplan_id: str) -> None:
    """Add the planning brief's automations to a persisted care plan view.

    The FHIR bundle carries only enabled, valid automations (the
    activity-automation extension). Incomplete, escalated and disabled ones
    live in the run's planning brief, which is what the review gate shows;
    the persisted view should show the same set with the same statuses.
    """
    if not _sonataflow or not _phi_store:
        return
    try:
        instances = await _sonataflow.list_instances()
    except Exception as exc:
        logger.warning('Could not list runs to enrich care plan exception_type=%s (details redacted)', type(exc).__name__)
        return
    for inst in instances:
        summary = map_to_run_summary(inst)
        if summary.get("careplanId") != careplan_id:
            continue
        try:
            full = await _sonataflow.get_instance(inst["id"])
        except Exception as exc:
            # Enrichment is optional: the persisted plan is still readable.
            logger.warning(
                'Could not load run to enrich care plan instance_id=%s exception_type=%s (details redacted)',
                inst.get("id"), type(exc).__name__,
            )
            return
        run_detail = enrich_run_detail(map_to_run_detail(full), _phi_store, _artifacts_store)
        if not detail.get("runId"):
            detail["runId"] = summary.get("runId") or run_detail.get("runId")
        brief_activities = (run_detail.get("carePlan") or {}).get("activities") or []
        by_id = {a.get("id"): a for a in brief_activities if a.get("id")}
        # Provenance the FHIR bundle does not carry per activity but the brief
        # does: source guideline, source recommendation, rationale, dosing.
        provenance_keys = (
            "sourceCpg", "sourceRecommendationId", "clinicalRationale",
            "specialty", "dose", "route", "frequency", "medication",
            "sourceRecommendationIds", "sourceGuideline", "sourceRecommendations",
        )
        for activity in (detail.get("view") or {}).get("activities") or []:
            source = by_id.get(activity.get("id"))
            if not source:
                continue
            for key in provenance_keys:
                if source.get(key) and not activity.get(key):
                    activity[key] = source[key]
            if not source.get("automations"):
                continue
            merged = list(activity.get("automations") or [])
            seen = {a.get("id") for a in merged}
            for automation in source["automations"]:
                if automation.get("id") not in seen:
                    merged.append(automation)
                    seen.add(automation.get("id"))
            activity["automations"] = merged
        return


# ---------------------------------------------------------------------------
# System status
# ---------------------------------------------------------------------------

@app.get("/api/v1/status", dependencies=[Depends(_patient_session)])
async def system_status():
    result: dict = {
        "version": "0.1.0",
        "decisionEngine": {"available": False, "modelsDeployed": 0, "decisions": []},
        "knowledgeBase": {"available": False, "guidelines": 0, "recommendations": 0, "cpgs": []},
    }
    try:
        resp = await _http.get(f"{LLM_REASONING_URL}/api/v1/status", timeout=5)
        if resp.status_code == 200:
            data = resp.json()
            de = data.get("decision_engine", {})
            kb = data.get("knowledge_base", {})
            result["decisionEngine"] = {
                "available": de.get("status") == "healthy",
                "modelsDeployed": de.get("models_deployed", 0),
                "decisions": [],
            }
            result["knowledgeBase"] = {
                "available": kb.get("status") == "healthy",
                "guidelines": kb.get("guidelines_registered", 0),
                "recommendations": kb.get("recommendations_ingested", 0),
                "cpgs": [],
            }
    except Exception:
        pass

    try:
        resp = http_requests.get(f"{LLM_REASONING_URL}/api/v1/decisions/models", timeout=5)
        if resp.status_code == 200:
            result["decisionEngine"]["decisions"] = [
                {"id": m.get("id", ""), "name": m.get("name", ""), "sourceCpg": m.get("source_cpg")}
                for m in resp.json()
            ]
    except Exception:
        pass

    try:
        resp = http_requests.get(f"{LLM_REASONING_URL}/api/v1/guidelines", timeout=5)
        if resp.status_code == 200:
            result["knowledgeBase"]["cpgs"] = [
                {"cpgId": g.get("cpg_id", ""), "title": g.get("title", ""), "version": g.get("version"), "issuingBody": g.get("issuing_body")}
                for g in resp.json()
            ]
    except Exception:
        pass

    ready, failures = await asyncio.to_thread(_library_ready)
    result["artifactRegistration"] = {"complete": ready, "failures": failures}

    return result


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _extract_patient_name(ips_bundle: dict) -> str:
    """Extract patient name from a FHIR IPS bundle."""
    for entry in ips_bundle.get("entry", []):
        resource = entry.get("resource", {})
        if resource.get("resourceType") == "Patient":
            for name in resource.get("name", []):
                parts = []
                if name.get("given"):
                    parts.extend(name["given"])
                if name.get("family"):
                    parts.append(name["family"])
                if parts:
                    return " ".join(parts)
    return "Unknown Patient"


def _extract_patient_name_from_bundle(bundle: dict) -> str:
    """Extract patient display name from a stored FHIR care-plan bundle."""
    for entry in bundle.get("entry", []):
        resource = entry.get("resource", {})
        if resource.get("resourceType") == "Patient":
            for name in resource.get("name", []):
                parts = []
                if name.get("given"):
                    parts.extend(name["given"])
                if name.get("family"):
                    parts.append(name["family"])
                if parts:
                    return " ".join(parts)
    return ""


def _to_careplan_summary(raw: dict) -> dict:
    """Shape a raw care-plan record into a CarePlanSummary view-model."""
    return {
        "id": raw.get("id", ""),
        "patientName": raw.get("patient_name", ""),
        "patientReference": raw.get("patient_reference", ""),
        "status": raw.get("status", ""),
        "generatedAt": raw.get("generated_at"),
        "runId": raw.get("run_id"),
    }


def _to_careplan_detail(raw: dict) -> dict:
    """Shape a raw care-plan record into a CarePlanDetail view-model."""
    bundle = raw.get("bundle", {})
    summary = _to_careplan_summary(raw)
    patient_name = summary["patientName"] or _extract_patient_name_from_bundle(bundle)
    if patient_name:
        summary["patientName"] = patient_name

    patient = _extract_patient_from_bundle(bundle)
    goals, activities, conflicts = _extract_view_from_bundle(bundle)

    detail = {
        **summary,
        "patient": patient,
        "view": {
            "goals": goals,
            "activities": activities,
            "conflicts": conflicts,
            "fhirBundle": bundle if bundle.get("entry") else None,
        },
    }
    publication = raw.get("automation_publication")
    if isinstance(publication, dict) and isinstance(publication.get("status"), str):
        detail["automationPublication"] = {"status": publication["status"]}
    return detail


def _extract_patient_from_bundle(bundle: dict) -> dict | None:
    """Extract PatientSummary from a stored FHIR care-plan bundle."""
    for entry in bundle.get("entry", []):
        resource = entry.get("resource", {})
        if resource.get("resourceType") == "Patient":
            name = ""
            for n in resource.get("name", []):
                if isinstance(n, dict):
                    text = n.get("text")
                    if text:
                        name = text
                        break
                    parts = []
                    if n.get("given"):
                        parts.extend(n["given"])
                    if n.get("family"):
                        parts.append(n["family"])
                    if parts:
                        name = " ".join(parts)
                        break
            return {
                "name": name,
                "birthDate": resource.get("birthDate", ""),
                "gender": resource.get("gender", ""),
                "patientReference": "",
                "conditions": [],
                "medications": [],
                "observations": [],
            }
    return None


@trace_safe(name="bff.extract_careplan_view")
def _extract_view_from_bundle(bundle: dict) -> tuple[list, list, list]:
    """Extract goals, activities, and conflicts from a FHIR CarePlan bundle."""
    entries = bundle.get("entry", [])
    resources = {}
    resource_items = []
    for entry in entries:
        resource = entry.get("resource", {})
        full_url = entry.get("fullUrl")
        canonical_ref = full_url or (
            f"{resource.get('resourceType')}/{resource.get('id')}"
            if resource.get("resourceType") and resource.get("id") else ""
        )
        if canonical_ref:
            resource_items.append((canonical_ref, resource))
        if full_url:
            resources[full_url] = resource
        if resource.get("resourceType") and resource.get("id"):
            resources[f"{resource['resourceType']}/{resource['id']}"] = resource

    source_cpgs = _extract_source_cpgs(resources)

    goals = []
    for url, r in resource_items:
        if r.get("resourceType") == "Goal":
            target_text = _format_goal_target(r.get("target", []))
            goals.append({
                "id": r.get("id", ""),
                "description": r.get("description", {}).get("text", ""),
                "target": target_text or None,
                "sourceCpgId": source_cpgs.get(url),
            })

    careplan = next((r for _url, r in resource_items if r.get("resourceType") == "CarePlan"), {})
    careplan_activities = careplan.get("activity", [])
    task_activity_ids: dict[str, list[str]] = {}
    for act in careplan_activities:
        activity_id = act.get("id")
        for extension in act.get("extension", []) or []:
            if extension.get("url") != ACTIVITY_AUTOMATION_EXT:
                continue
            fields = {item.get("url"): item for item in extension.get("extension", [])}
            task_ref = fields.get("instance", {}).get("valueReference", {}).get("reference")
            if activity_id and task_ref:
                ids = task_activity_ids.setdefault(task_ref, [])
                if activity_id not in ids:
                    ids.append(activity_id)

    activities = []
    represented_resource_refs = set()
    for act in careplan_activities:
        reference = act.get("reference", {}).get("reference")
        resource = resources.get(reference, {}) if reference else {}
        if reference:
            represented_resource_refs.add(reference)
        detail = act.get("detail")
        description = ""
        extra_detail = ""
        if resource.get("resourceType") == "MedicationRequest":
            description = resource.get("medicationCodeableConcept", {}).get("text", "")
            extra_detail = "; ".join(
                item.get("text", "") for item in resource.get("dosageInstruction", [])
            )
        elif resource.get("resourceType") == "ServiceRequest":
            description = resource.get("code", {}).get("text", "")
            extra_detail = "; ".join(item.get("text", "") for item in resource.get("note", []))
        if detail:
            description = detail.get("description") or detail.get("code", {}).get("text") or description
        activity: dict = {
            "id": act.get("id") or resource.get("id", ""),
            "description": description,
            "goalId": None,
        }
        if extra_detail:
            activity["detail"] = extra_detail
        elif detail and detail.get("description"):
            activity["detail"] = detail["description"]
        automations = []
        for extension in act.get("extension", []) or []:
            if extension.get("url") != ACTIVITY_AUTOMATION_EXT:
                continue
            automation = _automation_view_from_fhir_extension(
                extension, resources, task_activity_ids
            )
            if automation:
                automations.append(automation)
        if automations:
            activity["automations"] = automations
        activities.append(activity)

    # Preserve old bundles whose CarePlan omitted activity rows.
    for reference, resource in resource_items:
        if reference in represented_resource_refs:
            continue
        if resource.get("resourceType") == "MedicationRequest":
            activities.append({
                "id": resource.get("id", ""),
                "description": resource.get("medicationCodeableConcept", {}).get("text", ""),
                "goalId": None,
                "detail": "; ".join(
                    item.get("text", "") for item in resource.get("dosageInstruction", [])
                ),
            })
        elif resource.get("resourceType") == "ServiceRequest":
            activities.append({
                "id": resource.get("id", ""),
                "description": resource.get("code", {}).get("text", ""),
                "goalId": None,
                "detail": "; ".join(item.get("text", "") for item in resource.get("note", [])),
            })

    conflicts = []
    for _url, r in resource_items:
        if r.get("resourceType") != "Provenance":
            continue
        # plan_conflict_from_provenance returns None for any Provenance without
        # the conflict-id extension, so it doubles as the conflict filter (C6).
        pc = plan_conflict_from_provenance(r)
        if pc:
            conflicts.append(pc)

    return goals, activities, conflicts


@trace_safe(name="bff.read_activity_automation")
def _automation_view_from_fhir_extension(
    extension: dict, resources: dict, task_activity_ids: dict[str, list[str]]
) -> dict | None:
    """Reconstruct the UI automation summary from linked Task and DocumentReference resources."""
    fields = {item.get("url"): item for item in extension.get("extension", [])}
    task_ref = fields.get("instance", {}).get("valueReference", {}).get("reference")
    docref_ref = fields.get("definition", {}).get("valueReference", {}).get("reference")
    task = resources.get(task_ref, {}) if task_ref else {}
    docref = resources.get(docref_ref, {}) if docref_ref else {}
    if task.get("resourceType") != "Task" or docref.get("resourceType") != "DocumentReference":
        return None

    identifiers = {item.get("system"): item.get("value") for item in task.get("identifier", [])}
    template_refs = []
    for item in task.get("extension", []) or []:
        if item.get("url") != AUTOMATION_TEMPLATE_EXT:
            continue
        template_fields = {field.get("url"): field for field in item.get("extension", [])}
        ref = {
            "templateId": template_fields.get("templateId", {}).get("valueString", ""),
            "version": template_fields.get("version", {}).get("valueString", ""),
        }
        source_cpg = template_fields.get("sourceCpg", {}).get("valueString")
        if source_cpg:
            ref["sourceCpg"] = source_cpg
        template_refs.append(ref)

    bindings = []
    for item in task.get("input", []) or []:
        coding = (item.get("type", {}).get("coding") or [{}])[0]
        if coding.get("code") != "parameter":
            continue
        name = item.get("type", {}).get("text") or coding.get("text")
        if not name:
            continue
        value = next((value for key, value in item.items() if key.startswith("value") and key != "valueReference"), None)
        unit = None
        if isinstance(value, dict):
            if "valueQuantity" in item:
                unit = value.get("code") or value.get("unit")
                value = value.get("value")
            elif "valueDuration" in item:
                amount = value.get("value")
                unit = value.get("code") or value.get("unit")
                value = amount if amount is not None else ""
            elif "valueCodeableConcept" in item:
                code = (value.get("coding") or [{}])[0]
                value = f"{code.get('system', '')}|{code.get('code', '')}"
        source_extension = next((
            child for child in item.get("extension", [])
            if child.get("url") == AUTOMATION_PARAMETER_SOURCE_EXT
        ), {})
        binding = {
            "name": name,
            "value": value,
            "source": source_extension.get("valueCode", "authored"),
        }
        if unit:
            binding["unit"] = unit
        bindings.append(binding)

    attachment = ((docref.get("content") or [{}])[0].get("attachment") or {})
    encoded = attachment.get("data", "")
    try:
        bpmn_xml = base64.b64decode(encoded, validate=True).decode("utf-8") if encoded else ""
    except (ValueError, binascii.Error, UnicodeDecodeError):
        bpmn_xml = ""
    status = next((
        child.get("valueCode") for child in extension.get("extension", [])
        if child.get("url") == "status"
    ), "enabled")
    revision = identifiers.get(AUTOMATION_REVISION_SYSTEM, "")
    return {
        "id": identifiers.get(AUTOMATION_ID_SYSTEM, ""),
        "templateRefs": template_refs,
        "activityIds": task_activity_ids.get(task_ref, []),
        "enabled": status == "enabled",
        "revision": revision,
        "bpmnXml": bpmn_xml,
        "capabilitiesUsed": [],
        "bindings": bindings,
        "validation": {"status": "valid", "rungsPassed": [], "warnings": [], "errors": []},
        "reviewNotes": [],
    }


def _format_goal_target(targets: list) -> str:
    """Format Goal.target[] into a human-readable string, e.g. "HbA1c < 7 %"."""
    parts = []
    for t in targets:
        measure = t.get("measure", {}).get("text", "")
        detail_range = t.get("detailRange", {})
        low = detail_range.get("low", {})
        high = detail_range.get("high", {})
        if not measure:
            continue
        if high and low:
            parts.append(f"{measure}: {_format_number(low.get('value'))}–{_format_number(high.get('value'))} {high.get('unit', '')}".rstrip())
        elif high:
            parts.append(f"{measure} < {_format_number(high.get('value'))} {high.get('unit', '')}".rstrip())
        elif low:
            parts.append(f"{measure} > {_format_number(low.get('value'))} {low.get('unit', '')}".rstrip())
        else:
            parts.append(measure)
    return "; ".join(parts)


def _extract_source_cpgs(resources: dict) -> dict:
    """Map resource fullUrls to source CPG IDs from Provenance resources."""
    cpg_map: dict[str, str] = {}
    for r in resources.values():
        if r.get("resourceType") != "Provenance":
            continue
        cpg_names = []
        for entity in r.get("entity", []):
            if entity.get("role") == "derivation":
                display = entity.get("what", {}).get("display", "")
                if display.startswith("CPG: "):
                    cpg_names.append(display[5:])
        if cpg_names:
            cpg_str = ", ".join(cpg_names)
            for target in r.get("target", []):
                ref = target.get("reference", "")
                if ref:
                    cpg_map[ref] = cpg_str
    return cpg_map


# ---------------------------------------------------------------------------
# Startup
# ---------------------------------------------------------------------------

@app.on_event("startup")
async def _on_startup():
    logger.info(
        "acp-writer BFF starting (sonataflow=%s, minio=%s)",
        bool(SONATAFLOW_URL), bool(MINIO_ENDPOINT),
    )
    _reload_cpg_artifacts()


@app.on_event("shutdown")
async def _on_shutdown():
    await _http.aclose()
    if _sonataflow:
        await _sonataflow.close()


# SMART authorization stays server-side; the SPA receives only its session.
def _issuer(value: str) -> str:
    return value.rstrip('/') + '/'


def _write_target_issuers() -> set[str]:
    return {
        _issuer(value.strip())
        for value in ACP_WRITE_TARGET_ISSUERS.split(',')
        if value.strip()
    }


def _write_mode(iss: str) -> str:
    """Where the plan's patient lives: destination, import, standalone or blocked."""
    if not iss:
        return 'standalone'
    if _issuer(iss) in _write_target_issuers():
        return 'destination'
    if ACP_ALLOW_PATIENT_IMPORT:
        return 'import'
    return 'blocked'


def log_write_policy(log=None) -> None:
    """Announce the one flag that turns a SMART run into a patient import."""
    if ACP_ALLOW_PATIENT_IMPORT:
        (log or logger).warning(
            'ACP_ALLOW_PATIENT_IMPORT is enabled: SMART runs from issuers outside '
            'ACP_WRITE_TARGET_ISSUERS create a patient in the write target')


def _server_url(url: str, iss: str) -> str:
    if SMART_FHIR_INTERNAL_BASE:
        public = urlsplit(iss)
        target = urlsplit(url)
        internal = urlsplit(SMART_FHIR_INTERNAL_BASE)
        if (target.scheme, target.netloc) == (public.scheme, public.netloc):
            return target._replace(scheme=internal.scheme, netloc=internal.netloc).geturl()
    return url


@trace_safe
async def _smart_configuration(iss: str) -> dict:
    cached = _discovery_cache.get(iss)
    if cached and cached[0] > time.time():
        return cached[1]
    try:
        response = await _http.get(_server_url(iss + '.well-known/smart-configuration', iss), timeout=15)
        response.raise_for_status()
        config = response.json()
        for key in ('authorization_endpoint', 'token_endpoint'):
            endpoint = urlsplit(config[key])
            if endpoint.scheme not in {'http', 'https'} or not endpoint.hostname or endpoint.username or endpoint.password:
                raise ValueError('Invalid discovery endpoint')
    except Exception:
        logger.warning('SMART discovery unavailable')
        raise HTTPException(503, detail={'error': 'smart-unconfigured'}) from None
    _discovery_cache[iss] = (time.time() + 3600, config)
    return config


@trace_safe
async def _begin_launch(iss: str, launch: str, *, review_only: bool):
    _require_session_signing()
    normalized = _issuer(iss)
    allowed = {_issuer(value.strip()) for value in SMART_ISS_ALLOWLIST.split(',') if value.strip()}
    if normalized not in allowed:
        raise HTTPException(400, detail={'error': 'iss-not-allowed'})
    if not launch or not SMART_CLIENT_ID or not SMART_CLIENT_SECRET or not SMART_REDIRECT_URI or not ACP_PUBLIC_ORIGIN:
        raise HTTPException(503, detail={'error': 'smart-unconfigured'})
    verifier, challenge = new_pkce()
    nonce = secrets.token_urlsafe(32)
    try:
        state = _launch_states.issue({'iss': normalized, 'launch': launch, 'verifier': verifier,
                                      'nonce_hash': token_hash(nonce), 'created': time.time(),
                                      'review_only': review_only}, ttl_seconds=600)
    except Exception:
        raise _sessions.unavailable() from None
    config = await _smart_configuration(normalized)
    query = urlencode({
        'response_type': 'code', 'client_id': SMART_CLIENT_ID, 'redirect_uri': SMART_REDIRECT_URI,
        'scope': SMART_SCOPES, 'state': state, 'aud': normalized, 'launch': launch,
        'code_challenge': challenge, 'code_challenge_method': 'S256',
    })
    response = RedirectResponse(config['authorization_endpoint'] + '?' + query, status_code=302)
    response.set_cookie('acp_launch', nonce, max_age=600, httponly=True, secure=SESSION_COOKIE_SECURE, samesite='lax', path='/')
    return response


@app.get('/api/v1/launch')
@trace_safe
async def smart_launch(iss: str = '', launch: str = ''):
    """Begin a SMART launch that starts a care plan run for the launched patient."""
    return await _begin_launch(iss, launch, review_only=False)


@app.get('/api/v1/launch/review')
@trace_safe
async def smart_review_launch(iss: str = '', launch: str = ''):
    """Begin a SMART launch that opens the writer without starting a run.

    Same authorization and the same patient-scoped session as a launch that
    starts a run; existing runs and plans can then be reviewed. This is a
    route of its own, not a parameter on ``/api/v1/launch``, so that a writer
    without it answers 404 instead of quietly starting a run.
    """
    return await _begin_launch(iss, launch, review_only=True)


def _launch_error(status, error):
    response = JSONResponse(status_code=status, content={'detail': {'error': error}})
    response.delete_cookie('acp_launch', httponly=True, secure=SESSION_COOKIE_SECURE, samesite='lax', path='/')
    return response


@app.get('/api/v1/launch/callback')
@trace_safe
async def smart_callback(request: Request, code: str = '', state: str = '', error: str = ''):
    _require_session_signing()
    try:
        pending = _launch_states.consume(state)
    except Exception:
        return _launch_error(503, 'session-store-unavailable')
    nonce = request.cookies.get('acp_launch', '')
    if not pending or not nonce or not secrets.compare_digest(token_hash(nonce), pending.get('nonce_hash', '')):
        return _launch_error(400, 'launch-state')
    if error or not code:
        return _launch_error(403, 'launch-failed')
    iss = pending['iss']
    config = await _smart_configuration(iss)
    try:
        token_response = await _http.post(
            _server_url(config['token_endpoint'], iss),
            data={'grant_type': 'authorization_code', 'code': code, 'redirect_uri': SMART_REDIRECT_URI,
                  'client_id': SMART_CLIENT_ID, 'code_verifier': pending['verifier']},
            auth=httpx.BasicAuth(SMART_CLIENT_ID, SMART_CLIENT_SECRET), timeout=15,
        )
        if token_response.status_code != 200:
            logger.warning('SMART code exchange refused (HTTP %d)', token_response.status_code)
            return _launch_error(403, 'launch-failed')
        tokens = token_response.json()
        patient = tokens.get('patient')
        access_token = tokens.get('access_token')
        if not isinstance(patient, str) or not re.fullmatch(r'[A-Za-z0-9.-]{1,64}', patient) or not isinstance(access_token, str) or not access_token:
            return _launch_error(403, 'launch-failed')
    except Exception:
        return _launch_error(403, 'launch-failed')
    # Either way the user's own token must be able to see the patient, so the
    # EHR's access rules decide who gets a session. A launch that starts a run
    # reads the summary it needs. A review-only launch starts no run, so it
    # asks only how many patients with that id the token can see: a count-only
    # search returns no patient fields, where a read returns the whole record.
    review_only = pending.get('review_only') is True
    fhir_base = SMART_FHIR_INTERNAL_BASE.rstrip('/') + '/' if SMART_FHIR_INTERNAL_BASE else iss
    bundle = None
    if review_only:
        try:
            visible = await _http.get(
                fhir_base + 'Patient', params={'_id': patient, '_summary': 'count'},
                headers={'Authorization': 'Bearer ' + access_token}, timeout=15,
            )
            visible.raise_for_status()
            counted = visible.json()
            if counted.get('resourceType') != 'Bundle' or type(counted.get('total')) is not int or counted['total'] != 1:
                return _launch_error(403, 'launch-failed')
        except Exception:
            return _launch_error(403, 'launch-failed')
    else:
        try:
            summary = await _http.get(
                fhir_base + f'Patient/{patient}/$summary',
                headers={'Authorization': 'Bearer ' + access_token}, timeout=15,
            )
            summary.raise_for_status()
            bundle = summary.json()
            if bundle.get('resourceType') != 'Bundle' or _patient_id(bundle) != patient:
                return _launch_error(502, 'ips-unavailable')
        except Exception:
            return _launch_error(502, 'ips-unavailable')
    # An ID-token hint is display/audit context only; never an authorization or
    # named-clinician Provenance claim. Patient scope comes from the token response.
    hint = None
    try:
        encoded = tokens.get('id_token', '').split('.')[1]
        claims = json.loads(base64.urlsafe_b64decode(encoded + '=' * (-len(encoded) % 4)))
        hint = claims.get('fhirUser') if isinstance(claims.get('fhirUser'), str) else None
    except Exception:
        pass
    del access_token, tokens
    try:
        run_ids = [] if review_only else [(await _create_patient_run(bundle, patient, iss))['runId']]
        session, raw_id = _sessions.create('patient', patient, run_ids, meta={'iss': iss, 'fhirUser': hint})
    except HTTPException as exc:
        if exc.status_code == 503 and exc.detail == {'error': 'artifacts-not-registered'}:
            return _launch_error(503, 'artifacts-not-registered')
        raise
    except Exception:
        return _launch_error(503, 'session-store-unavailable')
    response = RedirectResponse(ACP_PUBLIC_ORIGIN + '/runs' + ('/' + run_ids[0] if run_ids else ''), status_code=302)
    _sessions.set_cookie(response, raw_id)
    response.delete_cookie('acp_launch', httponly=True, secure=SESSION_COOKIE_SECURE, samesite='lax', path='/')
    return response


@app.get('/api/v1/session')
@trace_safe
async def browser_session(request: Request):
    try:
        session = _sessions.load(request)
    except Exception:
        raise _sessions.unavailable() from None
    if session is None:
        return JSONResponse(status_code=401, content={'detail': {'error': 'session-required'}, 'directIpsEnabled': _direct_ips_allowed()})
    return {'kind': session.kind, 'subject': session.subject, 'runIds': session.run_ids,
            'csrfToken': session.csrf_token, 'expiresAt': session.expires_at, 'directIpsEnabled': _direct_ips_allowed()}


@app.post('/api/v1/session/logout', dependencies=[Depends(_patient_session)])
@trace_safe
async def browser_logout(request: Request):
    try:
        _sessions.store.delete(request.state.session.id_hash)
    except Exception:
        raise _sessions.unavailable() from None
    response = Response(status_code=204)
    _sessions.clear_cookie(response)
    return response


@trace_safe
async def _sweep_browser_records():
    try:
        _sessions.store.sweep()
        _launch_states.sweep()
    except Exception:
        _sessions.unavailable()


async def _browser_record_maintenance():
    while True:
        await _sweep_browser_records()
        await asyncio.sleep(3600)


@app.on_event('startup')
async def start_browser_maintenance():
    log_write_policy()
    if _direct_ips_allowed():
        logger.warning('Dev-only direct IPS submission is enabled')
    app.state.browser_maintenance = asyncio.create_task(_browser_record_maintenance())
    if _artifacts_store is not None:
        app.state.registration_retry = asyncio.create_task(_registration_retry_loop())


@app.on_event('shutdown')
async def stop_browser_maintenance():
    task = getattr(app.state, 'browser_maintenance', None)
    if task:
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
    retry = getattr(app.state, 'registration_retry', None)
    if retry:
        retry.cancel()
        try:
            await retry
        except asyncio.CancelledError:
            pass
