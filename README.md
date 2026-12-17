# Carewright: CPG to Actionable Care Plans

> **Note:** This project is just starting. None of the code in this repo is finalized. Treat it all as experimental and expect volatile and frequent changes.

A multi-agent system that transforms Clinical Practice Guidelines (CPGs) into patient-specific, FHIR-compliant, actionable care plans — built on the Red Hat AI platform.

CPGs are published as narrative documents (PDFs, sometimes hundreds of pages) containing decision logic, recommendations, dosing tables, risk assessments, and care pathways. Today, translating a CPG into actionable care for a specific patient is manual, error-prone, and depends on individual clinician recall. This project bridges that gap with AI while keeping clinical decisions deterministic, auditable, and governed.

**See the project website:** [https://samschifman.github.io/carewright/](https://samschifman.github.io/carewright/)

## Architecture

The system has four application components connected by standards-based contracts, plus shared platform services:

```
  CPG (PDF)
      │
      ▼
┌─────────────┐   DMN    ┌─────────────┐   FHIR CarePlan   ┌──────────┐
│ cpg-ingester │ ───────► │  acp-writer  │ ────────────────► │ mock-EHR │
│              │  Recs    │              │                   └──────────┘
│              │ ───────► │  (Drools /   │   BPMN
└─────────────┘          │   Kogito)    │ ────────────────► ┌────────────┐
                         └─────────────┘                   │ automation  │
                               ▲                           └────────────┘
                               │
                          Patient Data
                           (FHIR IPS)
```

**Standards as contracts:** DMN is the interface between `cpg-ingester` and `acp-writer` for decision logic. FHIR is the interface for patient data and care plans. BPMN is the interface between `acp-writer` and `automation`. Each component is pluggable behind its standard — swap the runtime without changing the producer. Recommendations use a custom contract defined in `shared/cpg_contracts/` (`Recommendation`, `RecommendationBundle`) — no established standard exists for this boundary, so we defined one with normalized certainty grades, cross-references, and source provenance.

## Components

| Directory | Purpose |
|---|---|
| [`cpg-ingester/`](cpg-ingester/) | Parses CPG documents (via Docling) and produces DMN decision tables, recommendations, and BPMN automation templates for acp-writer. Includes a PatternFly 6 / React 19 UI for upload, progress monitoring, and human-in-the-loop review with cyclical feedback gates, plus a FastAPI BFF that mediates between the UI and SonataFlow/MinIO. |
| [`acp-writer/`](acp-writer/) | Composes patient-specific care plans by invoking DMN decision services (Drools/Kogito), retrieving recommendations from its vector store, and integrating patient data from FHIR. Outputs FHIR CarePlans and BPMN for automatable activities. The decision engine and vector store are internal implementation details. Includes the clinician review UI (SMART on FHIR). |
| [`automation/`](automation/) | Receives, validates, and stores approved BPMN produced by acp-writer. Process execution is not included in this release. |
| [`carewright-operator/`](carewright-operator/) | Kubernetes operator for cluster-managed `CPGIngester` and `CarePlanWriter` resources. It provisions OpenShell sandboxes for processing components and reconciles their Kubernetes services, UIs, routes, and SonataFlow workflows. See its [deployment and prerequisite guide](carewright-operator/README.md#1-install-the-prerequisites). |
| [`mock-EHR/`](mock-EHR/) | Mock EHR built on Medplum (FHIR R4, OAuth, SMART on FHIR). Includes a clinical-facing React UI ("CareView EHR") and an IPS Viewer SMART app. Used for development and demonstration. See [`mock-EHR/README.md`](mock-EHR/README.md). |
| [`platform/`](platform/) | Shared infrastructure services (MaaS, MLflow) consumed by multiple application components. On OpenShift AI these are platform capabilities; for local dev this directory provides equivalent deployments. |
| [`shared/`](shared/) | Shared contracts and utilities across components. Used sparingly to prevent coupling. |
| [`docs/`](docs/) | User-facing documentation: architecture, security, deployment guides. |
| [`dev_docs/`](dev_docs/) | Internal development documents: design docs, spikes, project plan. Point-in-time references — may not reflect current state. |

## Pipeline Overview

1. **Ingest CPGs** — Parse complex guideline PDFs into structured, machine-readable form (Docling).
2. **Extract Decision Logic** — LLM extracts operational logic into DMN decision tables — the reviewable, executable artifact at the center of the system.
3. **Extract Recommendations** — Narrative recommendations and clinical rationale become RAG-retrievable context.
4. **Ingest Patient Data** — Query patient data from FHIR (IPS format), fresh for every plan.
5. **Compose Care Plan** — Multi-agent system invokes decision services, retrieves recommendations, and assembles a patient-specific FHIR CarePlan with provenance. Produces BPMN for automatable activities.
6. **Execute Automations** — BPMN process definitions drive care plan activities through pre-approved automation pathways.

## Key Design Principles

- **Deterministic where it matters.** Clinical decisions are made by validated DMN logic executed in a rules engine, not by LLM inference.
- **Standards-based contracts.** DMN, BPMN, and FHIR at every component boundary. Swap any runtime without changing its neighbors.
- **Auditable end-to-end.** Every decision traceable to its guideline source. Full provenance chain in FHIR output.
- **Human-in-the-loop.** Clinicians review and approve DMN tables (extraction) and care plans (composition). The system proposes; clinicians approve.
- **Pluggable architecture.** The platform is the constant; document parsers, decision engines, agent frameworks, vector stores, and automation runtimes are all swappable.

## Introduction Videos

Here is a playlist of videos that introduce the project. The purpose is to provide a high-level understanding of the parts and concepts in the project, not an in-depth exploration of the subjects.

[Full playlist](https://www.youtube.com/playlist?list=PLBrn0oRf1lNM)

Individual Videos:
- [CPG to ACP Intro Part 1: overview](https://youtu.be/bP39Nwj0WUQ) - a general overview of the goals and parts of the project
- [CPG to ACP Intro Part 2: CPG](https://youtu.be/-pfzh3IQH18) - a short introduction to Clinical Practice Guidelines
- [CPG to ACP Intro Part 3: DMN](https://youtu.be/H6Z3my6Lv5Q) - a short introduction to Decision Model and Notation
- [CPG to ACP Intro Part 4: Recommendations](https://youtu.be/h2ekn2hdnfo) - a short introduction to modeling recommendations
- [CPG to ACP Intro Part 5: FHIR](https://youtu.be/LuFMUkjXaOY) - a short introduction to Fast Healthcare Interoperability Resources
- [CPG to ACP Intro Part 6: Care Plan](https://youtu.be/-7EwXg68jMA) - a short introduction to care plans
- [CPG to ACP Intro Part 7: BPMN](https://youtu.be/rotr4CHi794) - a short introduction to Business Process Model and Notation
- [CPG to ACP Intro Part 8: UI](https://youtu.be/CKAtb7Ibbz4) - a brief overview of the user interfaces needed
- [CPG to ACP Intro Part 9: Future](https://youtu.be/vcVf6HB4zy8) - a brief look at future directions for the project
- [CPG to ACP Intro Part 10: Code](https://youtu.be/iU2ok5_p5r8) - a brief overview of the project structure

> **WARNING:** These videos were shot at a point in time; the project may have changed since then. Please refer to the GitHub repository for the latest.

## Getting Started

Use the **operator-managed deployment path** for the application pipelines:

1. Follow the [operator deployment guide](carewright-operator/README.md) to provision
   prerequisites, install the CRDs/operator, and create `CPGIngester` and
   `CarePlanWriter` resources. Keep credentials in Kubernetes Secrets; do not put
   their values in manifests or shell command arguments.
2. For the validated OpenShift development procedure and troubleshooting, use the
   [end-to-end guide](carewright-operator/docs/openshift-e2e.md).
3. For Kubernetes/Kind, read the [bootstrap reference](carewright-operator/docs/bootstrap-prerequisites.md)
   and [Ingress/HTTPS configuration](carewright-operator/docs/ui-exposure.md).
   Portable bootstrap and UI exposure are implemented, but a healthy operator
   Deployment is not proof of a complete application deployment. Full Kind
   workload, EHR/SMART browser, and recovery validation remain incomplete.
4. Use the browser entry and review flow documented for that deployment. A Ready
   custom resource does not prove that an ingestion or care-plan run completed.

The full-system Compose launchers and legacy root/component deployment scripts have been removed. See the
[deployment migration note](docs/deployment-migration.md) for the scope, retained
evaluation tooling, and existing local data/backups. There is no automatic
migration of local volumes or snapshots into an operator-managed deployment.

### Component development and evaluation

Python services, CLI tools, UI development servers, and their unit tests remain
available; see each component's README. These are component development tools,
not another complete-system installation path. Component Containerfiles and image
publishing remain; see [building component images](docs/component-images.md).

The explicitly selected [slice evaluation harness](compose.slice.yml) and
`scripts/run-slice-local.sh` remain pending evaluation-owner sign-off. The slice
configuration is self-contained and is for synthetic evaluation only; it is not
an operator deployment, cluster verification command, or general demo stack.

## Standards Versions

| Standard | Version | Notes |
|---|---|---|
| **DMN** | 1.4 | Latest version supported by Drools/Kogito at conformance level 3. Language namespace: `https://www.omg.org/spec/DMN/20211108/MODEL/` (the per-model target `namespace=` attribute is a unique URI per model). Upgrade to 1.5 when Drools/Kogito formally adds support. |
| **FHIR** | R4 | Via Medplum FHIR server |
| **BPMN** | 2.0 | Phase 4 |

## Developer Setup

### Secret scanning

This repo has two layers of protection against committing secrets:

1. **GitHub Push Protection** — enabled server-side, blocks pushes containing known API key patterns
2. **Gitleaks pre-commit hook** — local scanning before each commit

To activate the local hook:
```bash
brew install gitleaks
git config core.hooksPath .githooks
```

**Never hardcode API keys, passwords, or tokens in source files.** Use environment variables or Kubernetes Secrets. See `AGENTS.md` for the full policy.

## License

This project is licensed under the [Apache License, Version 2.0](https://www.apache.org/licenses/LICENSE-2.0).
