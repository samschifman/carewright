"""Synthetic unit fixtures for provenance and scoring, not benchmark cases."""

import copy
import hashlib

import pytest

pytest.importorskip("prompt_eval")
from rec_eval_fixtures import example_case, write_case


def context_case():
    data = example_case()
    definitions = "This unit guideline uses GRADE."
    data.update(
        schema_version="1.1.0",
        convention_version="1.0.0",
        grading_definitions=definitions,
        grading_context={
            "declared_system": "GRADE",
            "evidence": [
                {
                    "input_field": "grading_definitions",
                    "input_sha256": hashlib.sha256(definitions.encode()).hexdigest(),
                    "quote": "uses GRADE",
                }
            ],
            "rationale": "Unit-only independently supplied definition.",
        },
    )
    return data


def test_context_must_be_supported_by_the_model_input():
    from benchmarks.recommendations.models_v1_1 import EvaluationCaseV1_1

    data = context_case()
    case = EvaluationCaseV1_1.model_validate(data)
    assert case.grading_context.declared_system == "GRADE"
    for field, value in (("quote", "invented"), ("input_sha256", "0" * 64)):
        changed = copy.deepcopy(data)
        changed["grading_context"]["evidence"][0][field] = value
        with pytest.raises(ValueError):
            EvaluationCaseV1_1.model_validate(changed)


@pytest.mark.parametrize("mutation", ["no-evidence", "blank-quote", "blank-rationale"])
def test_reject_unsubstantiated_or_blank_context(mutation):
    from benchmarks.recommendations.models_v1_1 import EvaluationCaseV1_1

    data = context_case()
    if mutation == "no-evidence":
        data["grading_context"]["evidence"] = []
    elif mutation == "blank-quote":
        data["grading_context"]["evidence"][0]["quote"] = "  "
    else:
        data["grading_context"]["rationale"] = "  "
    with pytest.raises(ValueError):
        EvaluationCaseV1_1.model_validate(data)


@pytest.mark.parametrize(
    "actual,reference,default,status",
    [
        (None, "GRADE", "GRADE", "agreement"),
        ("GRADE", None, "GRADE", "agreement"),
        (None, None, "GRADE", "agreement"),
        ("GRADE", "GRADE", None, "agreement"),
        ("COR-LOE", "GRADE", "GRADE", "mismatch"),
        (None, "GRADE", None, "unresolved"),
        (None, None, None, "unresolved"),
        ("missing", "GRADE", "GRADE", "missing-certainty"),
        ("GRADE", "missing", "GRADE", "missing-certainty"),
        ("missing", "missing", "GRADE", "missing-certainty"),
    ],
)
def test_effective_system_is_symmetric_and_never_borrows_the_golden(
    actual, reference, default, status
):
    from benchmarks.recommendations.models_v1_1 import EvaluationCaseV1_1
    from benchmarks.recommendations.scoring_v1_1 import score_v1_1

    data = context_case()
    data["grading_context"]["declared_system"] = default
    golden = data["golden"]["recommendations"][0]
    rows = [copy.deepcopy(golden)]
    for row, system in ((golden, reference), (rows[0], actual)):
        if system == "missing":
            row["certainty"] = None
        else:
            row["certainty"]["grading_system"] = system
    result = score_v1_1(EvaluationCaseV1_1.model_validate(data), rows)
    assert result.schema_version == "1.1.0"
    assert result.effective_system_details[0].status == status
    counts = result.metrics
    assert (
        sum(
            counts[f"effective_grading_system_{s}_count"]
            for s in ("agreement", "mismatch", "unresolved", "missing_certainty")
        )
        == result.matched_count
        == 1
    )
    if status in ("agreement", "mismatch"):
        assert counts["effective_grading_system_agreement"] == (status == "agreement")
        assert counts["effective_grading_system_coverage"] == 1
    else:
        assert "effective_grading_system_agreement" in result.undefined_metrics
        assert "effective_grading_system_agreement" not in counts
        assert counts["effective_grading_system_coverage"] == 0
    # The raw field observation remains visible even when inheritance resolves it.
    if actual is None and reference == "GRADE":
        assert counts["certainty_grading_system_error_count"] == 1


def test_missing_recommendations_reduce_effective_coverage():
    from benchmarks.recommendations.models_v1_1 import EvaluationCaseV1_1
    from benchmarks.recommendations.scoring_v1_1 import score_v1_1

    data = context_case()
    second = copy.deepcopy(data["golden"]["recommendations"][0])
    second["id"] = "walk2"
    data["golden"]["recommendations"].append(second)
    data["items"].append({"id": "walk2", "section": "1", "title": "Walking 2"})
    annotation = copy.deepcopy(data["annotations"][0])
    annotation["recommendation_id"] = "walk2"
    data["annotations"].append(annotation)
    rows = [copy.deepcopy(data["golden"]["recommendations"][0])]
    result = score_v1_1(EvaluationCaseV1_1.model_validate(data), rows)
    assert result.missing_count == 1
    assert result.metrics["effective_grading_system_agreement"] == 1
    assert result.metrics["effective_grading_system_coverage"] == 0.5
    assert result.ratios["effective_grading_system_coverage"] == (1, 2)


