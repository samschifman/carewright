"""Offline fixed-DMN replay against a locally launched decision service."""
import json
import subprocess
from dataclasses import asdict
from hashlib import sha256
from pathlib import Path

import mlflow
import yaml

from compile_check import compile_check, validate_check
from cpg_ingester.validators.dmn_schema import validate_dmn_schema
from cpg_ingester.validators.dmn_syntax import validate_dmn

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
PIN = "1fc50fc548466ed8e2f0363790c9861c425cf162"


@mlflow.trace
def replay():
    subprocess.run(
        ["git", "diff", "--exit-code", PIN, "--", "compile_check.py",
         "../../../src/cpg_ingester/validators", "../../../../acp-writer/decision-service"],
        cwd=HERE, check=True,
    )
    hashes = {}
    report = dict(evaluator=PIN, engine_source=PIN, sha256=hashes, models=[])
    files = [HERE / x for x in ("track-d/corpus.yaml", "corpus.yaml")]
    for path in [*files, Path(__file__).resolve(), HERE / "compile_check.py"]:
        hashes[str(path.relative_to(ROOT))] = sha256(path.read_bytes()).hexdigest()
    scoped, full = [yaml.safe_load(p.read_text())["corpora"] for p in files]
    scoped.update({key: full[key] for key in ("ng136", "ng3")})
    seen = set()
    for key, corpus in scoped.items():
        source = ROOT / corpus["source_cpg"]
        hashes[corpus["source_cpg"]] = sha256(source.read_bytes()).hexdigest()
        for dec in corpus["decisions"]:
            model = ROOT / dec["golden"]
            hashes[dec["golden"]] = sha256(model.read_bytes()).hexdigest()
            xml = model.read_text()
            schema = validate_dmn_schema(xml)
            errors, warnings = validate_dmn(xml)
            validation = validate_check(xml)
            cases = []
            report["models"].append(dict(corpus=key, id=dec["id"], schema_errors=schema,
                                         lint_errors=errors, lint_warnings=warnings,
                                         validation=asdict(validation), cases=cases))
            for case in dec["representative_inputs"]:
                if case["case_id"] in seen:
                    raise ValueError("Duplicate case")
                seen.add(case["case_id"])
                run = compile_check(xml, case["inputs"]) if validation.compiled else None
                value = (run.outputs or {}).get(dec["name"]) if run else None
                actual = value if isinstance(value, dict) else {dec["outputs"][0]["name"]: value}
                cases.append(dict(**case, raw=asdict(run) if run else None, normalized=actual,
                                  match=bool(run and run.http_status == 200 and actual == case["expect"])))
    (HERE / "golden-results.json").write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n")
    for m in report["models"]:
        print(m["id"], m["schema_errors"], m["lint_errors"], m["validation"]["status"],
              sum(c["match"] for c in m["cases"]), "/", len(m["cases"]))
    return len(seen) == 29 and all(
        not m["schema_errors"] and not m["lint_errors"] and m["validation"]["status"] == "COMPILE_OK"
        and all(c["match"] for c in m["cases"]) for m in report["models"]
    )


if __name__ == "__main__":
    mlflow.tracing.disable()
    raise SystemExit(0 if replay() else 1)
