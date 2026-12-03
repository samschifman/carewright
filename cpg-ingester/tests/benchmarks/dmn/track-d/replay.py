"""Replay Track D golden inputs against fixed ATP III DMN via the benchmark engine checks."""

import argparse
from dataclasses import asdict
from hashlib import sha256
from pathlib import Path
import subprocess

import mlflow
import yaml

from compile_check import compile_check, validate_check
from cpg_ingester.validators.dmn_schema import validate_dmn_schema
from cpg_ingester.validators.dmn_syntax import validate_dmn
from prompt_eval.models import CaseRef
from prompt_eval.security import Redactor, digest
from prompt_eval.storage import LocalStore

REVISION = "694e8c15384ca0ea4ae9099f0e2a857eb56d389c"
SOURCE_DIGEST = "911864237641cb3bbf8abf2a0bf17a1830b7677fe320e6d2f8002865ee8d6999"
MODEL_DIGESTS = {
    "total-cholesterol-classification": "208f42ccced147b89844c0e75a43e3aeb86b5a2b16db49f68f309c9b3e4b5dd6",
    "hdl-cholesterol-classification": "82712f65c7b9541693a9a3a23a854236e618b5ef21b79ab0be1ba24849eea52c",
}


@mlflow.trace
def read_pinned(path, expected_digest):
    data = path.read_bytes()
    if sha256(data).hexdigest() != expected_digest:
        raise ValueError(f"Digest mismatch for {path}")
    return data.decode("utf-8")


@mlflow.trace
def replay(root, corpus):
    source = read_pinned(root / corpus["source_cpg"], SOURCE_DIGEST).splitlines()
    results = []
    for decision in corpus["decisions"]:
        model_digest = MODEL_DIGESTS[decision["id"]]
        xml = read_pinned(root / decision["golden"], model_digest)
        schema_errors = validate_dmn_schema(xml)
        lint_errors, lint_warnings = validate_dmn(xml)
        compilation = validate_check(xml)
        rows = []
        for case in decision["representative_inputs"]:
            ref = CaseRef(
                case_id=case["case_id"],
                corpus="atp_iii",
                split="tuning",
                source_digests={"source": SOURCE_DIGEST, "dmn": model_digest, "case": digest(case)},
            )
            execution = compile_check(xml, case["inputs"]) if compilation.compiled else None
            raw = execution.outputs if execution else None
            value = raw.get(decision["name"]) if raw is not None else None
            # KIE emits the result of a one-column table directly under the decision name.
            actual = value if isinstance(value, dict) else {"Category": value}
            match = bool(execution and execution.http_status == 200 and actual == case["expect"])
            rows.append({
                "case": ref.model_dump(mode="json"),
                "inputs": case["inputs"],
                "unit": "mg/dL",
                "source_passage": source[case["source_line"] - 1],
                "rationale": case["rationale"],
                "expected": case["expect"],
                "execution": asdict(execution) if execution else None,
                "actual": actual if raw is not None else None,
                "match": match,
            })
        results.append({
            "decision": decision["id"],
            "schema_errors": schema_errors,
            "lint_errors": lint_errors,
            "lint_warnings": lint_warnings,
            "compilation": asdict(compilation),
            "cases_matched": sum(row["match"] for row in rows),
            "cases_total": len(rows),
            "cases": rows,
        })
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("worktree", type=Path)
    parser.add_argument("report_root", type=Path)
    parser.add_argument("run_id")
    args = parser.parse_args()
    head = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=args.worktree, text=True).strip()
    if head != REVISION:
        parser.error(f"Expected pinned evaluator revision {REVISION}, got {head}")
    manifest = Path(__file__).with_name("corpus.yaml")
    corpus = yaml.safe_load(manifest.read_text())["corpora"]["atp_iii"]
    results = replay(args.worktree / "cpg-ingester", corpus)
    store = LocalStore(args.report_root, args.run_id, Redactor())
    store.put("metadata.json", {
        "evaluator_revision": head,
        "dataset_digest": sha256(manifest.read_bytes()).hexdigest(),
        "replay_digest": sha256(Path(__file__).read_bytes()).hexdigest(),
        "inference_calls": 0,
    })
    store.put("results.json", {"decisions": results})
    store.put("checksums.json", {ref.name: ref.sha256 for ref in store.refs})
    print(store.path)
    return int(any(
        result["schema_errors"] or result["lint_errors"]
        or result["compilation"]["status"] != "COMPILE_OK"
        or result["cases_matched"] != result["cases_total"]
        for result in results
    ))


if __name__ == "__main__":
    raise SystemExit(main())
