# Real-CPG recommendation benchmark

Dataset **0.10.0** contains 14 source-reviewed sections / 42 reference
recommendations from five real CPGs. The scored selection is **13 sections /
38 recommendations**. One validity-only section / four references remains
excluded because its interpretation was unresolved. Three repetitions give
39 executions / 114 expected recommendations per prompt, not 39 independent
clinical cases.

The documents are NICE NG136 hypertension, NG203 chronic kidney disease, NG238
cardiovascular/lipids, VA/DoD diabetes, and VA/DoD low back pain. Every scored
case was exposed during the historical tuning effort. This is a regression and
comparison set, not fresh unseen validation, a representative clinical sample,
or clinician-approved ground truth. The reviewed references were approved as
engineering evaluation references; no clinical signoff is claimed.

## Files and identities

- [Execution manifest](corpora/real-cpg-v0.10.0.json): scored CaseRefs and a
  separate excluded inventory, with source/golden/case hashes and review identity.
- [Artifact index](corpora/real-cpg-v0.10.0-artifacts.json): exact private bundle,
  archive hash, selected member hashes, original evaluator/runtime and prompt pins.
- [Source provenance](corpora/real-cpg-v0.10.0-provenance.json): publisher URLs,
  historical PDF hashes and each case's original transformation identity. The five
  source entries are also pinned in the existing [runtime download inventory](../parsing/real-cpgs.manifest.yaml).
- [Annotation conventions](CONVENTIONS.md) and
  [clinical-context supplement](CONTEXT-CONVENTIONS-1.0.0.md): what the reviewed
  labels mean and which diagnostics require source adjudication.
- [Replay verification](corpora/real-cpg-v0.10.0-replay.json): machine-readable
  migration evidence; original results and review findings remain unchanged.

Historical dataset identity is
`566ebdaeb17e090c60f084d7d8864c9660adcdc4b27d03dcd291d09421ffd584`.
The portable execution manifest has its own digest because it selects scored
cases and uses relative paths. That wrapper does not change the approved cases,
references, dataset version or exposure history. The original private manifest,
source review, approval and all original scores remain in the frozen bundle.

Case/score schema and evaluator are **1.1.0**; annotation and clinical-context
conventions are separately pinned at **1.0.0**. These evaluation schemas are
independent of RecommendationBundle contract versions. The archived goldens
retain contract 1.0 bytes. Current evaluator code has a new code digest; the
replay report pins its sources and the original evaluator identity separately.

Cases use bounded unchanged Docling Markdown excerpts, curated assigned items,
and supplied governing context. This measures extraction from selected inputs,
not whole-document recommendation discovery, parsing quality or the production
section selector. Exact document/transformation hashes are retained. Re-parsing
updated PDFs or redrafting references would not recreate these frozen inputs.

## Restore without generation

Use the benchmark environment from [README.md](README.md). Commands below run
from the repository root:

```sh
export PYTHONPATH=cpg-ingester/tests:cpg-ingester/src:shared/src:shared/prompt-eval/src
export MLFLOW_DISABLE_AGENT_HINT=1
python -m benchmarks.recommendations.corpus prepare \
  --output working/rec-eval/real-cpg-v0.10.0
```

The default source is the exact `runs:/` artifact in the index. Configure MLflow
as described in [the shared guide](../../../../docs/prompt-evaluation.md), using
workspace `ksulayma-cpg-to-acp`, the artifact owner's workspace. Reading requires
access to that workspace. Authentication and credentials remain in environment
variables; the command neither obtains cluster credentials nor calls a model.
The owner-authenticated round trip was verified on 2026-12-02; this is not proof
that every teammate already has the necessary workspace permissions.

For an off-cluster copy of the original verified archive:

```sh
python -m benchmarks.recommendations.corpus prepare \
  --archive /secure/path/recommendations-v010-compact-v23-comparison-20261119.tar.gz \
  --output working/rec-eval/real-cpg-v0.10.0
```

The archive must match SHA256
`9bbfd03937b1e519cb0a63d1a1af62d872f93e8655fadbfb702ec528ca406ebb`.
Both paths verify that identity and selected member hashes before publishing the
prepared directory. Only selected regular members are read; no arbitrary archive
extraction or archived Python execution occurs. Case/golden digests and reviewed
status are checked. Existing directories are never overwritten. Restored cases,
references, source-review material and historical captures are private files.

