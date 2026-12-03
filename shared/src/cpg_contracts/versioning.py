"""Contract-version validation shared by every ingestion boundary.

Callers check the raw payload before model validation: the pydantic models
default `contract_version`, so a missing value would otherwise be filled in
silently and an unsupported one would be accepted.
"""

from cpg_contracts.guidelines import SUPPORTED_CONTRACT_VERSIONS


class ContractVersionError(ValueError):
    """Raised when a payload's contract version is missing or unsupported."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def require_supported_contract_version(payload) -> None:
    """Raise `ContractVersionError` unless the payload names a supported version."""
    if not isinstance(payload, dict) or not isinstance(payload.get("contract_version"), str):
        raise ContractVersionError("contract-version-required")
    if payload["contract_version"] not in SUPPORTED_CONTRACT_VERSIONS:
        raise ContractVersionError("unsupported-contract-version")
