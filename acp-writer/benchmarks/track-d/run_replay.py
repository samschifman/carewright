"""Build the shared-runner config for the saved writer case."""

import argparse
import json
from pathlib import Path
import subprocess

from prompt_eval.security import digest
from replay import HERE, read_case


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("checkout", type=Path)
    args = parser.parse_args()
    checkout = args.checkout.resolve()
    case = read_case()
    revision = subprocess.check_output(
        ["git", "-C", str(checkout), "rev-parse", "HEAD"], text=True
    ).strip()
    if revision != case["revision"]:
        parser.error(f"checkout must be at {case['revision']}")
    pins = {key: source["sha256"] for key, source in case["sources"].items()}
    config = {
        "experiment_id": case["case_id"],
        "source_revision": revision,
        "dataset": {"version": "provisional-replay-v1", "digest": digest(case)},
        "production_behavior": {"version": "scripted-composer-replay", "digest": digest(pins)},
        "model": {
            "provider": "offline", "model": "scripted-response",
            "endpoint": "https://example.invalid", "service_tier": "none",
            "inference_parameters": {},
        },
        "repetitions": 1,
        "variant": "development",
        "cases": [{
            "case_id": case["case_id"], "corpus": "synthetic", "split": "tuning",
            "source_digests": pins,
        }],
        "stages": [{
            "name": "writer-replay",
            "configuration": {"version": "v1", "digest": digest(case)},
            "evaluator": {
                "version": "writer-replay-v1",
                "digest": digest((HERE / "replay.py").read_text()),
            },
            "prompt": {"version": "production-composer", "digest": digest(
                (checkout / "acp-writer/src/acp_writer/prompts/plan_composer.py").read_text()
            )},
            "parameters": {"evidence_root": str(checkout)},
        }],
    }
    print(json.dumps(config, indent=2))


if __name__ == "__main__":
    main()
