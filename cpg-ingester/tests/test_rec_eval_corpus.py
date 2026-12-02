"""Synthetic restoration checks; real corpus bytes remain private."""

import hashlib
import io
import json
import tarfile

import pytest

pytest.importorskip("prompt_eval")

from benchmarks.recommendations import corpus
from prompt_eval.security import canonical_bytes, digest
from rec_eval_fixtures import case_ref
from test_rec_eval_conventions import context_case


def synthetic_package(tmp_path, *, reviewed=True):
    case = context_case()
    case["derivation_status"] = "reviewed" if reviewed else "draft"
    ref = case_ref(case)
    manifest = {
        "version": case["dataset_version"],
        "case_root": "cases",
        "cases": [ref.model_dump(mode="json")],
        "excluded_cases": [],
        "historical_dataset": {"version": case["dataset_version"], "digest": "a" * 64},
    }
    snapshot = (
        b"REC_EXTRACTOR_SYSTEM = 'Unit prompt'\nREC_EXTRACTOR_USER = 'Unit user'\n"
    )
    prompt_digest = digest(
        {
            "system": hashlib.sha256(b"Unit prompt").hexdigest(),
            "user_template": hashlib.sha256(b"Unit user").hexdigest(),
        }
    )
    files = {
        "cases/walking.json": canonical_bytes(case),
        "snapshots/upstream.py": snapshot,
        "snapshots/v23.py": snapshot,
    }
    archive = io.BytesIO()
    with tarfile.open(fileobj=archive, mode="w:gz") as saved:
        for name, raw in files.items():
            member = tarfile.TarInfo(name)
            member.size = len(raw)
            saved.addfile(member, io.BytesIO(raw))
    raw = archive.getvalue()
    descriptor = {
        "archive_sha256": hashlib.sha256(raw).hexdigest(),
        "archive_members": len(files),
        "files": [
            {
                "source": name,
                "destination": name.replace("snapshots/", "historical/").replace(
                    ".py", "-prompt.py"
                ),
                "sha256": hashlib.sha256(data).hexdigest(),
            }
            for name, data in files.items()
        ],
        "prompts": {arm: {"digest": prompt_digest} for arm in ("upstream", "v23")},
    }
    manifest_path, descriptor_path = (
        tmp_path / "manifest.json",
        tmp_path / "artifacts.json",
    )
    manifest_path.write_bytes(canonical_bytes(manifest))
    descriptor_path.write_bytes(canonical_bytes(descriptor))
    return manifest_path, descriptor_path, raw


def test_restore_exact_cases_and_prompts_without_executing_archived_code(tmp_path):
    manifest, descriptor, archive = synthetic_package(tmp_path)
    output = tmp_path / "corpus"
    result = corpus.restore(manifest, descriptor, output, archive)
    assert result["model_calls"] == 0
    assert result["scored_cases"] == 1
    assert (output / "prompts/v23-system.txt").read_text() == "Unit prompt"
    assert (
        json.loads((output / "cases/walking.json").read_bytes())["grading_context"][
            "declared_system"
        ]
        == "GRADE"
    )
    assert (output / "cases/walking.json").stat().st_mode & 0o777 == 0o600
    with pytest.raises(ValueError, match="overwrite"):
        corpus.restore(manifest, descriptor, output, archive)


@pytest.mark.parametrize("mutation", ["archive", "member", "escape", "prompt"])
def test_restore_fails_closed_before_publishing_partial_corpus(tmp_path, mutation):
    manifest, descriptor, archive = synthetic_package(tmp_path)
    data = json.loads(descriptor.read_bytes())
    if mutation == "archive":
        archive += b"corruption"
    elif mutation == "member":
        data["files"][0]["sha256"] = "0" * 64
    elif mutation == "escape":
        data["files"][0]["destination"] = "../outside.json"
    else:
        data["prompts"]["v23"]["digest"] = "0" * 64
    descriptor.write_bytes(canonical_bytes(data))
    with pytest.raises(ValueError):
        corpus.restore(manifest, descriptor, tmp_path / "corpus", archive)
    assert not (tmp_path / "corpus").exists()
    assert not (tmp_path / "outside.json").exists()


def test_restoration_does_not_turn_draft_goldens_into_reviewed_cases(tmp_path):
    manifest, descriptor, archive = synthetic_package(tmp_path, reviewed=False)
    with pytest.raises(ValueError, match="reviewed"):
        corpus.restore(manifest, descriptor, tmp_path / "corpus", archive)
    assert not (tmp_path / "corpus").exists()


def test_prompt_snapshot_is_parsed_without_executing_imports_or_calls():
    raw = "raise RuntimeError('must not execute')\nREC_EXTRACTOR_SYSTEM = 'Unit'\n"
    assert corpus.prompt_templates(raw) == {"REC_EXTRACTOR_SYSTEM": "Unit"}
    with pytest.raises(ValueError):
        corpus.prompt_templates("REC_EXTRACTOR_SYSTEM = print('must not execute')")


def test_replay_comparison_distinguishes_reconstruction_from_disagreement():
    previous = {
        "details": [{"token_f1": "[REDACTED]"}],
        "metrics": {"recommendation_recall": 1},
    }
    current = {"details": [{"token_f1": 0.5}], "metrics": {"recommendation_recall": 1}}
    assert corpus.differences(previous, current) == ([], 1)
    current["metrics"]["recommendation_recall"] = 0
    assert corpus.differences(previous, current) == (
        ["metrics.recommendation_recall"],
        1,
    )
    assert corpus.differences({"other": "[REDACTED]"}, {"other": 1}) == (["other"], 0)


def test_published_selection_and_artifact_index_are_consistent():
    manifest = corpus.read_json(corpus.MANIFEST)
    artifacts = corpus.read_json(corpus.ARTIFACTS)
    assert len(manifest["cases"]) == 13
    assert len(manifest["excluded_cases"]) == 1
    assert manifest["scored_recommendations"] == 38
    assert all(ref["split"] == "tuning" for ref in manifest["cases"])
    assert all(ref["split"] == "validity-only" for ref in manifest["excluded_cases"])
    refs = manifest["cases"] + manifest["excluded_cases"]
    assert len({ref["case_id"] for ref in refs}) == 14
    files = {entry["destination"] for entry in artifacts["files"]}
    assert {"cases/" + ref["case_id"] + ".json" for ref in refs} <= files
