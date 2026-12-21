# Creator golden review

Evaluator and engine source baseline is 1fc50fc548466ed8e2f0363790c9861c425cf162. No generation or identification ran. The creator receives decision definitions from corpus.yaml. Select ng136 or ng3 explicitly. Neither is included in the default all list. For future live comparisons include the scoring and FEEL fixes from #220. For the six-case ATP comparison point corpus_manifest in a local config copy used by the runner at track-d/corpus.yaml (verbatim Track D manifest from PR 213). The ordinary atp_iii selector in corpus.yaml is broader and includes assumptions.

## Source review

Checked the complete numbered recommendation articles on NICE's HTML pages on 2026-12-21. Each line in data/nice-{key}.md is one article in document order with tags stripped and whitespace collapsed. The manifest pins page bytes, edition, exact line, inputs, cases and derivations. Each ID maps to data/golden/ID.dmn. Outputs are concise labels for the indicated decision only.

| ID | Publisher and span | Cases | Scope |
|---|---|---:|---|
| confirmation-fallback | [NG136, 26 Feb 2026, 1.2.4](https://www.nice.org.uk/guidance/ng136/chapter/recommendations#ng136-1_2_4) L1 | 3 | Either barrier or both. Offer HBPM for confirmation. Both false leaves the table unmatched. |
| waking-average-target | [NG136 1.4.22](https://www.nice.org.uk/guidance/ng136/chapter/recommendations#ng136-1_4_22) L2 | 3 | Adults 79/80/81, ABPM or HBPM treatment monitoring, strict below targets in mmHg. Exclude frailty and multimorbidity requiring judgement. |
| gestational-diabetes-diagnosis | [NG3, 16 Dec 2020, 1.2.8](https://www.nice.org.uk/guidance/ng3/chapter/recommendations#ng3-1_2_8) L1 | 5 | Inclusive fasting or two-hour thresholds in mmol/litre, including simultaneous positives. Neither met gives no stated diagnosis. |
| postnatal-fasting-plasma-glucose | [NG3 1.6.12](https://www.nice.org.uk/guidance/ng3/chapter/recommendations#ng3-1_6_12) L2 | 6 | Three bands, tenths of mmol/litre. Upper result means likely diabetes requiring confirmation. |
| postnatal-hba1c | [NG3 1.6.13](https://www.nice.org.uk/guidance/ng3/chapter/recommendations#ng3-1_6_13) L3 | 6 | Three bands, whole mmol/mol. Upper result indicates diabetes and referral. |

Independent review remains open. Confirm inclusive reading of “between” at printed precision, the interpretation labels and postnatal population after gestational diabetes (1.6.11). Test selection, counselling and subsequent care are outside these classifications. Do not interpolate (6.9,7.0) or (47,48), convert percentages or infer negatives from silence. The OR tables partition overlap for UNIQUE with complete inputs. No missing-value behavior is scored. Review gaps manually because positive execution alone cannot detect an invented default.

## Split and prior exposure

Use ATP III for tuning and regression. Keep NG136 for development and reserve all NG3 for final evaluation after freezing prompts. Isolate drafting from ng3 manifest rows, source, goldens, this brief and results. NICE was absent from the inspected earlier corpus and these fixtures have had no prompt runs here. Confirm prior exposure with authors before calling them blind. Historical synthetic diabetes has related subject matter.

PR 187 exercised the legacy manifest. Counts below are representative inputs in decision order. Each ID has a matching data/golden basename.

- Synthetic hypertension sections 3.2 and 3.3 cover treatment and monitoring (4, 3).
- Synthetic diabetes sections 2.1–2.3 cover treatment, monitoring and escalation monitoring (2, 2, 3).
- ATP III lines 214–218, 220–228, 229–232, 233–235, 474–480 and 237–274 cover screening, LDL, total, HDL, triglycerides and risk category (4, 2, 2, 3, 2, 2).
- Sol comparisons used only [May 2001 ATP III, Table 2, printed p. 3](https://www.nhlbi.nih.gov/sites/default/files/publications/01-3670.pdf#page=13), total 199/200/239/240 and HDL 39/60 mg/dL. Exclude (239,240), HDL [40,60), and screening precedence pending review.

## Reproduction

From repository root with JDK 21 and Maven 3.9.11 build the pinned service and leave it running in one terminal.

```sh
cd acp-writer/decision-service
mvn -B -DskipTests package
java -Dquarkus.http.host=127.0.0.1 -Dquarkus.http.port=18091 -jar target/quarkus-app/quarkus-run.jar
```

In a second terminal with the ingester Python environment (mlflow, requests, PyYAML, lxml), from repository root run

```sh
cd cpg-ingester/tests/benchmarks/dmn
PYTHONPATH=.:../../../src:../../../../shared/src KOGITO_URL=http://127.0.0.1:18091 python replay_goldens.py
shasum -a 256 golden-results.json
```

Used cached JDK 21.0.8 service build (source tree and pom compared with checkout), Quarkus 3.21.3, KIE 10.2.0, runner jar SHA-256 2766ffd535339cd929e1ee7c1ade34cc5df677cf7bc0437b8481d4cbd484f3b8. The client assumes the specified server revision. Two runs yielded cc824e1668ec8c70f540ed3f67f44990eb8c2f3b61d8e069a750ef70bfd911cb. See golden-results.json for hashes and receipts. XSD and lint clean 7/7. Validation compiled 7/7 with warnings about single-output name and type on each. Separate execution returned HTTP 200 and exact normalized matches 29/29. No clinical sign-off implied.