The full archive is the historical recovery copy. Restoration selects the corpus,
review packet, prompt snapshots and upstream/V23 records from it. It does not
copy the entire research workspace. Retain the full archive off-cluster as well;
this PR does not establish a storage retention policy or make public downloads
of publisher PDFs sufficient to reconstruct reviewed goldens.

## Verify historical replay

```sh
python -m benchmarks.recommendations.corpus verify-replay \
  working/rec-eval/real-cpg-v0.10.0 > working/rec-eval/replay-v0.10.0.json
```

This replays upstream and V23, 39 captured executions / 114 expected objects per
arm. It compares retained per-case scores, aggregate metrics, per-CPG/corpus
findings and repetition summaries. It preserves archived error classifications
and validates every selected execution is present exactly once. Nonzero exit
means a retained result differs. No inference or new baseline is involved.

The old credential filter redacted 198 upstream and 342 V23 pair-level numeric
values named `token_precision`, `token_recall` and `token_f1`. They are recomputed
from unchanged outputs/references and explicitly counted as reconstructions.
Their original numbers cannot be verified from that export. Every retained
score field and aggregate matched; the old exports are not rewritten.

Source-reviewed judgments are not replaced by lexical scores. Missing clinical
scope, faithful paraphrases, conditional meaning and type disagreements require
source inspection. Effective grading diagnostics do not resolve unknown source
grading context by guessing. Semantic-reviewer quality remains a separate study.

## Run a new comparison

The prepared directory contains `dataset.json`, `cases/`, and the exact archived
upstream/V23 system prompt text under `prompts/`. The model example preserves the
historical Sol 6.1 configuration; model availability must be checked before use.
The evaluator uses the production extractor and the current production user
template. Inspect the saved exact prompt digest and code revision: running on
new production code is a new measurement, not a reproduction of the old runtime.

```sh
python -m benchmarks.recommendations.experiment run \
  --dataset working/rec-eval/real-cpg-v0.10.0/dataset.json \
  --prompt working/rec-eval/real-cpg-v0.10.0/prompts/v23-system.txt \
  --model-config cpg-ingester/tests/benchmarks/recommendations/corpora/sol-6.1.json \
  --evaluator-version 1.1.0 --repetitions 3 \
  --source-revision "$(git rev-parse HEAD)" \
  --output working/rec-eval/runs
```

Run the other prompt under the same declared cases, settings and attempt budget;
keep failures and assess paired quality alongside total usage and latency.
An exact numeric prompt-registry version can replace the file selection.
Publication remains a separate `experiment publish RUN_DIRECTORY` command so
network/persistence retries do not repeat inference. No case/source/raw evidence
belongs in ordinary trace inputs or feedback.

This corpus does not automatically enforce blind allocation or prevent reuse of
holdouts. Its current manifest explicitly labels every scored case as tuning.
Choose and independently review genuinely fresh cases for claims requiring unseen
validation. Changing references or scorer semantics requires explicit versioning
and a separately labeled measurement or rescore.

## Historical result context

V23 improved contract-valid rows from 90/114 to 114/114 and supplied section
agreement from 78/114 to 114/114; raw type disagreements fell from 13 to six.
Total usage rose 19.0% relative to upstream. One inclusive-age omission and six
type disagreements remain documented. Controls and V23 were generated on
consecutive days, so provider drift is possible. These are bounded experimental
results, not a pipeline clinical release or evidence of reviewer repair.

The exact prompt integration and its evidence are [PR #204](https://github.com/samschifman/carewright/pull/204).
The original [private source/results checkpoint](https://rh-ai.apps.rosa.agentic-mcp.jolf.p3.openshiftapps.com/mlflow/#/experiments/116/runs/cf98eeb496dd4a2d89cb4a339dc92899?workspace=ksulayma-cpg-to-acp)
contains the full research history. This benchmark package adds a reproducible
entry point without making that history or its source-rich goldens public.

## Verification of this package

On 2026-12-02, 153 focused ingester checks passed, including corpus integrity,
evaluator compatibility, extractor and semantic-reviewer regression tests.
The separate shared prompt-evaluation suite passed 73 tests. Ruff and whitespace
checks passed. Tests use synthetic fixtures for software behavior; the real
benchmark replay uses the unchanged private cases and archived outputs. Some
production regression tests attempted their default local MLflow trace export
from the restricted test process; those export warnings did not affect the
explicit trace-privacy checks or the separately verified RHOAI artifact download.