def test_legacy_scores_are_preserved_and_null_context_is_unknown():
    from benchmarks.recommendations.models import EvaluationCase
    from benchmarks.recommendations.scoring import score
    from benchmarks.recommendations.scoring_v1_1 import score_v1_1

    case = EvaluationCase.model_validate(example_case())
    rows = [case.golden.recommendations[0].model_dump(mode="json"), {}]
    old, new = score(case, rows), score_v1_1(case, rows)
    for key, value in old.metrics.items():
        assert new.metrics[key] == value
    assert new.details == old.details
    assert new.metrics["effective_grading_system_unresolved_count"] == 1
    assert new.schema_error_count == 1
    assert score(case, rows).model_dump() == old.model_dump()


def test_new_context_is_pinned_and_draft_is_not_official(tmp_path):
    from benchmarks.recommendations.dataset import load_case

    data, ref = write_case(tmp_path, context_case())
    assert load_case(ref, tmp_path).schema_version == "1.1.0"
    with pytest.raises(ValueError, match="reviewed"):
        load_case(ref, tmp_path, require_reviewed=True)
    data["grading_context"]["rationale"] = "Changed review"
    import json

    (tmp_path / "walking.json").write_text(json.dumps(data))
    with pytest.raises(ValueError, match="case.*digest"):
        load_case(ref, tmp_path)


def adapter_v1_1(tmp_path):
    import json

    from benchmarks.recommendations.extractor_eval import ExtractorAdapter
    from prompt_eval.capture import Capture
    from test_rec_eval_adapter import Provider, setup_adapter

    old, _, _, store = setup_adapter(tmp_path)
    data, ref = write_case(old.case_root, context_case())
    rows = copy.deepcopy(data["golden"]["recommendations"])
    rows[0]["source_cpg"] = "TBD"
    stage = old.stage.model_copy(
        update={
            "evaluator": old.stage.evaluator.model_copy(update={"version": "1.1.0"})
        }
    )
    adapter = ExtractorAdapter(
        stage,
        old.model,
        require_reviewed=False,
        provider_factory=lambda _: Provider(json.dumps({"recommendations": rows})),
    )
    return adapter, ref, Capture(store, stage.name, ref.case_id, 1), old


def test_adapter_v1_1_preserves_raws_and_aggregates_effective_metrics(tmp_path):
    adapter, ref, capture, _ = adapter_v1_1(tmp_path)
    record = adapter.execute(ref, 1, capture)
    assert record.usable and adapter.validate(record)
    assert record.findings["score"]["schema_version"] == "1.1.0"
    assert record.artifacts["raw-rows.json"][0]["source_cpg"] == "TBD"
    assert record.artifacts["normalized-rows.json"][0]["source_cpg"] == "unit-cpg"
    summary = adapter.summarize((record, record))
    assert summary.metrics["effective_grading_system_agreement_count"] == 2
    assert summary.metrics["effective_grading_system_coverage"] == 1
    assert (
        summary.findings["by_cpg"]["unit-cpg"]["metrics"][
            "effective_grading_system_agreement"
        ]
        == 1
    )
    assert (
        summary.findings["macro_ranges"]["effective_grading_system_coverage"]["n"] == 2
    )


def test_legacy_evaluator_rejects_new_case_before_provider_call(tmp_path):
    from prompt_eval.capture import Capture

    _, ref, capture, old = adapter_v1_1(tmp_path)
    old.provider_factory = lambda _: pytest.fail("Provider must not be constructed")
    record = old.execute(ref, 1, Capture(capture.store, old.stage.name, ref.case_id, 1))
    assert not record.usable and record.errors[0].kind == "configuration"
    assert not any("attempt-" in r.name for r in capture.store.refs)


def test_score_version_must_match_adapter_and_summary(tmp_path):
    from benchmarks.recommendations.extractor_eval import group_metrics

    adapter, ref, capture, old = adapter_v1_1(tmp_path)
    record = adapter.execute(ref, 1, capture)
    assert not old.validate(record)
    with pytest.raises(ValueError, match="version"):
        old.summarize((record,))
    from benchmarks.recommendations.models import EvaluationCase
    from benchmarks.recommendations.scoring import score

    case = EvaluationCase.model_validate(example_case())
    strict = score(case, [case.golden.recommendations[0].model_dump(mode="json")])
    legacy = record.model_copy(
        update={
            "metrics": strict.metrics,
            "findings": {**record.findings, "score": strict.model_dump(mode="json")},
        }
    )
    with pytest.raises(ValueError, match="version"):
        group_metrics((record, legacy))


def test_schema_cli_versions_are_explicit(capsys):
    import json

    from benchmarks.recommendations.models import EvaluationCase
    from benchmarks.recommendations.run_benchmark import main

    assert main(["schema", "--model", "case"]) == 0
    assert json.loads(capsys.readouterr().out) == EvaluationCase.model_json_schema()
    for model, expected in (
        ("case", "grading_context"),
        ("score", "effective_system_details"),
    ):
        assert main(["schema", "--model", model, "--version", "1.1.0"]) == 0
        assert expected in json.loads(capsys.readouterr().out)["properties"]


