# Actionable Care Plan Writer

Composes patient-specific, FHIR-compliant care plans by combining clinical decision logic (DMN), retrieved recommendations (vector store), and patient data (FHIR IPS). Uses a multi-agent LangGraph pipeline with adversarial review.

## Architecture

Two-phase LangGraph pipeline:

**Phase 1 — Clinical Reasoning:**
1. **Condition Scanner** — Extract patient conditions, medications, allergies from IPS (deterministic)
2. **Guideline Resolver** — Match conditions to registered CPGs and DMN models
3. **DMN Executor** — Evaluate decision models with concept-resolution pipeline for patient data extraction (see [Clinical Data QA](../docs/clinical-data-qa.md)). Uses an LLM (via MaaS/LiteLLM) as the final resolution fallback for open-vocabulary clinical terms; degrades gracefully to deterministic-only extraction when the LLM is unavailable
4. **Recommendation Retriever** — Search vector store for applicable recommendations
5. **Plan Composer** — LLM maps decisions + recommendations → Planning Brief
6. **Brief Reviewer** — Adversarial LLM review (clinical pharmacist persona, max 2 loops)
7. **Conflict Analyst** — LLM flags plan-level conflicts (overlap / contradiction / divergent target / divergent schedule) across the brief's goals and activities; annotates the brief only — never edits goals or activities. See [Conflict surfacing](#conflict-surfacing)

**Phase 2 — FHIR Generation:**
8. **FHIR Bundle Generator** — Deterministic FHIR R4 from Planning Brief (no LLM)
9. **Terminology Validator** — Verify all codes against SNOMED/RxNorm/LOINC/ICD-10
10. **FHIR Syntax Validator** — Structural validation + AI Transparency IG compliance
11. **FHIR Semantic Reviewer** — LLM review for clinical coherence (max 2 loops)
12. **FHIR Server Writer** — write the approved transaction to the destination
    FHIR R4 server, read it back, then approve/reject and publish automations

```mermaid
flowchart TD
    A[Condition Scanner] --> B[Guideline Resolver]
    B --> C[DMN Executor]
    C --> D[Recommendation Retriever]
    D --> E[Plan Composer]
    E --> F[Brief Reviewer]
    F -->|request changes| E
    F -->|approved| G[Conflict Analyst]
    G --> H[FHIR Bundle Generator]
    H --> I[Terminology Validator]
    I --> J[FHIR Syntax Validator]
    J --> K[FHIR Semantic Reviewer]
    K -->|request changes| H
    K -->|approved| L[FHIR Server Writer]
```

### Sub-components

- **`decision-service/`** — Java/Quarkus (Apache KIE / Kogito) DMN engine runtime
- **`src/acp_writer/`** — Python pipeline service

Both the decision engine and vector store are internal implementation details, hidden behind the API.

The decision engine also validates and stores immutable BPMN automation template versions; the BFF reloads published templates from MinIO at startup.

### Automation service access

The writer uses `AUTOMATION_SERVICE_URL` and `AUTOMATION_SERVICE_TOKEN` for automation publication and withdrawal, sending the token in `X-Automation-Token` without following redirects. The Compose default `carewright-local-automation-dev-only` is for local development only and must not be used as a cluster credential. The automation service's health and read-only list/get routes are unauthenticated, so this Compose-only service is intended for a trusted local network, not an untrusted shared network. The base Compose file does not publish its port; the local slice binds it to `127.0.0.1:8096`.

## Getting Started

```bash
cd acp-writer
python3 -m venv .venv && source .venv/bin/activate
pip install -e "../shared" -e ".[test]"
```

The local Sentence Transformers embedding provider is optional because it adds
PyTorch and a local model runtime. Install it only when
`EMBEDDING_PROVIDER=sentence-transformers` is selected:

```bash
pip install -e ".[local-embeddings]"
```

### Run the pipeline via CLI

Requires LiteLLM proxy running:

```bash
LITELLM_URL=http://localhost:4000 acp-writer ../mock-EHR/data/patient-bundle-medication.json
```

### Run tests

```bash
# Unit tests (no external services needed)
pytest tests/ -k "not integration and not network"

# With live terminology servers
pytest tests/ -k "not integration"

# Full E2E (requires LiteLLM)
LITELLM_URL=http://localhost:4000 pytest tests/test_e2e.py -v
```

For an operator-managed BFF, `SONATAFLOW_URL` is the workflow API base URL and
`SONATAFLOW_WORKFLOW_NAME` is the generated SonataFlow workflow name. The latter
defaults to `acpwriter` for standalone deployments.

### Async service callbacks

