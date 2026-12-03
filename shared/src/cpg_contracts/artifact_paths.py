"""Validation helpers for run-scoped artifact keys."""

import re
import unicodedata

_RUN_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}\Z")
_RESERVED_NAMESPACE = "automation-publications"

OBJECT_KEY_SEGMENT = r"[A-Za-z0-9][A-Za-z0-9._-]*"
_OBJECT_KEY = re.compile(rf"{OBJECT_KEY_SEGMENT}(?:/{OBJECT_KEY_SEGMENT})*\Z")
MAX_OBJECT_KEY_LENGTH = 512


def validate_object_key(key: str) -> str:
    """Return `key` when it uses the declared object-key character set."""
    if (
        not isinstance(key, str)
        or not key
        or len(key) > MAX_OBJECT_KEY_LENGTH
        or not _OBJECT_KEY.fullmatch(key)
    ):
        raise ValueError("Invalid object key")
    return key


def safe_object_name(name: str, default: str) -> str:
    """Derive a safe single path segment from a user-supplied file name."""
    if not isinstance(name, str):
        return default
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "-", name)
    cleaned = re.sub(r"^[^A-Za-z0-9]+", "", cleaned)
    cleaned = cleaned[:100]
    return cleaned or default


def validated_run_artifact_key(run_id: str, path: str) -> str:
    """Return a run-scoped key after validating decoded route components."""
    if not isinstance(run_id, str) or not _RUN_ID.fullmatch(run_id):
        raise ValueError("Invalid run ID")
    if run_id == _RESERVED_NAMESPACE:
        raise ValueError("Reserved artifact namespace")
    if not isinstance(path, str) or not path or path.startswith("/"):
        raise ValueError("Invalid artifact path")
    if any(
        character in {":", "\\", "%"} or unicodedata.category(character) == "Cc"
        for character in path
    ):
        raise ValueError("Invalid artifact path")
    segments = path.split("/")
    if any(not segment or segment in {".", ".."} for segment in segments):
        raise ValueError("Invalid artifact path")
    if segments[0] == _RESERVED_NAMESPACE:
        raise ValueError("Reserved artifact namespace")
    return f"{run_id}/{path}"