def test_new_transformation_traces_never_serialize_source_or_context(tmp_path):
    import mlflow
    from prompt_eval.capture import Capture
    from prompt_eval.security import Redactor, tracing_session
    from prompt_eval.storage import MlflowStore

    adapter, ref, _, _ = adapter_v1_1(tmp_path)
    uri = f"sqlite:///{tmp_path}/safe.sqlite"
    client = mlflow.MlflowClient(tracking_uri=uri)
    experiment = client.create_experiment(
        "context-privacy", artifact_location=(tmp_path / "traces").as_uri()
    )
    store = MlflowStore(uri, "context-privacy", "unit", Redactor(), official=False)
    with tracing_session(store):
        result = adapter.execute(
            ref, 1, Capture(store, adapter.stage.name, ref.case_id, 1)
        )
    assert result.usable
    spans = [
        s
        for t in client.search_traces(locations=[experiment])
        for s in client.get_trace(t.info.trace_id).data.spans
    ]
    assert any("resolve_grading_system" in s.name for s in spans)
    assert any("model_visible_evidence" in s.name for s in spans)
    serialized = str([s.to_dict() for s in spans])
    assert "minutes/week" not in serialized
    assert "This unit guideline" not in serialized
    assert "Unit-only independently" not in serialized


def failed_execution(record, *, expected=9, known=True):
    from prompt_eval.models import OperationalError

    return record.model_copy(
        update={
            "case_id": "failed",
            "usable": False,
            "expected_count": expected,
            "produced_count": 0,
            "accounted_count": 0,
            "metrics": {},
            "findings": {
                "corpus": "unit",
                "source_cpg": "unit-cpg",
                "expected_count_known": known,
            },
            "errors": (OperationalError(kind="timeout", message="Unit timeout"),),
        }
    )


def test_stage_and_group_coverage_include_failed_expected_recommendations(tmp_path):
    adapter, ref, capture, _ = adapter_v1_1(tmp_path)
    good = adapter.execute(ref, 1, capture)
    failed = failed_execution(good)
    summary = adapter.summarize((good, failed))
    assert summary.metrics["expected_count"] == 10
    assert summary.metrics["effective_grading_system_coverage"] == 0.1
    for dimension, key in (("by_corpus", "unit"), ("by_cpg", "unit-cpg")):
        group = summary.findings[dimension][key]
        assert group["metrics"]["effective_grading_system_coverage"] == 0.1
        assert group["case_count"] == 2
    assert summary.metrics["type_exactness"] == 1  # legacy denominator retained


def test_unknown_expected_count_makes_total_coverage_undefined(tmp_path):
    adapter, ref, capture, _ = adapter_v1_1(tmp_path)
    good = adapter.execute(ref, 1, capture)
    unknown = failed_execution(good, expected=0, known=False)
    summary = adapter.summarize((good, unknown))
    assert "effective_grading_system_coverage" not in summary.metrics
    assert summary.metrics["effective_grading_system_unknown_expected_case_count"] == 1
    assert summary.metrics["effective_grading_system_known_expected_coverage"] == 1


def test_real_timeout_retains_group_and_expected_count_context(tmp_path):
    from test_rec_eval_adapter import Provider

    adapter, ref, capture, _ = adapter_v1_1(tmp_path)
    adapter.provider_factory = lambda _: Provider(TimeoutError("unit timeout"))
    result = adapter.execute(ref, 1, capture)
    assert not result.usable and result.findings["expected_count_known"] is True
    summary = adapter.summarize((result,))
    assert summary.metrics["effective_grading_system_coverage"] == 0
    assert summary.findings["by_cpg"]["unit-cpg"]["case_count"] == 1


def test_relabeling_a_legacy_score_cannot_bypass_version_validation(tmp_path):
    from benchmarks.recommendations.models import EvaluationCase
    from benchmarks.recommendations.scoring import score

    adapter, ref, capture, _ = adapter_v1_1(tmp_path)
    record = adapter.execute(ref, 1, capture)
    case = EvaluationCase.model_validate(example_case())
    legacy = score(case, [case.golden.recommendations[0].model_dump(mode="json")])
    invalid = record.model_copy(
        update={
            "metrics": legacy.metrics,
            "findings": {
                **record.findings,
                "score": {
                    **legacy.model_dump(mode="json"),
                    "schema_version": "1.1.0",
                    "effective_system_details": [],
                },
            },
        }
    )
    assert not adapter.validate(invalid)


def test_effective_partition_cannot_disagree_with_pair_results(tmp_path):
    adapter, ref, capture, _ = adapter_v1_1(tmp_path)
    record = adapter.execute(ref, 1, capture)
    findings = copy.deepcopy(record.findings)
    metrics = dict(record.metrics)
    metrics["effective_grading_system_agreement_count"] = 0
    findings["score"]["metrics"] = metrics
    invalid = record.model_copy(update={"findings": findings, "metrics": metrics})
    assert not adapter.validate(invalid)