When running async services by hand, set `WORKFLOW_CALLBACK_ORIGIN` to the
SonataFlow origin reachable **from those services**, for example
`WORKFLOW_CALLBACK_ORIGIN=http://localhost:8097`. A comma-separated list of
origins is supported. Each entry must be `http://host[:port]` or
`https://host[:port]`; paths and credentials are not allowed. A callback must
match a configured scheme, host, and effective port. Missing configuration or
a disallowed callback returns HTTP 400 before background work starts; callback
delivery rechecks the origin and never follows redirects.

`compose.orchestrated.yml` sets `http://sonataflow-devmode:8080` on each async
service. Operator-managed deployments also need their workflow Service origin
in this variable; the operator wiring is delivered separately in Track B6.

## API Contract

REST API defined in [`api/openapi.yaml`](api/openapi.yaml). MCP tools in [`api/mcp-tools.json`](api/mcp-tools.json).

### Endpoints

| Group | Endpoints | Purpose |
|---|---|---|
| **Guidelines** | `/api/v1/guidelines` | Register, list, get, delete CPG metadata |
| **Decisions** | `/api/v1/decisions/models`, `.../evaluate/{id}` | Deploy, list, remove, evaluate DMN models |
| **Knowledge** | `/api/v1/knowledge/recommendations`, `.../search` | Ingest, list, search recommendations |
| **Care Plans** | `/api/v1/careplans`, `.../status` | Generate, retrieve, approve/reject care plans |
| **Health** | `/health`, `/health/ready`, `/api/v1/status` | Liveness, readiness, component status |

### MCP Tools

| Tool | Description |
|---|---|
| `deploy_decision_model` | Deploy DMN to the decision engine |
| `list_decision_models` | List deployed models |
| `evaluate_decision` | Evaluate a model with inputs |
| `register_guideline` | Register CPG metadata |
| `ingest_recommendation` | Ingest a single recommendation |
| `ingest_recommendation_batch` | Ingest a RecommendationBundle |
| `search_recommendations` | Search recommendations by similarity |
| `generate_careplan` | Generate a care plan from an IPS Bundle |

DMN deployment validates the model with the decision service before storing it.
Every stored model must name its owning guideline (`source_cpg`) or the deploy is
refused with `400 source-cpg-required`. Invalid engine validation returns HTTP 422
with structured messages; an **unavailable engine refuses the deploy** with
`503 decision-engine-unavailable` (nothing is stored), unless the development-only
`ACP_ALLOW_UNVALIDATED_DMN=true` is set, which logs a startup warning and stores
models without engine validation. Use `?validate_only=true` to validate without
storing. A model ID collision across different `source_cpg` values returns HTTP
409 unless `?replace=true` is supplied; a model whose id does not match its own
identity returns 422. The same rules hold on the MCP deploy tool.

## AI Transparency

