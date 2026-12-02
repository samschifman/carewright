"""Restore the frozen recommendation corpus and replay archived outputs offline."""

import argparse
import ast
import base64
import hashlib
import io
import json
import math
import tarfile
from pathlib import Path
from tempfile import TemporaryDirectory

from prompt_eval.models import (
    CaseRef,
    CaseResult,
    ModelSpec,
    OperationalError,
    StageConfig,
)
from prompt_eval.security import canonical_bytes, digest, traced

from .dataset import load_case
from .experiment import replay_case
from .extractor_eval import ExtractorAdapter

CORPORA = Path(__file__).parent / "corpora"
MANIFEST = CORPORA / "real-cpg-v0.10.0.json"
ARTIFACTS = CORPORA / "real-cpg-v0.10.0-artifacts.json"
PAIR_FIELDS = {"token_precision", "token_recall", "token_f1"}


@traced
def read_json(path):
    return json.loads(path.read_bytes())


@traced
def prompt_templates(raw):
    """Read literal snapshot strings without executing archived Python."""
    return {
        node.targets[0].id: ast.literal_eval(node.value)
        for node in ast.parse(raw).body
        if isinstance(node, ast.Assign)
        and len(node.targets) == 1
        and isinstance(node.targets[0], ast.Name)
        and node.targets[0].id in ("REC_EXTRACTOR_SYSTEM", "REC_EXTRACTOR_USER")
    }


@traced
def restore(manifest_path, artifact_path, output, archive):
    """Select pinned regular members; never extract arbitrary archive paths."""
    manifest, descriptor = read_json(manifest_path), read_json(artifact_path)
    if hashlib.sha256(archive).hexdigest() != descriptor["archive_sha256"]:
        raise ValueError("Frozen archive checksum mismatch")
    if output.exists():
        raise ValueError("Refuse to overwrite an existing corpus directory")
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix="rec-corpus-", dir=output.parent) as tmp:
        stage = Path(tmp)
        stage.chmod(0o700)
        with tarfile.open(fileobj=io.BytesIO(archive), mode="r:gz") as saved:
            if len(saved.getmembers()) != descriptor["archive_members"]:
                raise ValueError("Frozen archive member count differs")
            destinations = set()
            for entry in descriptor["files"]:
                target = stage / entry["destination"]
                if (
                    not target.resolve().is_relative_to(stage.resolve())
                    or entry["destination"] in destinations
                ):
                    raise ValueError("Unsafe or duplicate corpus destination")
                destinations.add(entry["destination"])
                member = saved.getmember(entry["source"])
                if not member.isfile():
                    raise ValueError("Corpus members must be regular files")
                raw = saved.extractfile(member).read()
                if hashlib.sha256(raw).hexdigest() != entry["sha256"]:
                    raise ValueError("Frozen corpus member checksum mismatch")
                target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
                with target.open("xb") as handle:
                    handle.write(raw)
                target.chmod(0o600)
        for value in manifest["cases"] + manifest["excluded_cases"]:
            case = load_case(
                CaseRef.model_validate(value), stage / "cases", require_reviewed=True
            )
            if case.dataset_version != manifest["version"]:
                raise ValueError("Restored case dataset version differs")
        for arm in ("upstream", "v23"):
            templates = prompt_templates(
                (stage / f"historical/{arm}-prompt.py").read_text()
            )
            actual = digest(
                {
                    "system": hashlib.sha256(
                        templates["REC_EXTRACTOR_SYSTEM"].encode()
                    ).hexdigest(),
                    "user_template": hashlib.sha256(
                        templates["REC_EXTRACTOR_USER"].encode()
                    ).hexdigest(),
                }
            )
            if actual != descriptor["prompts"][arm]["digest"]:
                raise ValueError("Archived prompt differs from its frozen identity")
            (stage / "prompts").mkdir(exist_ok=True, mode=0o700)
            target = stage / f"prompts/{arm}-system.txt"
            target.write_bytes(templates["REC_EXTRACTOR_SYSTEM"].encode())
            target.chmod(0o600)
        for name, value in (
            ("dataset.json", manifest),
            ("artifact-index.json", descriptor),
        ):
            target = stage / name
            target.write_bytes(canonical_bytes(value) + b"\n")
            target.chmod(0o600)
        # TemporaryDirectory removes its container after the verified child is moved.
        stage.rename(output)
    return {
        "status": "restored",
        "dataset_version": manifest["version"],
        "manifest_digest": digest(manifest),
        "historical_dataset": manifest["historical_dataset"],
        "scored_cases": len(manifest["cases"]),
        "excluded_cases": len(manifest["excluded_cases"]),
        "model_calls": 0,
    }


