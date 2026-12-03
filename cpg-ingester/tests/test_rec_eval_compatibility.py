"""Compatibility at the thin command and persisted evidence boundaries."""

import json

import pytest

pytest.importorskip("prompt_eval")

from benchmarks.recommendations import experiment
from benchmarks.recommendations.models import EvaluationCase
from benchmarks.recommendations.scoring import score
from benchmarks.recommendations.versions import parse_score
from prompt_eval.models import ModelSpec
from prompt_eval.security import Redactor
from prompt_eval.storage import LocalStore
from rec_eval_fixtures import example_case, write_case
from test_rec_eval_adapter import Provider
from test_rec_eval_conventions import context_case


@pytest.mark.parametrize("version", ["1.0.0", "1.1.0"])
def test_thin_run_roundtrips_complete_typed_scores(tmp_path, monkeypatch, version):
    data = context_case() if version == "1.1.0" else example_case()
    data["derivation_status"] = "reviewed"
    data, ref = write_case(tmp_path / "cases", data)
    manifest = tmp_path / "dataset.json"
    manifest.write_text(
        json.dumps(
            {
                "version": data["dataset_version"],
                "case_root": "cases",
                "cases": [ref.model_dump(mode="json")],
            }
        )
    )
    prompt = tmp_path / "prompt.txt"
    prompt.write_text("Unit-only replacement prompt")
    model = tmp_path / "model.json"
    model.write_text(
        ModelSpec(
            provider="test",
            endpoint="https://example.invalid",
            model="offline",
            service_tier="default",
            inference_parameters={},
        ).model_dump_json()
    )
    reply = json.dumps({"recommendations": data["golden"]["recommendations"]})
    monkeypatch.setattr(
        "benchmarks.recommendations.extractor_eval.make_provider",
        lambda *_: Provider(reply),
    )
    output = tmp_path / "runs"
    assert (
        experiment.main(
            [
                "run",
                "--dataset",
                str(manifest),
                "--prompt",
                str(prompt),
                "--model-config",
                str(model),
                "--source-revision",
                "a" * 40,
                "--output",
                str(output),
                "--evaluator-version",
                version,
            ]
        )
        == 0
    )
    (run,) = output.iterdir()
    configuration = json.loads((run / "configuration.json").read_bytes())
    assert configuration["evaluator_version"] == version
    (record_path,) = run.glob("stages/*/repetition-*/cases/*/record.json")
    record = json.loads(record_path.read_bytes())
    saved = parse_score(record["findings"]["score"])
    replayed = experiment.replay_case(
        ref,
        tmp_path / "cases",
        record["artifacts"]["raw-rows.json"],
        evaluator_version=version,
    )
    assert saved == replayed
    assert saved.details[0].token_f1 == 1
    results = json.loads((run / "results.json").read_bytes())
    assert results["metrics"]["recommendation_recall"] == 1
    if version == "1.1.0":
        assert results["metrics"]["effective_grading_system_coverage"] == 1


@pytest.mark.parametrize(
    "split,version", [("validity-only", "1.1.0"), ("tuning", "1.0.0")]
)
def test_incompatible_or_excluded_inputs_fail_before_prompt_or_model_io(
    tmp_path, split, version
):
    data = context_case()
    data.update(derivation_status="reviewed", split=split)
    data, ref = write_case(tmp_path / "cases", data)
    manifest = tmp_path / "dataset.json"
    manifest.write_text(
        json.dumps(
            {
                "version": data["dataset_version"],
                "case_root": "cases",
                "cases": [ref.model_dump(mode="json")],
            }
        )
    )
    with pytest.raises(ValueError, match="Validity-only|requires evaluator"):
        experiment.main(
            [
                "run",
                "--dataset",
                str(manifest),
                "--prompt",
                "absent",
                "--model-config",
                "absent",
                "--source-revision",
                "a" * 40,
                "--output",
                str(tmp_path / "out"),
                "--evaluator-version",
                version,
            ]
        )
    assert not (tmp_path / "out").exists()


def test_score_artifact_roundtrip_keeps_only_trusted_numeric_ratios(tmp_path):
    case = EvaluationCase.model_validate(example_case())
    expected = score(
        case, [r.model_dump(mode="json") for r in case.golden.recommendations]
    )
    store = LocalStore(tmp_path, "roundtrip", Redactor())
    ref = store.put("score.json", expected)
    assert parse_score(json.loads(store.read(ref))) == expected
    cleaned = Redactor().clean(
        {
            "token_f1": "a-secret",
            "token_precision": 2,
            "token_recall": True,
            "access_token": 0.5,
        }
    )
    assert set(cleaned.values()) == {"[REDACTED]"}
