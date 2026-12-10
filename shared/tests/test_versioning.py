"""Contract-version validation at the ingestion boundary."""

import pytest

from cpg_contracts import (
    ContractVersionError,
    SUPPORTED_CONTRACT_VERSIONS,
    require_supported_contract_version,
)


@pytest.mark.parametrize("version", ["1.0", "1.1"])
def test_supported_versions_are_accepted(version):
    require_supported_contract_version({"contract_version": version})


def test_supported_set_is_one_zero_and_one_one():
    assert SUPPORTED_CONTRACT_VERSIONS == frozenset({"1.0", "1.1"})


def test_unsupported_version_is_refused_without_echoing_it():
    with pytest.raises(ContractVersionError) as exc:
        require_supported_contract_version({"contract_version": "2.0"})
    assert exc.value.code == "unsupported-contract-version"
    assert "2.0" not in str(exc.value)


def test_missing_version_is_required():
    with pytest.raises(ContractVersionError) as exc:
        require_supported_contract_version({"cpg_id": "x"})
    assert exc.value.code == "contract-version-required"


def test_non_string_version_is_required():
    with pytest.raises(ContractVersionError) as exc:
        require_supported_contract_version({"contract_version": 1.1})
    assert exc.value.code == "contract-version-required"


def test_non_dict_payload_is_required():
    with pytest.raises(ContractVersionError) as exc:
        require_supported_contract_version(["1.1"])
    assert exc.value.code == "contract-version-required"
