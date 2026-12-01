"""Upload object keys are derived from a sanitised file name (C5 / D12)."""

from cpg_contracts.artifact_paths import validate_object_key
from cpg_ingester.services.bff import _upload_key


def test_spaces_and_non_ascii_file_names_yield_a_valid_key():
    key = _upload_key("abcd1234", "Clinical Guideline — café (2024).pdf")
    assert validate_object_key(key) == key
    assert key == "uploads/abcd1234/Clinical-Guideline-caf-2024-.pdf"


def test_a_file_name_with_no_usable_characters_falls_back():
    assert _upload_key("abcd1234", "../..") == "uploads/abcd1234/document.pdf"
    assert _upload_key("abcd1234", None) == "uploads/abcd1234/document.pdf"
