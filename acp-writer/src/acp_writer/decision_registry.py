"""One deploy path for DMN models, used by both apps and both MCP tools.

Policy: reject by default when the validation engine is unreachable, require
an owning guideline (``source_cpg``) for every stored model, keep the
producer's identity, and reject cross-guideline id collisions explicitly.
"""

from __future__ import annotations

import hashlib
import logging
import os
import xml.etree.ElementTree as ET

ALLOW_UNVALIDATED_DMN = os.getenv("ACP_ALLOW_UNVALIDATED_DMN", "").lower() == "true"


def log_engine_policy(logger: logging.Logger) -> None:
    if ALLOW_UNVALIDATED_DMN:
        logger.warning(
            "ACP_ALLOW_UNVALIDATED_DMN is set: DMN models are stored without engine validation"
        )


class DeployError(Exception):
    def __init__(self, status: int, body: dict):
        super().__init__(body.get("error", "deploy-error"))
        self.status = status
        self.body = body


def deploy_model(
    dmn_xml: str,
    *,
    source_cpg: str | None,
    replace: bool = False,
    validate_only: bool = False,
    expected_id: str | None = None,
    models: dict,
    parse,
    validate,
) -> dict:
    if not validate_only and not source_cpg:
        raise DeployError(400, {"error": "source-cpg-required"})

    try:
        summary = parse(dmn_xml)
    except ET.ParseError:
        raise DeployError(400, {"error": "invalid-dmn"}) from None

    validation = validate(dmn_xml)
    engine_validated = True
    if validation is None:
        if not ALLOW_UNVALIDATED_DMN:
            raise DeployError(503, {"error": "decision-engine-unavailable"})
        engine_validated = False
    elif not validation.get("valid", False):
        status = 400 if validation.get("error") == "unsupported-dmn-feature" else 422
        raise DeployError(status, {
            "error": validation.get("error", "DMN engine validation failed"),
            "messages": validation.get("messages", []),
        })

    if expected_id is not None and expected_id != getattr(summary, "id", None):
        raise DeployError(422, {"error": "decision-model-id-mismatch"})

    if validate_only:
        return validation if validation is not None else {"valid": True, "messages": []}

    summary.source_cpg = source_cpg
    existing = models.get(summary.id)
    if existing is not None:
        existing_cpg = getattr(existing.get("summary"), "source_cpg", None)
        if existing_cpg != source_cpg and not replace:
            raise DeployError(409, {
                "error": "decision-model-id-collision",
                "model_id": summary.id,
            })

    digest = hashlib.sha256(dmn_xml.encode("utf-8")).hexdigest()
    models[summary.id] = {
        "summary": summary,
        "dmn_xml": dmn_xml,
        "engine_validated": engine_validated,
        "content_digest": digest,
    }
    return {
        **summary.model_dump(mode="json"),
        "engine_validated": engine_validated,
        "content_digest": digest,
    }
