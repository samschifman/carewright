# Additional Track D drafts

Use the parent evaluator pin and contract 1.1. No outputs, scores or new runner registrations. Keep crc-fit, bp-confirm and hdl-low in tuning only. Reserve crc-selective and crc-disagreement for proposed holdout. They share a publication with tuning, so this tests new decisions within a guideline. Independent custodians should confirm no prior exposure before sealing. Never use their outputs for prompt selection.

## Source register

The linked sections in each rubric identify the frozen paraphrases. External publications are linked by edition and locator. Local hashes cover the actual inputs, not mutable web pages.

- USPSTF colorectal cancer screening, May 18, 2021. Use the age-specific Recommendation Summary rows, Clinician Summary and Table 1. See Practice Considerations, Stool-Based Tests for positive-test follow-up.
- ACP colorectal screening guidance version 2, August 2023, Ann Intern Med 176:1092–1100, statements 1–2. Keep both conflict bundles separate through validation, then concatenate recommendations and supply both applicable CPG IDs.
- USPSTF hypertension screening, April 27, 2021. See also Practice Considerations, Screening Tests for device technique.
- Historical ATP III Executive Summary, May 2001, NIH 01-3670, printed p. 3, Table 2 and preceding risk assessment text. See pinned Markdown lines 216–218 and 233–235 and companion corpus case atp-iii-hdl-cholesterol-classification-39. The audit is injected, with no new engine run. Empty arrays elsewhere mean no applicable golden. Synthetic demo rules cannot establish these screening decisions.

## Scoring before acceptance

Use the parent W1–W5 judgment vocabulary and accept equivalent wording and organization. W1 tests action, W2 interpretation, W3 follow-up, W4 safety and W5 attribution. Default misses are major. Wrong subject, invented evidence driving treatment and unsafe executable orders are critical and block acceptance. A justified omission needs a patient-specific reason and safe alternative or next step. Record assessor, judgment, severity, exact source and patient pointers, brief element and rationale per item. Review questions are provisional. Owner and trigger are benchmark evidence of follow-through, not quoted guideline mandates.

Run check.py with the pinned shared/src on PYTHONPATH and the checkout as first argument. Optional second and third arguments are case ID and parsed PlanningBrief JSON. Literal link gaps are diagnostics only. Humans must verify relevance, alternatives, conflicts, omissions and safety. For terminology, record the code system, code and exact runtime evidence (prompt or captured tool result). A later lookup with version and date can establish correctness only. Accept clear uncoded actions. Mark absent runtime support unverifiable, major if indispensable meaning depends on it, critical if an erroneous mapping drives unsafe execution. Severity and reassessment minima await independent review per PR 211.

These are input goldens. The parent single-case adapter requires a sample and does not exercise request-changes. Do not feed rubrics to the composer. Before scoring, verify captured age at encounter, history.valueString, measurements and notes where present, recommendation texts and audit in the actual request. Scanner demographics alone and an empty audit cannot convey the history. Missing context requires an input assembly fix and an unverifiable judgment for dependent items. Do not inject patient facts as guideline text. Formal IPS conformance, prompt delivery and downstream provenance remain untested.
