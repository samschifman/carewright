"""Condition Scanner — extract patient condition codes from IPS Bundle.

Deterministic FHIR traversal, no LLM. Extracts active conditions,
medications, and allergies for downstream guideline matching.
"""

import logging
from typing import Any, Iterator

from acp_writer.state import CarePlanComposerState
from cpg_contracts.tracing import trace_safe

logger = logging.getLogger(__name__)

CLINICAL_STATUS_SYSTEM = "http://terminology.hl7.org/CodeSystem/condition-clinical"
VERIFICATION_EXCLUDED = frozenset({"refuted", "entered-in-error"})
ALLERGY_SECTION_LOINC = "48765-2"
LIST_EMPTY_REASON_SYSTEM = "http://terminology.hl7.org/CodeSystem/list-empty-reason"


def _get_resources(bundle: dict, resource_type: str) -> list[dict]:
    return [
        e["resource"]
        for e in bundle.get("entry", [])
        if e.get("resource", {}).get("resourceType") == resource_type
    ]


def _extract_codings(codeable_concept: dict | None) -> list[dict[str, str]]:
    if not codeable_concept:
        return []
    result = []
    for coding in codeable_concept.get("coding", []):
        entry = {
            "system": coding.get("system", ""),
            "code": coding.get("code", ""),
        }
        if coding.get("display"):
            entry["display"] = coding["display"]
        result.append(entry)
    return result


def _is_active_status(resource: dict, status_field: str = "clinicalStatus") -> bool:
    status_cc = resource.get(status_field)
    if not status_cc:
        return True
    for coding in status_cc.get("coding", []):
        if coding.get("code") in ("active", "recurrence", "relapse"):
            return True
    return False


def _codeable_display(codeable_concept: dict | None, codings: list[dict]) -> str:
    if codeable_concept and codeable_concept.get("text"):
        return codeable_concept["text"]
    if codings:
        return codings[0].get("display") or codings[0].get("code") or ""
    return ""


def _reaction_manifestations(allergy: dict) -> list[str]:
    manifestations: list[str] = []
    for reaction in allergy.get("reaction") or []:
        for manifestation in reaction.get("manifestation") or []:
            codings = _extract_codings(manifestation)
            display = _codeable_display(manifestation, codings)
            if display:
                manifestations.append(display)
    return manifestations


def _allergy_sections(sections: list | None) -> Iterator[dict]:
    for section in sections or []:
        if not isinstance(section, dict):
            continue
        code = section.get("code") or {}
        if any(coding.get("code") == ALLERGY_SECTION_LOINC for coding in code.get("coding") or []):
            yield section
        yield from _allergy_sections(section.get("section"))


def _extract_allergies(bundle: dict) -> list[dict]:
    """One entry per active, non-refuted AllergyIntolerance, in bundle order."""
    entries: list[dict] = []
    for allergy in _get_resources(bundle, "AllergyIntolerance"):
        if not _is_active_status(allergy):
            continue
        verification = allergy.get("verificationStatus") or {}
        verification_codes = {
            coding.get("code") for coding in verification.get("coding") or []
        }
        if verification_codes & VERIFICATION_EXCLUDED:
            continue
        code_cc = allergy.get("code") or {}
        codings = _extract_codings(code_cc)
        first = codings[0] if codings else {}
        allergy_id = allergy.get("id")
        entries.append({
            "id": f"allergy-{len(entries) + 1}",
            "system": first.get("system", ""),
            "code": first.get("code", ""),
            "display": _codeable_display(code_cc, codings),
            "text": code_cc.get("text"),
            "codings": codings,
            "criticality": allergy.get("criticality"),
            "reactions": _reaction_manifestations(allergy),
            "reference": f"AllergyIntolerance/{allergy_id}" if allergy_id else None,
        })
    return entries