Every care plan bundle includes:
- **AIAST `meta.security`** on all generated resources
- **AI-Device** resource (AI Transparency IG profile)
- **AI-Provenance** with CPG derivation lineage
- **AI-InputPrompt** DocumentReferences for the captured LLM prompts (when `ACP_CAPTURE_PROMPTS=true`)
- **AI-ModelCard** DocumentReference (when `LLM_MODEL_CARD_URL` is set)
- **Per-activity Provenance** linking each activity to its source recommendation
- **Conflict Provenance** for each detected conflict, carrying an `AIconfidence` extension (see [Conflict surfacing](#conflict-surfacing))
- On approval: AIAST → CLINAST_AIRPT, clinician added as a `verifier` human agent

acp-writer targets the HL7 [AI Transparency on FHIR IG](https://build.fhir.org/ig/HL7/aitransparency-ig). See [`docs/ai-transparency.md`](../docs/ai-transparency.md) for the full conformance inventory, the conflict-Provenance pattern, and the custom extension table.

### Conflict surfacing

The **Conflict Analyst** node inspects the composed Planning Brief and flags plan-level conflicts an LLM can reasonably judge — it applies no clinical knowledge base and runs no DMN. Categories:

| Category | Meaning |
|---|---|
| `overlap` | Two guidelines contribute substantially-the-same activity (e.g. both recommend a healthy diet) |
| `contradiction` | Two plan items cannot both be followed as written (e.g. titrate a drug up vs. reduce it) |
| `divergent_target` | Conflicting goal targets (e.g. BP <140/90 vs. <130/80) |
| `divergent_schedule` | Conflicting timing/frequency for related activities |

No conflict is auto-resolved — every conflicting item stays in the plan and the clinician acts through the review gate. Each conflict is recorded as a FHIR **Provenance** (AI-Provenance profile) that targets the affected activities/goals via `targetPath`, lists the source recommendations as entities, carries an AI-authored rationale note, and stores `conflict-id` / `-description` / `-severity` / `-category` / `-status` / `-suggested-resolution` + `AIconfidence` extensions. The CarePlan carries exactly one `careplan-conflict-detected` marker extension. Conflicts read back from these Provenances when a stored plan is viewed (not only in the live run-review view).

The analyst also emits a one-sentence, clinically conservative **suggested resolution** per conflict (advisory only — never auto-applied). It is shown to the clinician under the conflict in the review UI. On a **request-changes** loop the composer runs in revision mode: the prior brief is the base, and the clinician's comment + the prior conflicts (with their suggestions) + the accumulated feedback history are rendered into a durable **"Clinician-directed changes"** section (`render_clinician_directives`) on every composer iteration — so *"resolve all identified conflicts as you suggested"* has a referent that survives the internal review loop. The analyst then re-runs with continuity (same conflict ids) and marks directed conflicts `resolved`; a directed resolution that was not applied triggers one enforcement retry and, failing that, flags the brief naming the unapplied directives. Per-conflict *structured* feedback (target one conflict, record an explicit resolution note) is deferred to [#172](https://github.com/samschifman/cpg-to-acp/issues/172). See [`docs/ai-transparency.md`](../docs/ai-transparency.md#conflict-resolution-feedback-loop) for the loop diagram. The whole revision flow is testable locally, no cluster needed: `pytest tests/test_revision_flow.py` (structural, scripted LLMs) or `LLM_BASE_URL=… python -m tests.test_revision_flow` (live two-round drive).

### Care-plan review gate (round-bound submissions)

The care-plan review is a human gate in the `acpwriter` SonataFlow workflow
(`ReviewCarePlan` state). A `request_changes` decision loops the run back through
recomposition and arms a **new** gate, so the same run can present several review
rounds. The engine tracks the current round in `careplanReviewCount`; the UI
shows it as `reviewIteration` (the two are the same number).

Each submission is **bound to the round it was made against**: the UI stamps the
`ReviewAction` with `reviewRound = reviewIteration`, and the workflow validates
it in the `ValidateReviewRound` state — the workflow engine is the only
authoritative component, so validation lives there, not in the BFF. A submission
whose `reviewRound` no longer matches `careplanReviewCount` (the clinician
reviewed a plan version that has since been superseded) is **discarded** and the
gate re-arms on the current plan, rather than approving content the clinician
never saw. A submission with `reviewRound == null` is **discarded** as well: it
cannot be shown to have been made against the armed round.

This replaces all timing/dedupe machinery that previously lived in the BFF: the
BFF now passes the review through verbatim (wrapping engine-unavailable errors as
`503`) and resolves the run's business key to its SonataFlow instance id. The UI
keys the review panel by round so it remounts fresh each gate, and — because
CloudEvent delivery is at-most-once — offers a neutral retry if a submission
isn't picked up within ~30s (retry is safe by construction: a duplicate is
either the first-consumed event or an engine-discarded stale one).

```mermaid
sequenceDiagram
    participant UI as Review UI
    participant BFF
    participant WF as SonataFlow (acpwriter)
    Note over WF: gate armed, careplanReviewCount = 0
    UI->>BFF: submit review (reviewRound = 0, request_changes)
    BFF->>WF: careplan-reviewed event (reviewRound = 0)
    Note over WF: ValidateReviewRound: 0 == 0 → accept
    WF->>WF: careplanReviewCount → 1, recompose, re-arm gate
    Note over WF: gate armed, careplanReviewCount = 1
    Note over UI: a stale tab still shows round 0
    UI->>BFF: submit review (reviewRound = 0, approve)
    BFF->>WF: careplan-reviewed event (reviewRound = 0)
    Note over WF: ValidateReviewRound: 0 ≠ 1 → discard, re-arm
    UI->>BFF: submit review (reviewRound = 1, approve)
    BFF->>WF: careplan-reviewed event (reviewRound = 1)
    Note over WF: ValidateReviewRound: 1 == 1 → accept → WriteFHIR
```

### Configuration (AI Transparency + reviewer identity)

| Env var | Purpose |
|---|---|
| `ACP_CAPTURE_PROMPTS` | `true` to emit AI-InputPrompt DocumentReferences for the captured prompts |
| `LLM_MODEL_CARD_URL` | URL of the model card; emitted as an AI-ModelCard DocumentReference |
| `ACP_REVIEWER_DISPLAY` | Default reviewer display name recorded as the verifier on approval |
| `ACP_REVIEWER_REFERENCE` | Default reviewer FHIR reference (e.g. `Practitioner/123`). Unset by default: a reference that does not exist in the destination would make every readback fail |
| `ACP_REVIEWER_ID_SYSTEM` | Identifier system for the default reviewer |
| `ACP_REVIEWER_ID_VALUE` | Identifier value for the default reviewer |

Reviewer identity comes from the configured default in `services/reviewer.py`. Browser review requests cannot override it; a SMART identity hint does not establish clinical attribution.

### Review findings and acknowledgement

Run detail carries `reviewFindings`, computed by the server from the stored
bundle, the stored planning brief and the workflow callbacks on every read
(`services/review_findings.py`). The browser never supplies the list, so a
finding cannot be removed by editing a request.

- `blocking` findings refuse approval (`409 artifact-invalid`).
- `advisory` findings must each be acknowledged before approval succeeds
  (`409 findings-unacknowledged` when the list changed since it was shown).
- `info` findings are context only.

Approval writes a **signed approval record** bound to the exact artifact revision
and to the session patient, issuer and write destination. The write path verifies
the signature, the artifact revision and the destination before any transaction,
so a record signed for another artifact or another EHR is refused. See
[Review safeguards](../docs/review-safeguards.md) for the full code table,
guideline selection, allergy and unit findings, and the no-action outcome.

### Delivered versus verified writes

A `2xx` transaction is *delivered*; the local record becomes `active` only then.
The writer then reads the plan back and resolves every reference of the approved
transaction. `verification.status` is `verified`, `failed` or `unavailable`, and
**automations are not published unless it is `verified`** — the publisher refuses
any job with `write-unverified`, on every path including startup recovery. A run
whose write did not deliver or did not verify is shown as failed with its code
(`ehr-unreachable`, `ehr-auth-failed`, `ehr-auth-rejected`, `ehr-rejected`,
`ehr-response-unreadable`, `ehr-response-shape`, `ehr-write-failed`,
`ehr-write-unverified`).

## Clinical Data Extraction

The DMN Executor extracts patient data from FHIR IPS bundles using a layered resolution strategy:

1. **DecisionVariable.extraction** — explicit temporal primitive plus parameters from the CPG manifest
2. **Prior DMN results** — chained decision outputs
3. **DecisionVariable.codes** — terminology codes from DMN metadata (when cpg-ingester provides them)
4. **Concept resolver** — deterministic mapping of 60+ observation terms, 20+ conditions, drug classes, and computed values (age, BMI) to FHIR codes

Temporal queries (time-windowed counts, consecutive readings, rate of change)
are handled by named primitives in `tools/temporal_queries.py`; explicit
annotations are retained in the input-resolution audit trail.

See [Clinical Data QA](../docs/clinical-data-qa.md) for the full architecture.

### Benchmarking

```bash
# 50-question smoke suite
python -m acp_writer.benchmark run --suite smoke --backend current --no-mlflow

# 200-question standard suite
python -m acp_writer.benchmark run --suite standard --backend current --no-mlflow
```

See `benchmarks/README.md` for details.

## Observability

MLflow tracing via `mlflow.langchain.autolog()` + `mlflow.fastapi.autolog()`. Set `MLFLOW_TRACKING_URI` to enable.

## Cluster Deployment

See [`deploy/README.md`](../deploy/README.md) for the full cluster deployment guide.

### Quick reference

```bash
# Full deploy (builds + Helm + OpenShell sandboxes)
acp-writer/deploy/deploy.sh --config deploy/config/cluster.env

# Redeploy without rebuilding images
acp-writer/deploy/deploy.sh --skip-build --tag <sha> --config deploy/config/cluster.env

# Deploy with Helm-managed pods instead of OpenShell sandboxes
acp-writer/deploy/deploy.sh --skip-openshell --config deploy/config/cluster.env

# Verify
acp-writer/deploy/verify.sh --config deploy/config/cluster.env

# Teardown (preserves Secrets and ImageStreams)
acp-writer/deploy/teardown.sh --config deploy/config/cluster.env
```

### Pod-split architecture

In cluster mode (`openshellMode: true`), acp-writer runs as 5 OpenShell sandboxes + 1 Helm pod:

| Sandbox/Pod | Service | Role |
|---|---|---|
| `sb-patient-data` | `acp-patient-data` | IPS scanning, condition extraction |
| `sb-llm-reasoning` | `acp-llm-reasoning` | DMN input resolution, composition, recommendations |
| `sb-decision-engine` | `acp-decision-engine` | DMN evaluation (thin wrapper) |
| `sb-fhir-generation` | `acp-fhir-generation` | FHIR bundle generation |
| `sb-fhir-server` | `acp-fhir-server` | Care plan storage, FHIR write |
| `acp-ui` (Helm) | `acp-ui` | Web UI |

The Kogito decision service (`cpg-decision-svc-decision-service`) runs as a separate Helm deployment.

The UI shows automation BPMN with bpmn.io unless `TRISOTECH_DES_URL` is set, in which case it uses an embedded Trisotech DES viewer. See [BPMN viewer](../deploy/README.md#bpmn-and-dmn-viewer-trisotech-des).

### SonataFlow workflow

The `acpwriter` SonataFlow workflow orchestrates the pipeline: ScanPatient → ResolveGuidelines → ExecuteDMN → RetrieveRecommendations → ComposePlan → GenerateBundle → ReviewFHIR → WritePlan. The workflow and its props CM (`acpwriter-props.yaml`) are applied automatically by `deploy.sh`.

The **Conflict Analyst** is not a separate SonataFlow state — it runs inside the `ComposePlan` step (the llm-reasoning pod's `/api/v1/compose` / `/api/v1/compose-async`), right after the brief-review loop converges, mirroring the monolith ordering. The conflicts it detects are annotated onto the planning brief, which flows unchanged into `GenerateBundle` where the conflict Provenances are emitted. This keeps conflict detection on the split/cluster path without a workflow change.

## Decision Service (Internal)

The decision service bundles no DMN models. It compiles and validates DMN sent by acp-writer at request time; use the acp-writer API rather than calling the internal service directly.

## Browser sessions and publication security

Launch from the EHR at `/api/v1/launch?iss=...&launch=...`; register `/api/v1/launch/callback` as the redirect. Configure `SMART_CLIENT_ID`, `SMART_CLIENT_SECRET`, comma-separated `SMART_ISS_ALLOWLIST`, `SMART_REDIRECT_URI` and exact `ACP_PUBLIC_ORIGIN` on the BFF. Credentials stay server-side. `SMART_FHIR_INTERNAL_BASE` optionally supplies the internal FHIR base for backend requests; the browser continues using the declared EHR origin. Use a single EHR patient-identifier authority per writer deployment.

A launch starts a run for the launched patient and lands on it. Launching at `/api/v1/launch/review?iss=...&launch=...` opens the writer on that patient's existing runs instead: authorization is identical, but the callback starts no run. Instead of reading the patient summary, it confirms the user may see that patient with a count-only search under the user's token (`Patient?_id=...&_summary=count`), which returns no patient fields. Which kind of launch it is is fixed by the address it began at; no query parameter changes it.

The callback creates an eight-hour patient session. Browser requests include its cookie and use the CSRF token from `/api/v1/session` for mutations; logout revokes it. Runs and CarePlans are patient scoped. Direct IPS submission is disabled unless `ACP_ALLOW_DIRECT_IPS=true` for synthetic development/evaluation, and that flag is accepted only with a localhost public origin (the BFF refuses to start otherwise). `SESSION_COOKIE_SECURE=false` is accepted only with a localhost HTTP public origin. Use one BFF replica/worker with Recreate updates.

`ACP_WRITE_TARGET_ISSUERS` is the comma-separated list of EHR issuers whose sessions may write to the destination; a SMART run from any other issuer is `blocked` and the review gate refuses it with `issuer-not-write-target`. Both the BFF and the fhir-server must receive the same value. When running under the operator, set `spec.smart.writeTargetIssuers` instead of `extraEnv`; existing SMART deployments must add that field on upgrade or approvals will be refused. `ACP_ALLOW_PATIENT_IMPORT=true` turns such a run into an explicit patient import instead (it logs a warning at startup) and is intended for development or evaluation only.

Internal callers send the receiver's `X-Service-Token`. Reviews require the displayed `reviewRound` and `artifactRevision`. `/api/v1/write` and status activation require `approval_ref`, `fhir_bundle_ref` and the workflow instance `careplan_id`; a service token, inline bundle or `approved=true` alone cannot publish. Provision `APPROVAL_SIGNING_KEY` only to the BFF and FHIR publication service in this pipeline. MCP generation produces drafts. See [security](../docs/security.md) for deployment wiring, accepted gaps and rotation.

The BFF separately requires `SESSION_SIGNING_KEY` for sessions, launch states and signed run metadata. It must differ from `APPROVAL_SIGNING_KEY`. Local BFF/browser development uses `compose.yml` with `compose.orchestrated.yml`; its default tokens and keys are localhost-only synthetic development values. Run the Medplum loader before recreating the BFF to read `.medplum/smart-client.env`.
