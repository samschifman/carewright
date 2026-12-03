"""Recommendation-owned context; production contracts and 1.0 cases stay intact."""

import hashlib
from typing import Literal

from cpg_contracts.guidelines import GradingSystem
from prompt_eval.models import Digest, Model, Nonempty
from prompt_eval.security import traced
from pydantic import model_validator

from .models import EvaluationCase


class GradingEvidence(Model):
    input_field: Literal["source_text", "grading_definitions"]
    input_sha256: Digest
    quote: Nonempty


class GradingContext(Model):
    declared_system: GradingSystem | None
    evidence: tuple[GradingEvidence, ...] = ()
    rationale: Nonempty

    @model_validator(mode="after")
    @traced
    def supported(self):
        if not self.rationale.strip() or any(
            not e.quote.strip() for e in self.evidence
        ):
            raise ValueError("Grading context evidence/rationale must not be blank")
        if self.declared_system is not None and not self.evidence:
            raise ValueError("Declared grading system requires independent evidence")
        return self


class EvaluationCaseV1_1(EvaluationCase):
    schema_version: Literal["1.1.0"]
    convention_version: Literal["1.0.0"]
    grading_context: GradingContext

    @model_validator(mode="after")
    @traced
    def model_visible_evidence(self):
        for evidence in self.grading_context.evidence:
            text = getattr(self, evidence.input_field)
            if (
                hashlib.sha256(text.encode("utf-8")).hexdigest()
                != evidence.input_sha256
            ):
                raise ValueError("Grading evidence input digest mismatch")
            if evidence.quote not in text:
                raise ValueError(
                    "Grading evidence quote must occur in model-visible input"
                )
        return self