@trace_safe(name="condition_scanner.allergy_status")
def _allergy_status(bundle: dict, allergies: list[dict]) -> str:
    if allergies:
        return "recorded"
    status = "none-recorded" if _get_resources(bundle, "AllergyIntolerance") else "unavailable"
    for composition in _get_resources(bundle, "Composition"):
        for section in _allergy_sections(composition.get("section")):
            empty_reason = section.get("emptyReason")
            if empty_reason and not any(
                coding.get("code") == "nilknown"
                and coding.get("system") in (None, LIST_EMPTY_REASON_SYSTEM)
                for coding in empty_reason.get("coding") or []
            ):
                return "unavailable"
            status = "none-recorded"
    return status


def _extract_patient_demographics(patient: dict, entry: dict | None = None) -> dict[str, Any]:
    pid = patient.get("id", "")
    if pid:
        ref = f"Patient/{pid}"
    elif entry and entry.get("fullUrl"):
        ref = entry["fullUrl"]
    else:
        ref = "Patient/"
    demographics: dict[str, Any] = {
        "id": pid,
        "reference": ref,
    }
    if patient.get("gender"):
        demographics["gender"] = patient["gender"]
    if patient.get("birthDate"):
        demographics["birth_date"] = patient["birthDate"]
    names = patient.get("name", [])
    if names:
        name = names[0]
        given = " ".join(name.get("given", []))
        family = name.get("family", "")
        demographics["name"] = f"{given} {family}".strip()
    identifiers = patient.get("identifier", [])
    if identifiers:
        demographics["identifiers"] = [
            {"system": ident.get("system", ""), "value": ident.get("value", "")}
            for ident in identifiers
            if ident.get("value")
        ]
    return demographics


@trace_safe(name="condition_scanner")
def condition_scanner(state: CarePlanComposerState) -> dict:
    """Extract condition codes, medication codes, and demographics from IPS."""
    logger.info("── Condition Scanner ──")
    bundle = state.get("ips_bundle", {})
    if not bundle:
        logger.warning("No IPS bundle provided")
        return {}

    patient_entries = [
        (e["resource"], e)
        for e in bundle.get("entry", [])
        if e.get("resource", {}).get("resourceType") == "Patient"
    ]
    if not patient_entries:
        logger.warning("No Patient resource in bundle")
        return {}
    patient, patient_entry = patient_entries[0]
    demographics = _extract_patient_demographics(patient, patient_entry)
    patient_ref = demographics["reference"]
    logger.info('Patient (details redacted)')

    condition_codes = []
    for condition in _get_resources(bundle, "Condition"):
        if not _is_active_status(condition):
            continue
        codes = _extract_codings(condition.get("code"))
        if codes:
            reference = (
                f"Condition/{condition['id']}" if condition.get("id") else None
            )
            for entry in codes:
                entry["reference"] = reference
            condition_codes.extend(codes)

    medication_codes = []
    for med_stmt in _get_resources(bundle, "MedicationStatement"):
        if med_stmt.get("status") not in ("active", "intended", "completed", None):
            continue
        codes = _extract_codings(med_stmt.get("medicationCodeableConcept"))
        if codes:
            medication_codes.extend(codes)
    for med_req in _get_resources(bundle, "MedicationRequest"):
        if med_req.get("status") in ("cancelled", "entered-in-error", "stopped"):
            continue
        codes = _extract_codings(med_req.get("medicationCodeableConcept"))
        if codes:
            medication_codes.extend(codes)

    allergy_codes = _extract_allergies(bundle)
    demographics["allergy_status"] = _allergy_status(bundle, allergy_codes)

    logger.info(
        "Scanned: %d conditions, %d medications, %d allergies",
        len(condition_codes),
        len(medication_codes),
        len(allergy_codes),
    )

    return {
        "patient_reference": patient_ref,
        "patient_demographics": demographics,
        "condition_codes": condition_codes,
        "medication_codes": medication_codes,
        "allergy_codes": allergy_codes,
    }