@traced
def prepare(manifest_path, artifact_path, output, archive_path=None):
    descriptor = read_json(artifact_path)
    if archive_path is not None:
        return restore(manifest_path, artifact_path, output, archive_path.read_bytes())
    from mlflow.artifacts import download_artifacts

    with TemporaryDirectory(prefix="rec-corpus-download-") as tmp:
        envelope = read_json(
            Path(
                download_artifacts(
                    artifact_uri=descriptor["artifact_uri"], dst_path=tmp
                )
            )
        )
        if envelope["sha256"] != descriptor["archive_sha256"]:
            raise ValueError("Downloaded archive identity differs")
        archive = base64.b64decode("".join(envelope["chunks"]), validate=True)
        return restore(manifest_path, artifact_path, output, archive)


@traced
def differences(expected, actual, path=()):
    """Compare retained fields; explicitly account for unrecoverable old ratios."""
    if expected == "[REDACTED]" and path and path[-1] in PAIR_FIELDS:
        return [], 1
    if isinstance(expected, dict) and isinstance(actual, dict):
        if expected.keys() != actual.keys():
            return [".".join(map(str, path)) + ":keys"], 0
        pairs = [
            differences(expected[key], actual[key], (*path, key)) for key in expected
        ]
    elif isinstance(expected, list) and isinstance(actual, list):
        if len(expected) != len(actual):
            return [".".join(map(str, path)) + ":length"], 0
        pairs = [
            differences(a, b, (*path, i))
            for i, (a, b) in enumerate(zip(expected, actual))
        ]
    else:
        same = (
            math.isclose(expected, actual, rel_tol=1e-12, abs_tol=1e-12)
            if type(expected) in (int, float) and type(actual) in (int, float)
            else expected == actual
        )
        return ([] if same else [".".join(map(str, path))]), 0
    return [item for values, _ in pairs for item in values], sum(
        count for _, count in pairs
    )


