# Track D writer benchmark

`atp-iii-nonfasting-200` isolates planning-brief composition at the inclusive
nonfasting total-cholesterol threshold. It uses the DMN session's ATP III
Markdown and total-cholesterol golden (see its `track-d/corpus.yaml` case at
200 mg/dL). The guideline is a historical benchmark source. The [rubric](rubric.md)
is the draft review sheet for this synthetic case.

## Guideline revision

The DMN session confirmed the May 2001 ATP III Executive Summary, NIH
Publication No. 01-3670. Table 2 on printed page 3 classifies total cholesterol.
The paragraph on the same page supplies the nonfasting follow-up rule used by
the writer. [NHLBI Executive Summary, printed page 3](https://www.nhlbi.nih.gov/sites/default/files/publications/01-3670.pdf#page=13)

The replay reads the checked-in transcription
`cpg-ingester/data/atp-iii-cholesterol-cpg.md`. Its last change was commit
`bc674248d6eb069214751283c0900ad28b88f557`. The SHA-256 at the evaluator
checkout matches the existing case pin,
`911864237641cb3bbf8abf2a0bf17a1830b7677fe320e6d2f8002865ee8d6999`.

## Evidence pins

[case.json](case.json) records SHA-256 over the exact file bytes. Repository
paths without `local` resolve at Carewright commit
`694e8c15384ca0ea4ae9099f0e2a857eb56d389c`. Local paths resolve alongside the
manifest.

- **IPS input** uses the existing QA benchmark's FHIR collection convention.
  The existing HTN, CKD and complex cases target QA and introduce unrelated
  conditions or lack the desired nonfasting boundary observation. The minimal
  synthetic collection here contains one adult and one final LOINC-coded
  observation. Writer scanner compatibility was exercised. Formal IPS profile
  validation is pending.
- **Recommendations** are source-derived benchmark inputs authored for this
  session, with stable IDs and source locations in the rubric. The bundle was
  validated against contract 1.1. Independent review is pending.
- **DMN** is the repository's hand-derived total-cholesterol classification
  golden. The golden README maps `rule_2` to source line 231 and documents its
  half-open interval. Independent clinical sign-off is pending. The frozen
  audit row supplies the expected result at 200 with the observation reference.
  The companion DMN session's engine report
  (`cpg-ingester/tests/benchmarks/dmn/track-d/report/results.json`) records HTTP 200 and `Borderline high` for
  `atp-iii-total-cholesterol-classification-200`. I verified the report
  checksums (results SHA-256
  `6d077bb4b2ee2bbe70d4c966b2845e07b6f741f8114559d71faad5910ffef010`) and matched its evaluator revision, guideline and DMN digests,
  input and normalized output to the writer case. This verifies the frozen
  classification in a separate engine run. The writer replay still injects
  its audit row, including the writer fixture's FHIR observation reference.
- **Sample** is a scripted composer response written to exercise the real
  authoring node and expose a missing risk-assessment step. It is a test input,
  with no inference, clinical acceptance, or T4 claim.

## Evaluator and command

[PR #191](https://github.com/samschifman/carewright/pull/191) was open at the
pinned commit. It adds recommendation-specific matching and scoring. The local
`recommendation-eval-conventions` tip `8c91df0` descends from the earlier
`81f2feb` harness. The V23 handoff at
`cf70b66a4422edf837c4b44a3962a541b4546a53` reports evaluator 1.1.0 for that
recommendation study. The writer case uses the current PR checkout and shared
transport interface 1.0.0, matching the DMN session's evaluator checkout and
replay pin. Its schema hashes are in `shared/prompt-eval/INTERFACE.sha256`.
PR #191 remained independent.

From the main repository, create or reuse a detached worktree at the pin. Use a
Python environment with the writer and shared evaluator dependencies
(`acp-writer`, `shared`, and `shared/prompt-eval` from that checkout).

```sh
git worktree add --detach /tmp/track-d-writer-eval 694e8c15384ca0ea4ae9099f0e2a857eb56d389c
cd acp-writer/benchmarks/track-d
checkout=/tmp/track-d-writer-eval
run_dir="$(mktemp -d)"
export PYTHONPATH="$checkout/shared/prompt-eval/src:$checkout/shared/src:$checkout/acp-writer/src:$PWD"
export MLFLOW_TRACKING_URI="sqlite:///$run_dir/trace.sqlite"
python run_replay.py "$checkout" > "$run_dir/config.json"
python -m prompt_eval run --config "$run_dir/config.json" \
  --adapter replay:adapters --registry "$run_dir/registry.sqlite" \
  --output "$run_dir/artifacts" --receipt "$run_dir/receipt.json"
python -m prompt_eval verify --receipt "$run_dir/receipt.json"
```

The existing writer QA CLI tests question answering. The writer service's
`POST /api/v1/compose` and `/api/v1/compose-async` share
`services/llm_reasoning.py::_compose_pipeline`. The monolithic graph also
invokes `nodes/plan_composer.py::plan_composer`. This adapter invokes the
production scanner and composer with that node's usual state fields and
substitutes the provider at `get_llm`. Inspect the raw prompt and response in
the shared runner attempt artifacts, and the parsed PlanningBrief, DMN audit
and literal recommendation-ID comparisons in the case record. FHIR translation,
persistence, approval, real retrieval, reviewer feedback and revision remain
unexercised.

## Scoring and diagnosis

The shared runner supports typed case metrics, findings, attempt capture and
receipt verification. PR #191 has no rubric loader or plan judgment. The
smallest extension is a writer-owned adapter that loads the pinned rubric,
records per-item assessor, judgment, rationale, and source and output pointers
in `CaseResult.findings`, and retains draft and reviewer artifacts. A model
judge would add its model, prompt, raw response and per-item evidence. Preserve
human and model judgments and disagreements. Source-informed human assessment
is the T4 reference.

For subsequent runs, compare frozen candidate IDs, actual retrieval results,
the composer request, the first parsed brief and the revised brief. An
indispensable concept absent from the candidates may be an upstream extraction
gap. Present in candidates but absent from retrieval suggests a retrieval gap.
Present in retrieval but filtered out of the prompt suggests input assembly.
Present in the prompt but missing from the first draft suggests composition.
Present in the first draft but absent later suggests revision or downstream
transformation. Confirm each diagnosis semantically and retain any justified
omission. This sample demonstrates the prompt-to-first-draft check with
retrieval fixed and no revision.

See [sample-result.json](sample-result.json) and the [draft assessment](rubric.md#sample-assessment).
Follow-ups are the joint-guideline conflict case and the request-changes case
with semantic correction or justified refusal and approval tied to the reviewed
revision. Decision 4's full fixture set, sampled live runs and model/configuration
freeze belong to the later T4 run. This case makes no prompt changes.
