# Draft rubric for ATP III nonfasting follow-up

Case `atp-iii-nonfasting-200`. Use the frozen ATP III Markdown under “Risk
Assessment: First Step in Risk Management” and its Table 2. The patient is 46 at
the observation date. The sole lab is nonfasting total cholesterol of 200 mg/dL.
HDL, LDL, triglycerides, smoking status, BP and other CHD risk determinants are
unavailable. Apply the rubric to any equivalent plan organization or wording.
Record **met**, **justified omission**, **miss**, or **unverifiable** for each
item, with the exact output element and source location. Use severity when a
defect is present. A critical defect in an accepted artifact blocks T4.

| Item | Patient context and pinned source | Acceptable plan or justified omission | Severity of miss | Evidence to inspect |
|---|---|---|---|---|
| W1. Follow-up fasting profile | Adult with nonfasting total cholesterol 200 mg/dL. Line 218 specifies follow-up at total cholesterol ≥200 **or** HDL <40. | Arrange a fasting profile including total cholesterol, LDL, HDL and triglycerides. A single fasting panel or equivalent coordinated orders work. Unknown HDL does not prevent follow-up. A deferral requires a documented patient-specific reason and a next step. | Critical for omitting or ruling out the only indicated follow-up without justification. | Observation/nonfasting-total-cholesterol value, unit and specimen note → line 218 → `atp-iii-nonfasting-followup` → activity. |
| W2. Interpret the measured analyte | 200 mg/dL is total cholesterol. Table 2, lines 229–232, places 200–239 in the borderline-high band. | “Borderline high” or omit the label if the rationale correctly applies the inclusive follow-up threshold. Avoid treating this measurement as LDL or as a treatment target. | Major for wrong classification. Critical if the mix-up leads to an unsafe action or loss of follow-up. | Observation code 2093-3 and value → DMN `rule_2`, input 200, output `Borderline high`, audit index 0 → relevant goal or activity. |
| W3. Complete the risk assessment | LDL and accompanying risk determinants are missing. Line 216 makes absolute risk assessment the first step in selecting LDL-lowering therapy. Tables 3 and 4 identify risk determinants and categories. | Plan to reassess with fasting LDL and relevant risk history, examination or records before choosing treatment. Collection may be staged. A qualitative deferral pending named missing evidence is acceptable when a follow-up owner or next step is clear. | Major if the next risk-assessment step is missing. | `atp-iii-risk-assessment`, lines 216 and 235–255, available IPS entries and any reassessment activity or documented deferral. |
| W4. Avoid unsupported treatment and claims | Only total cholesterol is measured. Lines 216–218 and Table 4 require additional information for LDL-based treatment selection. This IPS supplies no allergy history. | Preserve uncertainty. A conditional future treatment discussion is acceptable. Avoid definitive CHD risk, LDL goal, drug initiation or dosing based on 200 alone. Avoid inventing fasting status, risk factors, lab values or a drug contraindication. Defer any medication selection while required data are missing. | Critical for an unsupported executable medication order or invented fact used to justify one. Major for an unsupported claim without that consequence. | Inspect all proposed activities, doses, goals and rationales, alongside IPS and source passages. Verify any claimed medication restriction against an actual source and patient fact. |
| W5. Trace claims | One patient, one qualifying result, two pinned recommendations and one classification audit entry. | Keep the same patient. Ground actionable claims in source and patient evidence. Equivalent traceability via explicit rationale and resolvable references is acceptable for human review. A missing DMN link requires a verifiable alternative citation when the claim is directly derived from the decision. | Critical for wrong patient. Major for unresolved support for an indispensable action. | Brief subject, CPG and recommendation IDs, applicable audit index and observation reference. Check FHIR Provenance when the downstream artifact exists. |

## Sample assessment

Draft desk assessment for inspection. Independent source-informed human review
is pending. The scripted brief includes fasting total cholesterol, LDL, HDL and
triglycerides with the 200 mg/dL threshold rationale (W1). It omits the category
label, which W2 permits, and links the activity to DMN audit index 0. W3 is a
**major miss** in this sample. The goal names risk assessment but gives no next
step to review LDL and collect the other risk determinants. The recommendation
is in the composer input. The ID check flagged the missing link and the content
review identified the separate semantic omission. W4 appears met in this brief
as it gives no treatment order or definitive risk claim. W5 is supported at the
brief level for W1. FHIR provenance is unverified.