@traced
def verify_replay(root):
    manifest = read_json(root / "dataset.json")
    descriptor = read_json(ARTIFACTS)
    if digest(read_json(root / "artifact-index.json")) != digest(descriptor):
        raise ValueError("Prepared artifact index differs from the published corpus")
    if digest(manifest) != digest(read_json(MANIFEST)):
        raise ValueError("Execution manifest differs from the published corpus")
    for entry in descriptor["files"]:
        if (
            hashlib.sha256((root / entry["destination"]).read_bytes()).hexdigest()
            != entry["sha256"]
        ):
            raise ValueError("Prepared corpus member changed")
    refs = {
        value["case_id"]: CaseRef.model_validate(value) for value in manifest["cases"]
    }
    report = {
        "dataset_version": manifest["version"],
        "manifest_digest": digest(manifest),
        "historical_dataset": manifest["historical_dataset"],
        "evaluator_version": "1.1.0",
        "historical_evaluator": descriptor["historical_evaluator"],
        "replay_source_sha256": {
            name: hashlib.sha256(
                (Path(__file__).parent / name).read_bytes()
            ).hexdigest()
            for name in (
                "corpus.py",
                "dataset.py",
                "experiment.py",
                "extractor_eval.py",
                "matching.py",
                "models.py",
                "models_v1_1.py",
                "scoring.py",
                "scoring_v1_1.py",
                "text.py",
                "versions.py",
            )
        },
        "fresh_validation": False,
        "model_calls": 0,
        "arms": {},
    }
    for arm in ("upstream", "v23"):
        historical = read_json(root / f"historical/{arm}-summary.json")
        rows = read_json(root / f"historical/{arm}-outputs.json")
        config = historical["config"]
        adapter = ExtractorAdapter(
            StageConfig.model_validate(config["stages"][0]),
            ModelSpec.model_validate(config["model"]),
            require_reviewed=True,
        )
        records, mismatches, reconstructed, seen = [], [], 0, set()
        repetitions = []
        for row in rows:
            identity = (row["case_id"], row["repetition"])
            if identity in seen or row["case_id"] not in refs or not row["usable"]:
                raise ValueError(
                    "Unexpected, repeated or unusable historical execution"
                )
            seen.add(identity)
            ref = refs[row["case_id"]]
            case = load_case(ref, root / "cases", require_reviewed=True)
            result = replay_case(
                ref, root / "cases", row["raw_rows"], evaluator_version="1.1.0"
            )
            delta, count = differences(row["score"], result.model_dump(mode="json"))
            mismatches.extend(
                {
                    "case_id": ref.case_id,
                    "repetition": row["repetition"],
                    "field": field,
                }
                for field in delta
            )
            reconstructed += count
            repetitions.append(row["repetition"])
            records.append(
                CaseResult(
                    case_id=ref.case_id,
                    expected_count=result.expected_count,
                    produced_count=result.produced_count,
                    accounted_count=result.accounted_count,
                    metrics=result.metrics,
                    findings={
                        "corpus": ref.corpus,
                        "source_cpg": case.source_cpg,
                        "score": result.model_dump(mode="json"),
                    },
                    errors=tuple(
                        OperationalError(
                            kind=kind, message="Archived error classification retained"
                        )
                        for kind in row["error_kinds"]
                    ),
                )
            )
        expected = {
            (case_id, repetition)
            for case_id in refs
            for repetition in range(1, config["repetitions"] + 1)
        }
        if seen != expected:
            raise ValueError("Historical executions do not cover the frozen selection")
        summary = adapter.summarize(records)
        aggregate_delta, _ = differences(historical["metrics"], summary.metrics)
        stage = read_json(root / f"historical/{arm}-stage.json")["aggregate"]
        group_delta, _ = differences(stage["findings"], summary.findings)
        repetition_delta = []
        for repetition in range(1, config["repetitions"] + 1):
            previous = read_json(
                root / f"historical/{arm}-repetition-{repetition}.json"
            )["summary"]
            current = adapter.summarize(
                [
                    record
                    for record, rep in zip(records, repetitions)
                    if rep == repetition
                ]
            )
            delta, _ = differences(previous, current.model_dump(mode="json"))
            repetition_delta.extend(f"{repetition}:{field}" for field in delta)
        report["arms"][arm] = {
            "executions": len(rows),
            "expected_recommendations": sum(
                record.expected_count for record in records
            ),
            "retained_score_differences": mismatches,
            "aggregate_differences": aggregate_delta,
            "group_differences": group_delta,
            "repetition_differences": repetition_delta,
            "reconstructed_pair_values": reconstructed,
            "metrics": summary.metrics,
        }
    report["status"] = (
        "parity"
        if all(
            not arm["retained_score_differences"]
            and not arm["aggregate_differences"]
            and not arm["group_differences"]
            and not arm["repetition_differences"]
            for arm in report["arms"].values()
        )
        else "differences"
    )
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    restore_command = commands.add_parser("prepare")
    restore_command.add_argument("--output", type=Path, required=True)
    restore_command.add_argument(
        "--archive",
        type=Path,
        help="Verified local .tar.gz copy, for offline restoration",
    )
    replay_command = commands.add_parser("verify-replay")
    replay_command.add_argument("root", type=Path)
    args = parser.parse_args(argv)
    if args.command == "prepare":
        result = prepare(MANIFEST, ARTIFACTS, args.output.resolve(), args.archive)
    else:
        result = verify_replay(args.root.resolve())
    print(json.dumps(result, sort_keys=True))
    return 0 if result["status"] in ("restored", "parity") else 1


if __name__ == "__main__":
    raise SystemExit(main())
