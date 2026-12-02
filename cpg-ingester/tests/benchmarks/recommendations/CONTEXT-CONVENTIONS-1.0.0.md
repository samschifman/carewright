# Clinical-context annotation convention

ID: `recommendation-clinical-context`  
Version: `1.0.0`  
2026-11-10. Implements the approved requirement from
the source-review packet retained in the private frozen bundle. The exact v0.10
reference package was approved on 2026-11-10; see [the corpus guide](CORPUS.md). This supplements
the unchanged [type/grading convention 1.0.0](CONVENTIONS.md); it does not replace
that convention or alter its schema field.

## Source-grounded context

Retain explicit governing clinical purpose, condition/treatment context,
applicability and exclusions when the assigned item otherwise loses meaning
outside its enclosing text. Use only supplied source evidence. An explicit
eligibility statement is different from a generic topic, audience or publisher
description. Topic/actor labels alone must not invent a patient restriction.

Combine applicable global and section context with item-level conditions. Preserve
narrower limits and exceptions; a local statement about one dimension does not
erase governing limits on another. When the local item already expresses the
applicable meaning, do not require redundant wording. A global description must
not broaden the local action. Preserve the distinction between the population
covered by a guideline and a condition triggering a particular intervention.

Keep supplied shared clinical cautions with their exceptions and modality.
An explicit cross-reference to supplied guidance must retain any applicable
actionable qualifier, with the referenced population and the assigned item's
eligible branch intact. A pointer to absent guidance does not license completing
it from outside knowledge. Do not propagate a neighbor's branch-specific rule
merely because both items share a heading or treatment class.

Preserve supported clinical purpose without inventing temporal detail. A heading
about treatment response can supply that purpose; it does not establish that
every treatment change resets an adjacent item's 12-month clock.

## Reference and scoring representation

Preserve the source local recommendation text and its original action, type,
certainty and item provenance. Goldens may add source-grounded applicability
context to `scope_notes`; source-supplied implementation guidance can remain in
`remarks`. Record the exact supporting source span, full input hash, applicable
references, narrower-limit considerations and rationale in the private review
packet. Do not treat drafting or hash membership as clinical approval.

Use the existing `population_phrases`, `qualification_phrases` and `allowed_atoms`
where they provide useful diagnostics. Clinical-atom checks already examine
content, scope notes, remarks and rationale. Extend allowed atoms only with
source-backed context so legitimate inherited quantities are not newly labeled
unsupported. These checks are lexical proxies: they can miss contradictions,
accept a phrase in the wrong relationship, or reject faithful paraphrases.

Source review determines whether the required meaning survives across appropriate
semantic fields. A type label, source ID or provenance quote alone does not
satisfy a missing clinical-context requirement. The semantic checklist is broader
than its phrase probes and must assess polarity, applicability and narrower
conditions. Do not claim full fidelity from perfect phrase counts.

## Versioning and exposure

New or changed goldens/annotations require a new dataset and benchmark identity.
Case schema 1.1.0 and evaluator 1.1.0 remain usable when unchanged logic suffices;
pin this separate context convention in the package/protocol manifest. Changing
scorer logic would require a new evaluator revision. The existing case field
`convention_version=1.0.0` continues to identify the original type/grading policy.

Preserve v0.9 sources, cases, scores and decisions. Applications to archived
outputs are reanalysis, not new inference or unseen validation. Record original
case assignments and consumed-source provenance. Previously exposed cases remain
exposed after a version bump; validity-only cases stay excluded from scored
official runs. Review the new references and freeze exact approved bytes before
measuring new controls/baselines or tuning another prompt.
