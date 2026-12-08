"""Versioned contract-semantic diagnostics, alongside unchanged strict scoring."""

from collections import Counter
from typing import Literal

from cpg_contracts import CertaintyGrade, Recommendation
from prompt_eval.models import Model
from prompt_eval.security import traced
from pydantic import model_validator

from .models import EvaluationCase
from .models_v1_1 import EvaluationCaseV1_1, GradingContext
from .scoring import ExtractionScore, score


class EffectiveSystemPair(Model):
    golden_id: str
    output_index: int
    candidate_system: str | None
    reference_system: str | None
    status: Literal["agreement", "mismatch", "unresolved", "missing-certainty"]


class ExtractionScoreV1_1(ExtractionScore):
    schema_version: Literal["1.1.0"] = "1.1.0"
    effective_system_details: tuple[EffectiveSystemPair, ...]

    @model_validator(mode="after")
    @traced
    def effective_accounting(self):
        pairs = self.effective_system_details
        if len(pairs) != self.matched_count or [
            (p.golden_id, p.output_index) for p in pairs
        ] != [(p.golden_id, p.output_index) for p in self.details]:
            raise ValueError("Effective details must cover the strict matched pairs")
        counts = Counter(p.status.replace("-", "_") for p in pairs)
        prefix = "effective_grading_system_"
        for name in ("agreement", "mismatch", "unresolved", "missing_certainty"):
            if self.metrics.get(prefix + name + "_count") != counts[name]:
                raise ValueError(
                    "Effective partition counts disagree with pair details"
                )
        for pair in pairs:
            actual, expected = pair.candidate_system, pair.reference_system
            known = actual is not None and expected is not None
            if pair.status == "agreement" and (not known or actual != expected):
                raise ValueError("Effective agreement requires equal known systems")
            if pair.status == "mismatch" and (not known or actual == expected):
                raise ValueError("Effective mismatch requires different known systems")
            if pair.status in ("unresolved", "missing-certainty") and known:
                raise ValueError("Unknown/missing pairs cannot have two known systems")
        comparable = counts["agreement"] + counts["mismatch"]
        if self.metrics.get(prefix + "comparable_count") != comparable:
            raise ValueError("Effective comparable count disagrees with partition")
        for name, ratio in {
            prefix + "agreement": (counts["agreement"], comparable),
            prefix + "coverage": (comparable, self.expected_count),
        }.items():
            if self.ratios.get(name) != ratio:
                raise ValueError("Effective ratio disagrees with its denominator")
            numerator, denominator = ratio
            if denominator:
                if (
                    self.metrics.get(name) != numerator / denominator
                    or name in self.undefined_metrics
                ):
                    raise ValueError("Effective metric disagrees with ratio")
            elif name in self.metrics or name not in self.undefined_metrics:
                raise ValueError("Zero-coverage metric must be undefined")
        return self


@traced
def resolve_grading_system(
    certainty: CertaintyGrade | None, context: GradingContext | None
) -> str | None:
    """No reference-answer fallback; a missing object never inherits."""
    if certainty is None:
        return None
    if certainty.grading_system is not None:
        return certainty.grading_system
    if context is not None and context.declared_system is not None:
        return context.declared_system.value
    return None


@traced
def score_v1_1(
    case: EvaluationCase | EvaluationCaseV1_1, raw_rows: list[object]
) -> ExtractionScoreV1_1:
    strict = score(case, raw_rows)
    context = getattr(case, "grading_context", None)
    goldens = {r.id: r for r in case.golden.recommendations}
    details = []
    counts = Counter()
    for pair in strict.details:
        candidate = Recommendation.model_validate(raw_rows[pair.output_index]).certainty
        reference = goldens[pair.golden_id].certainty
        actual = resolve_grading_system(candidate, context)
        expected = resolve_grading_system(reference, context)
        if candidate is None or reference is None:
            status = "missing-certainty"
        elif actual is None or expected is None:
            status = "unresolved"
        else:
            status = "agreement" if actual == expected else "mismatch"
        counts[status.replace("-", "_")] += 1
        details.append(
            EffectiveSystemPair(
                golden_id=pair.golden_id,
                output_index=pair.output_index,
                candidate_system=actual,
                reference_system=expected,
                status=status,
            )
        )
    prefix = "effective_grading_system_"
    metrics = dict(strict.metrics)
    metrics.update(
        {
            prefix + name + "_count": counts[name]
            for name in ("agreement", "mismatch", "unresolved", "missing_certainty")
        }
    )
    comparable = counts["agreement"] + counts["mismatch"]
    metrics[prefix + "comparable_count"] = comparable
    ratios = {
        **strict.ratios,
        prefix + "agreement": (counts["agreement"], comparable),
        # Coverage of all expected items exposes missing recommendations too.
        prefix + "coverage": (comparable, strict.expected_count),
    }
    metrics.update({name: num / den for name, (num, den) in ratios.items() if den})
    return ExtractionScoreV1_1.model_validate(
        {
            **strict.model_dump(),
            "schema_version": "1.1.0",
            "effective_system_details": details,
            "metrics": metrics,
            "ratios": ratios,
            "undefined_metrics": tuple(
                name for name, (_, den) in ratios.items() if not den
            ),
            "manual_review_required": strict.manual_review_required
            or any(d.status != "agreement" for d in details),
        }
    )
