# CPG-to-ACP Documentation

User-facing documentation for the CPG-to-Actionable Care Plans system.

| Document | Description |
|---|---|
| [Application deployment](../carewright-operator/README.md) | Canonical operator-managed application deployment and prerequisite references |
| [Deployment migration](deployment-migration.md) | Removed legacy scripts/manifests, retained tooling, and existing-environment considerations |
| [Component image builds](component-images.md) | Retained Containerfiles, build contexts, and image-publishing inputs |
| [Reference-release security](security.md) | Sessions, service credentials, signed approvals, exposure/access matrices and accepted gaps |
| [Agent Security with OpenShell](openshell-agent-security.md) | How OpenShell sandboxes enforce per-agent security policies on OpenShift |
| [API Gateway](api-gateway.md) | Historical separate-gateway design; not part of the operator-managed deployment |
| [Workflow Orchestration with SonataFlow](sonataflow-orchestration.md) | How SonataFlow orchestrates the pipelines, async callback patterns, and MinIO-based state transfer |
| [Adversarial Review Pattern](adversarial-review-pattern.md) | How agents check agents — the adversarial review architecture across both pipelines |
| [Clinical Data Question Answering](clinical-data-qa.md) | How acp-writer extracts patient data from FHIR IPS bundles — layered resolution, temporal primitives, benchmarking |
| [AI Transparency on FHIR](ai-transparency.md) | How acp-writer labels and traces AI-produced care plans (AI-Device/Provenance/InputPrompt/ModelCard, AIAST, AIconfidence) and records plan-level conflicts as Provenance resources |
| [Automation templates and publication](automation.md) | How CPG automation templates are reviewed, selected, and published; current service limits and configuration |
| [Review safeguards](review-safeguards.md) | Review findings and severities, what approval requires, guideline selection, allergies, units, decision deployment rules, contract versions, object keys, and delivered-versus-verified writes |

For internal development documentation (design docs, spikes, project plan), see [`dev_docs/`](../dev_docs/).
