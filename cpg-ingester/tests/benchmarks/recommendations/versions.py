"""Exact schema dispatch, without silently migrating historical data."""

from prompt_eval.security import traced

from .models import EvaluationCase
from .models_v1_1 import EvaluationCaseV1_1
from .scoring import ExtractionScore
from .scoring_v1_1 import ExtractionScoreV1_1


@traced
def parse_case(data) -> EvaluationCase | EvaluationCaseV1_1:
    models = {"1.0.0": EvaluationCase, "1.1.0": EvaluationCaseV1_1}
    version = data.get("schema_version") if isinstance(data, dict) else None
    if version not in models:
        raise ValueError("Unsupported recommendation case schema version")
    return models[version].model_validate(data)


@traced
def parse_score(data) -> ExtractionScore | ExtractionScoreV1_1:
    models = {"1.0.0": ExtractionScore, "1.1.0": ExtractionScoreV1_1}
    version = data.get("schema_version") if isinstance(data, dict) else None
    if version not in models:
        raise ValueError("Unsupported recommendation score schema version")
    return models[version].model_validate(data)
