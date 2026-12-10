"""Unit preservation, comparison and withholding for DMN decision inputs (D16).

Conversions are never hard-coded: they come only from the JSON file named by
``ACP_UNIT_CONVERSIONS_FILE``, and no such file ships with this repository.
A number is never passed to a decision in a unit it was not recorded in.
"""

from __future__ import annotations

import json
import logging
import os
from typing import Any

from cpg_contracts.tracing import trace_safe

logger = logging.getLogger(__name__)

UCUM = "http://unitsofmeasure.org"

# Unit statuses recorded on the audit trail and shown in the review UI.
NOT_DECLARED = "not-declared"
MATCH = "match"
CONVERTED = "converted"
UNSUPPORTED = "unsupported"
NOT_NUMERIC = "not-numeric"
NOT_APPLICABLE = "not-applicable"

_WITHHOLDING = frozenset({UNSUPPORTED, NOT_NUMERIC})

_cache: dict | None = None
_cache_path: str | None = None


def reset_conversions() -> None:
    """Drop the cached conversion table (tests that change the file)."""
    global _cache, _cache_path
    _cache = None
    _cache_path = None


def _parse_conversions(payload: Any) -> dict[tuple[str, str, str], tuple[float, float]]:
    if not isinstance(payload, dict) or not isinstance(payload.get("conversions"), list):
        raise ValueError("unit conversions file must contain a 'conversions' list")
    table: dict[tuple[str, str, str], tuple[float, float]] = {}
    for entry in payload["conversions"]:
        if not isinstance(entry, dict):
            raise ValueError("each conversion must be an object")
        code = entry.get("code")
        source = entry.get("from")
        target = entry.get("to")
        factor = entry.get("factor")
        offset = entry.get("offset", 0)
        if not isinstance(code, str) or not code:
            raise ValueError("a conversion needs a non-empty 'code' ('*' for any)")
        if not isinstance(source, str) or not source:
            raise ValueError("a conversion needs a non-empty 'from' unit")
        if not isinstance(target, str) or not target:
            raise ValueError("a conversion needs a non-empty 'to' unit")
        if isinstance(factor, bool) or not isinstance(factor, (int, float)):
            raise ValueError("a conversion needs a numeric 'factor'")
        if isinstance(offset, bool) or not isinstance(offset, (int, float)):
            raise ValueError("a conversion 'offset' must be numeric")
        table[(code, source, target)] = (float(factor), float(offset))
    return table


def load_conversions(path: str | None = None) -> dict[tuple[str, str, str], tuple[float, float]]:
    """Load the configured conversion table once (empty when unset/missing)."""
    global _cache, _cache_path
    resolved = os.environ.get("ACP_UNIT_CONVERSIONS_FILE") if path is None else path
    if _cache is not None and _cache_path == resolved:
        return _cache
    table: dict[tuple[str, str, str], tuple[float, float]] = {}
    if resolved:
        try:
            with open(resolved, "r", encoding="utf-8") as handle:
                table = _parse_conversions(json.load(handle))
        except FileNotFoundError:
            logger.warning("Unit conversions file is configured but missing; no conversions")
            table = {}
    _cache = table
    _cache_path = resolved
    return table


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _source_unit(unit: str | None, unit_code: str | None, unit_system: str | None) -> str | None:
    if unit_system == UCUM and unit_code:
        return unit_code
    return unit or None


def _lookup(
    table: dict[tuple[str, str, str], tuple[float, float]],
    code_token: str | None,
    source: str,
    expected: str,
) -> tuple[float, float] | None:
    if code_token:
        exact = table.get((code_token, source, expected))
        if exact is not None:
            return exact
    return table.get(("*", source, expected))


@trace_safe(name="resolve_unit")
def resolve_unit(
    value: Any,
    *,
    unit: str | None,
    unit_code: str | None = None,
    unit_system: str | None = None,
    expected: str | None = None,
    code_token: str | None = None,
) -> dict:
    """Compare a recorded value's unit with a decision's declared unit.

    Never returns a value in the wrong unit: an unsupported pair (or a
    non-numeric value under a declared unit) withholds the value as ``None``.
    """
    source_unit = _source_unit(unit, unit_code, unit_system)
    result = {
        "status": NOT_DECLARED,
        "value": value,
        "source_value": value,
        "source_unit": source_unit,
        "expected_unit": expected,
    }
    if not expected:
        return result

    if not _is_number(value):
        result["status"] = NOT_NUMERIC
        result["value"] = None
        return result

    if not source_unit:
        result["status"] = UNSUPPORTED
        result["value"] = None
        return result

    if source_unit == expected:
        result["status"] = MATCH
        return result

    conversion = _lookup(load_conversions(), code_token, source_unit, expected)
    if conversion is None:
        result["status"] = UNSUPPORTED
        result["value"] = None
        return result

    factor, offset = conversion
    result["status"] = CONVERTED
    result["value"] = float(value) * factor + offset
    return result


def withholds(resolution: dict) -> bool:
    """True when :func:`resolve_unit` refused to hand the value to a decision."""
    return resolution.get("status") in _WITHHOLDING
