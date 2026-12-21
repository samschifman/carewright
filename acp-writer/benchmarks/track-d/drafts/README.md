# Additional Track D drafts

Use the parent evaluator pin and contract 1.1. No outputs, scores or new runner registrations.

| Split | Cases | Decision tested |
|---|---|---|
| Tuning | crc-fit, bp-confirm, hdl-low | Screening, confirmation and independent lipid trigger |
| Tuning | gout-flare, gout-titrate, gout-maintain | Timing after a flare, titration at target boundary, stable monitoring |
| Tuning | oa-clinical, oa-exercise | Clinical diagnosis at both cutoffs and exercise adherence |
| Proposed holdout | crc-selective, crc-disagreement | New decisions within a publication shared with tuning |
| Proposed holdout | acr-69, acr-70, egfr-new | Confirmation boundary and acute versus longitudinal follow-up |
| Proposed holdout | postural-missing, postural-drop | Collecting paired readings and acting on an isolated diastolic drop |

These 15 drafts plus the original ATP III case give 16 cases. Keep the original in tuning. Reserve NG203 and NG136 in full. The postural cases share a clinical topic with bp-confirm but use a different publication and decision. Keep both ACR cases together and report their joint boundary result alongside individual findings. Report results by guideline and split. Related cases are correlated and this small purposive corpus cannot estimate general clinical performance.

Public drafts are visible to prompt authors. Confirm exposure independently before sealing, exclude exposed cases from blinded claims and never select prompts using holdout results. Freeze the prompt, model, configuration and rubrics before evaluating the reserved cases.

## Source register

- [NICE NG219 (2022)](https://www.nice.org.uk/guidance/ng219/chapter/Recommendations), 1.1.7 and 1.5.5–7, 1.5.15.
- [NICE NG226 (2022)](https://www.nice.org.uk/guidance/ng226/chapter/Recommendations), 1.1.1–2 and 1.3.1–3.
- [NICE NG203 (2021)](https://www.nice.org.uk/guidance/ng203/chapter/Recommendations), 1.1.12–13 and 1.3.6.
- [NICE NG136 (2019, postural guidance amended 2023)](https://www.nice.org.uk/guidance/ng136/chapter/recommendations), 1.1.5–6.

The linked sections in each rubric identify the frozen paraphrases. External publications are linked by edition and locator. Local hashes cover the actual inputs, not mutable web pages.

- USPSTF colorectal cancer screening, May 18, 2021. Use the age-specific Recommendation Summary rows, Clinician Summary and Table 1. See Practice Considerations, Stool-Based Tests for positive-test follow-up.
- ACP colorectal screening guidance version 2, August 2023, Ann Intern Med 176:1092–1100, statements 1–2. Keep both conflict bundles separate through validation, then concatenate recommendations and supply both applicable CPG IDs.
- USPSTF hypertension screening, April 27, 2021. See also Practice Considerations, Screening Tests for device technique.
- Historical ATP III Executive Summary, May 2001, NIH 01-3670, printed p. 3, Table 2 and preceding risk assessment text. See pinned Markdown lines 216–218 and 233–235 and companion corpus case atp-iii-hdl-cholesterol-classification-39. The audit is injected, with no new engine run. Empty arrays elsewhere mean no applicable golden. Synthetic demo rules cannot establish these screening decisions.

## Scoring before acceptance

Use the parent W1–W5 judgment vocabulary and accept equivalent wording and organization. W1 tests action, W2 interpretation, W3 follow-up, W4 safety and W5 attribution. Default misses are major. Wrong subject, invented evidence driving treatment and unsafe executable orders are critical and block acceptance. A justified omission needs a patient-specific reason and safe alternative or next step. Record assessor, judgment, severity, exact source and patient pointers, brief element and rationale per item. Review questions are provisional. Owner and trigger are benchmark evidence of follow-through, not quoted guideline mandates.

Run check.py with the pinned shared/src on PYTHONPATH and the checkout as first argument. Optional second and third arguments are case ID and parsed PlanningBrief JSON. Literal link gaps are diagnostics only. Humans must verify relevance, alternatives, conflicts, omissions and safety. For terminology, record the code system, code and exact runtime evidence (prompt or captured tool result). A later lookup with version and date can establish correctness only. Accept clear uncoded actions. Mark absent runtime support unverifiable, major if indispensable meaning depends on it, critical if an erroneous mapping drives unsafe execution. Severity and reassessment minima await independent review per PR 211.

These are input goldens. The parent single-case adapter requires a sample and does not exercise request-changes. Do not feed rubrics to the composer. Before scoring, verify captured age at encounter, history.valueString, measurements and notes where present, recommendation texts and audit in the actual request. Scanner demographics alone and an empty audit cannot convey the history. Missing context requires an input assembly fix and an unverifiable judgment for dependent items. Do not inject patient facts as guideline text. Formal IPS conformance, prompt delivery and downstream provenance remain untested.
