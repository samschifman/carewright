# Recommendation annotation and grading conventions

Policy `1.0.0`, reviewed 2026-11-04. Applies to newly authored datasets; it does
not revise v0.8 references or its failed, consumed validation. V13 remains frozen.
Cases are source-derived engineering references, not clinical approval.

## Type annotation

Use the main prescribed action with all its source conditions and exceptions.
Record the reason in `normalization_rationale` before viewing extraction outputs.
Do not infer type solely from the actor, setting, delivery channel or a keyword.

| Type | Primary action |
|---|---|
| treatment | Select, initiate, adjust, continue or stop a therapeutic intervention. |
| diagnostic | Initially characterize a condition or select/calculate/report/interpret its diagnostic measurement, including analytical method and validity. |
| monitoring | Reassess a known condition, treatment response or adverse effects over time. |
| lifestyle | Change daily behavior or health practices, even with a therapeutic goal. |
| educational | Improve knowledge when education itself is the prescribed action. |
| referral | Obtain another service's or professional's assessment or care. |
| screening | Case finding in an asymptomatic or defined screening population. |
| contraindication | Explicit patient-specific safety or suitability restriction, including qualified avoidance and safety-driven discontinuation. |
| process | Arrange care delivery or procedural logistics when that arrangement is itself the main action. |

Specific boundaries:

- Counseling/discussion as a delivery method does not override the clinical
  action. Clinical selection discussed with a patient keeps its clinical type;
  arranging the delivery alone is process.
- Ordinary cessation, tapering, completion or de-escalation is treatment.
  Safety-driven discontinuation can be contraindication. Negative wording alone
  is insufficient. Preserve qualifications; the category is not absolute prohibition.
- An analytically unsuitable measurement is diagnostic; that alone is not a
  patient-specific safety contraindication. Distinguish initial assessment,
  longitudinal reassessment and asymptomatic case finding by the source purpose.
- Evidence-neutral/no-recommendation statements keep the type of their clinical
  subject and their neutral strength. Insufficient evidence is not avoidance.
- Use a dominant purpose for mixed actions only when the source establishes that
  other actions are supporting or conditional. There is no blanket type ranking.
  If coequal purposes remain unresolved, record uncertainty and independently
  adjudicate before outputs. Do not silently split the assigned item or introduce
  accepted labels after seeing model answers. Keep unresolved selections in a
  separately reported validity-only inventory before campaign freeze.

## Grading context and certainty

The production contract allows a present certainty object with null
`grading_system` to inherit from guideline metadata. Case 1.1.0 records a narrow,
independently reviewed `grading_context`; it is not sent as a new model input.

- `declared_system`: a supported `GradingSystem` or null when unresolved.
- `evidence`: exact quotes in `source_text` or supplied `grading_definitions`,
  each with its input field and complete UTF-8 input SHA256.
- `rationale`: nonblank explanation of the source-backed declaration or why it
  remains unresolved. A declaration requires evidence. A valid quote/hash proves
  membership and integrity, not clinical correctness; independent review is required.

Do not infer a grading default from the golden, publisher name, or output label.
Do not invent a GRADE default for an ungraded guideline. Preserve modality in
content; where the production prompt's ungraded fallback is used, explain that
`consensus` is a contract encoding fallback, not proof of formal source consensus.

## Evaluator 1.1.0

The legacy strict scorer remains intact. Raw certainty equality and the four
field-error counts remain published. New results have score schema 1.1.0 and
separate `effective_system_details` for valid matched recommendation pairs.

Resolve each present certainty object's explicit system, otherwise the independent
declared system. Apply the same rule to output and reference. Missing certainty
never inherits. Missing metadata leaves null unresolved, even when both raw values
are null. Different explicit systems remain mismatches. Do not treat unknown as
correct or use another certainty field to infer the grading system.

| Additional metric | Meaning |
|---|---|
| `effective_grading_system_agreement_count` | Matched pairs with equal known effective systems |
| `effective_grading_system_mismatch_count` | Matched pairs with different known effective systems |
| `effective_grading_system_unresolved_count` | Matched pairs with a present object on both sides, but an unknown system |
| `effective_grading_system_missing_certainty_count` | Matched pairs with a missing certainty object on either side |
| `effective_grading_system_comparable_count` | Agreement plus mismatch count |
| `effective_grading_system_agreement` | Agreement / comparable pairs; undefined and omitted at zero coverage |
| `effective_grading_system_coverage` | Comparable pairs / all expected recommendations, including misses |

The first four counts partition valid matched pairs. Schema-invalid/duplicate/
ambiguous/missing recommendations retain existing strict accounting. Coverage
uses all expected recommendations so a missing output cannot hide behind a
perfect comparable-only ratio. Summaries aggregate numerators and denominators;
case macro ranges and per-CPG/corpus micro metrics remain separate.

Stage and group coverage include the known expected recommendations of unusable
executions as well as usable scores. A timeout with known expected items therefore
reduces coverage. If an execution's expected count is unknown, total coverage is
omitted; `effective_grading_system_unknown_expected_case_count` and the separately
named `effective_grading_system_known_expected_coverage` expose that limitation.
`effective_grading_system_coverage_expected_count` records the known denominator.
Failures before source identity is available are listed in `ungrouped_cpg_cases`.
Other strict metrics retain their legacy usable-score denominators.

The resolver measures documented contract semantics. It does not establish that
the writer materializes inherited grading values; that production behavior must
be tested separately. It does not erase transport failures, raw encoding
differences, other certainty errors or clinical-content defects.

## Compatibility and command

Case and score schemas 1.0.0 remain supported. Evaluator version 1.0.0 rejects
1.1.0 cases before provider construction. Evaluator 1.1.0 can score legacy cases
without inventing context; it adds unresolved diagnostics to raw-equal null
systems. This creates a new result, not a replacement historical 1.0.0 score.
Score versions must match their adapter's evaluator version; mixed-version
summaries are rejected. Unknown evaluator/schema versions are rejected.
The 1.1 score model validates its matched-pair coverage, partition counts,
required effective ratios and zero-denominator representation; changing a legacy
score's version string alone is not a valid migration.

Schema CLI defaults remain 1.0.0. Export 1.1.0 explicitly from `cpg-ingester`:

```bash
PYTHONPATH=tests:src:../shared/src:../shared/prompt-eval/src \
  python -m benchmarks.recommendations.run_benchmark schema --model case --version 1.1.0
PYTHONPATH=tests:src:../shared/src:../shared/prompt-eval/src \
  python -m benchmarks.recommendations.run_benchmark schema --model score --version 1.1.0
```

For new inference, use `experiment run --evaluator-version 1.1.0` as
documented in [the corpus guide](CORPUS.md). The historical shared-runner
configuration remains available for archived campaigns. Pin dataset/policy/schema,
production behavior, prompt, model/provider/settings and raw artifacts before
inference. A changed evaluator/dataset needs newly measured controls. Fresh
real-CPG references and acceptance gates still require review and freeze before
an official baseline. Synthetic fixtures exercise mechanics only.
