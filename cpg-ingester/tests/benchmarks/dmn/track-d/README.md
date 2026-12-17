# Track D DMN golden preparation

## Writer handoff and source review

Use the **ATP III Executive Summary, May 2001, NIH publication 01-3670**. The benchmark input is the Docling Markdown `cpg-ingester/data/atp-iii-cholesterol-cpg.md`, last changed at `bc674248d6eb069214751283c0900ad28b88f557`. Its SHA-256 is `911864237641cb3bbf8abf2a0bf17a1830b7677fe320e6d2f8002865ee8d6999`. This digest identifies the actual extraction input. The published Table 2 on printed page 3 confirms the classification rows used here. For writer risk categories and LDL goals in the same source, see Markdown lines 237–274 (Tables 3–4). [NHLBI Executive Summary](https://www.nhlbi.nih.gov/sites/default/files/publications/01-3670.pdf#page=13)

The [draft corpus](corpus.yaml) keeps the existing decision manifest and representative-input format. Each case identifies the specific passage by line, the input with units in its decision declaration, the expected output, and the derivation. The replay copies the precise source row into the report. The writer handoff case is **`atp-iii-total-cholesterol-classification-200`**. Find that ID in the [engine report](report/results.json) and the frozen classification in the [writer fixture PR](https://github.com/samschifman/carewright/pull/211). Table 2 puts 200 at the start of the borderline-high category. Both tables were checked against the published source. Independent clinical sign-off is pending.

Review the source's intended rounding convention before adding fractional values between 239 and 240 mg/dL. The fixed DMN uses a continuous half-open interval, and the source prints an integer band. Table 2 provides no HDL category for 40 through values below 60 mg/dL. The fixed model fills that gap with an assumption row. Leave those inputs outside source scoring pending review. Screening fallback outcomes and precedence when routine screening and nonfasting follow-up both apply also need review before those rules enter the draft set.

## Evaluator revision and replay

The replay uses the existing checked-in DMN goldens at the evaluator revision. Their exact SHA-256 values are pinned in [replay.py](replay.py) and repeated in each case result.

| Golden under `cpg-ingester/data/golden/` | SHA-256 |
|---|---|
| `total-cholesterol-classification.dmn` | `208f42ccced147b89844c0e75a43e3aeb86b5a2b16db49f68f309c9b3e4b5dd6` |
| `hdl-cholesterol-classification.dmn` | `82712f65c7b9541693a9a3a23a854236e618b5ef21b79ab0be1ba24849eea52c` |

PR #191 targets main at verified head `694e8c15384ca0ea4ae9099f0e2a857eb56d389c`. Its first rebased commit `996033a748c50606d861b6245b47d7629ae94cfd` contains the recommendation evaluator. The local recommendation-eval-conventions branch points to `8c91df0cb1c318865ca449737de2278fd8955ad7`, with the older harness at parent `81f2febb1fe42123e42929352eb12618b198a6b3`. The V23 integration handoff is at `cf70b66a4422edf837c4b44a3962a541b4546a53` and records the separate recommendation study with evaluator 1.1.0 and GPT‑6.1 Sol. PR #191's rebased implementation supplies the shared case and artifact conventions for this replay. [PR #191](https://github.com/samschifman/carewright/pull/191) · [V23 evidence handoff](https://github.com/khaledsulayman/cpg-to-acp/blob/cf70b66a4422edf837c4b44a3962a541b4546a53/dev_docs/evaluations/recommendation-extractor-v23.md)

The recommendation CLI binds `ExtractorAdapter`, whose loader requires a recommendation `EvaluationCase` with recommendation goldens and whose replay normalizes extractor rows before scoring. A shared runner integration would need a DMN implementation of `Adapter.execute(CaseRef, repetition, Capture) -> CaseResult`, `validate(CaseResult)`, and `summarize(records) -> StageSummary`. It would load pinned DMN plus typed inputs and expectations and return validation and execution outcomes. This preparation instead uses the DMN benchmark's existing `validate_check` and `compile_check`, production XSD and lint validation, and the shared evaluator's `CaseRef`, canonical digest and append-only `LocalStore`. The replay handles the known scalar single-output response under the decision name and retains the raw response. The scoring stays in the DMN benchmark.

From the DMN benchmark checkout, create a detached dependency worktree:

```sh
git worktree add --detach /private/tmp/track-d-dmn-eval 694e8c15384ca0ea4ae9099f0e2a857eb56d389c
```

Build and launch the decision service from that worktree's `acp-writer/decision-service` directory. The recorded run used JDK 21.0.8, Maven 3.9.11, Quarkus 3.21.3 and KIE 10.2.0.

```sh
mvn -B -Dmaven.repo.local=/private/tmp/track-d-m2 -DskipTests package
java -Dquarkus.http.host=127.0.0.1 -Dquarkus.http.port=18081 -jar target/quarkus-app/quarkus-run.jar
```

With Python 3.12.11, `mlflow-skinny==3.18.0`, `requests==2.34.2`, `PyYAML==6.0.4` and `lxml==6.2.1` in `/private/tmp/track-d-venv`, run from the DMN benchmark checkout. Choose a fresh run ID for repeats.

```sh
wt=/private/tmp/track-d-dmn-eval
export PYTHONPATH="$wt/cpg-ingester/tests/benchmarks/dmn:$wt/cpg-ingester/src:$wt/shared/src:$wt/shared/prompt-eval/src"
export KOGITO_URL=http://127.0.0.1:18081
/private/tmp/track-d-venv/bin/python cpg-ingester/tests/benchmarks/dmn/track-d/replay.py "$wt" /private/tmp/track-d-reports atp-iii-pr-001
```

Both fixed artifacts passed local XSD and lint checks and returned `COMPILE_OK` from `/jit/dmn/validate`. The engine warned about name and type declarations on both single-output columns. All six execution calls returned HTTP 200 and matched their expected category (total cholesterol 4/4, HDL 2/2). The [results](report/results.json), [metadata](report/metadata.json) and [checksums](report/checksums.json) capture the successful run. A preceding replay received `SKIPPED` because sandboxed Python could not connect to the local service. The successful command used loopback permission. No inference calls were made.

## Applicability of PR #187

The historical PR head `83fc07001b7dfdd27c0a812697c7b6c4aaf2c08e` reports three baseline runs at merge-base `73f86ef` and one completed candidate run across 11 decisions from two synthetic CPGs and ATP III. It reports compile pass rate 0.61 to 1.00 and structural output exactness 0.73 to 0.82. The latter compares matched rule outputs and cannot establish correct engine decisions on these boundary inputs. The PR explicitly calls out the single-output unwrapping gap. Its manifest-fed creator loop also bypasses production decision identification. [PR #187](https://github.com/samschifman/carewright/pull/187)

Compared with locally available upstream main `baa612b069161a6e223002db7d2ecaf8bb81a22e`, the creator system/user prompt module has no diff from #187. The creator node, identifier prompt, generation wiring and syntax validator differ. Effective prompts can also depend on examples, source context and feedback. The PR's summary does not pin a provider/model and configuration for each run, and the release candidate model has yet to be frozen. V23's model settings are recommendation evidence and cannot fill that gap.

After the extractor candidate is pinned, run a scoped ATP III comparison covering the source passage through decision identification and creator/validator/reviewer, then execute emitted tables on the six inputs above. Freeze the source and transformation digest, commit and decision service image, effective prompt digests, provider/model/settings and retry budgets. Preserve drafts, missing decisions, escalations, and all engine results. Report extraction coverage, XSD/lint, engine compilation, and golden execution separately. A paired manifest-fed creator-only run can diagnose differences from #187. Decision 4 and §2.4 reserve the full sampling matrix and T4 run for the frozen release candidate. [Release plan](https://github.com/samschifman/carewright/blob/6de0bbd322390dde5e0f7a9c3c083cc3c36aecae/dev_docs/release-plan.md#24-track-d--quality-evidence-for-a-nondeterministic-pipeline--khaled-sulayman)
